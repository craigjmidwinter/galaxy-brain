"""_stem_remote_send: the TARGET side of a send into a session on another host (H1, the remote half).

The design is katra/tasks/2026-11-29-h1-remote-half-sending-into-a-session-on-another-host.md, way A: the sender records one
`send-requested` line on ITS OWN bus; the federation carries it to the target's bus; the target's stemd reads it from there
and runs the request through its ordinary local `enqueue` (the door, the journal, the guard, the typing). Nothing here types.
Nothing here opens a port. The only thing this module does is decide whether a line that arrived may be handed to the door.

THE BUS HAS NO AUTHENTICATED SENDER, so identity is taken from the one thing a sender cannot write for itself: the `origin`
the federation mirror stamps on a line it carried. A line with no `origin` was written on THIS machine and is refused (typing
locally has `stem-send`); a claimed `from_host` in the body is shown, never trusted. The origin must be in the operator's allow
file, which is the same kind of trust file as `lease-relays`: `$CC_COCKPIT_STATE/send-hosts`, one host name per line, `#`
comments, counted only when it is a regular file owned by this user that group and other cannot write (the ONE test,
`_stem_winacl.trust_problem`). Absent, empty or unsafe means NO remote typing at all: that is the default.

What a request must pass, in this order, each refusal a `send-request-refused` line carrying the request id and the reason
(so the sender sees the target's reason, not a timeout):
  shape      `rid`, `to_host`, `session`, `last_msg` (the text) are well formed; the text fits one literal write
  addressed  `to_host` is this host (a line for another host is not ours and gets no answer)
  origin     the line was carried here (has `origin`) and `origin` is in the allow file
  fresh      the request is no older than EXPIRES_S (a request that sat for hours is not typed)
  once       the request id has not been claimed before. Every answered request is claimed, a refusal as well as an accept,
             so a restart that re-reads the bus neither types twice nor repeats a refusal. The claim is written (and flushed)
             to `send-requests-seen` BEFORE the door is called, so a crash between the two types at most once
then the door (`enqueue`) decides as it does for a local send: a dialog, a missing session, a busy composer is its verdict, and
it comes back as `send-request-refused` (door refused) or `send-request-accepted` with the queued message id. The `sent` or
`send-refused` line the queue writes later carries the same message id, and that is what the sender waits for.

Exit codes and bus kinds are documented in schema/events.md.
"""
import json
import os
import re
import stat
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402

REQUESTED = "send-requested"
ACCEPTED = "send-request-accepted"
REFUSED = "send-request-refused"
OUTCOME = "send-request-outcome"
STATES = (REQUESTED, ACCEPTED, REFUSED, OUTCOME)
#: The queue's terminal verdicts on a message (stemd's write queue): the first one seen for an accepted message is its outcome.
TERMINAL = ("sent", "send-refused", "send-lost", "send-superseded", "send-unsubmitted")
ALLOW_FILE = "send-hosts"
SEEN_FILE = "send-requests-seen"
EXPIRES_S = 300
SOURCE = "remote-send"
RID_RE = re.compile(r"[0-9a-f]{12,32}\Z")
HOST_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}\Z")
SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
SEEN_MAX = 20000            # claims kept; older ones are past EXPIRES_S anyway


def _unsafe(path, why):
    sys.stderr.write("stemd: %s ignored (%s); no remote typing is allowed\n" % (path, why))
    return set()


def read_allow(path):
    """The set of host names an operator-owned `send-hosts` file allows; empty when it is absent, unsafe or empty."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return set()
    except OSError as e:
        return _unsafe(path, "cannot open: %s" % (e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return _unsafe(path, "not a regular file")
        import _stem_winacl as WACL
        why = WACL.trust_problem(st, path)
        if why:
            return _unsafe(path, why)
        try:
            with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as f:
                fd = None
                text = f.read(65536 + 1)
        except OSError:
            return _unsafe(path, "unreadable")
    finally:
        if fd is not None:
            os.close(fd)
    if len(text) > 65536 or st.st_size > 65536:   # BYTES too (text mode counts characters); a cut last line could be a valid PREFIX of a name: refuse, never parse part
        return _unsafe(path, "over 64 KiB; refused")
    out = set()
    for line in text.splitlines():
        host = line.split("#", 1)[0].strip().lower()
        if host and HOST_RE.match(host):
            out.add(host)
    return out


class Seen(object):
    """The claimed request ids: a file in the state dir, appended and flushed before the door is called."""

    def __init__(self, path):
        self.path = path
        self.ids = set()
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                self.ids = set(l.strip() for l in f if RID_RE.match(l.strip()))
        except OSError:
            pass

    def claim(self, rid):
        """True when `rid` was not claimed before and is now; False when it was, or when the claim could not be written
        (a request that cannot be recorded is not typed)."""
        if rid in self.ids:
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
        return True


def judge(ev, host, allow, now, seen_has=None):
    """(verdict, reason, request) for one bus event. verdict is None (not ours: no answer), or "refuse" with the reason, or
    "ok". The `once` check is NOT here: it is a claim, made by the caller at the moment it commits."""
    if not isinstance(ev, dict) or ev.get("state") != REQUESTED:
        return None, "", None
    to_host = str(ev.get("to_host") or "").strip().lower()
    if to_host != host:
        return None, "", None
    rid = str(ev.get("rid") or "")
    session = str(ev.get("session") or "")
    text = ev.get("last_msg")
    req = {"rid": rid, "session": session, "text": text if isinstance(text, str) else "",
           "origin": str(ev.get("origin") or "").strip().lower(), "claimed": str(ev.get("sender") or "")[:64]}
    if not RID_RE.match(rid):
        return "refuse", "malformed request id", req
    if not SESSION_RE.match(session):
        return "refuse", "malformed session name", req
    if not isinstance(text, str) or not text.strip():
        return "refuse", "no text", req
    if C.type_size(text.strip()) > C.TYPE_BYTES_MAX:
        return "refuse", "text too long to type whole (%d bytes, limit %d)" % (C.type_size(text.strip()), C.TYPE_BYTES_MAX), req
    if not req["origin"]:
        return "refuse", "not carried from another host (no origin): a send on this machine is `stem-send`", req
    if req["origin"] not in allow:
        return "refuse", "host %s is not in this machine's %s file" % (req["origin"] or "?", ALLOW_FILE), req
    ts = ev.get("ts")
    if not isinstance(ts, (int, float)) or isinstance(ts, bool) or now - ts > EXPIRES_S:
        return "refuse", "expired (older than %d s) or undated" % EXPIRES_S, req
    if ts - now > 60:
        return "refuse", "dated in the future", req
    return "ok", "", req


def result_event(state, req, host, reason="", mid=""):
    ev = {"ts": int(time.time()), "session": req["session"], "window": "", "state": state, "source": SOURCE,
          "rid": req["rid"], "to_host": req["origin"], "from_host": host,
          "msg": ("remote send %s: %s" % ("accepted" if state == ACCEPTED else "refused", reason or "queued")),
          "last_msg": ""}
    if mid:
        ev["mid"] = mid
    return ev


def step(lines, host, allow, seen, door, emit, now=None, outcomes=None):
    """Process complete bus lines (bytes or str). `door(session, text, actor)` is the local enqueue and returns its reply
    dict (`queued` or `error`); `emit(event)` appends to the bus. Returns {"accepted": n, "refused": n}."""
    now = time.time() if now is None else now
    n = {"accepted": 0, "refused": 0}
    for raw in lines:
        try:
            ev = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
        except ValueError:
            continue
        verdict, why, req = judge(ev, host, allow, now)
        if verdict is None:
            continue
        if not RID_RE.match(req["rid"]):
            emit(result_event(REFUSED, req, host, why))     # nothing to claim: answered as it comes (one line, no id)
            n["refused"] += 1
            continue
        if not seen.claim(req["rid"]):
            continue                      # already answered once (or cannot be recorded): never typed, never answered twice
        if verdict == "refuse":
            emit(result_event(REFUSED, req, host, why))
            n["refused"] += 1
            continue
        actor = "remote:%s:%s" % (req["origin"], req["claimed"] or "?")
        reply = door(req["session"], req["text"].strip(), actor) or {}
        queued = reply.get("queued") or {}
        if queued:
            emit(result_event(ACCEPTED, req, host, mid=str(queued.get("id") or "")))
            if outcomes is not None:
                outcomes.add(str(queued.get("id") or ""), req)
            n["accepted"] += 1
        else:
            emit(result_event(REFUSED, req, host, str(reply.get("error") or "the door refused")))
            n["refused"] += 1
    return n


class Outcomes(object):
    """The last leg: the sender waits for what became of the message the target queued, and the queue's own `sent` or `send-refused`
    line stays on the target's bus (it carries no address, so nothing carries it back). So the target watches the message ids it
    accepted, and when the queue's first terminal line for one appears, writes ONE `send-request-outcome` addressed to the requester
    (`to_host`), carrying the request id and the queue's verdict. In memory only: a target that restarts between accepting and
    the verdict simply never answers, and the sender's `--wait` ends as "not confirmed" (exit 3), which is the honest state."""

    def __init__(self):
        self.watch = {}                     # mid -> request

    def add(self, mid, req):
        if mid:
            self.watch[mid] = req

    def pending(self):
        return bool(self.watch)

    def step(self, lines, host, emit):
        """Scan bus lines for terminal verdicts on watched messages; emit one outcome each. Returns how many."""
        n = 0
        for raw in lines:
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
            if not any(m in text for m in self.watch):
                continue
            try:
                ev = json.loads(text)
            except ValueError:
                continue
            mid = ev.get("mid") if isinstance(ev, dict) else None
            if mid not in self.watch or ev.get("state") not in TERMINAL:
                continue
            req = self.watch.pop(mid)
            out = {"ts": int(time.time()), "session": req["session"], "window": "", "state": OUTCOME, "source": SOURCE,
                   "rid": req["rid"], "to_host": req["origin"], "from_host": host, "mid": mid,
                   "outcome": ev.get("state"), "msg": str(ev.get("msg") or "")[:500], "last_msg": ""}
            if "verified" in ev:
                out["verified"] = ev["verified"]
            emit(out)
            n += 1
        return n
