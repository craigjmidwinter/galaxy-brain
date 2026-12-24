"""Event constructors — the fabric's whole vocabulary on the bus.

Two rules govern every line built here, and both are load-bearing:

1. **The base keys are exactly the cockpit's** (`ts session window state msg cwd ntype source
   mid last_msg`), so no existing reader can tell a fabric event from a hook's except by
   `source`. Verified against a live `~/.cockpit/events.jsonl` and `_cockpit.append_event` on
   2026-08-17.
2. **`session` is never a bare tmux name.** The cockpit derives its fleet rows from a tmux
   survey, not from the bus, and prefixing every fabric subject (`job/`, `fsession/`,
   `runner/`) keeps a job from ever rendering as a phantom session.

The bus carries facts and measurements, never verdicts (GROUND-UP §3.3). `msg` is one human
line; the structured payload rides in exactly one of `job`, `sess`, or `fab`.

AND NOTHING HERE EVER CARRIES A SECRET. `needs:` puts credential NAMES on the bus; values
never appear, because the bus is replayed forever in front of anyone.
"""
from __future__ import annotations

from .ids import now

JOB_STATES = ("job-queued", "job-unassigned", "job-refused", "job-claimed",
              "job-running", "job-done", "job-failed",
              "job-cancel-requested", "job-cancelled")
SESSION_STATES = ("session-requested", "session-unassigned", "session-refused",
                  "session-started", "session-ended",
                  "session-attached", "session-detached",
                  "session-end-requested", "session-end-refused")

# `session-requested` is the conductor's INTENT, appended to its own bus and acted on by the
# runner that is tailing it — exactly the shape `job-queued` has. It exists because the vocabulary
# could not previously express "start a session here", which is why `sessions.create()` sat wired
# to nothing (CONTRACT §16.28): there was no event a conductor could append to ask for one, so no
# builder had anything to implement against. That omission was the conductor's, not a builder's.
#
# The runner treats it exactly as it treats a job: validate the spec, check `needs:`, run
# `requires:`, and only then create. Nothing is pushed to a runner; it still pulls.
SESSION_REQUEST_STATE = "session-requested"

# `session-unassigned` and `session-refused` exist because the first wiring pass had to encode
# both conditions by OVERLOADING other states, and both overloads were lies a consumer would
# have to learn:
#
#   * "no eligible runner" rode `session-requested` and was made inert by the ABSENCE of the
#     `assignee` key. Clever, and fragile: any consumer or future code path that defaults
#     `assignee` turns an unplaceable request into an actionable one. Jobs carry `job-unassigned`
#     as a state precisely so inertness is a property of the state rather than of a missing key.
#   * a runner-side refusal rode `session-ended` with `refused: true`. But **a session that never
#     started did not end**, and `docs/EVENTS.md` tells consumers to switch on `state` — so
#     anything counting `session-ended` would have counted sessions that never ran.
#
# Two vocabularies that differ arbitrarily are a tax on every consumer forever, and the cockpit's
# UI half is being built from this schema in another repo by someone who cannot ask. So sessions
# now mirror jobs exactly: requested -> unassigned | refused | started -> ended.
# `runner-address-changed` is the conductor's record that a runner's reachable addresses moved
# (old -> new), from the runner's own report riding its bus pull (`addresses.py`). Its subject
# is the runner that moved; its source is the conductor that noticed.
FABRIC_STATES = ("runner-online", "runner-offline", "runner-health",
                 "peer-admitted", "federation-reset", "runner-address-changed",
                 # per-node credentials (auto-join R1). None of them ever carries a secret
                 # or a credential hash: names, fingerprints, roles and source addresses.
                 "peer-revoked", "peer-token-created", "peer-token-accepted",
                 "legacy-auth", "legacy-auth-refused", "legacy-switch", "auth-refused",
                 "address-report-refused", "legacy-switch-failed",
                 # the `loopback-trusted` opt-in (security review R2/R3 on c1763b5): it was honoured and
                 # was not on the last look; it is present but refused (symlink, owner, mode).
                 "loopback-trusted", "loopback-trust-ignored")

# The admission envelope's audit trail (OQ4, cooperative bound). `envelope-admitted` /
# `envelope-refused` record a session's attempt to submit a job through its project envelope:
# who, which operation, the outcome, and — on admit — the resulting job_id and spec hash, so an
# auditor can bind the decision to the exact `job-queued` it authorised (Codex MEDIUM 8). The
# subject is the requester session (`fsession/...`). A refusal carries only bounded summaries and
# hashes, never a full prompt or argv, so a refusal loop cannot inflate the append-only bus
# (Codex HIGH 7).
ENVELOPE_STATES = ("envelope-admitted", "envelope-refused")

PROJECT_STATES = ("project-registered", "project-state-changed", "project-open-requested",
                  "project-opened", "project-open-refused", "project-evict-requested",
                  "project-evicted", "project-evict-refused")
LANE_STATES = ("lane-requested", "lane-up", "lane-up-failed", "lane-hold", "lane-unhold",
               "lane-down-requested", "lane-held", "lane-reaped", "lane-down-failed",
               "lane-observed", "lane-drift")
LINK_STATES = ("link-up", "link-down", "link-stale", "join-invited", "join-accepted",
               "join-refused")
KEY_STATES = ("key-requested", "key-added", "key-in-use", "key-revoke-pending", "key-revoked",
              "key-revoke-failed", "key-orphan")
# The eye's device credentials (eye plan SC-03; galaxybrain.eyedevices), written by `gb peer-token
# accept-device` and `revoke`. Identifiers only: the device name, its scopes, `expires_at`, a `digest_id`
# (a hash of the digest, never the digest) and, on a grant, the clearance id. Every one WAKES the
# coordinating agent (the security review's ruling of 2026-12-23, Q3): none is in any brainstem quiet set.
DEVICE_STATES = ("device-accepted", "device-rotated", "device-scope-granted", "device-revoked")

ALL_STATES = (JOB_STATES + SESSION_STATES + FABRIC_STATES + ENVELOPE_STATES
              + PROJECT_STATES + LANE_STATES + LINK_STATES + KEY_STATES + DEVICE_STATES)

TERMINAL_JOB_STATES = ("job-done", "job-failed", "job-unassigned", "job-refused",
                       "job-cancelled")


def is_terminal_job_event(ev):
    """True when `ev` is a job's terminal answer: a TERMINAL_JOB_STATES state, and not a runner's notice that it refused
    a line which failed its signature check (`job.recorded` is False: runner.refuse_unverified).

    That notice carries whatever job_id the forged line named, so a reader that took it as terminal could be told a
    genuine pending job had ended (the security review's N5): a shard wait ending early, a job body pruned early. A
    genuine refusal always writes its done record and never carries `recorded: false`.
    """
    if not isinstance(ev, dict) or ev.get("state") not in TERMINAL_JOB_STATES:
        return False
    job = ev.get("job")
    return not (isinstance(job, dict) and job.get("recorded") is False)


#: `session-refused` signatures that are NOT a final answer: the runner refused for a reason that frees up by itself and
#: did not mark the request decided, so the same genuine request may still be created later (a replay inside the
#: freshness window, or a re-request). `seen-set-full`: the runner's replay guard held its ceiling of live entries
#: (remotesig.SEEN_SET_FULL, A'' N2); it drains as the 15-minute window passes.
RETRYABLE_SESSION_REFUSALS = ("seen-set-full",)


def is_final_session_refusal(ev):
    """True when `ev` is a `session-refused` a reader may treat as the request's end. False for a retryable refusal
    (`sess.retryable` or a RETRYABLE_SESSION_REFUSALS signature: the request is still pending) and for a forgery notice
    (`sess.recorded` is False: a runner refused a line that failed its signature check, whose name the forger chose)."""
    if not isinstance(ev, dict) or ev.get("state") != "session-refused":
        return False
    sess = ev.get("sess")
    if not isinstance(sess, dict):
        return True
    if sess.get("recorded") is False:
        return False
    return not (sess.get("retryable") is True or sess.get("signature") in RETRYABLE_SESSION_REFUSALS)

# Cancellation flows BY PULL, exactly like dispatch. `job-cancel-requested` is the
# conductor's intent on its own bus; the runner sees it while tailing and kills the child,
# then reports `job-cancelled`. There is deliberately no inbound cancel route on a runner:
# "no inbound route can cause execution or mutation" (D-10) would be spent on a convenience,
# and a cancel that must wait for the next tail is a cost worth paying to keep that sentence
# absolutely true.
CANCEL_STATES = ("job-cancel-requested", "job-cancelled")

BASE_KEYS = ("ts", "session", "window", "state", "msg", "cwd",
             "ntype", "source", "mid", "last_msg")

PAYLOAD_KEYS = ("job", "sess", "fab", "env", "proj", "lane", "link", "key", "dev")

#: The event schema marker (STABILITY.md, "Event schema"). Every line a stack component writes
#: carries top-level `"schema"`, OUTSIDE the ten base keys, so the cockpit's base shape is
#: unchanged. Its value is the version of THAT LINE'S SHAPE FOR ITS KIND: `SCHEMA` (1) for every
#: kind here; brainstem's grant lines are at 2. No generic reader refuses a number above 1. It is added at the WRITE POINT (`bus.append`), not in the constructors, because a
#: writer that bypasses a constructor must not be able to forget it. Readers go through
#: `schema_of`: a line without the key is schema 1, because the bus is append-only and every
#: line written before the key shipped stays as it was.
SCHEMA_KEY = "schema"
SCHEMA = 1


#: THE REASONS A RUNNER'S `msg` MAY NAME, and nothing else: a job's or a session's refusal, failure or
#: cancel says one of these, never an exception's text, a probe or a path. `msg` crosses machines
#: (federation.foreign_line matches it against its state's template over these codes), so a reason
#: added in the runner without a code here is shown as "refused"/"failed" by `msg_reason`.
VERIFY_REASONS = ("unsigned", "bad-signature", "not-the-conductor", "no-pinned-conductor", "no-ssh-keygen")
MSG_REASONS = (
    # job-failed
    "worktree failed", "checkout mismatch", "prompt unavailable", "spawn failed", "timeout",
    "artifact missing", "nonzero exit", "cancelled", "process gone at reconciliation",
    "child record unprotected", "child record failed",
    # job-refused / session-refused
    "invalid spec", "invalid session spec", "missing credential", "credentials unavailable",
    "probe failed", "sessions are not installed on this runner", "session refused", "session failed",
    "body-over-cap", "body-bytes-mismatch", "body-sha-mismatch", "body-head-mismatch", "body-not-argv",
    "body-missing", "body-fetch-failed", "stale-signature", "seen-set-full", "disk-floor",
    # job-cancelled
    "cancelled before it started", "cancel requested by the conductor",
) + VERIFY_REASONS


def msg_reason(reason, payload=None, default="refused"):
    """`reason` when it is one of MSG_REASONS, else the payload's `signature` code when that is one,
    else `default`: the reason as a bus `msg` may carry it."""
    if isinstance(reason, str) and reason in MSG_REASONS:
        return reason
    sig = (payload or {}).get("signature") if isinstance(payload, dict) else None
    if isinstance(sig, str) and sig in MSG_REASONS:
        return sig
    return default


def stamp(ev):
    """`ev` with the schema marker added, as a NEW dict; the caller's dict is not touched.

    A key the writer already set is kept (a writer that knows it writes a later schema says
    so); anything that is not a dict is returned unchanged for the encoder to refuse."""
    if not isinstance(ev, dict) or SCHEMA_KEY in ev:
        return ev
    out = dict(ev)
    out[SCHEMA_KEY] = SCHEMA
    return out


def schema_of(ev):
    """The schema number of a line READ from the bus: the version of its shape for its kind.
    Missing means 1 (old lines). Only a reader that knows the kind may judge the number; a
    generic reader never refuses a line for it."""
    if not isinstance(ev, dict):
        return SCHEMA
    v = ev.get(SCHEMA_KEY, 1)
    return v if isinstance(v, int) and not isinstance(v, bool) else 1


def base(session, state, msg="", source="", cwd="", ts=None, **kw):
    """One bus line with every base key present.

    Absent values are `""` rather than omitted, because the cockpit's readers index these
    keys directly and an absent key is a different shape from an empty one.
    """
    ev = {
        "ts": int(ts) if ts is not None else now(),
        "session": session,
        "window": "",
        "state": state,
        "msg": msg,
        "cwd": cwd,
        "ntype": "",
        "source": source,
        "mid": "",
        "last_msg": "",
    }
    for key, value in kw.items():
        if value is not None:
            ev[key] = value
    return ev


def job_subject(job_id):
    return "job/%s" % job_id


def session_subject(runner, name):
    return "fsession/%s/%s" % (runner, name)


def runner_subject(runner):
    return "runner/%s" % runner


def job_event(state, job_id, payload, msg, source, cwd=""):
    """A job lifecycle event. `payload` lands under `job` untouched.

    The caller owns the payload's shape (spec on `job-queued`, result on `job-done`), because
    a constructor that reshaped it would be a second schema to keep in sync with spec.py.
    """
    if state not in JOB_STATES:
        raise ValueError("not a job state: %r" % (state,))
    ev = base(job_subject(job_id), state, msg=msg, source=source, cwd=cwd)
    ev["job"] = dict(payload or {})
    ev["job"].setdefault("job_id", job_id)
    return ev


def session_event(state, runner, name, payload, msg, source):
    """A gb session lifecycle event.

    `session-attached`/`session-detached` are OBSERVER lifecycle only — someone started or
    stopped reading. Nothing in this vocabulary describes input, because no route accepts
    input off-box (CONTRACT §7).
    """
    if state not in SESSION_STATES:
        raise ValueError("not a session state: %r" % (state,))
    ev = base(session_subject(runner, name), state, msg=msg, source=source)
    ev["sess"] = dict(payload or {})
    ev["sess"].setdefault("runner", runner)
    ev["sess"].setdefault("name", name)
    return ev


def fabric_event(state, runner, payload, msg, source):
    if state not in FABRIC_STATES:
        raise ValueError("not a fabric state: %r" % (state,))
    ev = base(runner_subject(runner), state, msg=msg, source=source)
    ev["fab"] = dict(payload or {})
    ev["fab"].setdefault("runner", runner)
    return ev


def envelope_subject(requester):
    """A DISTINCT subject for an envelope audit event, so it does not collide with the requester
    session's own lifecycle timeline. `fsession/<node>/<name>` -> `envelope/<node>/<name>`: same
    node/name (a fold can still group a requester's submissions), different prefix, so a
    session-state fold keyed on `fsession/...` never mistakes an `envelope-refused` for the
    session being refused (found by the TUI session, 2026-08-18: cc-pilot read refused while
    running). Anything else is namespaced under `envelope/` too."""
    if requester.startswith("fsession/"):
        return "envelope/" + requester[len("fsession/"):]
    return "envelope/" + requester


def envelope_event(state, requester, payload, msg, source):
    """An admission-envelope audit event. `requester` is the session subject (`fsession/...`)
    the decision was about; the event's own subject is `envelope/...` (see `envelope_subject`) so
    it does not ride the session's lifecycle. `payload` (bound to the job_id, spec hash, envelope
    version, matched operation and outcome by the caller) lands under `env`."""
    if state not in ENVELOPE_STATES:
        raise ValueError("not an envelope state: %r" % (state,))
    ev = base(envelope_subject(requester), state, msg=msg, source=source)
    ev["env"] = dict(payload or {})
    ev["env"].setdefault("requester", requester)
    return ev


def project_subject(project):
    return "project/%s" % project


def lane_subject(project, name):
    return "lane/%s/%s" % (project, name)


def link_subject(peer):
    return "link/%s" % peer


def key_subject(key_id):
    return "key/%s" % key_id


def device_subject(device):
    return "device/%s" % device


def project_event(state, project, payload, msg, source):
    """A project lifecycle event; `payload` lands under `proj`."""
    if state not in PROJECT_STATES:
        raise ValueError("not a project state: %r" % (state,))
    ev = base(project_subject(project), state, msg=msg, source=source)
    ev["proj"] = dict(payload or {})
    ev["proj"].setdefault("id", project)
    return ev


def lane_event(state, project, name, payload, msg, source):
    """A lane lifecycle event; `payload` lands under `lane`."""
    if state not in LANE_STATES:
        raise ValueError("not a lane state: %r" % (state,))
    ev = base(lane_subject(project, name), state, msg=msg, source=source)
    ev["lane"] = dict(payload or {})
    ev["lane"].setdefault("lane", "%s/%s" % (project, name))
    return ev


def link_event(state, peer, payload, msg, source):
    """A link or join event; `payload` lands under `link`."""
    if state not in LINK_STATES:
        raise ValueError("not a link state: %r" % (state,))
    ev = base(link_subject(peer), state, msg=msg, source=source)
    ev["link"] = dict(payload or {})
    return ev


def key_event(state, key_id, payload, msg, source):
    """A key lifecycle event; `payload` lands under `key`."""
    if state not in KEY_STATES:
        raise ValueError("not a key state: %r" % (state,))
    ev = base(key_subject(key_id), state, msg=msg, source=source)
    ev["key"] = dict(payload or {})
    return ev


def device_event(state, device, payload, msg, source):
    """An eye device credential event; `payload` lands under `dev`, with `device` set."""
    if state not in DEVICE_STATES:
        raise ValueError("not a device state: %r" % (state,))
    ev = base(device_subject(device), state, msg=msg, source=source)
    ev["dev"] = dict(payload or {})
    ev["dev"].setdefault("device", device)
    return ev


def validate(ev):
    """[] when the event is well-formed, else human-readable problems.

    Used by the runner before appending and by tests as the schema's single definition. It
    checks shape, not truth: whether a job really ran is the acceptance harness's question.
    """
    problems = []
    if not isinstance(ev, dict):
        return ["not a dict"]
    for key in BASE_KEYS:
        if key not in ev:
            problems.append("missing base key: %s" % key)
    if not isinstance(ev.get("ts"), int):
        problems.append("ts must be an int (epoch seconds)")
    state = ev.get("state")
    if state not in ALL_STATES:
        problems.append("unknown state: %r" % (state,))
    session = ev.get("session") or ""
    if not session:
        problems.append("session must not be empty")
    elif not session.startswith(("job/", "fsession/", "runner/", "envelope/",
                                 "project/", "lane/", "link/", "key/", "device/")):
        problems.append("session must be prefixed job/ fsession/ runner/ envelope/ project/ "
                        "lane/ link/ key/ or device/: %r" % (session,))
    present = [k for k in PAYLOAD_KEYS if k in ev]
    if len(present) > 1:
        problems.append("at most one payload key, got %s" % (present,))
    if state in JOB_STATES:
        if "job" not in ev:
            problems.append("job state without a job payload")
        elif not (ev["job"] or {}).get("job_id"):
            problems.append("job payload without job_id")
    if state in SESSION_STATES and "sess" not in ev:
        problems.append("session state without a sess payload")
    if state in FABRIC_STATES and "fab" not in ev:
        problems.append("fabric state without a fab payload")
    if state in ENVELOPE_STATES and "env" not in ev:
        problems.append("envelope state without an env payload")
    if state in DEVICE_STATES and "dev" not in ev:
        problems.append("device state without a dev payload")
    return problems


def is_fabric_event(ev):
    """True for a line this vocabulary produced. Lets a mirror or a UI filter cheaply."""
    return isinstance(ev, dict) and ev.get("state") in ALL_STATES
