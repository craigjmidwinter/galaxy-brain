"""The conductor's signature on a remote-send request (the H1 review's condition 2), verified on the runner side.

The conductor's stemd signs every `send-requested` line it records with this package's own Ed25519 identity key
(`<state>/peer/key`, through `ssh-keygen -Y sign`, namespace `gb-remote-send@v1`) over a canonical payload: the request id,
the target host, the session, the time, the sha256 of the text and the signer (the signing machine's gb fingerprint). The line carries the signature (`sig`) and the signing
key's public line (`sig_pub`). This module checks it the same way brainstem's `_stem_remote_send.verify` does, byte for byte
(both test suites hold the same vector): the key is trusted only when its fingerprint is the conductor fingerprint pinned in
this runner's own `conductor.json`, and a missing signature, a missing pin or a missing `ssh-keygen` refuses.

Standard library plus the system `ssh-keygen`, which `transport.ensure_identity` already uses to make the key. Nothing
here reads a private key.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

NAMESPACE = "gb-remote-send@v1"
SIG_MAX = 4096
PUB_RE = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]{60,80}={0,2}\Z")

#: THE DEFAULT for remote send: True = ON for the fleet-admitted, per-node-authenticated, pinned conductor->runner link (a
#: runner's intake takes in its conductor's signed lines with no opt-in file); False = the per-pair opt-in of sha #1 (intake only
#: while the operator's `remote-send-intake` file is there, and the target types only what its `send-hosts` lists). The
#: default-on ruling of 2026-12-08 (bosun/RULING-gb-remote-send-default-on-2026-12-08.md) defines True, but the security owner's
#: ruling for merging M1 to main (2026-12-09) ships False: default-on waits for the operator lifting the H1 hold in his own
#: words (that ruling's step 4). It MUST agree with brainstem's `_stem_remote_send.REMOTE_SEND_DEFAULT_ON`: the two halves of
#: one switch. The opt-out file (OFF_FILE) and the conductor's kill switch win over it either way.
REMOTE_SEND_DEFAULT_ON = False
#: The per-machine opt-in file, read only while REMOTE_SEND_DEFAULT_ON is False: a regular file, not a symlink.
INTAKE_FILE = "remote-send-intake"


def signed_payload(ev):
    """The exact bytes the conductor signs for a request: canonical JSON, keys sorted, no spaces, ASCII. The text itself is
    not on the line; its sha256 (`text_sha256`) is, and is what is signed. So is `signer`, the signing machine's gb
    fingerprint, so a signature cannot be re-presented under another machine's name."""
    sha = ev.get("text_sha256") if isinstance(ev.get("text_sha256"), str) else ""
    signer = ev.get("signer") if isinstance(ev.get("signer"), str) else ""
    body = {"v": 3, "signer": signer, "rid": str(ev.get("rid") or ""), "to_host": str(ev.get("to_host") or "").strip().lower(),
            "session": str(ev.get("session") or ""), "ts": ev.get("ts") if isinstance(ev.get("ts"), int) else -1,
            "text_sha256": sha}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def pub_fingerprint(pub):
    """`SHA256:<unpadded base64>` of an `ssh-ed25519 <base64>` line's key blob, or "" (transport.fingerprint's construction)."""
    bits = (pub or "").split()
    if len(bits) < 2:
        return ""
    try:
        blob = base64.b64decode(bits[1], validate=True)
    except (ValueError, TypeError):
        return ""
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")


def verify(ev, pinned, keygen=None):
    """"" when `ev` carries a valid signature by the key whose fingerprint is `pinned`; else a reason code."""
    if not pinned:
        return "no-pinned-conductor"
    sig, pub = ev.get("sig"), ev.get("sig_pub")
    if not isinstance(sig, str) or not isinstance(pub, str) or not sig or not pub:
        return "unsigned"
    if len(sig) > SIG_MAX or not PUB_RE.match(pub) or not sig.startswith("-----BEGIN SSH SIGNATURE-----"):
        return "bad-signature"
    if pub_fingerprint(pub) != pinned or ev.get("signer") != pinned:
        return "not-the-conductor"
    keygen = keygen or shutil.which("ssh-keygen")
    if not keygen:
        return "no-ssh-keygen"
    d = tempfile.mkdtemp(prefix="gb-rsig-")
    try:
        signers, sigf = os.path.join(d, "allowed"), os.path.join(d, "sig")
        with open(signers, "w", encoding="ascii") as f:
            f.write('conductor namespaces="%s" %s\n' % (NAMESPACE, pub))
        with open(sigf, "w", encoding="ascii") as f:
            f.write(sig + "\n")
        r = subprocess.run([keygen, "-Y", "verify", "-f", signers, "-I", "conductor", "-n", NAMESPACE, "-s", sigf],
                           input=signed_payload(ev), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        return "" if r.returncode == 0 else "bad-signature"
    except (OSError, subprocess.SubprocessError, UnicodeEncodeError):
        return "bad-signature"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ----- SIGNED EXECUTABLE LINES (Bosun's FIX-SCOPE-gb-federation-auth, item 2) ------------------------------------------
# A runner acts on two kinds of conductor line that make it RUN something: `job-queued` and `session-requested`. Both are
# signed by the conductor's gb identity (namespace `gb-exec`) over a canonical payload of the whole line body (the job's
# spec, assignee, argv or command_ref, requires, ...), its state, subject and time, and the signer's fingerprint; a runner
# verifies it against the conductor it pinned (its own fingerprint, on the conductor itself) BEFORE any probe, claim,
# worktree or exec. The body is signed whole, so nothing in it can be changed without failing the check.
EXEC_NAMESPACE = "gb-exec"
EXEC_KINDS = ("job-queued", "session-requested", "job-cancel-requested", "session-end-requested",
              "project-open-requested", "project-evict-requested")
BODY_KEYS = {"job-queued": "job", "job-cancel-requested": "job", "session-requested": "sess",
             "session-end-requested": "sess", "project-open-requested": "proj", "project-evict-requested": "proj"}


def exec_payload(ev, signer):
    state = ev.get("state")
    body = ev.get(BODY_KEYS.get(state, ""), None)
    doc = {"v": 1, "state": state, "subject": ev.get("subject"), "ts": ev.get("ts"), "signer": signer, "body": body}
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _identity():
    from . import transport
    ident = transport.ensure_identity()
    pub = " ".join(str(ident.get("pub") or "").split()[:2])
    return ident.get("key_path") or "", pub, str(ident.get("fingerprint") or "")


def sign_exec(ev, keygen=None):
    """Sign `ev` in place with this machine's gb identity: `sig`, `sig_pub`, `signer`. Returns "" or a problem; on a problem
    the line must not be appended (a runner would refuse it anyway)."""
    keygen = keygen or shutil.which("ssh-keygen")
    if not keygen:
        return "no ssh-keygen to sign with"
    try:
        key, pub, fp = _identity()
    except Exception as e:                       # noqa: BLE001 -- any identity failure is "cannot sign"
        return "no gb identity: %s" % e
    if not PUB_RE.match(pub) or not key or not os.path.isfile(key) or pub_fingerprint(pub) != fp:
        return "the gb identity is not an Ed25519 ssh key"
    ev.pop("sig", None)
    ev.pop("sig_pub", None)
    ev["signer"] = fp
    try:
        r = subprocess.run([keygen, "-Y", "sign", "-q", "-f", key, "-n", EXEC_NAMESPACE], input=exec_payload(ev, fp),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        return "ssh-keygen could not sign: %s" % e
    sig = r.stdout.decode("ascii", "replace").strip()
    if r.returncode != 0 or not sig.startswith("-----BEGIN SSH SIGNATURE-----") or len(sig) > SIG_MAX:
        return "ssh-keygen could not sign (rc %d)" % r.returncode
    ev["sig"], ev["sig_pub"] = sig, pub
    return ""


def verify_exec(ev, pinned, keygen=None):
    """"" when `ev` is signed by the key whose fingerprint is `pinned`; else a reason code. Never raises."""
    if not pinned:
        return "no-pinned-conductor"
    sig, pub, signer = ev.get("sig"), ev.get("sig_pub"), ev.get("signer")
    if not isinstance(sig, str) or not isinstance(pub, str) or not sig or not pub:
        return "unsigned"
    if len(sig) > SIG_MAX or not PUB_RE.match(pub) or not sig.startswith("-----BEGIN SSH SIGNATURE-----"):
        return "bad-signature"
    if pub_fingerprint(pub) != pinned or signer != pinned:
        return "not-the-conductor"
    keygen = keygen or shutil.which("ssh-keygen")
    if not keygen:
        return "no-ssh-keygen"
    d = tempfile.mkdtemp(prefix="gb-xsig-")
    try:
        signers, sigf = os.path.join(d, "allowed"), os.path.join(d, "sig")
        with open(signers, "w", encoding="ascii") as f:
            f.write('conductor namespaces="%s" %s\n' % (EXEC_NAMESPACE, pub))
        with open(sigf, "w", encoding="ascii") as f:
            f.write(sig + "\n")
        r = subprocess.run([keygen, "-Y", "verify", "-f", signers, "-I", "conductor", "-n", EXEC_NAMESPACE, "-s", sigf],
                           input=exec_payload(ev, signer), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        return "" if r.returncode == 0 else "bad-signature"
    except (OSError, subprocess.SubprocessError, UnicodeEncodeError, TypeError, ValueError):
        return "bad-signature"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ----- THE REPLAY BOUND (the security review's C1) -----------------------------------------------------------------
# A signature proves the conductor wrote a line, not that it wrote it NOW. A line re-served from an old offset (an
# impostor at the conductor's address replaying the real bus, or a legitimate bus shrink: `bus.read_from` past EOF reads
# from 0 again) would otherwise run work the conductor authorised in the past. Three guards bound it:
#   * a freshness window on the SIGNED `ts`, checked the first time a runner sees the line (exec_freshness);
#   * for jobs, the done/claim records in `jobs/` AND `jobs-archive/` (runner.Runner.job_already_decided);
#   * for sessions, a durable seen-set of the signed payloads already decided (ExecSeen), because "a live record exists"
#     says nothing once a session has ended.
#
# THE WINDOW. A tailing runner polls every couple of seconds, so a live runner sees a line seconds after it was signed.
# 15 minutes past covers a daemon restart, a short network outage and a few minutes of clock drift between machines;
# 2 minutes ahead tolerates a conductor clock that runs slightly fast, and no more, so a line cannot be pre-dated to stay
# "fresh" long after it was signed. The window is also what keeps the seen-set small: an entry older than the window can
# be forgotten, because the line it guards is refused as stale anyway.
#
# THE COST, chosen deliberately (fail closed): a runner that was down or cut off for longer than the window refuses the
# jobs queued for it meanwhile, each with a terminal `job-refused` naming `stale-signature` and the signed time, and the
# conductor re-posts what is still wanted. Running a job somebody queued an hour ago is not something a runner may
# decide on the strength of a signature alone.
EXEC_MAX_AGE_S = 15 * 60
EXEC_MAX_FUTURE_S = 2 * 60
STALE_SIGNATURE = "stale-signature"
#: The most entries the seen-set holds inside the window. At the ceiling a new session request is REFUSED (SEEN_SET_FULL),
#: never admitted by forgetting an entry that still guards a replay (A'' N2).
EXEC_SEEN_MAX = 4096


def exec_freshness(ev, now=None):
    """"" when the line's signed `ts` is inside the window, else STALE_SIGNATURE. Call it only after verify_exec passed,
    so the `ts` judged is the one the conductor signed (exec_payload covers it)."""
    ts = ev.get("ts")
    if not isinstance(ts, int) or isinstance(ts, bool):
        return STALE_SIGNATURE
    now = int(time.time()) if now is None else int(now)
    if ts < now - EXEC_MAX_AGE_S or ts > now + EXEC_MAX_FUTURE_S:
        return STALE_SIGNATURE
    return ""


def exec_seen_key(ev):
    """The replay key of a signed line: sha256 of the canonical payload the signature covers (exec_payload), or "" when
    the line carries no signature.

    NOT the signature text: `ssh-keygen -Y verify` accepts the same signature re-wrapped or padded with whitespace, so a
    key on the armored string would let a replay with a reformatted signature through. The payload is what was
    authorised; a re-signature of the same request by the same key is the same request and has the same key."""
    sig = ev.get("sig")
    if not isinstance(sig, str) or not sig:
        return ""
    try:
        return hashlib.sha256(exec_payload(ev, ev.get("signer"))).hexdigest()
    except (TypeError, ValueError, UnicodeEncodeError):
        return ""


#: How long a writer waits for the seen-set lock before the write fails (an OSError, logged by the caller as an ALARM).
EXEC_SEEN_LOCK_TIMEOUT_S = 10.0
#: The SEEN-SET-FULL refusal reason: the seen-set holds EXEC_SEEN_MAX entries still inside the window, so a new session
#: request is refused rather than an entry that still guards a replay being forgotten (A'' N2).
SEEN_SET_FULL = "seen-set-full"

#: flock/msvcrt locks belong to an open file, so threads of one process still need an in-process gate (as bus.bus_lock).
_SEEN_THREAD_LOCK = threading.Lock()


class ExecSeen(object):
    """The signed requests this machine has already decided: one `<sha256 of the signed payload> <signed ts>` line each,
    in one file.

    DURABLE, because a daemon replays its batch after a crash or a cursor reset, which is exactly when memory is empty.

    BOUNDED by the window, and NEVER by forgetting a live entry (A'' N2). An entry whose signed ts has left the freshness
    window is dropped on the next write (that line is refused as stale anyway). An entry still inside the window is never
    dropped, because it is what stops a replay of an ended session: when EXEC_SEEN_MAX entries are inside the window,
    `has_room` is False and the caller REFUSES the new request (SEEN_SET_FULL) instead. Fail closed: a refused request
    runs nothing, an evicted entry would let one run twice. Reaching the ceiling takes more than EXEC_SEEN_MAX genuine
    conductor session requests inside ~17 minutes; only lines that passed verify_exec are ever added, so a forger cannot.
    The ceiling is checked before the decision and the entry is written after it, so several handlers deciding at once can
    overshoot it by at most their number; the file stays bounded and no live entry is lost.

    LOCKED across processes (A'' N3): every read-modify-write holds `<path>.lock` (flock, or msvcrt on Windows) plus an
    in-process lock, so two daemons sharing a state home cannot lose each other's entry.

    OWNER-ONLY: written through a temp file (mkstemp, 0600) and an atomic replace, inside the state home (0700). On Windows
    the temp file's ACL is CHECKED before it replaces the file (winacl, ctypes, no child process); only when it is not
    owner-only is `proc.restrict_windows_acl` run, and if that fails the write fails (fail closed, A'' N6). That helper
    also protects the directory with inheritable owner-only entries, so in practice PowerShell runs once, when the file is
    first created, and every later temp file inherits the owner-only ACL.

    A file that cannot be read is treated as empty and the problem is the caller's to log: the window still bounds a
    replay.
    """

    def __init__(self, path, windows=None, acl_problem=None, acl_fix=None):
        self.path = path
        self.windows = (os.name == "nt") if windows is None else bool(windows)
        self._acl_problem = acl_problem
        self._acl_fix = acl_fix

    def _load(self):
        out = {}
        try:
            with open(self.path, "r", encoding="ascii") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) == 2 and len(parts[0]) == 64:
                        try:
                            out[parts[0]] = int(parts[1])
                        except ValueError:
                            continue
        except (OSError, UnicodeDecodeError):
            pass
        return out

    @staticmethod
    def floor(now):
        """The oldest signed ts an entry can have and still guard anything: older lines are refused as stale."""
        return now - EXEC_MAX_AGE_S - EXEC_MAX_FUTURE_S

    def __contains__(self, key):
        return bool(key) and key in self._load()

    def live(self, now=None):
        """How many entries are still inside the window."""
        now = int(time.time()) if now is None else int(now)
        floor = self.floor(now)
        return sum(1 for t in self._load().values() if t >= floor)

    def has_room(self, now=None):
        """False when EXEC_SEEN_MAX entries are inside the window: the caller refuses the request (SEEN_SET_FULL)."""
        return self.live(now) < EXEC_SEEN_MAX

    @contextlib.contextmanager
    def _locked(self):
        """The cross-process lock around a read-modify-write: `<path>.lock`, never the data file (it is replaced)."""
        from . import bus                                # lazily: the bound, non-blocking OS lock lives there
        if not _SEEN_THREAD_LOCK.acquire(timeout=EXEC_SEEN_LOCK_TIMEOUT_S):
            raise OSError("exec-seen: the in-process lock was not acquired in %.0f s" % EXEC_SEEN_LOCK_TIMEOUT_S)
        fd = None
        try:
            d = os.path.dirname(self.path) or "."
            os.makedirs(d, mode=0o700, exist_ok=True)
            fd = os.open(self.path + ".lock", os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                bus._os_lock(fd, True, EXEC_SEEN_LOCK_TIMEOUT_S)
            except bus.BusLockTimeout as exc:
                raise OSError("exec-seen: %s" % exc)
            try:
                yield
            finally:
                bus._os_unlock(fd)
        finally:
            if fd is not None:
                os.close(fd)
            _SEEN_THREAD_LOCK.release()

    def _harden(self, tmp):
        """Windows: make sure `tmp` is owner-only before it becomes the seen-set. Raises OSError when it cannot be."""
        if self._acl_problem is not None:
            problem = self._acl_problem(tmp)
        else:
            from . import winacl
            problem = winacl.owner_only_problem(tmp)
        if not problem:
            return
        if self._acl_fix is not None:
            fixed = self._acl_fix(tmp)
        else:
            from . import proc                           # lazily: proc is not needed to sign or verify
            fixed = proc.restrict_windows_acl(tmp)       # 0600 means nothing there; the ACL is the owner-only rule
        if not fixed:
            raise OSError("exec-seen: could not make the file owner-only on Windows (%s); not written" % problem)

    def add(self, key, ts, now=None):
        """Record `key`; prune what the window has already made harmless, never an entry still inside it. Raises OSError
        when it cannot be written (locked out, unwritable, or an ACL that cannot be made owner-only)."""
        if not key:
            return
        now = int(time.time()) if now is None else int(now)
        with self._locked():
            seen = self._load()
            seen[key] = int(ts) if isinstance(ts, int) and not isinstance(ts, bool) else now
            floor = self.floor(now)
            kept = sorted(((t, k) for k, t in seen.items() if t >= floor or k == key), reverse=True)
            d = os.path.dirname(self.path) or "."
            fd, tmp = tempfile.mkstemp(prefix=".exec-seen-", dir=d)
            try:
                os.chmod(tmp, 0o600)
                with os.fdopen(fd, "w", encoding="ascii") as f:
                    for t, k in kept:
                        f.write("%s %d\n" % (k, t))
                    f.flush()
                    os.fsync(f.fileno())
                if self.windows:
                    self._harden(tmp)
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise


# ----- THE TEXT, OFF THE BUS (the default-on ruling, 2026-12-08: `last_msg` never crosses machines) ---------------------
# The conductor's stemd keeps a request's text in an owner-only file named by its request id, and the signed line carries only
# the text's sha256. A runner whose intake took the line in fetches the text from the conductor's
# `/api/remote-send-text/<rid>` (answered only to a per-node-authenticated peer whose name is that request's `to_host`),
# checks the sha against the signed line, and keeps it in its own file of the same shape, which the target's stemd reads,
# types and deletes. A text file older than TEXT_TTL is never served or typed.
TEXT_DIR = "remote-send-texts"
TEXT_TTL = 600
TEXT_MAX = 65536
RID_RE = re.compile(r"[0-9a-f]{12,32}\Z")


def text_path(state, rid):
    if not RID_RE.match(rid or ""):
        raise ValueError("not a request id: %r" % (rid,))
    return os.path.join(state, TEXT_DIR, rid + ".json")


def store_text(state, rid, to_host, text, ts):
    """Write the text record owner-only (0700 dir, 0600 file, created exclusively). Returns "" or a problem."""
    try:
        path = text_path(state, rid)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        body = json.dumps({"rid": rid, "to_host": str(to_host or "").lower(), "ts": int(ts), "text": text})
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        if os.name == "nt":
            from . import proc                   # Windows ignores the mode: the ACL is the owner-only, BEFORE the text
            if not proc.restrict_windows_acl(path):
                os.close(fd)
                os.unlink(path)
                return "could not keep the text: no owner-only ACL on %s" % path
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        return ""
    except (OSError, ValueError) as e:
        return "could not keep the text: %s" % e


def read_text(state, rid, now):
    """The text record `{rid, to_host, ts, text}` when it is an owner-only regular file, fresh and well formed; else None."""
    import stat as _stat
    import time as _time
    try:
        path = text_path(state, rid)
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except (OSError, ValueError):
        return None
    try:
        st = os.fstat(fd)
        if not _stat.S_ISREG(st.st_mode) or st.st_size > TEXT_MAX:
            return None
        if os.name != "nt" and (st.st_mode & 0o077 or (hasattr(os, "geteuid") and st.st_uid != os.geteuid())):
            return None
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            fd = None
            rec = json.loads(f.read(TEXT_MAX + 1))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        if fd is not None:
            os.close(fd)
    if not isinstance(rec, dict) or rec.get("rid") != rid or not isinstance(rec.get("text"), str) \
            or not isinstance(rec.get("ts"), int):
        return None
    if abs((now if now is not None else _time.time()) - rec["ts"]) > TEXT_TTL:
        return None
    return rec


def text_sha256(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


# ----- THE SWITCHES (the default-on ruling, section 5) -----------------------------------------------------------------
#: A machine's own opt-out: present (any kind of file) = refuse everything remote-send, whatever else is configured. On the
#: conductor it is also the FLEET kill switch: its mirror drops the four kinds, its stemd signs nothing, and its bus responses
#: say `off` in REMOTE_SEND_HEADER, which a runner records as FLEET_OFF_MARK so every target refuses.
OFF_FILE = "remote-send-off"
FLEET_OFF_MARK = "remote-send-fleet-off"


#: THE CONDUCTOR'S PROOF that remote send is on (finding F1 on 8f23ba31): the answer to a runner's fresh nonce, signed by the
#: conductor's identity in STATE_NAMESPACE. The plain REMOTE_SEND_HEADER is only a claim: it can turn a runner OFF and never on.
STATE_NAMESPACE = "gb-remote-send-state@v1"
NONCE_RE = re.compile(r"[0-9a-f]{32}\Z")
PROOF_MAX = 8192
#: How long a runner goes on believing a proof it verified while every answer since still says "on" (PROOF_TTL_S), and how
#: soon it starts asking for the next one (PROOF_ASK_S): from then every pull carries a nonce, so one failed signing on the
#: conductor costs a retry two seconds later, not an off. Past the TTL with no new proof the mark is set. Any answer that does
#: not say "on" switches the runner off at once, proof or no proof. So the longest a machine that takes the conductor's address
#: over can keep a runner believing "on" is PROOF_TTL_S, and it can never turn a switched-off runner on.
PROOF_TTL_S = 20.0
PROOF_ASK_S = 10.0
#: The newest moment the conductor saw its kill switch on (its own clock, whole seconds). On the conductor: written by its gbd
#: while the kill file is there. On a runner: the value from the conductor's last verified proof. A request signed at or before
#: it is never taken in and never typed (reason `stopped-by-kill`), however the kill mark stands now.
KILL_EPOCH_FILE = "remote-send-kill-epoch"
#: The request ids this runner's intake has DECIDED (taken in, or refused by a switch): one decision per id, across restarts
#: and across any re-read of the conductor's bus.
INTAKE_SEEN_FILE = "remote-send-intake-seen"
INTAKE_SEEN_MAX = 20000
#: A request older than this is never taken in (brainstem's `_stem_remote_send.EXPIRES_S`: the target refuses it too).
EXPIRES_S = 300


def cockpit_state():
    """brainstem's state dir on this machine, or "" when there is none to look in: `$CC_COCKPIT_STATE`, else `~/.cockpit` but
    only beside the DEFAULT galaxy-brain state dir (a scratch GB_STATE is an isolation choice, the rule `bus.bus_path` keeps)."""
    explicit = os.environ.get("CC_COCKPIT_STATE")
    if explicit:
        return os.path.expanduser(explicit)
    from . import DEFAULT_STATE, state_home
    if os.path.realpath(state_home()) == os.path.realpath(os.path.expanduser(DEFAULT_STATE)):
        return os.path.expanduser("~/.cockpit")
    return ""


def off(state):
    """True when the opt-out file is there (anything at that name counts: refusing is the safe reading)."""
    return os.path.lexists(os.path.join(state, OFF_FILE))


def off_here(state=None):
    """True when this machine's opt-out is in EITHER state dir: galaxy-brain's (`state`, default this machine's) or brainstem's
    (finding F3 on 8f23ba31: docs/REMOTE-SEND.md calls the two equivalent, and brainstem's stemd already reads both)."""
    if state is None:
        from . import state_home
        state = state_home()
    cc = cockpit_state()
    return off(state) or bool(cc and off(cc))


def read_kill_epoch(state):
    """The kill epoch recorded in `state` (whole seconds), 0 when there is none. A record that is there but cannot be read as a
    number counts as its own modification time: refusing what came before an unreadable record is the safe reading."""
    path = os.path.join(state, KILL_EPOCH_FILE)
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            raw = f.read(64).strip()
    except FileNotFoundError:
        return 0
    except OSError:
        raw = ""
    if raw.isdigit() and len(raw) <= 12:
        return int(raw)
    try:
        return int(os.lstat(path).st_mtime) + 1
    except OSError:
        return 0


_KILL_EPOCH_LOCK = threading.Lock()


def raise_kill_epoch(state, epoch):
    """Record `epoch` unless a newer one is already there (it never goes down). Returns the epoch now on record.

    N6 of the M1 review: on the conductor the api threads and the tick thread both call this. The temp file is a fresh
    `mkstemp` per call (a shared `path.<pid>.tmp` let two threads truncate each other's write), and the read, compare and
    replace run under one lock, so the newest observation is the one that lands."""
    try:
        epoch = int(epoch)
    except (TypeError, ValueError):
        return read_kill_epoch(state)
    path = os.path.join(state, KILL_EPOCH_FILE)
    with _KILL_EPOCH_LOCK:
        have = read_kill_epoch(state)
        if epoch <= have:
            return have
        tmp = ""
        try:
            fd, tmp = tempfile.mkstemp(prefix=KILL_EPOCH_FILE + ".", suffix=".tmp", dir=state)
            try:
                os.write(fd, ("%d\n" % epoch).encode("ascii"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, path)
        except OSError:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            return have
    return epoch


def observe_kill(state=None, now=None):
    """THE CONDUCTOR's bookkeeping, called wherever it reads its switch: while the kill is on, the kill epoch follows the clock.
    Returns (on, epoch). After the kill is lifted the epoch stays at the last moment it was seen on, and that is what every
    proof carries: a request signed before then is dead everywhere, even on a runner that never heard the kill."""
    import time as _time
    if state is None:
        from . import state_home
        state = state_home()
    if off_here(state):
        return False, raise_kill_epoch(state, int(_time.time() if now is None else now))
    return True, read_kill_epoch(state)


def statement_payload(doc):
    """The exact bytes signed for a state statement: canonical JSON of its six fields."""
    body = {"v": 1, "state": str(doc.get("state") or ""), "nonce": str(doc.get("nonce") or ""),
            "ts": doc.get("ts") if isinstance(doc.get("ts"), int) else -1,
            "epoch": doc.get("epoch") if isinstance(doc.get("epoch"), int) else -1,
            "signer": str(doc.get("signer") or "")}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def sign_statement(nonce, epoch, now=None, keygen=None):
    """(header value, problem): this machine's signed statement "remote send is on, the kill epoch is `epoch`", bound to the
    caller's `nonce`. There is no signed "off": saying nothing provable is off."""
    import time as _time
    if not NONCE_RE.match(nonce or ""):
        return "", "malformed nonce"
    keygen = keygen or shutil.which("ssh-keygen")
    if not keygen:
        return "", "no ssh-keygen to sign with"
    try:
        key, pub, fp = _identity()
    except Exception as e:                       # noqa: BLE001 -- any identity failure is "cannot sign"
        return "", "no gb identity: %s" % type(e).__name__
    if not PUB_RE.match(pub) or not key or not os.path.isfile(key) or pub_fingerprint(pub) != fp:
        return "", "the gb identity is not an Ed25519 ssh key"
    doc = {"v": 1, "state": "on", "nonce": nonce, "ts": int(_time.time() if now is None else now), "epoch": int(epoch),
           "signer": fp}
    try:
        r = subprocess.run([keygen, "-Y", "sign", "-q", "-f", key, "-n", STATE_NAMESPACE], input=statement_payload(doc),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        return "", "ssh-keygen could not sign: %s" % type(e).__name__
    sig = r.stdout.decode("ascii", "replace").strip()
    if r.returncode != 0 or not sig.startswith("-----BEGIN SSH SIGNATURE-----") or len(sig) > SIG_MAX:
        return "", "ssh-keygen could not sign (rc %d)" % r.returncode
    doc["sig"], doc["sig_pub"] = sig, pub
    return base64.urlsafe_b64encode(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii")).decode("ascii"), ""


#: N3, PROOF SIGNING IS BOUNDED (each proof is one `ssh-keygen -Y sign` spawn on the conductor, and the bus route answers on a
#: thread per request). Per calling peer (its fingerprint): at most one NEW signature per PROOF_SIGN_MIN_S; the same nonce
#: asked again gets the proof already made for it (no new spawn); a different nonce inside the window gets no proof, which
#: the runner reads as "unproven" and asks again on its next pull. An honest runner asks at most once per pull (POLL_S, 2 s),
#: so it is never refused for long. Across all callers at most PROOF_SIGN_CONCURRENT spawns run at once; a caller over that
#: gets no proof for that pull. The table is pruned so a churn of callers cannot grow it.
PROOF_SIGN_MIN_S = 1.5
PROOF_SIGN_CONCURRENT = 4
PROOF_SIGN_CALLERS_MAX = 1024
RATE_LIMITED = "rate-limited"
_PROOF_LOCK = threading.Lock()
_PROOF_LAST = {}                          # caller -> [monotonic at, nonce, epoch, value or None while signing]
_PROOF_SLOTS = threading.BoundedSemaphore(PROOF_SIGN_CONCURRENT)


def reset_proof_limits():
    """Forget every caller's last proof (tests; a conductor never needs it)."""
    with _PROOF_LOCK:
        _PROOF_LAST.clear()


def sign_statement_limited(caller, nonce, epoch, mono=None, sign=None):
    """`sign_statement`, bounded per caller (N3). (header value, problem); problem is RATE_LIMITED when this call was refused a
    new signature. `caller` is the peer's fingerprint; `mono` and `sign` are injectable for tests."""
    sign = sign or sign_statement
    caller = str(caller or "")
    if not caller or not NONCE_RE.match(nonce or ""):
        return "", "malformed nonce" if caller else "no caller"
    at = time.monotonic() if mono is None else mono
    with _PROOF_LOCK:
        last = _PROOF_LAST.get(caller)
        if last is not None and last[1] == nonce and last[2] == int(epoch):
            return (last[3], "") if last[3] else ("", RATE_LIMITED)      # the same question: the same answer, no new spawn
        if last is not None and at - last[0] < PROOF_SIGN_MIN_S:
            return "", RATE_LIMITED
        if len(_PROOF_LAST) >= PROOF_SIGN_CALLERS_MAX:
            for k in [k for k, v in _PROOF_LAST.items() if at - v[0] >= PROOF_SIGN_MIN_S]:
                del _PROOF_LAST[k]
            if len(_PROOF_LAST) >= PROOF_SIGN_CALLERS_MAX:
                return "", RATE_LIMITED
        entry = _PROOF_LAST[caller] = [at, nonce, int(epoch), None]       # the slot is taken BEFORE the spawn: a burst signs once
    if not _PROOF_SLOTS.acquire(blocking=False):
        with _PROOF_LOCK:
            if _PROOF_LAST.get(caller) is entry:
                del _PROOF_LAST[caller]                                   # nothing was signed: the window is not spent
        return "", RATE_LIMITED
    try:
        value, problem = sign(nonce, epoch)
    finally:
        _PROOF_SLOTS.release()
    if value:
        with _PROOF_LOCK:
            if _PROOF_LAST.get(caller) is entry:
                entry[3] = value
    return value, problem


def verify_statement(value, pinned, nonce, keygen=None):
    """(why, statement): "" and the statement when `value` is the pinned conductor's signed "on" for exactly `nonce`; else a
    reason code and None. Never raises. No clock is consulted: the nonce is this runner's own and fresh, so an old statement
    cannot be shown again."""
    if not pinned:
        return "no-pinned-conductor", None
    if not NONCE_RE.match(nonce or ""):
        return "no-nonce", None
    if not isinstance(value, str) or not value:
        return "unsigned", None
    if len(value) > PROOF_MAX:
        return "bad-signature", None
    try:
        doc = json.loads(base64.urlsafe_b64decode(value.encode("ascii")).decode("ascii"))
    except (ValueError, UnicodeError):
        return "bad-signature", None
    if not isinstance(doc, dict):
        return "bad-signature", None
    sig, pub = doc.get("sig"), doc.get("sig_pub")
    if not isinstance(sig, str) or not isinstance(pub, str) or not sig or not pub:
        return "unsigned", None
    if len(sig) > SIG_MAX or not PUB_RE.match(pub) or not sig.startswith("-----BEGIN SSH SIGNATURE-----"):
        return "bad-signature", None
    if pub_fingerprint(pub) != pinned or doc.get("signer") != pinned:
        return "not-the-conductor", None
    if doc.get("nonce") != nonce:
        return "stale-proof", None
    if doc.get("state") != "on" or doc.get("v") != 1:
        return "not-on", None
    for k in ("ts", "epoch"):
        if not isinstance(doc.get(k), int) or isinstance(doc.get(k), bool) or doc[k] < 0:
            return "bad-signature", None
    keygen = keygen or shutil.which("ssh-keygen")
    if not keygen:
        return "no-ssh-keygen", None
    d = tempfile.mkdtemp(prefix="gb-rstate-")
    try:
        signers, sigf = os.path.join(d, "allowed"), os.path.join(d, "sig")
        with open(signers, "w", encoding="ascii") as f:
            f.write('conductor namespaces="%s" %s\n' % (STATE_NAMESPACE, pub))
        with open(sigf, "w", encoding="ascii") as f:
            f.write(sig + "\n")
        r = subprocess.run([keygen, "-Y", "verify", "-f", signers, "-I", "conductor", "-n", STATE_NAMESPACE, "-s", sigf],
                           input=statement_payload(doc), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        if r.returncode != 0:
            return "bad-signature", None
    except (OSError, subprocess.SubprocessError, UnicodeEncodeError):
        return "bad-signature", None
    finally:
        shutil.rmtree(d, ignore_errors=True)
    return "", doc


class IntakeSeen(object):
    """The request ids a runner's intake has decided, in `<state>/remote-send-intake-seen`: appended and flushed when the
    decision is made, read back at start, trimmed to the newest INTAKE_SEEN_MAX (older ones are long past EXPIRES_S). The
    shape of brainstem's `_stem_remote_send.Seen`, one layer earlier."""

    def __init__(self, state, max_ids=None):
        self.path = os.path.join(state, INTAKE_SEEN_FILE)
        self.max_ids = max_ids or INTAKE_SEEN_MAX
        self.order, self.ids = [], set()
        try:
            with open(self.path, encoding="ascii", errors="replace") as f:
                for l in f:
                    rid = l.strip()
                    if RID_RE.match(rid) and rid not in self.ids:
                        self.ids.add(rid)
                        self.order.append(rid)
        except OSError:
            pass
        if len(self.order) > self.max_ids:
            self._trim()

    def _trim(self):
        self.order = self.order[-self.max_ids:]
        self.ids = set(self.order)
        tmp = self.path + ".tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, "".join(r + "\n" for r in self.order).encode("ascii"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def has(self, rid):
        return rid in self.ids

    def claim(self, rid):
        """True when `rid` is now on record (or already was); False only when it could not be written."""
        if rid in self.ids:
            return True
        if not RID_RE.match(rid or ""):
            return False
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, (rid + "\n").encode("ascii"))
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            return False
        self.ids.add(rid)
        self.order.append(rid)
        if len(self.order) > self.max_ids:
            self._trim()
        return True
