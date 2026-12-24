"""Link health and tunnel keep-alive: what `gb link status` and `gb link watch` run.

A probe is `{"peer", "mode", "process", "listener", "http", "identity", "state"}`. Something that cannot be
measured from this side reads "n/a": `process` of a remote-tunnel (the far side holds ssh), and
`listener` and `http` of a tunnel with only R forwards (up means the process is alive). `direct`
and `tls` links declare no port at all, so their state is "n/a": no events, not counted by
`status`.

**The health probe proves that a gbd answered, not which one.** It is an unauthenticated GET of
`/api/health` (no bearer is ever sent). `http` is true only for a 200 with a JSON content type whose
body, at most HEALTH_MAX_BYTES, is an object with exactly `api.ANONYMOUS_HEALTH_KEYS` and sane
values. The whole HTTP exchange (connect, request, status line, headers, body) has HTTP_TIMEOUT_S
seconds, however slowly the answer drips. That shape is public, so anything can imitate it. An
anonymous answer carries no identity, so `identity` is normally "unverified". If a response does
carry `X-Fabric-Fingerprint` and the `runners` or `admitted-peers` file names a fingerprint for the
peer, it is compared: "mismatch"
fails the probe, "match" is still only the responder's claim. "n/a" means nothing answered HTTP or
nothing was asked. A far node that honours `loopback-trusted` answers a loopback probe with the
full health payload, so it reads as not healthy.

`step` turns probes into events: FAILS_TO_DOWN consecutive non-up probes emit one `link-down` or
`link-stale` (whichever the fifth probe says), the next `up` probe emits one `link-up`. `since` is
the time of the first failed probe of the outage and `fails` the failed probes in it. The state is
advanced only when the bus took the event.

Restarting (ssh-tunnel only). Only a tunnel with a pidfile whose process is gone is restarted:
`gb link down` removes the pidfile, so a link the operator stopped stays stopped. At most one
start per RESTART_EVERY_S.

While `loopback-trusted` is honoured every pass first stops the tunnels this side runs
(`links.stop_for_trust`), announcing each once as `link-down` with `reason` "loopback-trusted", and
starts none. A tunnel that cannot be stopped cleanly is left alone, announced once with `reason`
"loopback-trusted-stop-failed" and logged as an ALARM every pass; `watch --once` then exits 2. Once
the opt-in is gone the stopped tunnel is restarted under the rules above.

How the ssh exit status is learned: the watcher keeps the Popen of every ssh it starts itself and
polls it, so status 255 writes the backoff file. A process somebody else started (`gb link up`,
an earlier `watch`, `watch --once`) has no readable status. It counts as proven when it was seen
answering the health probe, or seen alive PROVEN_S apart; a proven one is restarted, an unproven
one may well be a refused login and is treated as 255. So a failing ssh is never retried in a
loop, at the price of one BACKOFF_S wait for a tunnel that died before any watcher saw it work.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import time

from . import bus, events, labels, links, proc, transport
from .api import ANONYMOUS_HEALTH_KEYS

FAILS_TO_DOWN = 5
RESTART_EVERY_S = 60
PROVEN_S = 60
HTTP_TIMEOUT_S = 5
CONNECT_TIMEOUT_S = 5
SSH_FAILED = 255
HEALTH_MAX_BYTES = 64 * 1024
HEALTH_MAX_HEADER_BYTES = 16 * 1024
TRUSTED = "loopback-trusted"
STOP_FAILED = "loopback-trusted-stop-failed"
NA = "n/a"
SOURCE = "gb-link"


# ----- probing ---------------------------------------------------------------

def _connect(port):
    try:
        with socket.create_connection((links.LOOPBACK, port), timeout=CONNECT_TIMEOUT_S):
            return True
    except OSError:
        return False


def _recv(sock, deadline, size):
    """One `recv` that cannot outlast `deadline`."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise OSError("the health probe took too long")
    sock.settimeout(left)
    return sock.recv(size)


def _head(head):
    """`(status, {lower-case name: value})` of a response head; ValueError when it is not one."""
    lines = head.decode("latin-1").split("\r\n")
    version, _, rest = lines[0].partition(" ")
    code = rest.split(" ", 1)[0]
    if not version.startswith("HTTP/1.") or len(code) != 3 or not code.isdigit():
        raise ValueError("not an HTTP status line")
    headers = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        name, value = name.lower(), value.strip()
        if not sep or not name or name != name.strip():
            raise ValueError("a malformed header")
        if name == "content-length" and headers.get(name, value) != value:
            raise ValueError("two lengths")
        headers.setdefault(name, value)
    return int(code), headers


def _http_get(port, path, timeout):
    """`(status, content type, body, fingerprint header)` of an unauthenticated GET on loopback.

    No proxy, no redirect, no credential. Connect, request, status line, headers and body share one
    deadline of `timeout` seconds, however slowly the answer drips. The head is at most
    HEALTH_MAX_HEADER_BYTES and at most HEALTH_MAX_BYTES + 1 bytes of the body are returned. The
    request is HTTP/1.0, so a chunked answer is an error, as is a body shorter than its length.
    """
    deadline = time.monotonic() + timeout
    with socket.create_connection((links.LOOPBACK, port), timeout=timeout) as sock:
        sock.settimeout(max(deadline - time.monotonic(), 0.001))
        sock.sendall(("GET %s HTTP/1.0\r\nHost: %s:%d\r\nAccept-Encoding: identity\r\n"
                      "Connection: close\r\n\r\n" % (path, links.LOOPBACK, port)).encode("ascii"))
        data = b""
        while b"\r\n\r\n" not in data:
            if len(data) > HEALTH_MAX_HEADER_BYTES:
                break
            block = _recv(sock, deadline, 4096)
            if not block:
                raise ValueError("no complete response head")
            data += block
        head, sep, body = data.partition(b"\r\n\r\n")
        if not sep or len(head) > HEALTH_MAX_HEADER_BYTES:
            raise ValueError("the response head is too large")
        status, headers = _head(head)
        if "transfer-encoding" in headers:
            raise ValueError("a transfer encoding")
        length = headers.get("content-length")
        if length is not None and not (length.isascii() and length.isdigit()):
            raise ValueError("a bad length")
        want = HEALTH_MAX_BYTES + 1 if length is None else min(int(length), HEALTH_MAX_BYTES + 1)
        while len(body) < want:
            block = _recv(sock, deadline, want - len(body))
            if not block:
                if length is not None:
                    raise ValueError("a short body")
                break
            body += block
    return (status, headers.get("content-type", ""), body[:want],
            headers.get(transport.FINGERPRINT_HEADER.lower(), ""))


def _known_fingerprints(peer):
    """The fingerprints this node records under the name `peer`; empty when it records none."""
    try:
        found = {fp for fp, entry in labels.read_inventory().items() if entry.get("name") == peer}
        found.update(fp for fp, name in transport.read_admitted().items() if name == peer)
    except (OSError, ValueError):
        return set()
    return found


def _health_body(content_type, body):
    """True for the body an anonymous `/api/health` of gbd has."""
    if content_type.split(";")[0].strip().lower() != "application/json":
        return False
    if len(body) > HEALTH_MAX_BYTES:
        return False
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        return False
    return (isinstance(data, dict) and set(data) == set(ANONYMOUS_HEALTH_KEYS)
            and data["ok"] is True
            and isinstance(data["version"], str) and bool(data["version"])
            and isinstance(data["methods"], list) and isinstance(data["routes"], list))


def _health(peer, port, http_get):
    """`(healthy, identity)` of whatever answers on `port`."""
    try:
        status, content_type, body, stated = (http_get or _http_get)(port, "/api/health",
                                                                     HTTP_TIMEOUT_S)
    except (OSError, ValueError):
        return False, NA
    identity = "unverified"
    known = _known_fingerprints(peer) if stated else set()
    if known:
        identity = "match" if stated.strip() in known else "mismatch"
    healthy = identity != "mismatch" and status == 200 and _health_body(content_type, body)
    return healthy, identity


def _alive(peer, pid_alive):
    record = links.read_pid(peer)
    if record is None:
        return False
    if pid_alive is None:
        return links.is_up(peer)
    return bool(pid_alive(*record))


def probe(decl, http_get=None, pid_alive=None, connect=None):
    """One look at one link. Seams:
    `http_get(port, path, timeout) -> (status, content type, body bytes, fingerprint header)`,
    `pid_alive(pid, pid_start) -> bool`, `connect(port) -> bool`."""
    peer, mode = decl["peer"], decl["mode"]
    process = listener = health = identity = NA
    port = None
    if mode == "ssh-tunnel":
        process = _alive(peer, pid_alive)
        port = next((f["listen_port"] for f in decl["forwards"] if f["dir"] == "L"), None)
    elif mode == "remote-tunnel":
        port = decl["probe_port"]
    if port is not None:
        listener = bool((connect or _connect)(port))
        health = False
        if listener:
            health, identity = _health(peer, port, http_get)

    if port is None:
        state = NA if process == NA else ("up" if process else "down")
    elif process is not False and listener and health:
        state = "up"
    elif listener and not health:
        state = "stale"
    else:
        state = "down"
    return {"peer": peer, "mode": mode, "process": process, "listener": listener,
            "http": health, "identity": identity, "state": state}


# ----- transitions -----------------------------------------------------------

def step(prev, result, now):
    """(new record, events). `prev` is None for a link never probed: it is taken to be up."""
    rec = dict(prev or {})
    state = rec.get("state") or "up"
    fails, since = rec.get("fails") or 0, rec.get("since") or 0
    out = []
    kind = None
    if result["state"] == "up":
        if state != "up":
            kind = "link-up"
        payload_fails, payload_since = fails, since
        state, fails, since = "up", 0, 0
    else:
        if not fails:
            since = int(now)
        fails += 1
        payload_fails, payload_since = fails, since
        if state == "up" and fails >= FAILS_TO_DOWN:
            state = result["state"]
            kind = "link-" + state
    if kind:
        peer = result["peer"]
        out.append(events.link_event(
            kind, peer, {"peer": peer, "mode": result["mode"], "fails": payload_fails,
                         "since": payload_since},
            "%s %s" % (kind, peer), SOURCE))
    rec.update(state=state, fails=fails, since=since)
    return rec, out


# ----- the watcher -----------------------------------------------------------

def state_path():
    return os.path.join(links.links_dir(), "watch.json")


def load_state():
    try:
        with open(state_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def save_state(state):
    transport._write_private(state_path(), json.dumps(state, sort_keys=True) + "\n")


def _say(text):
    print("gb link watch: %s" % text, file=sys.stderr)


class Watcher:
    """One `watch` process. Holds the Popen of each ssh it started; the rest is in watch.json."""

    def __init__(self, append=None, spawn=None, popen_of=None, clock=None, http_get=None,
                 pid_alive=None, connect=None, state_reader=None, kill=None, sleep=None):
        self.append = append or bus.append
        self.spawn = spawn
        self.popen_of = popen_of or proc.spawned_popen
        self.clock = clock or time.time
        self.seams = {"http_get": http_get, "pid_alive": pid_alive, "connect": connect}
        self.stop_seams = {"state_reader": state_reader, "kill": kill, "sleep": sleep}
        self.children = {}          # peer -> (pid, Popen)
        self.unclean = False        # the last pass left a tunnel it should have stopped

    def run_once(self):
        state = load_state()
        peers = links.names()
        state = {k: v for k, v in state.items() if k in peers}
        self.unclean = False
        trusted = transport.loopback_trusted()
        # Every tunnel is stopped before anything is probed. By pidfile, not by declaration: an
        # edited declaration does not keep a tunnel running.
        for peer in peers:
            rec = state.get(peer) or {}
            try:
                if trusted:
                    self._stop_trusted(peer, rec)
                elif rec.get("trust", {}).get("sent"):
                    del rec["trust"]
                self._announce_stop(peer, rec)
            except (links.LinkError, OSError) as exc:
                self.unclean = self.unclean or trusted
                _say("ALARM: %s: %s" % (peer, exc) if trusted else "%s: %s" % (peer, exc))
            if rec:
                state[peer] = rec
        for decl in links.list_all():
            peer = decl["peer"]
            try:
                state[peer] = self._one(decl, state.get(peer), trusted)
            except (links.LinkError, OSError) as exc:
                _say("%s: %s" % (peer, exc))
        save_state(state)

    def _stop_trusted(self, peer, rec):
        record = links.read_pid(peer)
        if record is None:
            return
        record = list(record)
        if rec.get("stopped") == record:
            return
        trust = rec.get("trust") or {}
        if trust.get("record") != record:
            trust = {}
        try:
            # After a failed stop the process is only looked at, never signalled again.
            done = links.stop_for_trust(peer, signal_it=trust.get("reason") != STOP_FAILED,
                                        **self.stop_seams)
        except links.LinkError as exc:
            self.unclean = True
            _say("ALARM: %s: loopback-trusted is honoured and the tunnel (pid %d) was not stopped: "
                 "%s. Check the process, then gb link down %s." % (peer, record[0], exc, peer))
            if not trust:
                rec["trust"] = {"record": record, "reason": STOP_FAILED, "sent": False}
            return
        if done == "gone" and not trust:
            return                  # it ended by itself: the ordinary rules judge that
        # Our stop, not an ssh failure: no backoff is owed for it.
        rec.update(stopped=record, handled=record[0])
        if not trust:
            rec["trust"] = {"record": record, "reason": TRUSTED, "sent": False}
            _say("%s: stopped the tunnel (pid %d): loopback-trusted is honoured" % (peer, record[0]))

    def _announce_stop(self, peer, rec):
        """The one `link-down` of a trust stop; kept in `rec` until the bus takes it."""
        trust = rec.get("trust")
        if not trust or trust.get("sent"):
            return
        # Recorded as down, so `step` does not announce the same outage a second time.
        rec.update(state="down", fails=rec.get("fails") or 1,
                   since=rec.get("since") or int(self.clock()))
        ev = events.link_event(
            "link-down", peer, {"peer": peer, "mode": "ssh-tunnel", "fails": rec["fails"],
                                "since": rec["since"], "reason": trust["reason"]},
            "link-down %s (%s)" % (peer, trust["reason"]), SOURCE)
        if self.append(ev):
            trust["sent"] = True
            _say(ev["msg"])
        else:
            _say("%s: the bus did not take link-down; retried next pass" % peer)

    def _one(self, decl, prev, trusted=False):
        peer = decl["peer"]
        child = self.children.get(peer)
        if child:
            child[1].poll()         # reap first: a zombie must not read as a live tunnel
        if trusted and (prev or {}).get("trust"):
            # Already announced. A tunnel we could not stop may still answer: that is no `link-up`.
            return dict(prev)
        result = probe(decl, **self.seams)
        if result["state"] == NA:
            return dict(prev or {})
        now = self.clock()
        rec, out = step(prev, result, now)
        for ev in out:
            if not self.append(ev):
                _say("%s: the bus did not take %s; retried next pass" % (peer, ev["state"]))
                rec["state"] = (prev or {}).get("state") or "up"
                if ev["state"] == "link-up":
                    rec.update(fails=prev["fails"], since=prev["since"])
            else:
                _say(ev["msg"])
        if decl["mode"] == "ssh-tunnel":
            self._keep_alive(peer, rec, result, now, trusted)
        return rec

    def _keep_alive(self, peer, rec, result, now, trusted=False):
        record = links.read_pid(peer)
        if record is None:
            return                  # never started, or stopped by `gb link down`
        if trusted and rec.get("stopped") == list(record):
            return                  # stopped for loopback-trusted: no restart
        pid = record[0]
        if result["process"]:
            if rec.get("pid") != pid:
                rec.update(pid=pid, seen=int(now), proven=False)
            if result["http"] is True or now - rec["seen"] >= PROVEN_S:
                rec["proven"] = True
            return
        if rec.get("handled") != pid:
            child = self.children.get(peer)
            if child and child[0] == pid:
                status = child[1].poll()
                if status is None:
                    return          # it is ours and has not exited
                failed = status == SSH_FAILED
            else:
                failed = not (rec.get("pid") == pid and rec.get("proven"))
            rec["handled"] = pid
            if failed:
                links.write_backoff(peer)
                _say("%s: ssh failed; no restart for %d s" % (peer, links.BACKOFF_S))
        if links.backoff_left(peer, now):
            return
        if now - (rec.get("restart_at") or 0) < RESTART_EVERY_S:
            return
        rec["restart_at"] = int(now)
        try:
            new = links.up(peer, spawn=self.spawn, now=now)
        except (links.LinkError, OSError) as exc:
            _say("%s: not restarted: %s" % (peer, exc))     # `rec` must still be saved
            return
        popen = self.popen_of(new)
        if popen is None:
            self.children.pop(peer, None)
        else:
            self.children[peer] = (new, popen)
        _say("%s: restarted, pid %d" % (peer, new))


def watch(interval=60, once=False, sleep=None, watcher=None):
    """Run passes. With `once`, returns 2 when a tunnel could not be stopped, else 0."""
    watcher = watcher or Watcher()
    while True:
        watcher.run_once()
        if once:
            return 2 if watcher.unclean else 0
        (sleep or time.sleep)(interval)
