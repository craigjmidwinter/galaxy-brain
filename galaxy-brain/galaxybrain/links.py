"""Links: how this node reaches a peer, as a declared thing (`<state>/links/<peer>.json`).

Modes: `direct` and `tls` (declarations only; nothing to start), `ssh-tunnel` (this side holds the
ssh session: a dedicated key, a pinned known-hosts file and the forwards) and `remote-tunnel` (the
far side holds the session; this side only has its forwarded listener, `probe_port`). Listen
addresses are always 127.0.0.1 and are not configurable.

A process that was started is not a link that works: health is `gb link status`'s question, not
this module's. Nothing here runs `ssh-keyscan` or retries a failed ssh.

The far side's authorized_keys line (`authorized_keys_line`) always names both a `permitopen` and a
`permitlisten`; a direction the link does not use gets the placeholder `127.0.0.1:1`, which allows
nothing. That still leaves unix-socket forwarding: `port-forwarding` turns it back on and no key
option turns it off. So the far-side account should be a dedicated tunnel account, or the far sshd
should apply `Match User <acct>` with `AllowStreamLocalForwarding no` (and `PermitTTY no`,
`X11Forwarding no`, `AllowAgentForwarding no`). `gb link keygen` prints the same warning.

`keygen` and `up` refuse while this node honours `loopback-trusted` (`transport.loopback_trusted`):
with that opt-in every loopback caller is treated as trusted, so a tunnel's loopback listener would
hand that trust to whoever is at the far end. `up` is also what `gb link watch` restarts with. A
file that is present but refused (symlink, owner, mode) is not honoured and does not block.
A tunnel already running when the opt-in appears is stopped by `gb link watch` (`stop_for_trust`).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import signal
import subprocess
import time

from . import proc, state_home, transport

MODES = ("direct", "tls", "ssh-tunnel", "remote-tunnel")
LOOPBACK = "127.0.0.1"
PORT_MIN, PORT_MAX = 1024, 65535
BACKOFF_S = 900
#: How long `stop_for_trust` waits for a signalled tunnel to exit: STOP_POLLS looks, STOP_POLL_S apart.
STOP_POLLS, STOP_POLL_S = 50, 0.1
KEYGEN_TIMEOUT_S = 30
NOTHING_TO_START = "nothing to start on this side"
#: Placeholder for a forward direction a link does not use. sshd rejects the key for `none` or port 0
#: in authorized_keys, so a real but unusable endpoint is named: port 1 on loopback, which no
#: declaration can use (ports below PORT_MIN are refused) and which only root could listen on.
DENY_FORWARD = "127.0.0.1:1"
#: Printed by `gb link keygen` after the line. No authorized_keys option turns off unix-socket
#: (streamlocal) forwarding once `port-forwarding` is on, so the far sshd must.
FAR_SIDE_WARNING = (
    "warning: this key can still forward unix sockets on the far side. Install the line in a dedicated\n"
    "tunnel account, or have the far sshd apply: Match User <acct> / AllowStreamLocalForwarding no,\n"
    "PermitTTY no, X11Forwarding no, AllowAgentForwarding no.")

_PEER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
#: `links/watch.json` is the watcher's own state, so no peer may take that name.
_RESERVED_PEERS = ("watch",)
# No leading '-' (ssh would read an option), no quote, space or ':' (they end up in argv,
# in `permitopen="..."` and in `-L a:b:c:d`).
_HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}\Z")
_USER_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}\Z")

_HOST_PATTERN = r"(?:[A-Za-z0-9][A-Za-z0-9._-]*|\[[A-Za-z0-9._:-]+\]:\d{1,5})"
_KNOWN_HOSTS_NAMES_RE = re.compile(
    r"(?:%s(?:,%s)*|\|1\|[A-Za-z0-9+/=]+\|[A-Za-z0-9+/=]+)\Z" % (_HOST_PATTERN, _HOST_PATTERN))
_KEY_TYPES = ("ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
              "ecdsa-sha2-nistp521", "sk-ssh-ed25519@openssh.com",
              "sk-ecdsa-sha2-nistp256@openssh.com")


class LinkError(Exception):
    """A refusal; the message is for the operator's terminal, never for the bus."""


# ----- paths -----------------------------------------------------------------

def links_dir():
    return os.path.join(state_home(), "links")


def check_peer(peer):
    """`peer` when it may name a link (and so a file); LinkError otherwise."""
    if not isinstance(peer, str) or not _PEER_RE.match(peer) or peer in _RESERVED_PEERS:
        raise LinkError("not a usable peer name: %r" % (peer,))
    return peer


def _path(peer, suffix):
    return os.path.join(links_dir(), check_peer(peer) + suffix)


def decl_path(peer):
    return _path(peer, ".json")


def key_path(peer):
    return _path(peer, ".key")


def pid_path(peer):
    return _path(peer, ".pid")


def log_path(peer):
    return _path(peer, ".log")


def backoff_path(peer):
    return _path(peer, ".backoff")


def known_hosts_path():
    return os.path.join(links_dir(), "known_hosts")


# ----- declarations ----------------------------------------------------------

def _is_port(value, low=PORT_MIN):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= PORT_MAX


def _matches(regex, value):
    return isinstance(value, str) and regex.match(value) is not None


def problems(decl):
    """[] when `decl` is a valid declaration, else human-readable problems."""
    if not isinstance(decl, dict):
        return ["not an object"]
    out = []
    peer = decl.get("peer")
    if not _matches(_PEER_RE, peer) or peer in _RESERVED_PEERS:
        out.append("peer: not a usable name")
    mode = decl.get("mode")
    if mode not in MODES:
        return out + ["mode: must be one of %s" % ", ".join(MODES)]
    wanted = {"ssh-tunnel": ("ssh", "forwards"), "remote-tunnel": ("probe_port",)}.get(mode, ())
    for key in sorted(str(k) for k in decl):
        if key not in ("peer", "mode") + wanted:
            out.append("%s: not allowed in mode %s" % (key, mode))
    for key in wanted:
        if key not in decl:
            out.append("%s: required in mode %s" % (key, mode))
    if "probe_port" in wanted and "probe_port" in decl and not _is_port(decl["probe_port"]):
        out.append("probe_port: must be %d to %d" % (PORT_MIN, PORT_MAX))
    if "ssh" in wanted and "ssh" in decl:
        out.extend(_ssh_problems(decl["ssh"]))
    if "forwards" in wanted and "forwards" in decl:
        out.extend(_forward_problems(decl["forwards"]))
    return out


def _ssh_problems(ssh):
    if not isinstance(ssh, dict):
        return ["ssh: not an object"]
    out = ["ssh.%s: unknown" % k for k in sorted(str(k) for k in ssh)
           if k not in ("host", "user", "port")]
    if not _matches(_HOST_RE, ssh.get("host")):
        out.append("ssh.host: not a host name or IPv4 address")
    if not _matches(_USER_RE, ssh.get("user")):
        out.append("ssh.user: not a user name")
    if not _is_port(ssh.get("port", 22), low=1):
        out.append("ssh.port: must be 1 to %d" % PORT_MAX)
    return out


def _forward_problems(forwards):
    if not isinstance(forwards, list) or not forwards:
        return ["forwards: at least one is needed"]
    out, seen = [], set()
    fields = ("dir", "listen_port", "target_host", "target_port")
    for i, fwd in enumerate(forwards):
        where = "forwards[%d]" % i
        if not isinstance(fwd, dict) or sorted(str(k) for k in fwd) != sorted(fields):
            out.append("%s: needs exactly %s (listen is always %s)"
                       % (where, ", ".join(fields), LOOPBACK))
            continue
        if fwd["dir"] not in ("L", "R"):
            out.append("%s.dir: must be L or R" % where)
        if not _matches(_HOST_RE, fwd["target_host"]):
            out.append("%s.target_host: not a host name or IPv4 address" % where)
        for key in ("listen_port", "target_port"):
            if not _is_port(fwd[key]):
                out.append("%s.%s: must be %d to %d" % (where, key, PORT_MIN, PORT_MAX))
        if _is_port(fwd["listen_port"]) and fwd["dir"] in ("L", "R"):
            if (fwd["dir"], fwd["listen_port"]) in seen:
                out.append("%s.listen_port: declared twice" % where)
            seen.add((fwd["dir"], fwd["listen_port"]))
    return out


def load(peer):
    """The declaration of `peer`, or None when there is none. LinkError when it is unreadable or
    invalid: a hand-edited file is validated on the way in, never trusted into an ssh argv."""
    path = decl_path(peer)
    try:
        with open(path, "r", encoding="utf-8") as f:
            decl = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise LinkError("cannot read %s: %s" % (path, type(exc).__name__))
    found = problems(decl)
    if not found and decl["peer"] != peer:
        found = ["peer: does not match the file name"]
    if found:
        raise LinkError("invalid declaration %s: %s" % (path, "; ".join(found)))
    return decl


def require(peer):
    decl = load(peer)
    if decl is None:
        raise LinkError("no link declared for %s (gb link add)" % peer)
    return decl


def require_tunnel(peer):
    """The declaration, only when this side is the one that holds the ssh session."""
    decl = require(peer)
    if decl["mode"] != "ssh-tunnel":
        raise LinkError(NOTHING_TO_START)
    return decl


def save(decl):
    found = problems(decl)
    if found:
        raise LinkError("; ".join(found))
    transport._write_private(decl_path(decl["peer"]),
                             json.dumps(decl, indent=2, sort_keys=True) + "\n")


def names():
    """Every peer that has a declaration file, sorted."""
    try:
        entries = os.listdir(links_dir())
    except FileNotFoundError:
        return []
    found = (e[:-len(".json")] for e in entries if e.endswith(".json"))
    return sorted(n for n in found if _PEER_RE.match(n) and n not in _RESERVED_PEERS)


def list_all():
    """Every valid declaration, sorted by peer. An invalid file is left out: `load` says why."""
    out = []
    for peer in names():
        try:
            decl = load(peer)
        except LinkError:
            continue
        if decl is not None:
            out.append(decl)
    return out


# ----- keys and known hosts --------------------------------------------------

def _refuse_loopback_trusted():
    """LinkError while the `loopback-trusted` opt-in is honoured here (see the module docstring)."""
    if transport.loopback_trusted():
        raise LinkError(
            "refused while loopback-trusted is honoured (%s): every loopback caller is treated as "
            "trusted, so a tunnel's loopback listener would hand that trust to whoever is at the "
            "far end. Delete the file first." % transport.loopback_trust_path())


def _run_keygen(argv):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True,
                          timeout=KEYGEN_TIMEOUT_S)


def fingerprint(pub):
    """OpenSSH's `SHA256:...` fingerprint of a public key line."""
    try:
        blob = base64.b64decode(pub.split()[1].encode("ascii"), validate=True)
    except (IndexError, ValueError, binascii.Error):
        raise LinkError("not a public key line")
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")


def keygen(peer, run=None):
    """The dedicated key of `peer`'s tunnel, made only if it does not exist. {"pub", "fingerprint"}."""
    require_tunnel(peer)
    _refuse_loopback_trusted()
    key = key_path(peer)
    if not os.path.exists(key):
        transport.ensure_dir(links_dir())
        argv = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "gb-link-%s" % peer,
                "-f", key]
        try:
            done = (run or _run_keygen)(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            raise LinkError("ssh-keygen did not run: %s" % type(exc).__name__)
        if done.returncode != 0 or not os.path.exists(key):
            raise LinkError("ssh-keygen failed (exit %s)" % done.returncode)
        transport._harden(key)
    try:
        with open(key + ".pub", "r", encoding="utf-8") as f:
            pub = f.read().strip()
    except OSError:
        raise LinkError("%s exists but its .pub cannot be read" % key)
    return {"pub": pub, "fingerprint": fingerprint(pub)}


def authorized_keys_line(decl, pub):
    """The one restricted line the operator pastes into the far side's authorized_keys."""
    pub = pub.strip()
    if "\n" in pub or "\r" in pub or not pub.startswith("ssh-ed25519 "):
        raise LinkError("not an ed25519 public key line")
    # Both directions are always narrowed: `port-forwarding` with no `permitopen` would allow any
    # local forward, unix sockets included (a far tmux socket is a shell), and with no
    # `permitlisten` any loopback listener. A direction with nothing declared gets DENY_FORWARD.
    opens = ['permitopen="%s:%d"' % (f["target_host"], f["target_port"])
             for f in decl["forwards"] if f["dir"] == "L"]
    listens = ['permitlisten="%s:%d"' % (LOOPBACK, f["listen_port"])
               for f in decl["forwards"] if f["dir"] == "R"]
    options = ["restrict", "port-forwarding"]
    options += opens or ['permitopen="%s"' % DENY_FORWARD]
    options += listens or ['permitlisten="%s"' % DENY_FORWARD]
    options.append('command="/bin/false"')
    return "%s %s" % (",".join(options), pub)


def _known_hosts_problem(line):
    if any(ord(c) < 32 and c != "\t" or ord(c) > 126 for c in line):
        return "one line of printable ASCII is needed"
    parts = line.split()
    if len(parts) != 3:
        return "exactly one entry is needed: <host> <key type> <base64 key>, no comment or marker"
    hosts, kind, blob = parts
    if not _KNOWN_HOSTS_NAMES_RE.match(hosts):
        return "host field: names, [host]:port or a hashed name; no wildcards or markers"
    if kind not in _KEY_TYPES:
        return "unknown key type"
    try:
        raw = base64.b64decode(blob.encode("ascii"), validate=True)
    except (ValueError, binascii.Error):
        return "the key is not base64"
    name = kind.encode("ascii")
    if not raw.startswith(len(name).to_bytes(4, "big") + name):
        return "the key does not match its type"
    return ""


def trust_host(peer, line):
    """Pin one host key for `peer`'s tunnel. The line comes from the operator, never from a scan."""
    require_tunnel(peer)
    line = line.rstrip("\r\n")
    why = _known_hosts_problem(line)
    if why:
        raise LinkError("known_hosts line refused: %s" % why)
    path = known_hosts_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            have = f.read()
    except FileNotFoundError:
        have = ""
    if line in have.splitlines():
        return
    if have and not have.endswith("\n"):
        have += "\n"
    transport._write_private(path, have + line + "\n")


# ----- the tunnel process ----------------------------------------------------

def tunnel_argv(decl):
    """The ssh argv of an ssh-tunnel declaration. Nothing from ssh's config or agent is used."""
    ssh = decl["ssh"]
    known = known_hosts_path()
    if any(c.isspace() for c in known):
        known = '"%s"' % known          # ssh splits this option's value into several files
    argv = ["ssh", "-F", "/dev/null", "-N", "-T", "-i", key_path(decl["peer"]),
            "-o", "IdentitiesOnly=yes",
            "-o", "IdentityAgent=none",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes",
            "-o", "UserKnownHostsFile=" + known,
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "ConnectTimeout=10",
            "-p", str(ssh.get("port", 22))]
    for f in decl["forwards"]:
        argv += ["-" + f["dir"], "%s:%d:%s:%d" % (LOOPBACK, f["listen_port"], f["target_host"],
                                                  f["target_port"])]
    argv.append("%s@%s" % (ssh["user"], ssh["host"]))
    return argv


def read_pid(peer):
    """(pid, pid_start) from the pidfile, or None."""
    try:
        with open(pid_path(peer), "r", encoding="utf-8") as f:
            record = json.load(f)
        return int(record["pid"]), str(record.get("start") or "")
    except (OSError, ValueError, TypeError, KeyError):
        return None


def process_state(peer, state_reader=None):
    """proc.PID_ALIVE / PID_GONE / PID_UNKNOWN for the recorded tunnel process (no pidfile: GONE)."""
    record = read_pid(peer)
    if record is None:
        return proc.PID_GONE
    return proc.alive_state(record[0], record[1], state_reader=state_reader)


def is_up(peer, state_reader=None):
    """True unless the tunnel process is definitely gone. This is not a health check."""
    return process_state(peer, state_reader) != proc.PID_GONE


def write_backoff(peer):
    """An ssh exit status of 255 leaves this: no restart for BACKOFF_S."""
    transport._write_private(backoff_path(peer), "255\n")


def backoff_left(peer, now=None):
    """Seconds of backoff still to run, 0 when there is none."""
    try:
        since = os.path.getmtime(backoff_path(peer))
    except FileNotFoundError:
        return 0
    age = (time.time() if now is None else now) - since
    return max(0, int(BACKOFF_S - age + 0.999))


def _spawn(argv, log):
    return proc.spawn_to_file(argv, None, None, log)


def up(peer, spawn=None, state_reader=None, now=None):
    """Start the tunnel detached and record it. Returns the pid. `spawn(argv, log) -> (pid, start)`."""
    decl = require_tunnel(peer)
    _refuse_loopback_trusted()
    if is_up(peer, state_reader):
        raise LinkError("%s is already up (gb link down %s first)" % (peer, peer))
    left = backoff_left(peer, now)
    if left:
        raise LinkError("%s is in backoff after an ssh failure: %d s left (%s)"
                        % (peer, left, backoff_path(peer)))
    if not os.path.exists(key_path(peer)):
        raise LinkError("%s has no key (gb link keygen %s)" % (peer, peer))
    try:
        pid, start = (spawn or _spawn)(tunnel_argv(decl), log_path(peer))
    except OSError as exc:
        raise LinkError("ssh did not start: %s" % type(exc).__name__)
    transport._write_private(pid_path(peer), json.dumps({"pid": pid, "start": start}) + "\n")
    return pid


def down(peer, state_reader=None, kill=None):
    """Stop the tunnel. True when a process was signalled, False when none was running.

    Only a pid whose recorded start time still matches is signalled: a reused pid is a stranger.
    """
    require_tunnel(peer)
    state = process_state(peer, state_reader)
    if state == proc.PID_UNKNOWN:
        raise LinkError("cannot tell whether pid %d is this tunnel; not signalled (check it, then "
                        "remove %s)" % (read_pid(peer)[0], pid_path(peer)))
    if state == proc.PID_ALIVE and not _terminate(peer, read_pid(peer)[0], kill):
        state = proc.PID_GONE
    _unlink(pid_path(peer))
    return state == proc.PID_ALIVE


def _terminate(peer, pid, kill=None):
    """SIGTERM `pid`. False when there is no such process; LinkError when it cannot be signalled."""
    try:
        (kill or os.kill)(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    except OSError as exc:
        raise LinkError("could not stop %s: %s" % (peer, type(exc).__name__))
    return True


def _exited(pid):
    """True for a process that has exited and only awaits its parent (linux)."""
    try:
        return proc.read_proc_stat(pid).rsplit(")", 1)[1].split()[0] in ("Z", "X")
    except (OSError, IndexError):
        return False


def stop_for_trust(peer, state_reader=None, kill=None, sleep=None, signal_it=True):
    """Stop `peer`'s tunnel and see it gone, because loopback-trusted is honoured.

    "stopped" when it was signalled and has exited, "gone" when its pid does not exist. LinkError
    when that cannot be done cleanly: the pid is alive with another or an unknown start time (it is
    not signalled), it cannot be signalled, or it outlives the grace. Unlike `down` the pidfile
    stays, so `watch` restarts the tunnel once the opt-in is gone; `gb link down` removes it.
    `signal_it=False` only looks.
    """
    record = read_pid(peer)
    if record is None:
        return "gone"
    pid, want = record[0], proc.normalize_start(record[1])

    def look():
        state, start = (state_reader or proc.pid_state)(pid)
        if state == proc.PID_GONE or (state_reader is None and _exited(pid)):
            return "gone"
        if state == proc.PID_ALIVE and want and proc.normalize_start(start) == want:
            return "ours"
        return "unsure"

    seen = look()
    if seen == "gone":
        return "gone"
    if seen != "ours":
        raise LinkError("cannot tell that pid %d is this tunnel (start time differs or is unknown); "
                        "not signalled" % pid)
    if not signal_it:
        raise LinkError("pid %d is still running" % pid)
    if not _terminate(peer, pid, kill):
        return "stopped"
    child = proc.spawned_popen(pid)
    for _ in range(STOP_POLLS):
        if child is not None:
            child.poll()                # our own child stays a zombie until reaped
        seen = look()
        if seen == "gone":
            return "stopped"
        (sleep or time.sleep)(STOP_POLL_S)
    raise LinkError("pid %d is still running after SIGTERM" % pid)


def _unlink(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def remove(peer, state_reader=None):
    """Delete `peer`'s declaration, key and process files. Refused while the tunnel is up.

    An invalid declaration can still be removed. The shared known_hosts file is kept.
    """
    if not os.path.exists(decl_path(peer)):
        raise LinkError("no link declared for %s" % peer)
    if is_up(peer, state_reader):
        raise LinkError("%s is up (gb link down %s first)" % (peer, peer))
    for path in (key_path(peer), key_path(peer) + ".pub", pid_path(peer), log_path(peer),
                 backoff_path(peer), decl_path(peer)):
        _unlink(path)
