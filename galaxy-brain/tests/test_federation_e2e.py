"""End-to-end: the REAL `api.py` serving a real bus, mirrored by the REAL `federation.py`.

CONTRACT §16.9 is a correctness fix in the seam between three modules — `api.py` states the
offset, `transport.fetch_bytes_since` reports whether it did, `federation.mirror_once` refuses
to replicate a peer that did not. Each module's own tests can pass while the seam is broken,
because each mocks the other two. So this file mocks none of them:

  * The origin is **`galaxybrain.api.serve` in its own OS process**, with its own
    `FABRIC_STATE`/`FABRIC_BUS`. Two processes, because `bus.bus_path()` reads the environment
    and one process cannot be both the origin and the mirror at once — an in-process server
    would end up serving the mirror its own output.
  * The client is `transport.fetch_bytes_since` over a loopback socket, and the mirror is
    `federation.mirror_once` writing to this process's own bus.

What each case proves, and the failure it would catch:

  1. a normal mirror works through the real route, with byte-correct `origin_offset` values,
     and `api.py` really does state its offset (`stated` is True, and the value is the one we
     asked from) — the whole mechanism is inert if the header is absent or wrong
  2. multi-byte UTF-8 in a `msg` does not shift later offsets (character counting would)
  3. a **genuine far-end truncation** — the origin's file rewritten shorter under a live
     server — is DETECTED: `federation-reset` on the bus, mirroring stopped, later passes
     inert, and the post-truncation events not silently swallowed
  4. a **deliberately non-compliant** `/api/bus` — the real route with `X-Fabric-Bus-Offset`
     stripped in transit by a loopback proxy — is REFUSED (`PeerNotReplicable`), not mirrored
     on inferred arithmetic. This is the case §16.9 exists for: with the header gone, case 3's
     truncation would be invisible.
  5. an undecodable byte at the origin leaves every later `origin_offset` byte-correct and
     does not push the resume cursor past EOF (which would trip `bus.read_from`'s reset and
     replay the origin's whole bus, forever). Served by a byte-exact reference `/api/bus`
     rather than by `api.py` — see the FINDING in that test: `api.py` derives its header by
     subtracting a *re-encoded* length from a raw-byte offset, so on this one input its own
     arithmetic is off. Reported rather than edited; `api.py` is not this builder's file.

  6. the WIRING added for CONTRACT §16.28 — the half that was missing, since `mirror_once` and
     `mirror_loop` had no production caller at all. The gate is exercised both ways against the
     same live origin (a machine with no `conductor.json` mirrors the `runners` inventory; one
     with a `conductor.json` mirrors nothing), self is excluded by fingerprint against a live
     server that IS this machine, and the three abnormal conditions are separated: an
     unreachable runner writes nothing anywhere, and a runner that will not state its offset is
     `not_replicable` rather than `refused`.

Nothing here writes outside `tempfile.mkdtemp()`, nothing binds anything but `127.0.0.1:0`,
and no remote host is contacted (CONTRACT §0.2/§0.4).
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import galaxybrain
from galaxybrain import bus, events, federation, labels, transport

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: The origin daemon, started exactly as a deployment would start it: `api.serve` on
#: `127.0.0.1:0`. The port is printed because the kernel picked it.
#: Where a slow start is stuck: the child dumps its stacks to stderr at this
#: point, before the parent gives up, and the failure quotes them. The first
#: macOS run (48029d7) timed out 18 times with no clue why.
START_TIMEOUT_S_CHILD = 15

_ORIGIN_MAIN = (
    "import faulthandler, sys\n"
    "faulthandler.dump_traceback_later(15, exit=False)\n"  # START_TIMEOUT_S_CHILD
    "from galaxybrain import api\n"
    "import os\n"
    "httpd, thread = api.serve(api.Context(name='origin', bind='127.0.0.1',\n"
    "                                      fingerprint=os.environ['E2E_ORIGIN_FP']),\n"
    "                          bind='127.0.0.1', port=0)\n"
    "sys.stdout.write('PORT %d\\n' % httpd.server_address[1])\n"
    "sys.stdout.flush()\n"
    "faulthandler.cancel_dump_traceback_later()\n"
    "thread.join()\n"
)

START_TIMEOUT_S = 20.0

#: The origin daemon's identity: it states it and the peer record pins it (the fingerprint check fails closed).
ORIGIN_FP = "SHA256:" + "E" * 43


def origin_line(msg, ts=1786979563):
    """One event as a runner really writes it, as the bytes it really occupies."""
    ev = events.fabric_event("runner-health", "host-a", {"jobs_running": 1}, msg,
                             "runner/host-a")
    # `msg` here is free text, which the mirror does not carry (federation.foreign_line: only a msg
    # matching its template crosses), so the same label rides `cwd` too and the tests read it there
    ev["cwd"] = msg
    ev["ts"] = ts
    return (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")


class _E2ECase(unittest.TestCase):
    """Two state dirs in one tmpdir: `origin/` for the far end, `local/` for this mirror."""

    peer_name = "host-a"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-fed-e2e-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved = dict((k, os.environ.get(k))
                           for k in ("FABRIC_STATE", "FABRIC_BUS", "CC_COCKPIT_STATE",
                                     "FABRIC_AGENT_CREDENTIALS"))
        self.addCleanup(self._restore)

        self.local_dir = os.path.join(self.tmp, "local")
        self.origin_dir = os.path.join(self.tmp, "origin")
        os.makedirs(self.local_dir)
        os.makedirs(self.origin_dir)
        self.origin_bus = os.path.join(self.origin_dir, "events.jsonl")

        os.environ["GB_STATE"] = self.local_dir
        os.environ["FABRIC_STATE"] = self.local_dir
        os.environ["GB_BUS"] = os.path.join(self.local_dir, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.local_dir, "events.jsonl")
        os.environ.pop("CC_COCKPIT_STATE", None)
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "credentials.json")

        # One token, both sides. The peer record carries it explicitly so the client never
        # needs to read the origin's state dir.
        self.token = transport.ensure_token()
        open(transport.legacy_switch_path(), "w").close()   # the shared-token world (R1 legacy switch)
        token_file = os.path.join(self.origin_dir, "token")
        with open(token_file, "w", encoding="utf-8") as f:
            f.write(self.token + "\n")
        os.chmod(token_file, 0o600)
        self.accept_at_origin(self.token)

    #: Who the mirror is, at the origin. Since 2026-11-27 a loopback socket peer confers no
    #: identity (security review P1 / Q3), so the origin must actually recognise the bearer this mirror
    #: presents. It is accepted there as a PER-NODE conductor credential rather than by turning
    #: the origin's legacy switch on: a legacy hit leaves a `legacy-auth` line on the origin's
    #: bus, which this mirror would then copy, and every offset assertion here would move.
    MIRROR_FP = "SHA256:" + "m" * 43

    def accept_at_origin(self, secret, name="mirrorbox"):
        saved = dict((k, os.environ.get(k)) for k in ("GB_STATE", "FABRIC_STATE"))
        os.environ["GB_STATE"] = os.environ["FABRIC_STATE"] = self.origin_dir
        try:
            with open(transport.admitted_path(), "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (self.MIRROR_FP, name))
            transport.accept_peer_token(name, transport.secret_hash(secret), role="conductor")
        finally:
            for key, value in saved.items():
                os.environ[key] = value

    def _restore(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # --- the origin's bus, written as bytes so every offset is measured, not assumed ---

    def seed_origin(self, chunks):
        """Append raw line-bytes to the origin's bus. Returns their byte offsets."""
        offsets = []
        with open(self.origin_bus, "ab") as f:
            pos = f.tell()
            for chunk in chunks:
                offsets.append(pos)
                f.write(chunk)
                pos += len(chunk)
        return offsets

    def origin_size(self):
        return os.path.getsize(self.origin_bus)

    def truncate_origin(self, chunks):
        """Rewrite the origin's bus SHORTER — a real rotation, under a live server."""
        with open(self.origin_bus, "wb") as f:
            for chunk in chunks:
                f.write(chunk)

    def set_origin_generation(self, value):
        """Give the origin's bus a generation, the way `bus.append` would on creation.

        Written here rather than by calling `bus.append` because this harness seeds the origin
        as raw bytes on purpose — every offset in these tests is measured, not produced by the
        code under test.
        """
        path = self.origin_bus + ".generation"
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
        os.chmod(path, 0o600)

    def replace_origin(self, chunks, generation=None):
        """A ROTATION that leaves the bus BIGGER — the case a size check cannot see.

        Deletes and recreates, so it is a different file, and writes more than was there
        before. If `generation` is given the new file gets it; if not, the origin keeps the
        old one, which is what a peer running a build without this field looks like.
        """
        os.remove(self.origin_bus)
        with open(self.origin_bus, "wb") as f:
            for chunk in chunks:
                f.write(chunk)
        if generation is not None:
            self.set_origin_generation(generation)

    # --- the real api.py, in its own process ---

    def start_origin_daemon(self):
        """`api.serve` in a child process whose FABRIC_BUS is the origin's. Returns the port."""
        env = dict(os.environ)
        env["GB_STATE"] = self.origin_dir
        env["FABRIC_STATE"] = self.origin_dir
        env["GB_BUS"] = self.origin_bus
        env["FABRIC_BUS"] = self.origin_bus
        env["PYTHONUNBUFFERED"] = "1"
        env["E2E_ORIGIN_FP"] = ORIGIN_FP                      # it states who it is; the peer record pins the same
        proc = subprocess.Popen([sys.executable, "-c", _ORIGIN_MAIN],
                                cwd=REPO_ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self._stop_daemon, proc)
        # Windows select() accepts sockets only, never anonymous pipe handles. A dedicated
        # reader thread gives both platforms the same bounded "one readiness line" wait.
        lines = []
        ready = threading.Event()
        def read_ready_line():
            lines.append(proc.stdout.readline())
            ready.set()
        reader = threading.Thread(target=read_ready_line, daemon=True)
        reader.start()
        if not ready.wait(START_TIMEOUT_S):
            proc.kill()
            self.fail("the origin daemon never announced a port; its stderr:\n%s"
                      % proc.stderr.read(8192).decode("utf-8", "replace"))
        line = (lines[0] if lines else b"").decode("utf-8", "replace").strip()
        if not line.startswith("PORT "):
            self.fail("the origin daemon did not start: %r / stderr=%r"
                      % (line, proc.stderr.read(4096)))
        return int(line.split()[1])

    def _stop_daemon(self, proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass

    def peer_at(self, port, name=None):
        return {"name": name or self.peer_name, "host": "127.0.0.1", "port": port,
                "token": self.token, "fingerprint": ORIGIN_FP}

    # --- this mirror's own bus ---

    def local_events(self):
        try:
            with open(bus.bus_path(), "r", encoding="utf-8") as f:
                return [bus.parse(line) for line in f.read().splitlines() if line.strip()]
        except OSError:
            return []

    def mirrored(self):
        return [ev for ev in self.local_events() if ev and "origin" in ev]

    def local_states(self):
        return [ev.get("state") for ev in self.local_events() if ev]

    def identity_counts(self):
        counts = {}
        for ev in self.mirrored():
            key = (ev["origin"], ev["origin_offset"])
            counts[key] = counts.get(key, 0) + 1
        return counts


class TestMirrorAgainstTheRealApi(_E2ECase):

    def test_a_normal_mirror_works_and_the_header_is_really_sent(self):
        lines = [origin_line("one"), origin_line("two"), origin_line("three")]
        offsets = self.seed_origin(lines)
        port = self.start_origin_daemon()
        peer = self.peer_at(port)

        # The seam itself, before the mirror: api.py states the offset, and the client can
        # tell that it was stated. If `stated` were False here the mirror below would refuse.
        batch = transport.fetch_bytes_since(peer, 0)
        self.assertTrue(batch.stated, "api.py must send X-Fabric-Bus-Offset (CONTRACT §16.3)")
        self.assertEqual(0, batch.served_offset)
        self.assertEqual(self.origin_size(), batch.next_offset)
        self.assertEqual(b"".join(lines), batch.data)

        result = federation.mirror_once(peer)

        self.assertEqual(3, result.mirrored)
        self.assertEqual(0, result.served_offset)
        self.assertEqual(self.origin_size(), result.offset)
        self.assertEqual(offsets, [ev["origin_offset"] for ev in self.mirrored()])
        self.assertEqual(["one", "two", "three"], [ev["cwd"] for ev in self.mirrored()])
        self.assertEqual(["host-a"] * 3, [ev["origin"] for ev in self.mirrored()])

        # An idle poll: nothing new, nothing written, and emphatically not a refusal.
        idle = federation.mirror_once(peer)
        self.assertEqual(0, idle.mirrored)
        self.assertFalse(idle.stopped)
        self.assertEqual({("host-a", o): 1 for o in offsets}, self.identity_counts())

        # …and an append at the origin is picked up from the same cursor.
        more = self.seed_origin([origin_line("four")])
        self.assertEqual(1, federation.mirror_once(peer).mirrored)
        self.assertEqual(offsets + more, [ev["origin_offset"] for ev in self.mirrored()])

    def test_multibyte_utf8_does_not_shift_later_offsets(self):
        """Byte offsets, end to end. Counting characters anywhere in the chain fails here."""
        lines = [origin_line("ünïcode — em dash 🙂"), origin_line("after")]
        offsets = self.seed_origin(lines)
        port = self.start_origin_daemon()

        result = federation.mirror_once(self.peer_at(port))

        self.assertEqual(2, result.mirrored)
        self.assertEqual(offsets, [ev["origin_offset"] for ev in self.mirrored()])
        self.assertEqual(self.origin_size(), result.offset)
        self.assertEqual("ünïcode — em dash 🙂", self.mirrored()[0]["cwd"])
        # The second line's offset is bigger than its character index — the assertion that
        # something is really being counted in bytes.
        self.assertGreater(offsets[1], len(lines[0].decode("utf-8")))


class TestARealTruncationIsDetected(_E2ECase):
    """Property 4 of federation.py, against a live server and a real file being rewritten."""

    def test_a_truncated_origin_stops_the_mirror_and_says_so(self):
        lines = [origin_line("pre-1"), origin_line("pre-2"), origin_line("pre-3")]
        offsets = self.seed_origin(lines)
        port = self.start_origin_daemon()
        peer = self.peer_at(port)

        self.assertEqual(3, federation.mirror_once(peer).mirrored)
        cursor = federation.read_state(peer)["offset"]
        self.assertEqual(self.origin_size(), cursor)

        # The rotation: the same path, fewer bytes, different content past byte 0.
        self.truncate_origin([origin_line("AFTER-1")])
        self.assertLess(self.origin_size(), cursor)

        # The one available signal, checked at the wire before the mirror sees it: the real
        # api.py, reading past its own EOF, resets to 0 and SAYS 0.
        batch = transport.fetch_bytes_since(peer, cursor)
        self.assertTrue(batch.stated)
        self.assertEqual(0, batch.served_offset)
        self.assertLess(batch.served_offset, cursor)

        with self.assertRaises(federation.FederationReset) as caught:
            federation.mirror_once(peer)

        exc = caught.exception
        self.assertEqual("host-a", exc.peer)
        self.assertEqual(cursor, exc.cursor_offset)
        self.assertEqual(self.origin_size(), exc.observed_size)
        self.assertEqual(1, self.local_states().count("federation-reset"))
        self.assertTrue(federation.is_stopped(peer))

        # Mirroring has STOPPED: the post-rotation line is not mirrored under an identity that
        # a pre-rotation line already used, and no second reset event piles up.
        self.seed_origin([origin_line("AFTER-2")])
        for _ in range(3):
            result = federation.mirror_once(peer)
            self.assertTrue(result.stopped)
            self.assertEqual(0, result.mirrored)
        self.assertEqual(1, self.local_states().count("federation-reset"))
        self.assertEqual({("host-a", o): 1 for o in offsets}, self.identity_counts())
        self.assertEqual(["pre-1", "pre-2", "pre-3"], [ev["cwd"] for ev in self.mirrored()])

        reset = [ev for ev in self.local_events()
                 if ev and ev.get("state") == "federation-reset"][0]
        self.assertEqual("runner/host-a", reset["session"])
        self.assertEqual(federation.RESET_REASON, reset["fab"]["reason"])
        self.assertEqual(cursor, reset["fab"]["cursor_offset"])


# ----- a deliberately non-compliant /api/bus --------------------------------


class TestARotatedOriginThatGrewIsDetected(_E2ECase):
    """The case that motivated the generation, proven end to end through the real route.

    A rotation that leaves the bus SMALLER is caught by `observed < prior_size` and has its
    own test above. This is the other one: the origin's bus is DELETED, RECREATED and REGROWN
    PAST ITS OLD SIZE between two polls. Nothing shrinks. The far end states an offset at or
    above our cursor. Both of federation's size signals are silent — and the new lines then
    lose to `origin_offset <= last` and are dropped as already-mirrored duplicates.

    The control test below runs the identical scenario with no generation published and
    asserts the silent loss actually happens, because a guard is only worth its complexity if
    the thing it prevents is real.
    """

    GEN_A = "a" * 32
    GEN_B = "b" * 32

    def _seed_and_mirror(self, generation):
        first = [origin_line("one"), origin_line("two")]
        self.seed_origin(first)
        self.set_origin_generation(generation)
        port = self.start_origin_daemon()
        peer = self.peer_at(port)
        result = federation.mirror_once(peer)
        self.assertEqual(2, result.mirrored)
        return peer, len(b"".join(first))

    def test_a_bigger_replacement_stops_the_mirror_and_names_the_generation(self):
        peer, size_before = self._seed_and_mirror(self.GEN_A)

        # Strictly larger than what was there, so no size argument can fire.
        bigger = [origin_line("replacement %d with padding %s" % (i, "z" * 40))
                  for i in range(8)]
        self.replace_origin(bigger, generation=self.GEN_B)
        self.assertGreater(self.origin_size(), size_before,
                           "the point of this test is that the origin GREW")

        with self.assertRaises(federation.FederationReset) as caught:
            federation.mirror_once(peer)

        exc = caught.exception
        self.assertEqual(federation.ROTATION_REASON, exc.reason)
        self.assertEqual(self.GEN_A, exc.generation_at_cursor)
        self.assertEqual(self.GEN_B, exc.observed_generation)

        reset = [e for e in self.local_events()
                 if e.get("state") == "federation-reset"]
        self.assertEqual(1, len(reset), "a stop must be announced exactly once")
        fab = reset[0]["fab"]
        self.assertEqual(federation.ROTATION_REASON, fab["reason"])
        self.assertEqual(self.GEN_A, fab["generation_at_cursor"])
        self.assertEqual(self.GEN_B, fab["observed_generation"])
        self.assertEqual("stopped", fab["mirroring"])

    def test_the_stop_is_sticky_and_mirrors_nothing_further(self):
        peer, _ = self._seed_and_mirror(self.GEN_A)
        self.replace_origin([origin_line("new %d %s" % (i, "z" * 40)) for i in range(8)],
                            generation=self.GEN_B)
        with self.assertRaises(federation.FederationReset):
            federation.mirror_once(peer)
        before = len(self.mirrored())
        result = federation.mirror_once(peer)
        self.assertTrue(result.stopped)
        self.assertEqual(federation.ROTATION_REASON, result.reason)
        self.assertEqual(before, len(self.mirrored()),
                         "a stopped mirror kept mirroring")

    def test_WITHOUT_a_generation_the_same_rotation_loses_events_in_silence(self):
        """The control. This asserts the BUG, so the guard above is not solving a hypothetical.

        Identical scenario, except the origin publishes no generation — which is exactly what
        every peer on a build older than this field looks like. Nothing raises and nothing
        lands on the bus.

        **The loss is a prefix, not a total.** Writing this test the mechanism turned out to be
        narrower than "everything is skipped as a duplicate": the mirror resumes from its
        cursor, so the replacement file's first `cursor` bytes are never REQUESTED at all —
        those events are simply gone, with no duplicate check involved. Whatever happens to sit
        past that byte is then mirrored under `(origin, origin_offset)` identities that already
        mean different content. So the real failure is silent partial loss plus identity
        collision, which is worse than a clean skip because the mirror looks like it is
        working. Asserted in that shape rather than the one this test was first written with.
        """
        first = [origin_line("one"), origin_line("two")]
        self.seed_origin(first)                      # NO set_origin_generation
        port = self.start_origin_daemon()
        peer = self.peer_at(port)
        self.assertEqual(2, federation.mirror_once(peer).mirrored)
        cursor = len(b"".join(first))

        replacements = ["replacement %d %s" % (i, "z" * 40) for i in range(8)]
        self.replace_origin([origin_line(m) for m in replacements])
        self.assertGreater(self.origin_size(), cursor)

        result = federation.mirror_once(peer)        # does NOT raise
        self.assertFalse(result.stopped)
        self.assertEqual([], [e for e in self.local_events()
                              if e.get("state") == "federation-reset"],
                         "nothing announced the rotation, which is the defect")

        got = [ev.get("cwd") for ev in self.mirrored()]
        missing = [m for m in replacements if m not in got]
        self.assertTrue(missing,
                        "this control is only meaningful if events were actually LOST; if the "
                        "mirror now gets all of them, re-derive what the gap is before "
                        "trusting the guard above")
        self.assertEqual([], [e for e in self.local_events()
                              if e.get("state") == "federation-reset"],
                         "%d of the origin's events never arrived and nothing said so"
                         % len(missing))


class _HeaderStrippingProxy(object):
    """A loopback relay in front of the real `/api/bus` that deletes ONE response header.

    This is how §16.9's case is produced without stubbing anything: the bytes, the status, the
    `Content-Length` and the routing are all the real `api.py`'s, and only
    `X-Fabric-Bus-Offset` is missing — exactly what a peer running an older daemon, or a proxy
    that filtered the header, looks like from here.

    Deliberately trivial: one request per connection, read to `\\r\\n\\r\\n`, relay, read the
    upstream response to EOF, forward it minus the stripped header line. `urllib` sends
    `Connection: close` and `api.py` honours it, so "to EOF" terminates.
    """

    def __init__(self, upstream_port, strip=transport.OFFSET_HEADER):
        self.upstream_port = upstream_port
        self.strip = strip.lower().encode("ascii")
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve)
        self.thread.daemon = True
        self.thread.start()

    def close(self):
        self.stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=5)

    def _serve(self):
        while not self.stop.is_set():
            try:
                client, _addr = self.sock.accept()
            except OSError:
                return
            try:
                self._one(client)
            except OSError:
                pass
            finally:
                try:
                    client.close()
                except OSError:
                    pass

    def _one(self, client):
        client.settimeout(10.0)
        request = b""
        while b"\r\n\r\n" not in request:
            block = client.recv(65536)
            if not block:
                return
            request += block
        upstream = socket.create_connection(("127.0.0.1", self.upstream_port), timeout=10.0)
        try:
            upstream.sendall(request)
            response = b""
            while True:
                block = upstream.recv(65536)
                if not block:
                    break
                response += block
        finally:
            upstream.close()
        head, sep, body = response.partition(b"\r\n\r\n")
        kept = [line for line in head.split(b"\r\n")
                if not line.lower().startswith(self.strip + b":")]
        client.sendall(b"\r\n".join(kept) + sep + body)


class TestANonCompliantPeerIsRefused(_E2ECase):
    """CONTRACT §16.9's fail-closed rule, end to end, against real bytes.

    The peer here is not broken in any way a mirror can see except one: it will not say where
    the bytes it just sent begin. That single omission makes the truncation proved in
    `TestARealTruncationIsDetected` undetectable, so the honest outcome is to decline — loudly,
    by name, and without touching a single byte of local state.
    """

    def test_a_peer_that_omits_the_header_is_refused_not_mirrored(self):
        lines = [origin_line("one"), origin_line("two")]
        self.seed_origin(lines)
        port = self.start_origin_daemon()
        proxy = _HeaderStrippingProxy(port)
        self.addCleanup(proxy.close)
        silent_peer = self.peer_at(proxy.port)

        # The bytes arrive intact — this is a compliance failure, not a broken connection.
        batch = transport.fetch_bytes_since(silent_peer, 0)
        self.assertEqual(b"".join(lines), batch.data)
        self.assertFalse(batch.stated, "the proxy must actually have stripped the header")

        with self.assertRaises(federation.PeerNotReplicable) as caught:
            federation.mirror_once(silent_peer)

        self.assertEqual([], self.local_events(), "nothing mirrored, no event of any kind")
        self.assertFalse(os.path.exists(federation.cursor_path(self.peer_name)),
                         "and no cursor: an unstated batch teaches us nothing, not even a size")
        exc = caught.exception
        self.assertEqual("host-a", exc.peer)
        self.assertEqual(federation.NOT_REPLICABLE_REASON, exc.reason)
        self.assertIn(transport.OFFSET_HEADER, str(exc))
        self.assertNotIn("federation-reset", self.local_states())
        self.assertFalse(federation.is_stopped(silent_peer))

        # Same peer, same bytes, header restored: it mirrors immediately. The refusal is a
        # refusal to proceed on this evidence, not a verdict on the origin.
        compliant = self.peer_at(port)
        result = federation.mirror_once(compliant)
        self.assertEqual(2, result.mirrored)
        self.assertEqual(self.origin_size(), result.offset)

    def test_the_refusal_is_distinguishable_from_an_idle_poll(self):
        """The operator-facing point of §16.9: "nothing happened" must not look like this."""
        port = self.start_origin_daemon()                 # an origin with an EMPTY bus
        idle = federation.mirror_once(self.peer_at(port))
        self.assertEqual(0, idle.mirrored)
        self.assertFalse(idle.stopped)

        proxy = _HeaderStrippingProxy(port)
        self.addCleanup(proxy.close)
        # Same empty bus, same zero lines — and now a named exception rather than a zero.
        self.assertRaises(federation.PeerNotReplicable,
                          federation.mirror_once, self.peer_at(proxy.port))


# ----- an undecodable byte at the origin ------------------------------------


class _ByteExactBusHandler(BaseHTTPRequestHandler):
    """`/api/bus` as CONTRACT §16.3 specifies it: raw bytes, and a header naming their start.

    A reference implementation, used for one case only — a bus containing a byte that is not
    valid UTF-8. `api.py` cannot serve that case truthfully today (see the FINDING in the test
    below), and `api.py` is not this builder's file to change.
    """

    server_version = "fabric-byte-exact/0"
    path_to_bus = ""
    token = ""

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        presented = transport.bearer_token(self.headers.get("Authorization"))
        if not presented or presented != _ByteExactBusHandler.token:
            self.send_response(401)
            self.end_headers()
            return
        if not self.path.startswith(transport.BUS_ROUTE):
            self.send_response(404)
            self.end_headers()
            return
        start = 0
        if "?" in self.path:
            for pair in self.path.split("?", 1)[1].split("&"):
                if pair.startswith("from="):
                    start = int(pair[len("from="):] or 0)
        try:
            with open(_ByteExactBusHandler.path_to_bus, "rb") as f:
                raw = f.read()
        except OSError:
            raw = b""
        if start > len(raw):
            start = 0                            # bus.read_from's reset-past-EOF behaviour
        chunk = raw[start:]
        cut = chunk.rfind(b"\n")                 # trimmed in BYTES, like bus.read_from
        chunk = chunk[:cut + 1] if cut >= 0 else b""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Content-Length", str(len(chunk)))
        self.send_header(transport.OFFSET_HEADER, str(start))
        self.send_header(transport.FINGERPRINT_HEADER, ORIGIN_FP)
        self.end_headers()
        self.wfile.write(chunk)


class TestAnUndecodableByteAtTheOrigin(_E2ECase):

    def start_byte_exact_origin(self):
        _ByteExactBusHandler.path_to_bus = self.origin_bus
        _ByteExactBusHandler.token = self.token
        server = ThreadingHTTPServer(("127.0.0.1", 0), _ByteExactBusHandler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.daemon = True
        thread.start()

        def _close():
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.addCleanup(_close)
        return server.server_address[1]

    def test_offsets_stay_byte_correct_and_the_cursor_never_passes_eof(self):
        """The compounding half of §16.9, which the old text path got wrong twice over.

        `\\xff` decodes to U+FFFD and re-encodes to THREE bytes. Measuring the decoded copy
        would (a) shift every `origin_offset` after the bad line by two and (b) leave a resume
        cursor two bytes past the origin's EOF — and a cursor past EOF trips
        `bus.read_from`'s reset-to-0, so the next pass replays the entire bus. Every number
        below is a count of bytes received.
        """
        good = origin_line("before")
        corrupt = b'\xff\xfe not json, and not decodable either\n'
        after = origin_line("after")
        offsets = self.seed_origin([good, corrupt, after])
        port = self.start_byte_exact_origin()
        peer = self.peer_at(port)

        result = federation.mirror_once(peer)

        self.assertEqual(2, result.mirrored)
        self.assertEqual(1, result.skipped_unparseable)
        self.assertEqual([offsets[0], offsets[2]],
                         [ev["origin_offset"] for ev in self.mirrored()],
                         "the line after the undecodable one keeps its TRUE byte offset")
        self.assertEqual(self.origin_size(), result.offset)
        self.assertEqual(self.origin_size(), federation.read_state(peer)["origin_size"])

        # The cursor is not past EOF, so the next pass is idle rather than a full replay.
        idle = federation.mirror_once(peer)
        self.assertEqual(0, idle.mirrored)
        self.assertFalse(idle.stopped)
        self.assertNotIn("federation-reset", self.local_states())
        self.assertEqual(2, len(self.identity_counts()))

        # And an append still lands where it really is.
        more = self.seed_origin([origin_line("later")])
        self.assertEqual(1, federation.mirror_once(peer).mirrored)
        self.assertEqual(more[0], self.mirrored()[-1]["origin_offset"])

    def test_the_route_is_byte_exact_even_on_an_undecodable_byte(self):
        """REGRESSION TEST for a defect this file originally pinned, now fixed.

        `api.py:_route_bus` used to compute `served = new_offset - _byte_len(text)` — subtracting
        a **re-encoded** length from `bus.read_from`'s **raw-byte** offset. That was the mirror
        image of the drift removed from `read_from` itself on 2026-08-17: `errors="replace"`
        turns one invalid byte into U+FFFD, which re-encodes to three, so the header understated
        the start by two bytes per invalid byte, and the body served was the substituted copy
        rather than the origin's bytes — unrecoverable by any client.

        It was latent (nothing `bus.append` writes can contain invalid UTF-8, since it only ever
        writes `json.dumps` output) and its failure mode was contained rather than silent: an
        understated offset reads as a shrink, which STOPS the mirror loudly. It was fixed anyway,
        because a replication route that cannot reproduce its source's bytes is not one.

        The route now reads through `bus.read_bytes_from` and never decodes. This test asserts
        the property that fix bought: **byte-exact, on a bus no other test can produce.**
        """
        good = origin_line("before")
        corrupt = b'{"ts":1,"msg":"\xff"}\n'
        self.seed_origin([good, corrupt])
        port = self.start_origin_daemon()
        peer = self.peer_at(port)

        asked = len(good)
        batch = transport.fetch_bytes_since(peer, asked)
        self.assertTrue(batch.stated)
        self.assertEqual(asked, batch.served_offset,
                         "the stated offset is exactly what we asked for, with no "
                         "U+FFFD inflation subtracted from it")
        self.assertEqual(corrupt, batch.data,
                         "and the origin's raw bytes survive the round trip intact")
        self.assertEqual(asked + len(corrupt), batch.next_offset)

        # And with the offsets honest, an unchanged origin is NOT read as a shrink: the mirror
        # advances normally instead of stopping. This is the assertion that would have failed
        # before the fix, and it is the one that matters — a false shrink is a stopped fabric.
        federation.mirror_once(peer)
        self.truncate_origin([good, corrupt])            # unchanged content
        federation.mirror_once(peer)
        self.assertEqual(0, self.local_states().count("federation-reset"),
                         "an unchanged origin must never look truncated")
        self.assertFalse(federation.is_stopped(federation.peer_name(peer)))


# ----- the conductor's mirror, wired the way fabricd wires it (§16.28) ------

class _WiringCase(_E2ECase):
    """`_E2ECase` plus the two files the gate reads: `runners` and `conductor.json`.

    No `conductor.json` is written by default, so this machine IS the conductor — the same
    convention `preflight.check_conductor` reads. `FABRIC_CONDUCTOR` is cleared as well: it
    overrides the path, and a developer with one exported would silently test the other branch.
    """

    def setUp(self):
        _E2ECase.setUp(self)
        saved = os.environ.get("FABRIC_CONDUCTOR")
        os.environ.pop("FABRIC_CONDUCTOR", None)
        self.addCleanup(lambda: os.environ.__setitem__("FABRIC_CONDUCTOR", saved)
                        if saved is not None else os.environ.pop("FABRIC_CONDUCTOR", None))
        self.fingerprint = transport.ensure_identity()["fingerprint"]
        self.runner_fingerprint = ORIGIN_FP          # the live origin states this; the inventory pins it

    def write_inventory(self, port, extra=()):
        """The real `runners` file: this machine, plus the live origin at a loopback port."""
        lines = ["%s conductorbox host=127.0.0.1" % self.fingerprint,
                 "%s %s host=127.0.0.1,port=%d"
                 % (self.runner_fingerprint, self.peer_name, port)]
        lines.extend(extra)
        with open(labels.inventory_path(), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    def become_a_runner(self):
        """Point this machine at a conductor on a loopback port nothing listens on.

        Never the default port: `bin/gbd --once` as a runner tails its conductor, and on a fleet
        machine 127.0.0.1:8787 is the operator's live gbd, which logged this test's scratch
        bearer as an auth refusal (2026-12-08). A closed scratch port is a quiet absence.
        """
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        finally:
            probe.close()
        transport.write_conductor({"name": "conductorbox", "host": "127.0.0.1",
                                   "port": port, "token": self.token})

    def wait_for(self, predicate, timeout=20.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False


class TestTheConductorMirrorsALiveRunner(_WiringCase):
    """The whole path §16.28 says was missing, with nothing stubbed.

    A live `api.serve` in its own process is the origin; the `runners` file is the real
    inventory; `federation.mirror_plan` decides; `federation.start_mirror` runs the thread that
    `bin/gbd` runs. If any link is missing the count assertion below reads zero — which is
    exactly the state the defect describes: implemented, tested, and inert.
    """

    def test_the_thread_mirrors_a_live_runner_exactly_once_per_identity(self):
        first = [origin_line("one"), origin_line("two")]
        offsets = self.seed_origin(first)
        port = self.start_origin_daemon()
        self.write_inventory(port)

        plan = federation.mirror_plan()
        self.assertTrue(plan["conductor"], "no conductor.json, so this machine IS the conductor")
        self.assertEqual([self.peer_name], [p["name"] for p in plan["peers"]],
                         "the inventory minus this machine")

        mirror = federation.start_mirror(stop=threading.Event(), interval=0.02, plan=plan)
        self.addCleanup(mirror.shutdown)
        self.assertTrue(self.wait_for(lambda: len(self.mirrored()) >= 2),
                        "nothing arrived: the mirror is wired to nothing again")

        # New events at the origin WHILE the thread runs arrive too, and only once.
        offsets += self.seed_origin([origin_line("three")])
        self.assertTrue(self.wait_for(lambda: len(self.mirrored()) >= 3))
        self.assertTrue(self.wait_for(lambda: mirror.summary["passes"] >= 6),
                        "and the loop keeps polling a quiet runner without re-mirroring")
        self.assertTrue(mirror.shutdown(timeout=10.0))

        self.assertEqual({(self.peer_name, o): 1 for o in offsets}, self.identity_counts())
        self.assertEqual(["one", "two", "three"], [ev["cwd"] for ev in self.mirrored()])
        self.assertEqual([], mirror.summary["errors"])

    def test_a_machine_with_a_conductor_record_mirrors_the_same_live_runner_never(self):
        """The other half of the gate, against the SAME live origin — a runner mirrors nothing.

        Asserted against a reachable, compliant, admitted origin so the "nothing mirrored" can
        only be the gate: every other reason for an empty bus has been removed.
        """
        self.seed_origin([origin_line("one"), origin_line("two")])
        port = self.start_origin_daemon()
        self.write_inventory(port)
        self.become_a_runner()

        plan = federation.mirror_plan()
        mirror = federation.start_mirror(stop=threading.Event(), interval=0.02, plan=plan)

        self.assertFalse(plan["conductor"])
        self.assertIsNone(mirror, "a runner gets no mirror thread at all")
        time.sleep(0.2)
        self.assertEqual([], self.mirrored())
        self.assertFalse(os.path.exists(galaxybrain.federation_dir()),
                         "and no cursor directory: a runner mirrors nothing, so it writes none")

    def test_the_conductor_does_not_mirror_its_own_bus_into_itself(self):
        """Self-exclusion by fingerprint, proved against a live server that IS this machine.

        The origin here is admitted, reachable and listed in `runners` under THIS machine's
        fingerprint. If self-exclusion were by name — or absent — the conductor would fetch its
        own `/api/bus` and stamp its own lines `origin=conductorbox`, doubling every local
        event forever under an identity `mirrored_line`'s loop guard cannot refuse.
        """
        self.seed_origin([origin_line("mine")])
        port = self.start_origin_daemon()
        with open(labels.inventory_path(), "w", encoding="utf-8") as f:
            f.write("%s conductorbox host=127.0.0.1,port=%d\n" % (self.fingerprint, port))

        plan = federation.mirror_plan()

        self.assertTrue(plan["conductor"])
        self.assertEqual([], plan["peers"])
        self.assertIsNone(federation.start_mirror(stop=threading.Event(), plan=plan))
        self.assertEqual([], self.mirrored())

    def test_an_unreachable_runner_produces_no_event_and_no_state_change(self):
        """A closed lid. Absence is normal here (PLAN T6.4), so it must cost nothing at all."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()
        self.write_inventory(dead_port)

        summary = federation.mirror_all(federation.mirror_plan()["peers"])

        self.assertEqual(1, summary["unreachable"])
        self.assertEqual([], self.local_events(), "no bus event of any kind for an absence")
        self.assertFalse(os.path.exists(galaxybrain.federation_dir()),
                         "and no cursor: we learned nothing, so nothing is recorded")

    def test_a_runner_that_will_not_state_its_offset_is_refused_distinctly(self):
        """§16.9 fail-closed, through the real route with the header stripped in transit.

        Reported as `not_replicable` and never as `refused`: the far end did not reject us, we
        declined it, and the two need opposite actions from a human.
        """
        self.seed_origin([origin_line("one")])
        port = self.start_origin_daemon()
        proxy = _HeaderStrippingProxy(port)
        self.addCleanup(proxy.close)
        self.write_inventory(proxy.port)

        reports = []
        summary = federation.mirror_all(
            federation.mirror_plan()["peers"],
            report=lambda condition, peer, message: reports.append((condition, peer)))

        self.assertEqual([self.peer_name], summary["not_replicable"])
        self.assertEqual([], summary["refused"])
        self.assertEqual([], summary["resets"])
        self.assertEqual(0, summary["mirrored"])
        self.assertEqual([(federation.CONDITION_NOT_REPLICABLE, self.peer_name)], reports)
        self.assertEqual([], self.local_events(), "and no bus event for a daemon mismatch")

    def test_a_wrong_token_over_loopback_is_a_refusal(self):
        """The e2e `refused` case, reproducible over `127.0.0.1` since 2026-11-27.

        This test used to be `..._is_still_not_a_refusal` and pinned the opposite: `api.py`
        exempted every loopback caller from the bearer check, so the far end rejecting our
        token could not be reproduced over loopback at all. That exemption was the finding
        (security review P1 / Q3: behind a tunnel or `ssh -L`, remote traffic IS loopback). Loopback now
        confers no identity, so a wrong token is refused here exactly as from the LAN, and
        nothing is mirrored.
        """
        self.seed_origin([origin_line("one")])
        port = self.start_origin_daemon()
        self.write_inventory(port)

        summary = federation.mirror_all(federation.mirror_plan(token="wrong")["peers"])

        self.assertEqual([self.peer_name], summary["refused"])
        self.assertEqual(0, summary["mirrored"])
        self.assertEqual({}, self.identity_counts())


if __name__ == "__main__":
    unittest.main()
