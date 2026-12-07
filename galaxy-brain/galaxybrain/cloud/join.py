"""First-class nodes: `gb cloud create --join` launches a machine AND admits it to the operator's own fleet in one step, and `destroy`, `reap` and `kill` revoke it first.

THIS IS THE ONE PLACE A CLOUD MACHINE IS ADMITTED, and admission is the gate the fleet keeps for a human (C-6). So everything here is opt-in, narrow and undoable:

  * DEFAULT OFF. `cloud.json` must carry a `join` object, and `create` must be given `--join` and `--yes`.
  * THE FINGERPRINT IS READ OVER A PINNED CONNECTION. Before anything is admitted the machine's firewall rules are read and the join is REFUSED if any rule opens the gb port to
    any source (a group that lets anyone reach gb is not a machine to admit). The ssh connection then uses `StrictHostKeyChecking=yes` against the host keys the machine printed
    on its own console, read through the provider's API, so a party on the network between this machine and the new one cannot hand back a fingerprint of its own. (The new machine
    writes its own console: this pins against a man in the middle, not against the machine lying about itself.)
  * NO SECRET TRAVELS. Each side mints its own outbound secret and sends only its `sha256:` hash to the other (`gb peer-token create` / `accept`, via=join), the way a human does it.
  * ONE ssh TUNNEL, started by this program on the operator's own machine, to the machine's loopback gb port. No gb port is opened to any CIDR.
  * EVERY STEP IS RECORDED BEFORE IT IS TAKEN in `cloud-joins.json` (0600), so a crash leaves what is needed to undo it. A join that fails half way is ROLLED BACK (tunnel, credentials,
    runners line, admission) and the machine destroyed. `revoke` is the same undoing, run before `destroy`/`reap`/`kill` destroy a joined machine.

Every process-starting step goes through the injected `ssh` object (the real one is in runner.py, the only module that starts a process); the conductor side goes through
`Conductor`, which calls the same transport functions `gb admit`, `gb peer-token` and `gb revoke` call.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time

from .. import bus, proc, transport
from .. import peerops
from .provider import CloudError

JOINS = "cloud-joins.json"
JOIN_LOCK = "cloud-joins.lock"
LOCK_TIMEOUT_S = 30
FINGERPRINT_COMMAND = "cat ~/.fabric/peer/fingerprint"          # where `gb identity` keeps it on the machine (docs/INSTALL.md, state layout)
_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9:._-]{0,127}\Z")
# transport's own patterns end in `$`, which also matches before a trailing newline; everything this module puts in a file or a remote command is checked with \A...\Z first.
_NODE_NAME = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_FP_STRICT = re.compile(r"\ASHA256:[A-Za-z0-9+/]{20,60}\Z")          # no '=' padding: transport names the credential file WITHOUT it, so a padded copy would collide with the unpadded peer's
_FP_PADDED = re.compile(r"\ASHA256:[A-Za-z0-9+/]{20,60}={1,2}\Z")
_HASH_STRICT = re.compile(r"\Asha256:[0-9a-f]{64}\Z")


class JoinRefused(CloudError):
    """The join was not started or was refused before anything was admitted: nothing to undo."""


class JoinFailed(CloudError):
    """The join began and failed; what it had done has been undone (or the message says what could not be)."""


class JoinConfig(object):
    """What `cloud.json`'s `join` object says. Every field is required: there are no built-in values."""

    __slots__ = ("ssh_user", "ssh_key", "gb_port", "local_port", "conductor_port", "labels", "wait_s", "poll_s")

    def __init__(self, ssh_user, ssh_key, gb_port, local_port, conductor_port=None, labels="cloud=aws", wait_s=600, poll_s=10):
        for name, value in (("gb_port", gb_port), ("local_port", local_port)):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
                raise ValueError("join.%s must be a port number, got %r" % (name, value))
        if conductor_port is not None and (isinstance(conductor_port, bool) or not isinstance(conductor_port, int) or not 1 <= conductor_port <= 65535):
            raise ValueError("join.conductor_port must be a port number, got %r" % (conductor_port,))
        if not isinstance(ssh_user, str) or not re.match(r"\A[a-z_][a-z0-9_-]{0,31}\Z", ssh_user):
            raise ValueError("join.ssh_user must be a plain account name, got %r" % (ssh_user,))
        if not isinstance(ssh_key, str) or not ssh_key or "\n" in ssh_key:
            raise ValueError("join.ssh_key must be the path of the operator's private key file")
        if conductor_port is not None and gb_port + 1 > 65535:
            raise ValueError("join.gb_port is %d: the reverse forward uses gb_port + 1, which is not a port" % gb_port)
        self.ssh_user, self.ssh_key, self.gb_port, self.local_port = ssh_user, ssh_key, gb_port, local_port
        self.conductor_port, self.labels, self.wait_s, self.poll_s = conductor_port, labels, wait_s, poll_s


# ---- pure parts ----------------------------------------------------------------------------------------------------------
def open_gb_port(rules, port):
    """The inbound rules that let ANY source reach `port`: those whose protocol is tcp or all, whose range covers it, whatever the source (a CIDR, another group, a prefix list,
    or one we cannot attribute). A rule with no port range (`-1`) covers every port."""
    bad = []
    for r in rules:
        proto = str(r.get("proto"))
        if proto not in ("tcp", "6", "-1"):
            continue
        lo, hi = r.get("from", -1), r.get("to", -1)
        if proto == "-1" or lo in (None, -1) or hi in (None, -1) or lo <= port <= hi:
            bad.append(r)
    return bad


def known_hosts_text(host, keys):
    """`known_hosts` lines pinning `host` to exactly `keys`."""
    if not _ID.match(host or ""):
        raise JoinRefused("the machine's address %r is not a plain host name" % (host,))
    return "".join("%s %s\n" % (host, k) for k in keys)


def _valid_fp(fp):
    return isinstance(fp, str) and bool(_FP_STRICT.match(fp))


def _ssh_common(host, user, known_hosts_path, key):
    if not _ID.match(host or "") or not re.match(r"\A[a-z_][a-z0-9_-]{0,31}\Z", user or ""):
        raise JoinRefused("not a plain host and user: %r %r" % (host, user))
    # -F /dev/null: none of the operator's ssh config (a ProxyCommand, a Host * block, a wider known_hosts) applies; GlobalKnownHostsFile=/dev/null: only the pinned file is trusted.
    return ["ssh", "-F", "/dev/null", "-i", key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=%s" % known_hosts_path,
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "ConnectTimeout=15", "-o", "ForwardAgent=no", "-o", "ForwardX11=no"]


def ssh_exec_argv(host, user, known_hosts_path, key, command):
    """argv for running `command` on the machine: host key checking STRICT against the pinned file, no agent forwarding, no password prompt, no shell on this side."""
    return _ssh_common(host, user, known_hosts_path, key) + ["%s@%s" % (user, host), command]


def ssh_tunnel_up_argv(host, user, known_hosts_path, key, control_path, forwards):
    """argv for the ONE tunnel: a background master with a control socket, every forward bound to 127.0.0.1 on this machine (`L`: local port -> the machine's loopback port;
    `R`: the machine's loopback port -> a port on this machine's loopback). Nothing is bound to any other address."""
    argv = _ssh_common(host, user, known_hosts_path, key) + ["-M", "-S", control_path, "-f", "-N", "-o", "ExitOnForwardFailure=yes",
                                                                       "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3"]
    for kind, a, b in forwards:
        if kind == "L":
            argv += ["-L", "127.0.0.1:%d:127.0.0.1:%d" % (a, b)]
        elif kind == "R":
            argv += ["-R", "127.0.0.1:%d:127.0.0.1:%d" % (a, b)]
        else:
            raise ValueError("a forward is L or R, got %r" % (kind,))
    return argv + ["%s@%s" % (user, host)]


def ssh_tunnel_down_argv(host, user, control_path):
    return ["ssh", "-F", "/dev/null", "-S", control_path, "-O", "exit", "%s@%s" % (user, host)]


def state_private(state):
    """None when the state directory holds nothing for group or other (POSIX 0700); else why not. The join record, the ssh control sockets and the credentials live under it. (Windows:
    its ACL is restricted by the state directory's own writers, and st_mode says nothing there.)"""
    if os.name == "nt":
        return None
    try:
        st = os.stat(state)
    except OSError as exc:
        return "cannot be read (%s)" % (exc.strerror or exc)
    if st.st_mode & 0o077:
        return "is accessible to group or other (mode %o)" % (st.st_mode & 0o777)
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return "is owned by another user"
    return None


# ---- the conductor's side: the same functions the CLI verbs call ---------------------------------------------------------------
class Conductor(object):
    """This machine's side of an admission. `own_name` and `own_fingerprint` say who the conductor is."""

    def __init__(self, own_name, own_fingerprint):
        if not (isinstance(own_name, str) and _NODE_NAME.match(own_name)) or not _valid_fp(own_fingerprint):
            raise ValueError("the conductor needs a name and a fingerprint of its own")
        self.name, self.fingerprint = own_name, own_fingerprint

    def name_taken(self, name):
        return name in set(transport.read_admitted().values())

    def fingerprint_known(self, fp):
        """Where this machine already knows `fp`, as a list of file names: its own identity, `admitted-peers`, `peer-tokens`, `runners`, `peer-creds`. Non-empty means `fp` is
        somebody ELSE's (or this machine's own): a new machine must not be admitted under it, because admitting would replace that peer's credential and its runners line, and the
        revoke that undoes the join would revoke the REAL node."""
        from .. import labels as labels_mod
        norm = lambda x: str(x).rstrip("=")                   # transport files a credential under the fingerprint WITHOUT its padding, so compare without it
        want = norm(fp)
        known = []
        if want == norm(self.fingerprint):
            known.append("this conductor's own identity")
        if any(norm(k) == want for k in transport.read_admitted()):
            known.append("admitted-peers")
        if any(norm(e["fingerprint"]) == want for e in transport.read_peer_tokens()[0]):
            known.append("peer-tokens")
        if any(norm(k) == want for k in labels_mod.read_inventory()):
            known.append("runners")
        try:
            if os.path.lexists(transport.peer_creds_path(fp)) or os.path.lexists(transport.peer_creds_path(want)):
                known.append("peer-creds")
        except ValueError:
            pass
        return known

    def admit(self, fp, name):
        transport.admit(fp, name)

    def accept(self, name, digest):
        return transport.accept_peer_token(name, digest, role="runner", via="join")

    def make_credential(self, fp):
        return transport.create_peer_cred(fp, replace=True)

    def add_runner(self, fp, name, labels):
        from .. import labels as labels_mod
        transport.add_inventory_line(fp, name, labels, labels_mod.inventory_path())

    def revoke(self, fp, name):
        return peerops.revoke(fp, name)


def local_conductor():
    """This machine as the conductor: its own name and its identity's fingerprint (created if it has none)."""
    return Conductor(peerops.own_name(), transport.ensure_identity()["fingerprint"])


# ---- the record of joins -------------------------------------------------------------------------------------------------
class Store(object):
    """`cloud-joins.json`: {instance id: record}. Written atomically, 0600, before each step is taken."""

    def __init__(self, state):
        self.path = os.path.join(state, JOINS)
        self.state = state
        self._rlock = threading.RLock()
        self._depth, self._fd = 0, None

    @contextlib.contextmanager
    def lock(self, timeout=None):
        """Hold the join lock: ONE at a time across processes (flock/msvcrt, the bus's own bounded pattern on a dedicated file) and threads, and re-entrant for this store, so the
        code that holds it across a check-then-admit can still `put`. A lock not taken in time raises JoinRefused: nothing is done unlocked."""
        timeout = LOCK_TIMEOUT_S if timeout is None else timeout
        if not self._rlock.acquire(timeout=timeout):
            raise JoinRefused("another join in this process holds the join lock")
        try:
            if self._depth == 0:
                os.makedirs(self.state, exist_ok=True)
                fd = os.open(os.path.join(self.state, JOIN_LOCK), os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    bus._os_lock(fd, True, timeout)
                except BaseException as exc:
                    os.close(fd)
                    if isinstance(exc, bus.BusLockTimeout):
                        raise JoinRefused("another join holds the join lock (%s): nothing was done" % exc)
                    raise
                self._fd = fd
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
                if self._depth == 0:
                    try:
                        bus._os_unlock(self._fd)
                    finally:
                        os.close(self._fd)
                        self._fd = None
        finally:
            self._rlock.release()

    def all(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, instance_id):
        return self.all().get(instance_id)

    def put(self, instance_id, record):
        with self.lock():
            data = self.all()
            data[instance_id] = record
            self._write(data)

    def drop(self, instance_id):
        with self.lock():
            data = self.all()
            if data.pop(instance_id, None) is not None:
                self._write(data)

    def _write(self, data):
        os.makedirs(self.state, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".cloud-joins.", dir=self.state)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            if os.name == "nt" and not proc.restrict_windows_acl(tmp):   # a mode means nothing on Windows: the join record is private there only through its ACL
                raise OSError("could not restrict the join record to its owner")
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


# ---- the join and its undoing --------------------------------------------------------------------------------------------------
class Joiner(object):
    def __init__(self, provider, ssh, conductor, store, cfg, state, clock=time.time, sleep=time.sleep):
        self.provider, self.ssh, self.conductor, self.store, self.cfg = provider, ssh, conductor, store, cfg
        self.state, self.clock, self.sleep = state, clock, sleep

    # -- waiting -----------------------------------------------------------------------------------------------------------
    def _wait(self, what, probe):
        deadline = self.clock() + self.cfg.wait_s
        while True:
            value = probe()
            if value:
                return value
            if self.clock() >= deadline:
                raise JoinRefused("%s did not appear within %d s" % (what, self.cfg.wait_s))
            self.sleep(self.cfg.poll_s)

    def _remote(self, host, kh, command):
        rc, out, err = self.ssh.exec(host, self.cfg.ssh_user, kh, command)
        if rc != 0:
            raise JoinFailed("the command on the machine failed (exit %s): %s" % (rc, (err or out or "").strip()[:200]))
        return out

    # -- join --------------------------------------------------------------------------------------------------------------------
    def join(self, instance_id, name):
        """Admit the running machine `instance_id` as `name`. Returns its record. Raises JoinRefused (nothing done) or JoinFailed (undone)."""
        if not isinstance(name, str) or not _NODE_NAME.match(name):
            raise JoinRefused("%r is not a node name ([A-Za-z0-9._-])" % (name,))
        why = state_private(self.state)
        if why:
            raise JoinRefused("the state directory %s %s: a join writes credentials and sockets there" % (self.state, why))
        if self.conductor.name_taken(name):
            raise JoinRefused("the name %s is already admitted: choose another, or revoke it first" % name)
        host = self._wait("the machine's address", lambda: self.provider.address(instance_id))
        keys = self._wait("the machine's SSH host keys on its console", lambda: self.provider.host_keys(instance_id))
        offending = open_gb_port(self.provider.ingress(instance_id), self.cfg.gb_port)
        if offending:
            r = offending[0]
            raise JoinRefused("the security group %s lets %s reach port %s (rule %s %s-%s): no gb port may be open to any source; nothing was admitted"
                              % (r.get("group"), r.get("source"), self.cfg.gb_port, r.get("proto"), r.get("from"), r.get("to")))
        kh = known_hosts_text(host, keys)
        fp = self._wait("the machine's gb identity", lambda: self._read_fingerprint(host, kh))
        record = {"instance": instance_id, "name": name, "host": host, "user": self.cfg.ssh_user, "fingerprint": fp, "stage": "fingerprinted", "tunnel": "", "created": int(self.clock())}
        # ONE LOCK across "is this fingerprint new?" and "admit it": two joins of machines cloned from one image both report the same fingerprint, and without the lock both pass
        # the check, both admit, and the rollback of one revokes the other. The loser finds the winner's admission and is refused. The record is written inside the same hold.
        with self.store.lock():
            if self.conductor.name_taken(name):                  # the early check above is only a courtesy: this one, under the lock, is the one that holds
                raise JoinRefused("the name %s is already admitted: choose another, or revoke it first" % name)
            known = self.conductor.fingerprint_known(fp)
            if known:
                raise JoinRefused("the machine reports the fingerprint %s, which this machine already knows (%s): a cloned image or an impostor, not a new node; nothing was admitted "
                                  "and nothing of that peer was touched" % (fp, ", ".join(known)))
            try:
                self.store.put(instance_id, record)               # BEFORE the first change to the fleet's files: a crash from here on leaves what is needed to undo it
                self.conductor.admit(fp, name)
                record["stage"] = "admitted"
                self.store.put(instance_id, record)
            except BaseException as exc:
                self._rolled_back(instance_id, exc)
        try:
            self._credentials(host, kh, fp, name)
            record["stage"] = "credentialled"
            self.store.put(instance_id, record)
            self.conductor.add_runner(fp, name, self.cfg.labels)
            record["stage"] = "listed"
            self.store.put(instance_id, record)
            record["tunnel"] = self._tunnel_path(instance_id)
            record["stage"] = "tunnelling"
            self.store.put(instance_id, record)                   # the tunnel is on record BEFORE it is started: a failure or a crash mid-start still gets it closed
            self._tunnel(host, kh, record["tunnel"])
            record["stage"] = "joined"
            self.store.put(instance_id, record)
            return record
        except BaseException as exc:
            self._rolled_back(instance_id, exc)

    def _rolled_back(self, instance_id, exc):
        """Undo what the join did and raise JoinFailed saying so (and what could not be undone)."""
        problems = self.revoke(instance_id)
        if not isinstance(exc, Exception):
            raise exc                                              # Ctrl-C and exit: undone first, then they propagate as themselves, never as a JoinFailed
        msg = "the join failed (%s) and was rolled back" % (exc,)
        if problems:
            msg += "; NOT undone: %s" % "; ".join(problems)
        raise JoinFailed(msg)

    def _read_fingerprint(self, host, kh):
        rc, out, err = self.ssh.exec(host, self.cfg.ssh_user, kh, FINGERPRINT_COMMAND)
        fp = (out or "").strip()
        if rc == 0 and _FP_PADDED.match(fp):
            raise JoinRefused("the machine reports a PADDED fingerprint (%r): that spelling names the same credential file as the unpadded one, so it could stand in for a known peer; refused" % fp)
        return fp if rc == 0 and _valid_fp(fp) else ""

    def _credentials(self, host, kh, fp, name):
        """Each side mints its own secret and hands the OTHER only the hash. The conductor's name and fingerprint are validated before they are placed in a remote command."""
        c = self.conductor
        self._remote(host, kh, "gb admit %s %s --yes" % (c.fingerprint, c.name))
        out = self._remote(host, kh, "gb peer-token create %s" % c.name)
        m = re.search(r"gb peer-token accept \S+ (sha256:[0-9a-f]{64})(?:\s|\Z)", out or "")
        if not m or not _HASH_STRICT.match(m.group(1)):
            raise JoinFailed("the machine did not print a credential hash")
        c.accept(name, m.group(1))                                 # the machine's secret never left it; only this hash did
        digest = c.make_credential(fp)
        if not _HASH_STRICT.match(digest or ""):
            raise JoinFailed("this machine's credential hash is not a hash")
        self._remote(host, kh, "gb peer-token accept %s %s --role conductor" % (c.name, digest))

    def _tunnel_path(self, instance_id):
        return os.path.join(self.state, "cloud-tunnel-%s.sock" % re.sub(r"[^A-Za-z0-9]", "", instance_id)[-24:])

    def _tunnel(self, host, kh, ctl):
        forwards = [("L", self.cfg.local_port, self.cfg.gb_port)]
        if self.cfg.conductor_port:
            forwards.append(("R", self.cfg.gb_port + 1, self.cfg.conductor_port))
        rc, err = self.ssh.tunnel_up(host, self.cfg.ssh_user, kh, ctl, forwards)
        if rc != 0:
            raise JoinFailed("the ssh tunnel did not come up: %s" % (err or "").strip()[:200])

    # -- revoke ------------------------------------------------------------------------------------------------------------------
    def revoke(self, instance_id):
        """Undo a join, in the order that cuts access first: the tunnel, then the conductor's lines and credentials. Returns [] when all is undone (the record is dropped),
        else what could not be (the record stays, so a later reap retries)."""
        rec = self.store.get(instance_id)
        if rec is None:
            return []
        problems = []
        if rec.get("tunnel"):
            try:
                rc, err = self.ssh.tunnel_down(rec.get("host", ""), rec.get("user", "ubuntu"), rec["tunnel"])
                if rc != 0:
                    problems.append("the tunnel did not close (%s)" % (err or rc))
            except Exception as exc:                                # noqa: BLE001
                problems.append("the tunnel did not close (%s)" % type(exc).__name__)
        if rec.get("fingerprint"):
            try:
                self.conductor.revoke(rec["fingerprint"], rec.get("name", ""))
            except Exception as exc:                                # noqa: BLE001
                problems.append("revoking %s failed (%s)" % (rec.get("name"), type(exc).__name__))
        if problems:
            return problems
        self.store.drop(instance_id)
        return []
