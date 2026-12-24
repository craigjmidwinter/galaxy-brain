"""Fold the local `events.jsonl` into resource state — no network, no token.

WHY A FOLD AND NOT AN API CALL. The list views the TUI shows (runners, jobs, sessions,
peers) are **folds over the local bus**, exactly as cc-cockpit's HANDOFF §2 measured and
insisted. The fabric appends to `events.jsonl` on this machine directly, and federation
mirrors every remote runner's lines into the same file, so the whole fleet is *already*
present locally. That routes around two real gaps in the fabric's own surface the handoff
names: there is **no `/api/runners` route** (fleet enumeration is the fold plus the local
inventory) and there is **no conductor-side HTTP server** at all. A fold therefore renders
with every runner unreachable, needs no bearer token, and can never touch CORS. The per-runner
GET API and the SSE stream are for the *live pane* and *freshness* in later waves, not for
these tables.

THE FOLD RULES, COPIED VERBATIM FROM THE HANDOFF BECAUSE EACH ENCODES A BUG SOMEONE HIT:

  * **A runner is up if it is speaking.** `runner-health` proves liveness as surely as
    `runner-online` does. A fold that trusts only the online *transition* leaves a runner that
    came up before this log started — or before federation began mirroring it — reading `?`
    forever. So any `runner/<name>` line at all counts as the machine speaking, and the
    freshest such line is what liveness is judged from.
  * **In the inventory but never on the bus -> `never-seen`, not absent.** `runner-offline`
    said goodbye; a `never-seen` machine never said hello. A list that silently omits the
    machine the operator admitted this morning *looks* complete and is not, which is the worse
    failure because nobody goes looking for a row that isn't there.
  * **A runner last heard from too long ago is `stale`.** Absence is a state, not an error
    (the fabric's standing rule). The threshold is `STALE_AFTER_S`, documented at its
    definition; a stalled watch and a legitimately-quiet fleet look identical without it.

EVENT FIELD SHAPE (the real one, verified against the frozen fixture). Base keys are the
cockpit's: `ts session window state msg cwd ntype source mid last_msg`. The structured payload
rides in exactly one of `job` / `sess` / `fab`. `session` is `runner/<name>`, `job/<id>`, or
`fsession/<runner>/<name>`. A federated (mirrored) line additionally carries `origin` naming
the runner it came from and `origin_offset`; a local line carries neither. Runner health rides
under `fab` (`agent_auth`, `jobs_running`, `load1`, `disk_free_bytes`, `runner`), while `bind`
and `fingerprint` ride only on `runner-online`'s `fab` — a distinction this fold respects by
keeping the freshest of each rather than assuming one payload has both.

Everything here is one pass over the events and pure: `fold()` takes text and two already-read
dicts and returns an immutable `FoldState`. The screen (wave 2) and the `--once`/`--json` CLI
render from the SAME `FoldState`, so a piped table and a watched table cannot drift.
"""
from __future__ import annotations

import collections
import copy

from .. import bus
from .. import events as events_mod


#: How long a runner may go unheard before the fold calls it `stale` rather than `up`.
#:
#: A runner heartbeats `runner-health` on a fixed cadence (~300 s / 5 min, measured on the
#: real bus). Fifteen minutes is three missed heartbeats — long enough that one dropped beat,
#: a GC pause, or a federation catch-up lag never flaps a healthy runner to `stale`, short
#: enough that a genuinely wedged or unreachable runner surfaces within a few minutes rather
#: than looking fine indefinitely. It is deliberately a constant and not a per-runner learned
#: cadence: a learned threshold would go quiet exactly when a runner does, which is the moment
#: the readout most needs to be blunt. `stale` is `warn`, never `error` — absence is a state
#: the fabric expects (a laptop sleeps and roams by design), not a fault.
STALE_AFTER_S = 15 * 60


# The folded records. Small immutable namedtuples so the whole `FoldState` is cheap to build,
# safe to share between the CLI and the screen, and impossible to mutate out from under a
# half-drawn frame. Each carries the *facts* the fold established; the mapping from these facts
# to a k9s row colour (ok/warn/error/inert) lives in `model.py`, so presentation and folding
# stay separable and each is testable alone.

#: One runner. `status` is one of `up` / `stale` / `offline` / `never-seen` (see the fold
#: rules). `fingerprint`/`bind` come only from `runner-online` and are `""` when the runner has
#: only ever been heard via `runner-health` (the up-if-speaking case). `labels` prefer the
#: authoritative inventory over any self-report (labels.py: a machine asserting its own labels
#: is a machine that can place jobs on itself). `last_ts` is the freshest evidence, `0` for a
#: never-seen machine that has none.
FoldedRunner = collections.namedtuple(
    "FoldedRunner",
    "name fingerprint status bind labels agent_auth jobs_running load1 disk_free_bytes "
    "last_ts first_ts")

#: One job. `state` is the LATEST lifecycle state (job-queued..job-done/job-failed). `errored`
#: is the STICKY memory of a fault: once a `job-failed` has been seen it stays True even if a
#: later out-of-order line reads `job-running`, so the row colour cannot be scrubbed green by a
#: replay — the k9s "error is sticky" rule, made a property of the fold rather than of the
#: screen.
FoldedJob = collections.namedtuple(
    "FoldedJob",
    "job_id state assignee artifact ref requester duration_s errored last_ts first_ts")

#: One fabric session. `state` is the latest; `errored` is sticky on `session-refused` (a
#: session that never started is a fault worth attention). `kind` is the session's declared
#: kind (e.g. `pinned`) when a payload has carried it.
FoldedSession = collections.namedtuple(
    "FoldedSession", "runner name kind state errored labels last_ts first_ts")

#: One peer identity. `admitted` is whether this fingerprint has a line in `admitted-peers`.
#: `name` prefers the admitted name, then the inventory name, then the runner name seen on the
#: bus. `last_ts` is the freshest bus evidence for the fingerprint, `0` if it is known only
#: from a file.
FoldedPeer = collections.namedtuple("FoldedPeer", "fingerprint name admitted last_ts")

#: The whole folded world in one immutable value. `now` is the epoch the fold judged freshness
#: against and is carried so the renderer computes ages against the same instant the staleness
#: verdict used — a table whose "age" column disagreed with its own row colour would be a lie.
FoldState = collections.namedtuple(
    "FoldState", "runners jobs sessions peers pins observed now snoozed",
    defaults=(frozenset(),))

#: Brainstem's project lifecycle events (`stem-project`, project snooze). The newest per project
#: wins; a snoozed project's `sessions[].name` (and its id) are the names the jump list hides.
_LIFECYCLE = ("project-snoozed", "project-woken")


_RUNNER_PREFIX = "runner/"
_JOB_PREFIX = "job/"
_SESSION_PREFIX = "fsession/"


def fold(bus_text, inventory, admitted, now=None, pins=(), observed=()):
    """Fold a chunk of bus text into a `FoldState`, in ONE pass over the events.

    `bus_text` is a `read_from()` chunk (newline-delimited JSON, malformed lines tolerated).
    `inventory` is `labels.read_inventory()` shape — `{fingerprint: {"name", "labels"}}` — and
    `admitted` is `transport.read_admitted()` shape — `{fingerprint: name}`. Both are passed in
    already-read rather than read here, so the fold stays pure and a test can hand it exactly
    the fleet it wants to assert about. `now` defaults to real time; tests pass it explicitly so
    the staleness verdict is deterministic.

    The one pass builds mutable accumulators keyed by resource id, then freezes them into the
    immutable folded records. Inventory is applied AFTER the pass: it supplies authoritative
    labels for runners the bus mentioned and conjures `never-seen` rows for machines the bus
    never did. A malformed or non-fabric line (a cockpit hook's `working`/`idle`/`done`, say)
    contributes nothing and never raises — a reader that died on one bad byte would take the
    whole fabric's visibility with it.
    """
    if now is None:
        now = _now()
    accs = new_accs()
    fold_events(accs, (ev for _raw, ev in bus.iter_events(bus_text or "")))
    return finish(accs, inventory, admitted, now=now, pins=pins, observed=observed)


# THE PASS AND THE FINISH, SPLIT (fab bus index, 2026-11-05). The pass builds six mutable
# accumulators line by line; nothing after it touches the text. So `galaxybrain.tui.busindex`
# keeps the accumulators between runs and continues the pass over appended bytes, and both it and
# `fold()` above run the SAME finish. One finish, so the incremental answer and the whole-bus
# answer cannot drift.
ACC_NAMES = ("runners", "jobs", "sessions", "peer_names", "peer_ts", "lifecycle")


def new_accs():
    """The six empty accumulators the pass fills, keyed by ACC_NAMES."""
    return {name: {} for name in ACC_NAMES}


def fold_events(accs, events):
    """Continue the one pass over `events` (dicts, or None for a malformed line) into `accs`."""
    runners, jobs, sessions = accs["runners"], accs["jobs"], accs["sessions"]
    peer_names, peer_ts, lifecycle = accs["peer_names"], accs["peer_ts"], accs["lifecycle"]
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if ev.get("state") in _LIFECYCLE:
            _fold_lifecycle(lifecycle, ev)
            continue
        session = ev.get("session") or ""
        if session.startswith(_RUNNER_PREFIX):
            _fold_runner(runners, peer_names, peer_ts, session, ev)
        elif session.startswith(_JOB_PREFIX):
            _fold_job(jobs, session, ev)
        elif session.startswith(_SESSION_PREFIX):
            _fold_session(sessions, session, ev)
    return accs


def finish(accs, inventory, admitted, now=None, pins=(), observed=()):
    """The post-pass `fold()` has always run, on a COPY of `accs`: the inventory, fingerprint
    coalescing and the freezes mutate what they are given, and an index that keeps its
    accumulators across runs must not see them changed by one."""
    if now is None:
        now = _now()
    accs = copy.deepcopy(accs)
    runners, jobs, sessions = accs["runners"], accs["jobs"], accs["sessions"]
    peer_names, peer_ts, lifecycle = accs["peer_names"], accs["peer_ts"], accs["lifecycle"]

    inv_by_name = _inventory_by_name(inventory)
    _apply_inventory(runners, inv_by_name)
    runners = _coalesce_by_fingerprint(runners, inventory)

    folded_runners = collections.OrderedDict()
    for name in sorted(runners):
        folded_runners[name] = _freeze_runner(runners[name], now)

    folded_jobs = collections.OrderedDict()
    for job_id in sorted(jobs):
        folded_jobs[job_id] = _freeze_job(jobs[job_id])

    folded_sessions = collections.OrderedDict()
    for sid in sorted(sessions):
        folded_sessions[sid] = _freeze_session(sessions[sid])

    folded_peers = _fold_peers(inventory, admitted, peer_names, peer_ts)

    # `pins` is the operator's own attention list (tui/pins.py) and `observed` is the agent
    # sessions actually running (tui/observe.py). NEITHER is a bus fact: a pin is a note to self,
    # and an observed session is poll STATE that would grow an append-only bus forever if it were
    # an event. Both ride on the state so every row builder sees them without a second read, and
    # so the `--once` table and the live screen render from one snapshot.
    snoozed = frozenset(name for _ts, st, names in lifecycle.values() if st == "project-snoozed"
                        for name in names)
    return FoldState(folded_runners, folded_jobs, folded_sessions, folded_peers,
                     frozenset(pins or ()), tuple(observed or ()), now, snoozed)


def _fold_lifecycle(lifecycle, ev):
    """Newest-wins per project id. Only the id, the direction and the member session names are
    kept; nothing else in the payload reaches the fold."""
    proj = ev.get("project")
    pid = proj.get("id") if isinstance(proj, dict) else None
    try:
        ts = float(ev.get("ts"))
    except (TypeError, ValueError):
        return
    if not isinstance(pid, str) or not pid:
        return
    prev = lifecycle.get(pid)
    if prev is not None and ts < prev[0]:
        return
    names = {pid}
    for s in (proj.get("sessions") or ()):
        if isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"]:
            names.add(s["name"])
    lifecycle[pid] = (ts, ev["state"], frozenset(names))


# ----- runners --------------------------------------------------------------


def _runner_acc(runners, name):
    """The mutable accumulator for one runner, created on first sight.

    `health_ts`/`online_ts`/`offline_ts` are kept SEPARATE rather than collapsed into one
    "last state", because the up-if-speaking rule needs to know that a `runner-health` arriving
    *after* a `runner-offline` means the machine is up again — a single last-write-wins state
    field could not express "it said goodbye, then kept talking". `-1` means the runner has
    never emitted that kind of line.
    """
    acc = runners.get(name)
    if acc is None:
        acc = {
            "name": name,
            "fingerprint": "",
            "bind": "",
            "labels": {},
            "agent_auth": "",
            "jobs_running": 0,
            "load1": None,
            "disk_free": None,
            "health_ts": -1,
            "online_ts": -1,
            "offline_ts": -1,
            "last_ts": 0,
            "first_ts": None,
            "never_seen": False,
        }
        runners[name] = acc
    return acc


def _fold_runner(runners, peer_names, peer_ts, session, ev):
    """One `runner/<name>` line folded into its accumulator."""
    name = session[len(_RUNNER_PREFIX):]
    if not name:
        return
    acc = _runner_acc(runners, name)
    ts = _int(ev.get("ts"))
    fab = ev.get("fab") if isinstance(ev.get("fab"), dict) else {}

    acc["last_ts"] = max(acc["last_ts"], ts)
    acc["first_ts"] = ts if acc["first_ts"] is None else min(acc["first_ts"], ts)

    fingerprint = fab.get("fingerprint")
    if fingerprint:
        acc["fingerprint"] = fingerprint
        # A runner's own line is the freshest naming of its fingerprint; peers fold from this.
        peer_names.setdefault(fingerprint, name)
        peer_ts[fingerprint] = max(peer_ts.get(fingerprint, 0), ts)

    state = ev.get("state")
    if state == "runner-health":
        if ts >= acc["health_ts"]:
            acc["health_ts"] = ts
            auth = fab.get("agent_auth")
            acc["agent_auth"] = auth.get("state", "") if isinstance(auth, dict) else ""
            if fab.get("jobs_running") is not None:
                acc["jobs_running"] = _int(fab.get("jobs_running"))
            # Operational metrics carried on the heartbeat (the density k9s shows as CPU/MEM):
            # kept as the LATEST health reading so the table breathes with the fleet.
            if fab.get("load1") is not None:
                acc["load1"] = _float(fab.get("load1"))
            if fab.get("disk_free_bytes") is not None:
                acc["disk_free"] = _int(fab.get("disk_free_bytes"))
    elif state == "runner-online":
        if ts >= acc["online_ts"]:
            acc["online_ts"] = ts
            if fab.get("bind"):
                acc["bind"] = fab.get("bind")
            labels = fab.get("labels")
            if isinstance(labels, dict) and labels:
                acc["labels"] = dict(labels)
    elif state == "runner-offline":
        acc["offline_ts"] = max(acc["offline_ts"], ts)


def _runner_status(acc, now):
    """`up` / `stale` / `offline` from the accumulator, given `now`.

    `never-seen` is decided elsewhere (it is an inventory fact, not a bus fact) and short-cuts
    this. The order matters: **offline is checked before staleness**, because a runner that
    cleanly said goodbye is `offline` (inert) forever after, not `stale` (attention) — the
    difference between "it's gone" and "did the watch stall?". `offline` only wins when it is
    the runner's *last* word: a `runner-health` after a `runner-offline` means up again.
    """
    speak_ts = max(acc["online_ts"], acc["health_ts"])
    if acc["offline_ts"] >= 0 and acc["offline_ts"] >= speak_ts:
        return "offline"
    if now - acc["last_ts"] <= STALE_AFTER_S:
        return "up"
    return "stale"


def _freeze_runner(acc, now):
    status = "never-seen" if acc["never_seen"] else _runner_status(acc, now)
    return FoldedRunner(
        name=acc["name"],
        fingerprint=acc["fingerprint"],
        status=status,
        bind=acc["bind"],
        labels=dict(acc["labels"]),
        agent_auth=acc["agent_auth"],
        jobs_running=acc["jobs_running"],
        load1=acc["load1"],
        disk_free_bytes=acc["disk_free"],
        last_ts=acc["last_ts"],
        first_ts=acc["first_ts"] or 0,
    )


def _canonical_name(inventory, fingerprint, accs):
    """The one name to show for a fingerprint: the inventory's, else the freshest bus name.

    The inventory wins because D-20 makes it the human-verified record of what a machine is
    called — and a rename is a deliberate act recorded there, not something to be inferred from
    whichever alias happened to speak last. It is only when the fingerprint is absent from the
    inventory (a machine seen on the bus but never admitted) that the bus decides, and then the
    freshest naming wins, with the name itself breaking ties so the table never reorders between
    two frames folded a second apart.
    """
    rec = inventory.get(fingerprint) if isinstance(inventory, dict) else None
    if isinstance(rec, dict) and rec.get("name"):
        return rec["name"]
    return max(accs, key=lambda a: (a["last_ts"], a["name"]))["name"]


def _coalesce_by_fingerprint(runners, inventory):
    """Collapse accumulators that share a fingerprint into ONE runner, keyed by identity.

    WHY, and what it fixes. The bus is append-only, so every name a host has ever answered to
    is still in it forever. After the runner-naming fix on main (28491b8) pinned one canonical
    name per host, the operator's real bus held `runner-online`/`runner-health` events under the Mac's
    former names as well as its current one — `My-MacBook`, `Mac` and `laptop`, one physical
    machine, one fingerprint, THREE rows in `fab runners`, two of them tombstones reporting
    `offline` for hardware that is up. The Windows box showed the same doubling under
    `a-win-host` and `host-e`. Six rows for three machines.

    Keying by name was always the bug: a name is a label a host wears, and labels change by
    design. The fingerprint is the host. So accumulators are grouped by fingerprint where one is
    known, and merged field by field, each field taken from whichever alias has the freshest
    EVIDENCE FOR THAT FIELD — health metrics from the latest heartbeat, bind and labels from the
    latest `runner-online` — rather than from whichever alias happens to sort first.

    That per-field merge is what makes the status come out right. `_runner_status` decides
    `up`/`stale`/`offline` by comparing the last goodbye against the last word of any kind, so
    a merged host whose OLD name went offline an hour ago and whose CURRENT name sent a
    heartbeat a minute ago reads `up` — which is the truth, and the opposite of what either row
    said alone.

    A runner with no fingerprint is left strictly alone, keyed by its own name. Fingerprints
    ride only on `runner-online` (never on `runner-health` — measured: 521 health events on
    the operator's bus, not one with a fingerprint), so a machine heard only through heartbeats has no
    identity to merge on, and inventing one from a shared bind address would collapse two real
    machines behind one NAT. Not merging is the safe failure: a duplicate row is visible and
    self-correcting, a wrongly-merged pair is neither.
    """
    groups = collections.OrderedDict()
    for name in sorted(runners):
        acc = runners[name]
        # No fingerprint -> identity is the name, and the group has exactly one member.
        key = acc["fingerprint"] or ("\0name\0" + name)
        groups.setdefault(key, []).append(acc)

    out = {}
    for key, accs in groups.items():
        if len(accs) == 1:
            merged = accs[0]
        else:
            merged = _merge_runner_accs(accs)
            merged["name"] = _canonical_name(inventory, accs[0]["fingerprint"], accs)
        out[merged["name"]] = merged
    return out


def _merge_runner_accs(accs):
    """One accumulator from several aliases of the same host, merged per field by freshness.

    Each group of fields is taken WHOLE from the alias with the freshest evidence for it, never
    mixed across aliases: a `load1` from one heartbeat beside a `jobs_running` from another
    would be a reading no machine ever reported. Timestamps take the extreme that preserves
    meaning — the newest last word, the newest goodbye, the oldest first sighting — and
    `never_seen` survives only if EVERY alias was never seen, since one real sighting under any
    name means the machine exists.
    """
    freshest_health = max(accs, key=lambda a: a["health_ts"])
    freshest_online = max(accs, key=lambda a: a["online_ts"])
    merged = dict(freshest_health)

    # Health-borne fields: the latest heartbeat, as one coherent reading.
    for field in ("agent_auth", "jobs_running", "load1", "disk_free"):
        merged[field] = freshest_health[field]
    # Online-borne fields: the latest `runner-online`, likewise as one reading.
    for field in ("bind", "labels"):
        merged[field] = freshest_online[field]
    merged["labels"] = dict(merged["labels"] or {})

    merged["health_ts"] = max(a["health_ts"] for a in accs)
    merged["online_ts"] = max(a["online_ts"] for a in accs)
    merged["offline_ts"] = max(a["offline_ts"] for a in accs)
    merged["last_ts"] = max(a["last_ts"] for a in accs)
    firsts = [a["first_ts"] for a in accs if a["first_ts"] is not None]
    merged["first_ts"] = min(firsts) if firsts else None
    merged["never_seen"] = all(a["never_seen"] for a in accs)
    merged["fingerprint"] = accs[0]["fingerprint"]
    return merged


def _inventory_by_name(inventory):
    """`{name: (fingerprint, labels)}` — the inventory re-keyed for name-matching.

    Runners are matched to the inventory by NAME (the bus subject `runner/<name>`), not by
    fingerprint, because a runner heard only via `runner-health` carries no fingerprint on the
    bus yet must still pick up its verified labels. The inventory is authoritative on labels
    (labels.py), so this is where a self-reported label gets overridden by the human-verified
    one.
    """
    by_name = {}
    if not isinstance(inventory, dict):
        return by_name
    for fingerprint, rec in inventory.items():
        if not isinstance(rec, dict):
            continue
        name = rec.get("name")
        if not name:
            continue
        by_name[name] = (fingerprint, rec.get("labels") or {})
    return by_name


def _apply_inventory(runners, inv_by_name):
    """Attach authoritative labels to seen runners and add `never-seen` rows for unseen ones.

    A machine in the inventory the bus never mentioned becomes a runner accumulator flagged
    `never_seen`, so it renders as a real (grey/inert) row instead of vanishing — the handoff's
    "omitting it looks complete and is not". Its fingerprint comes from the inventory key, which
    is the only place it is known for a machine that has never spoken.
    """
    for name, (fingerprint, labels) in inv_by_name.items():
        acc = runners.get(name)
        if acc is None:
            acc = _runner_acc(runners, name)
            acc["never_seen"] = True
            acc["fingerprint"] = fingerprint
        else:
            if not acc["fingerprint"]:
                acc["fingerprint"] = fingerprint
        # Inventory labels win over any self-report (labels.py's whole point).
        acc["labels"] = dict(labels)


# ----- jobs -----------------------------------------------------------------


def _fold_job(jobs, session, ev):
    """One `job/<id>` line folded into its accumulator.

    The latest state wins by ts (tie broken by document order, which for a single machine's
    append-only bus is causal order). `errored` is set — and never unset — by `job-failed`, so
    the sticky-error rule is enforced here and a later `job-running` cannot scrub it.
    """
    job_id = session[len(_JOB_PREFIX):]
    if not job_id:
        return
    if ev.get("state") in events_mod.TERMINAL_JOB_STATES and not events_mod.is_terminal_job_event(ev):
        return                     # a runner's forgery notice: not this job's state, and its assignee is the forger's
    ts = _int(ev.get("ts"))
    job = ev.get("job") if isinstance(ev.get("job"), dict) else {}
    acc = jobs.get(job_id)
    if acc is None:
        acc = {
            "job_id": job_id,
            "state": "",
            "state_ts": -1,
            "assignee": "",
            "artifact": "",
            "ref": "",
            "requester": "",
            "duration_s": None,
            "errored": False,
            "last_ts": 0,
            "first_ts": None,
        }
        jobs[job_id] = acc

    acc["last_ts"] = max(acc["last_ts"], ts)
    acc["first_ts"] = ts if acc["first_ts"] is None else min(acc["first_ts"], ts)
    if ts >= acc["state_ts"]:
        acc["state_ts"] = ts
        acc["state"] = ev.get("state") or acc["state"]
    if job.get("artifact"):
        acc["artifact"] = job.get("artifact")
    assignee = job.get("assignee")
    if isinstance(assignee, dict) and assignee.get("name"):
        acc["assignee"] = assignee.get("name")
    # Spec facts (the density k9s shows as NODE/QOS): the commit ref this job runs, and who
    # requested it. Carried on the job-request and echoed on running lines; kept whenever seen.
    if job.get("ref"):
        acc["ref"] = job.get("ref")
    if job.get("requester"):
        acc["requester"] = job.get("requester")
    if job.get("duration_s") is not None:
        acc["duration_s"] = _int(job.get("duration_s"))
    if ev.get("state") == "job-failed":
        acc["errored"] = True


def _freeze_job(acc):
    return FoldedJob(
        job_id=acc["job_id"],
        state=acc["state"],
        assignee=acc["assignee"],
        artifact=acc["artifact"],
        ref=acc["ref"],
        requester=acc["requester"],
        duration_s=acc["duration_s"],
        errored=acc["errored"],
        last_ts=acc["last_ts"],
        first_ts=acc["first_ts"] or 0,
    )


# ----- sessions -------------------------------------------------------------


def _fold_session(sessions, session, ev):
    """One `fsession/<runner>/<name>` line folded into its accumulator.

    The id is the full `<runner>/<name>` pair so two runners can each host a session of the
    same name without colliding. `errored` is sticky on `session-refused`: a session that was
    asked for and never started is a fault worth a red row even though its latest state reads
    like a benign terminal.
    """
    rest = session[len(_SESSION_PREFIX):]
    if "/" not in rest:
        return
    if ev.get("state") == "session-refused" and not events_mod.is_final_session_refusal(ev):
        return                     # retryable (seen-set-full) or a forgery notice: the request is still pending
    runner, name = rest.split("/", 1)
    if not runner or not name:
        return
    sid = "%s/%s" % (runner, name)
    ts = _int(ev.get("ts"))
    sess = ev.get("sess") if isinstance(ev.get("sess"), dict) else {}
    acc = sessions.get(sid)
    if acc is None:
        acc = {
            "runner": runner,
            "name": name,
            "kind": "",
            "state": "",
            "state_ts": -1,
            "errored": False,
            "labels": {},
            "last_ts": 0,
            "first_ts": None,
        }
        sessions[sid] = acc

    acc["last_ts"] = max(acc["last_ts"], ts)
    acc["first_ts"] = ts if acc["first_ts"] is None else min(acc["first_ts"], ts)
    if sess.get("kind"):
        acc["kind"] = sess.get("kind")
    # Session labels are METADATA recorded on the session (`request_session(labels=...)`), not
    # runner capability labels and not placement selectors — placement matches selectors against
    # the D-20 runner inventory and never against these. They ride on `session-started` only, so
    # the last non-empty set wins rather than the last event's (an `ended` line carries none and
    # must not erase what the session was).
    labels = sess.get("labels")
    if isinstance(labels, dict) and labels:
        acc["labels"] = dict(labels)
    if ts >= acc["state_ts"]:
        acc["state_ts"] = ts
        acc["state"] = ev.get("state") or acc["state"]
    if ev.get("state") == "session-refused":
        acc["errored"] = True


def _freeze_session(acc):
    return FoldedSession(
        runner=acc["runner"],
        name=acc["name"],
        kind=acc["kind"],
        state=acc["state"],
        errored=acc["errored"],
        labels=dict(acc["labels"]),
        last_ts=acc["last_ts"],
        first_ts=acc["first_ts"] or 0,
    )


# ----- peers ----------------------------------------------------------------


def _fold_peers(inventory, admitted, peer_names, peer_ts):
    """Peers folded from every fingerprint we know, by any route.

    A peer is an identity, so the id is the fingerprint. Three sources are merged: fingerprints
    seen speaking on the bus (from runner `fab` payloads), the inventory, and `admitted-peers`.
    `admitted` is the single truth for the admitted flag — a fingerprint with a line in that
    file is admitted, everything else is not, and a machine can be seen on the bus yet not
    admitted (or admitted yet never seen). The name prefers the admitted name, then inventory,
    then the runner name observed on the bus, because the admitted file is the one the operator curates
    by hand.
    """
    admitted = admitted if isinstance(admitted, dict) else {}
    inventory = inventory if isinstance(inventory, dict) else {}

    fingerprints = set()
    fingerprints.update(peer_names.keys())
    fingerprints.update(inventory.keys())
    fingerprints.update(admitted.keys())

    inv_names = {}
    for fp, rec in inventory.items():
        if isinstance(rec, dict) and rec.get("name"):
            inv_names[fp] = rec.get("name")

    peers = collections.OrderedDict()
    for fp in sorted(fingerprints):
        name = admitted.get(fp) or inv_names.get(fp) or peer_names.get(fp, "")
        peers[fp] = FoldedPeer(
            fingerprint=fp,
            name=name,
            admitted=fp in admitted,
            last_ts=peer_ts.get(fp, 0),
        )
    return peers


# ----- helpers --------------------------------------------------------------


def _int(value):
    """A best-effort int, `0` on anything that will not convert. Bus fields are human/JSON-fed
    and a stray string must not take down a fold."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _float(value):
    """A best-effort float, `None` on anything that will not convert. Unlike `_int` the default
    is `None` (not `0.0`) because a metric like `load1` genuinely absent must render as `-`, not
    as a fabricated zero load."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _now():
    """The current epoch. Split out so a test can monkeypatch it if it ever wants to, and so
    the default lives in exactly one place."""
    import time
    return int(time.time())
