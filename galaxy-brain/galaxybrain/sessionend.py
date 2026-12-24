"""Ending a session on another node through a signed bus request (LN-04).

THE THREAT: a bus line kills a running session. Two things stand in its way, and a request can waive
neither:

1. the conductor's signature over the whole request, verified FIRST (`remotesig.verify_exec`, through
   the runner's `exec_signature_problem`), inside the freshness window, and not already decided (the
   runner's seen-set);
2. `sessions.end`'s own two identity checks: a fabric record exists for the name, and the live
   session's `#{session_created}` equals the recorded value.

The conductor side is `request_end`: it builds `session-end-requested` addressed to one inventory
entry, signs it and appends it. The runner side is `handle`, called from `Runner.handle_event` (C-01b):

    1. addressed to me?     `runner.for_me(sess.assignee)`; not mine -> False, nothing at all
    2. name valid?          `dispatch.SESSION_NAME_RE`; a bad one -> logged, False, nothing on the bus
    3. replay?              the seen-set, keyed on the signed payload; a hit -> dropped, counted
    4. signature?           `runner.refuse_unverified` (rate-limited, nothing durable)
    5. fresh?               `stale-signature`; then `seen-set-full` when the seen-set has no room
    6. decide, then act     `mark_seen` BEFORE `sessions.end`: a kill that raises half-way is
                            decided, never retried by a replay (fail closed)

`sessions.end` emits `session-ended` itself. A `SessionError` becomes `session-end-refused` with a
closed `rule` and the request's `req_id`; no text from the exception reaches the bus.

REQ_ID AND `session-ended`: `sessions.end(name, reason)` writes the `session-ended` line and has no
place for a request id without a signature change, so that line does NOT carry `req_id`. Every line
this module writes does. A waiter (LN-06) matches success on `session-ended` for the session's
subject (`fsession/<node>/<name>`) appearing after its request, and failure on `session-end-refused`
with its `req_id`. An already-ended session appends no second `session-ended`.

Python 3.8, stdlib only.
"""
from __future__ import annotations

import re
import secrets

from . import bus, events, remotesig
from . import dispatch as dispatch_mod
from . import labels as labels_mod

try:
    from . import sessions as sessions_mod
except ImportError:                                   # a jobs-only install hosts no sessions
    sessions_mod = None

REQUEST_STATE = "session-end-requested"
REFUSED_STATE = "session-end-refused"
SOURCE = "dispatch"

REASON_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
REQ_ID_RE = re.compile(r"^r-[0-9a-f]{12}$")

#: The closed `rule` codes on `session-end-refused`.
RULE_NO_RECORD = "no-record"
RULE_IDENTITY_MISMATCH = "identity-mismatch"
RULE_KILL_FAILED = "kill-failed"
RULES = (RULE_NO_RECORD, RULE_IDENTITY_MISMATCH, RULE_KILL_FAILED,
         remotesig.STALE_SIGNATURE, remotesig.SEEN_SET_FULL)

#: The closed codes `SessionEndError` carries (conductor side; never on the bus).
ERROR_CODES = ("bad-name", "bad-reason", "unknown-node", "unsigned", "not-recorded")


class SessionEndError(Exception):
    """`request_end` refused; nothing was appended. `code` is one of ERROR_CODES; `detail` is a local
    sentence for stderr (it may quote ssh-keygen) and never goes on the bus."""

    def __init__(self, code, detail=""):
        Exception.__init__(self, code)
        self.code = code
        self.detail = detail


def new_req_id():
    return "r-" + secrets.token_hex(6)


def _resolve_node(node, inventory):
    """{"name", "fingerprint"} of the inventory entry named `node` (or keyed by that fingerprint)."""
    if not isinstance(node, str) or not node:
        return None
    for fingerprint, entry in sorted((inventory or {}).items()):
        name = str((entry or {}).get("name") or "")
        if name and (name == node or fingerprint == node) and str(fingerprint).strip():
            return {"name": name, "fingerprint": str(fingerprint)}
    return None


def request_end(name, node, reason="requested", inventory=None):
    """Append one signed `session-end-requested` for session `name` on `node`. Returns the event (its
    `sess.req_id` is what a waiter matches). Raises SessionEndError and appends nothing on any problem."""
    if not isinstance(name, str) or not dispatch_mod.SESSION_NAME_RE.match(name):
        raise SessionEndError("bad-name")
    if not isinstance(reason, str) or not REASON_RE.match(reason):
        raise SessionEndError("bad-reason")
    inv = labels_mod.read_inventory() if inventory is None else inventory
    assignee = _resolve_node(node, inv)
    if assignee is None:
        raise SessionEndError("unknown-node")
    payload = {"assignee": assignee, "reason": reason, "requested_by": "dispatch", "req_id": new_req_id()}
    ev = events.session_event(REQUEST_STATE, assignee["name"], name, payload,
                              "end of session %s requested on %s" % (name, assignee["name"]), SOURCE)
    unsigned = remotesig.sign_exec(ev)
    if unsigned:
        raise SessionEndError("unsigned", unsigned)
    if not bus.append(ev):
        raise SessionEndError("not-recorded", "bus append failed (%s)" % bus.bus_path())
    return ev


def rule_for(exc):
    """The closed rule for a `sessions.end` failure: its `code` when it is one of the three, else kill-failed."""
    code = getattr(exc, "code", "")
    if code in (RULE_NO_RECORD, RULE_IDENTITY_MISMATCH, RULE_KILL_FAILED):
        return code
    return RULE_KILL_FAILED


def _refuse(runner, name, rule, req_id):
    payload = {"name": name, "rule": rule}
    if req_id:
        payload["req_id"] = req_id
    runner.emit(events.session_event(REFUSED_STATE, runner.name, name, payload,
                                     "session %s end refused on %s: %s" % (name, runner.name, rule),
                                     runner.source))
    return True


def _limited(runner, kind, reason):
    """The runner's per-(kind, reason) refusal limiter when it has one: True when a line may go out."""
    limiter = getattr(runner, "_limited_refusal", None)
    return True if limiter is None else limiter(kind, reason) is not None


def handle(runner, ev):
    """One `session-end-requested`, in the order the module docstring fixes. True when it was this
    machine's to decide (including a dropped replay or a refusal); False when not addressed to it."""
    if not isinstance(ev, dict) or ev.get("state") != REQUEST_STATE:
        return False
    payload = ev.get("sess")
    if not isinstance(payload, dict) or not runner.for_me(payload.get("assignee")):
        return False
    name = payload.get("name")
    if not isinstance(name, str) or not dispatch_mod.SESSION_NAME_RE.match(name):
        runner.log("refusing an unsafe session name in a session-end request: %r" % (name,))
        return False

    seen = runner.exec_seen()
    key = remotesig.exec_seen_key(ev)
    if key in seen:                                   # already decided: do nothing, count it
        runner.replays_dropped += 1
        return True

    unsigned = runner.exec_signature_problem(ev)
    if unsigned:
        return runner.refuse_unverified(REQUEST_STATE, unsigned, name=name)

    req_id = payload.get("req_id")
    req_id = req_id if isinstance(req_id, str) and REQ_ID_RE.match(req_id) else ""
    if remotesig.exec_freshness(ev):
        if _limited(runner, REQUEST_STATE, remotesig.STALE_SIGNATURE):
            _refuse(runner, name, remotesig.STALE_SIGNATURE, req_id)
        return True
    if not seen.has_room():
        runner.log("ALARM: the seen-set holds %d requests inside the replay window; refusing to end session %s (%s)"
                   % (remotesig.EXEC_SEEN_MAX, name, remotesig.SEEN_SET_FULL))
        return _refuse(runner, name, remotesig.SEEN_SET_FULL, req_id)

    runner.mark_seen(ev)                              # decided BEFORE acting: a replay never kills twice
    if sessions_mod is None:
        return _refuse(runner, name, RULE_NO_RECORD, req_id)
    reason = payload.get("reason")
    reason = reason if isinstance(reason, str) and REASON_RE.match(reason) else "requested"
    try:
        sessions_mod.end(name, reason)                # emits session-ended itself
    except sessions_mod.SessionError as exc:
        return _refuse(runner, name, rule_for(exc), req_id)
    except Exception as exc:                          # noqa: BLE001 -- decided; the bus gets a code, the log the type
        runner.log("ending session %s raised %s" % (name, type(exc).__name__))
        return _refuse(runner, name, RULE_KILL_FAILED, req_id)
    return True
