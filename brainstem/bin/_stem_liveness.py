"""Liveness: the session record's classes and the ONE stuck rule (fleet RFC 4.1).

RFC: ~/shared-agent-docs/daisy/RFC-fleet-operating-model-2026-11-27.md, draft 3,
section 4.1 and the lead's ruling R2. Pure: no clock, no bus, no I/O. Every
collector uses this module: the fix B adapter (S1) and, from S2, each host's
stemd, so a session is stuck by the same rule wherever it runs.

Classes, from stemd's classifier (C.classify):
  working, idle (prompt-idle), dialog, dead (a dead pane, or no agent process
  under pane_pid: never-started), unknown; plus gone (no longer listed).

THE STUCK RULE (R2):
  - dialog past 15 min, on a PLACED session: stuck, always. A dialog never means done.
    Except kind `personal` (the operator's own interactive sessions, brainstem's Q6
    proposal): recorded, never stuck, because the owner is the person who would
    be paged.
  - idle past 15 min: stuck only for a `loop` placement. A finished interactive
    pane stays silent. A session holding a `doing` task (S6) is NOT idle-stuck:
    the task's own ladder covers it (Daisy's OQ-4); its dialog still pages.
  - working with its activity unchanged for 60 min: `working-stale`, to the
    OWNER only. It never wakes the Conductor (the operator scoped the alarm to idle
    and dialog).
  - Each episode repeats with a backoff of 30 m, 2 h and 8 h, each counted from the
    PREVIOUS flag (never from the episode's start or its first flag: see flag_due),
    then stops. A new episode starts at the next class change.
"""
import re

import _stem as C

_HOST_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


def _project_ok(p):
    """The board's own project rule (_stem_request.PROJECT_RE): one rule, not a copy."""
    import _stem_request as R
    # fullmatch, not match: PROJECT_RE ends in `$`, which also matches before a trailing
    # newline, so "conductor\n" passed (Daisy's A10)
    return isinstance(p, str) and bool(R.PROJECT_RE.fullmatch(p))

KIND_STATE = "session-state"          # a class transition: quiet information
KIND_STUCK = "session-stuck"          # wakes, except working-stale (owner only)
KIND_UNOWNED = "session-unowned"      # a live session with no placement: wakes, once
KIND_UNREACHABLE = "host-unreachable"  # once per episode: wakes
# A worker VM the adapter could not read: ONE line for the host at the episode's first failed
# pass (its records go unknown in the adapter's state, with no line each), and ONE when it is
# read again. Quiet (C.QUIET_HOST_READ); a failure that persists is host-unreachable.
KIND_NOT_READ = "host-not-read"
KIND_READ_AGAIN = "host-read-again"
KIND_PLACED = "session-placed"        # placement: {host, session, logical, project, kind}
KIND_UNPLACED = "session-unplaced"    # a deliberate stop: {host, session, by} (RFC v1.3)
# A Windows watcher job gave no usable WATCH for 15 min while its runner answered (RFC S7,
# SPEC Delta 2 Q5): once per episode, to Bosun, who owns the submitter. Wakes.
KIND_WATCHER_DOWN = "watcher-down"
# A placed LOOP whose session has been attached (so never captured: it reads `unknown
# (attached)`) for UNOBSERVABLE_AFTER continuously (SPEC-RFC-S7 Delta 3, probe 22): quiet,
# to the owner only, on the stuck backoff. It is never session-stuck: a human is viewing it.
KIND_UNOBSERVABLE = "session-unobservable"
UNOBSERVABLE_AFTER = 3600

STUCK_AFTER = {"dialog": 900, "idle": 900, "working-stale": 3600, "dead": 300, "gone": 300}
DEAD_PASSES = 2                       # no agent on this many passes in a row before `dead` (Bosun)
BACKOFF = (1800, 7200, 28800)         # after the first flag of an episode
FLAGS_PER_EPISODE = 1 + len(BACKOFF)

_FROM_CLASSIFIER = {"prompt-idle": "idle", "never-started": "dead", "working": "working",
                    "dialog": "dialog", "dead": "dead", "unknown": "unknown"}


def from_classifier(cls):
    """stemd's footer class as a session-record class."""
    return _FROM_CLASSIFIER.get(cls, "unknown")


def flag_due(age, flags, threshold, since_last=None):
    """Is flag number `flags + 1` due? The first at `threshold` seconds into the
    episode; each later one BACKOFF after the PREVIOUS FLAG (Bosun's H2), never
    from the episode's start: counted from the start, a gap (an install over an
    old dialog, the sweep itself down for hours) made every overdue flag fire on
    consecutive passes."""
    if flags >= FLAGS_PER_EPISODE:
        return False
    if flags == 0:
        return age >= threshold
    return since_last is not None and since_last >= BACKOFF[flags - 1]


STUCK_WHAT = {"idle": "idle", "dialog": "on a dialog", "working-stale": "working with no output",
              "dead": "its agent exited", "gone": "its session is gone"}


def next_flag(ep, reason, start, now):
    """One episode's bookkeeping, shared by every collector so the backoff is one rule.
    `ep` holds {reason, flags, last_flag_at} and is updated in place: a new reason starts
    a new episode. Returns the episode age in seconds when a session-stuck is due now
    (and counts it), else None. `start` is when the condition began."""
    if reason != ep.get("reason"):
        ep["reason"], ep["flags"], ep["last_flag_at"] = reason, 0, None
    if not reason:
        return None
    now = int(now)
    age = now - int(start)
    last = ep.get("last_flag_at")
    if flag_due(age, ep.get("flags") or 0, STUCK_AFTER[reason],
                None if last is None else now - last):
        ep["flags"] = (ep.get("flags") or 0) + 1
        ep["last_flag_at"] = now
        return age
    return None


def stuck_reason(cls, placement, doing=False, working_still_for=None):
    """The stuck condition this session is in ("dialog", "idle",
    "working-stale") or None, before any threshold is applied."""
    if not placement:
        return None                       # an unplaced session is session-unowned instead
    if placement.get("kind") == "personal":
        return None                       # the operator's own sessions: recorded, never paged (Q6)
    if cls == "dialog":
        return "dialog"
    # OQ-4 (Daisy, on the S6 plan): a session holding a `doing` task has its idle
    # stuck suppressed; the task goes late and the ledger's ladder applies instead
    if cls == "idle" and placement.get("kind") == "loop" and not doing:
        return "idle"
    # R-4 (RFC v1.3): a crashed loop is the silent stall itself. `gone` here
    # means no session-unplaced came first: an unplaced session has no placement.
    if cls in ("dead", "gone") and placement.get("kind") == "loop":
        return cls
    if cls == "working" and working_still_for is not None:
        return "working-stale"
    return None


def wakes(ev):
    """True when a liveness line should buy the Conductor a turn."""
    st = (ev or {}).get("state")
    if st == KIND_STUCK:
        return ((ev.get("liveness") or {}).get("stuck") != "working-stale")
    return st in (KIND_UNOWNED, KIND_UNREACHABLE, KIND_WATCHER_DOWN)


# Who may write a placement (Bosun's H3): the one-time seed now; stem-place and
# a host's stemd from S3. Any other source is refused and counted.
# `sweep:seed-host` is the seed a host's stemd derives from its own panes (Daisy's
# S3 spec, Amendment 4); `sweep:seed-bosun-placement` stays for registry rows only.
SEED_REGISTRY_SOURCE = "sweep:seed-bosun-placement"
SEED_HOST_SOURCE = "sweep:seed-host"
PLACEMENT_SOURCES = (SEED_REGISTRY_SOURCE, "stem-place", "stemd", SEED_HOST_SOURCE)
KINDS = ("loop", "interactive", "job", "personal")


def registry_row(row):
    """One row of Bosun's worker-sessions.json as (project, kind, None), or
    (None, None, reason) when it cannot be seeded. A plain string is a loop, as it
    always was; the object form {"project": P, "kind": K} (Bosun's S3 placement
    registry) names its kind, which must be one of KINDS. The project must pass the
    fold's own rule (Daisy's A11), so a row the fold would refuse never reaches the bus.
    `personal` is NOT decided here: the caller checks Bosun's personal list."""
    if isinstance(row, str):
        proj, kind = row, "loop"
    elif isinstance(row, dict):
        proj, kind = row.get("project"), row.get("kind", "loop")
        if set(row) - {"project", "kind"} or not isinstance(kind, str) or kind not in KINDS:
            return None, None, "seed-malformed-row"
    else:
        return None, None, "seed-malformed-row"
    if not _project_ok(proj):
        return None, None, "seed-malformed-project"
    return proj, kind, None


def parse_personal(doc):
    """Bosun's personal-sessions.json document -> {(host, session)}; anything else -> set()."""
    out = set()
    for x in (doc.get("sessions") or []) if isinstance(doc, dict) else []:
        if isinstance(x, dict) and isinstance(x.get("host"), str) and isinstance(x.get("session"), str):
            out.add((x["host"], x["session"]))
    return out


def fold_placements(lines, out=None, personal_ok=(), local_hosts=(), refused=None,
                    changes=None):
    """{(host, session): placement} from session-placed lines, in file order;
    a later accepted line for the same (host, session) replaces the earlier one.

    PLACEMENT IS ADVISORY ROUTING, NEVER AUTHORITY (Bosun's S3 note). Any process that
    can append to the bus can write a `source: stem-place` line; the source list is a
    typo guard, not authentication. A placement only decides WHO IS PAGED and by which
    stuck rule. Nothing may grant access or skip a gate because of a placement, and
    `personal` (never paged) is enforced HERE, on read, whoever wrote the line.

    `changes`, when a list, receives one `placement_change` dict per accepted line that
    changes an EXISTING placement's project or kind, or unplaces one (Daisy's probe 12,
    SPEC-RFC-S3 ruling 3): the consumer emits it as a quiet session-placement-changed,
    so a re-kind or unplace of someone's loop is visible, with its writer.

    Two refusals, each counted in `refused` ({reason: count}) and never silent:
    - WHERE IT CAME FROM (R-3, RFC 4.1 attribution): a line mirrored from a peer
      (it carries `origin`) is accepted only for that peer's own host; a local
      line only for a host in `local_hosts` (fabric itself and the VMs this
      adapter serves). Otherwise a peer could re-place another machine's session.
    - KIND `personal` (R-5, RFC v1.2): never self-declared. It is accepted only
      for a (host, session) on Bosun's fixed list `personal_ok`. Anywhere else
      the line is DROPPED, so the placement before it stands: folding it as
      `interactive` would still let a forged line turn a loop's idle paging off."""
    out = {} if out is None else out
    refused = {} if refused is None else refused

    def refuse(why):
        refused[why] = refused.get(why, 0) + 1
    for line in lines:
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
        if KIND_PLACED not in text and KIND_UNPLACED not in text:
            continue
        ev = C.parse_event(text)
        if not ev or ev.get("state") not in (KIND_PLACED, KIND_UNPLACED):
            continue
        unplace = ev.get("state") == KIND_UNPLACED
        p = ev.get("place")
        if not isinstance(p, dict):
            continue
        host, ses = p.get("host"), p.get("session")
        proj = p.get("project") if not unplace else (p.get("project") or "unplaced")
        if not all(isinstance(x, str) and x for x in (host, ses, proj)):
            continue
        # H3: every field that routes an alarm is a plain name, and only a known
        # writer may place: a forged project like "conductor\nINJ" never folds
        if not (_HOST_RE.match(host) and _NAME_RE.match(ses) and _project_ok(proj)):
            refuse("malformed-placement")
            continue
        if ev.get("source") not in PLACEMENT_SOURCES:
            refuse("source-not-allowed")
            continue
        origin = ev.get("origin")
        if isinstance(origin, str) and origin:
            if origin != host:
                refuse("mirrored-for-another-host")
                continue
        elif host not in local_hosts:
            refuse("local-for-unserved-host")
            continue
        # Only now, past the origin and served-host checks (Bosun's H5): an unplace
        # mirrored for another host would otherwise silence that session's paging.
        if unplace:
            was = out.pop((host, ses), None)   # a deliberate stop: no placement, so no page
            if was is not None and changes is not None:
                changes.append(placement_change(host, ses, was, None, ev))
            continue
        kind = p.get("kind") if p.get("kind") in ("loop", "interactive", "job", "personal") \
            else "interactive"
        if kind == "personal" and (host, ses) not in set(personal_ok):
            refuse("personal-not-on-list")
            continue
        was = out.get((host, ses))
        out[(host, ses)] = {"host": host, "session": ses, "project": proj,
                            "logical": p.get("logical") if isinstance(p.get("logical"), str)
                            else "%s/%s" % (proj, ses), "kind": kind}
        if changes is not None and was is not None \
                and (was["project"], was["kind"]) != (proj, kind):
            changes.append(placement_change(host, ses, was, out[(host, ses)], ev))
    return out


KIND_CHANGED = "session-placement-changed"


def placement_change(host, session, was, now_place, ev):
    """{host, session, from, to, source, by}: names only. `from`/`to` are
    {project, kind} or None (None `to` is an unplace). `by` is the line's place.by
    when it is a plain name, else ''."""
    by = (ev.get("place") or {}).get("by")
    pick = (lambda x: None if x is None else {"project": x["project"], "kind": x["kind"]})
    return {"host": host, "session": session, "from": pick(was), "to": pick(now_place),
            "source": ev.get("source") or "",
            "by": by if isinstance(by, str) and _NAME_RE.match(by) else ""}


# ONE LINE PER CHANGE, NEVER TWO (the reconcile of stem-place's own line with the consumer's).
# stem-place appends its own session-placement-changed right after its placement line,
# because only it knows the caller (`by`) and the before-state it acted on. Every other
# writer's change is reported by the consumer that folds it (stemd for this host, stem-sweep
# for the VMs). So a consumer never reports a change whose writer reports its own: the rule
# is keyed on the placement line's `source`, which the fold already admits by exact match.
SELF_REPORTING_SOURCES = ("stem-place",)


def consumer_reports(changes):
    """The changes a consumer emits: every one EXCEPT those whose writer emitted its own."""
    return [c for c in changes or () if c.get("source") not in SELF_REPORTING_SOURCES]


def changed_event(now, change, source):
    """One quiet session-placement-changed line (QUIET_STATES): a fixed template over names."""
    f, t = change["from"], change["to"]
    fmt = (lambda x: "unplaced" if x is None else "%s/%s" % (x["project"], x["kind"]))
    return {"ts": int(now), "session": (t or f or {}).get("project", ""), "window": "",
            "state": KIND_CHANGED,
            "msg": "%s:%s placement %s -> %s (by %s via %s)"
                   % (change["host"], change["session"], fmt(f), fmt(t),
                      change["by"] or "-", change["source"] or "-"),
            "cwd": "", "ntype": "", "source": source, "last_msg": "",
            "place_change": dict(change)}


# THE FROZEN E-1 SCHEMA of a session-state line's `liveness` (RFC 4.1): ids, enums and times
# only, never pane text. Every host collector builds it here, so the shapes cannot drift.
STATE_KEYS = ("id", "host", "session", "logical", "project", "harness", "instance", "state",
              "prev", "since", "observed_at", "source")


def state_liveness(now, host, session, pane_id, pane_pid, created, project, harness, state,
                   prev, since, source):
    """The `liveness` object of one session-state line: exactly STATE_KEYS."""
    return {"id": "%s/%s/%s@%s" % (host, session, pane_id, created), "host": host,
            "session": session, "logical": "%s/%s" % (project, session) if project else session,
            "project": project, "harness": harness,
            "instance": "%s:%s:%s" % (pane_id, pane_pid, created), "state": state,
            "prev": prev, "since": int(since), "observed_at": int(now), "source": source}


def liveness_event(now, kind, session, msg, liveness, source):
    """Any liveness line (session-state, session-stuck, session-unowned): ids, classes,
    ages and fixed phrases only, never pane text."""
    return {"ts": int(now), "session": session, "window": "", "state": kind,
            "msg": msg[:400], "cwd": "", "ntype": "", "source": source, "last_msg": "",
            "liveness": liveness}


def state_event(now, session, msg, liveness, source):
    return liveness_event(now, KIND_STATE, session, msg, liveness, source)


def unplaced_event(now, host, session, by, actor=None):
    """`by` is the WRITER (the source); `actor` is the caller's stem identity, so an unplace
    of someone's loop is visible with its author (Daisy's S3 Q1)."""
    return {"ts": int(now), "session": "", "window": "", "state": KIND_UNPLACED,
            "msg": "%s:%s is unplaced (a deliberate stop)" % (host, session),
            "cwd": "", "ntype": "", "source": by, "last_msg": "",
            "place": {"host": host, "session": session, "by": actor or by}}


def placed_event(now, host, session, project, kind, by, actor=None):
    return {"ts": int(now), "session": project, "window": "", "state": KIND_PLACED,
            "msg": "%s:%s is placed with project %s (%s)" % (host, session, project, kind),
            "cwd": "", "ntype": "", "source": by, "last_msg": "",
            "place": {"host": host, "session": session, "project": project,
                      "logical": "%s/%s" % (project, session), "kind": kind,
                      "by": actor or by}}

