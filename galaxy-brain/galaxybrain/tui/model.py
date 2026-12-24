"""The generic resource registry — table schema + row builder per fabric resource.

k9s is resource-centric: pick a resource, get a table of rows, each row a stable id, a status
colour, and a set of cells. This module is that registry for the fabric, and it is deliberately
*generic*: it knows about `runners`, `sessions`, `jobs`, `peers`, `projects` and `lanes` — the fabric's
own vocabulary — and nothing about directors or managers, which are one cockpit's words for
things that merely *run on* the fabric.

`projects` JOINED THAT LIST, and the move is worth recording because this docstring used to
name projects as a cockpit word alongside directors and managers. That was accurate when
`docs/notes/ARCHITECTURE-RATIFIED.md` was written ("the fabric knows nothing about projects"). The operator has
since ruled `.fabric.yml` and `gb up` in, which put `projectfile` and `fabup` in the fabric's
own core and made `project=<name>` a label the fabric itself writes onto sessions. A project is
therefore now a fabric fact, folded from the bus like any other — while *directors* and
*managers* remain firmly cockpit vocabulary and still have no place here.

WHY THE ROW BUILDING LIVES HERE AND NOT IN THE SCREEN. The `--once`/`--json` CLI (wave 1) and
the live curses screen (wave 2) render from the SAME `build` functions, over the SAME
`FoldState`. That is the handoff's hardest-won lesson: `fab jobs --once` and the watched table
must be *one computation*, or a piped table and a glanced-at table drift and the pipe stops
being a faithful witness of the screen. So every fact a row shows is decided here, once.

THE TWO SHARED TYPES ARE FROZEN (wave 2's screen imports them and must not have to change):

  * `Row(id, status, fresh_ts, cells)` — `id` is stable and unique per resource (selection is
    restored by id, never by row index, so a row inserting above the cursor cannot move it);
    `status` is one of `ok`/`warn`/`error`/`inert` and drives the k9s row colour (warm =
    attention, cool = fine, grey = inert); **error is sticky** — a healthy update never clears
    a known fault, which is enforced upstream in the fold (`FoldedJob.errored`) and honoured
    here; `fresh_ts` is the epoch of the last evidence (0 if none) for the freshness readout,
    because a stalled watch and a legitimately-quiet fleet look identical without it; `cells`
    is `{column: str}`.
  * `Resource(name, aliases, columns, build)` — `columns` is the ordered list of column names
    (widths are recomputed from the data by the renderer, not fixed here), and `build` is
    `(FoldState) -> list[Row]`.

NO EMOJI, NO WIDTH-2 GLYPHS in any cell (handoff §11.4): a double-width glyph breaks the column
arithmetic the whole table rests on. Status is carried by colour and by the plain-text state
word, never by a `●` or a `⭑`.
"""
from __future__ import annotations

import collections
import time

from .. import bus, laneinventory, lanes as lanes_mod, projects as projects_mod
from .. import labels as labels_mod
from ..fabup import PROJECT_LABEL


#: One table row. See the module docstring for the contract on each field. Frozen — wave 2
#: depends on this exact shape.
Row = collections.namedtuple("Row", "id status fresh_ts cells")

#: One resource: its canonical name, its aliases (k9s-style short codes), its ordered columns,
#: and the pure function that folds a `FoldState` into rows. Frozen alongside `Row`.
Resource = collections.namedtuple("Resource", "name aliases columns build")


class LaneRow(Row):
    """A `Row` that also carries `record`, the whole `laneinventory.build` row, which
    `--json` publishes beside the cells."""

    def __new__(cls, id, status, fresh_ts, cells, record):
        self = Row.__new__(cls, id, status, fresh_ts, cells)
        self.record = record
        return self


# ----- status mapping -------------------------------------------------------
#
# The fold establishes facts; these functions map facts to one of four k9s colours. The whole
# palette is warm=attention / cool=fine / grey=inert, capped well under eight colours. "Error
# is sticky" is honoured by consulting the fold's `errored` flag BEFORE the latest state, so a
# resource that once failed stays red even if its newest line looks healthy.


def _runner_status(fr):
    """Runner colour. `up` is fine; `stale` wants attention; `offline` and `never-seen` are
    inert — one said goodbye, the other never said hello, and neither is a fault to alarm on."""
    return {
        "up": "ok",
        "stale": "warn",
        "offline": "inert",
        "never-seen": "inert",
    }.get(fr.status, "inert")


def _job_status(fj):
    """Job colour, error first so a failed job cannot be scrubbed green by a later replay.

    A running or claimed job is fine (work in progress); a queued or unassigned job wants
    attention (it is waiting on placement); a refused job is attention (it could not be placed);
    a done job is fine; a cancelled job is inert. `errored` (sticky, set by `job-failed`) and a
    latest `job-failed` both mean error.
    """
    if fj.errored or fj.state == "job-failed":
        return "error"
    if fj.state in ("job-done", "job-running", "job-claimed"):
        return "ok"
    if fj.state in ("job-queued", "job-unassigned", "job-refused"):
        return "warn"
    if fj.state in ("job-cancelled", "job-cancel-requested"):
        return "inert"
    return "inert"


def _session_status(fs):
    """Session colour. A refused session is an error (asked for, never started); a requested
    session is attention (waiting on placement); a live session is fine; an ended session is
    inert. `errored` is sticky on refusal."""
    if fs.errored or fs.state == "session-refused":
        return "error"
    if fs.state == "session-requested":
        return "warn"
    if fs.state in ("session-started", "session-attached", "session-detached"):
        return "ok"
    if fs.state in ("session-ended", "session-unassigned"):
        return "inert"
    return "inert"


def _peer_status(fp):
    """Peer colour. An admitted peer is fine; a known-but-unadmitted fingerprint wants
    attention, because a machine speaking on the bus that the operator has not admitted is exactly the
    thing to notice."""
    return "ok" if fp.admitted else "warn"


def _pin_mark(state, resource_name, row_id):
    """The PIN cell: `*` when the operator has pinned this row, `-` otherwise.

    A pin is a note to self kept in a TUI-owned file (`tui/pins.py`), never a bus fact — it
    marks a row worth coming back to and changes nothing about the thing it marks. Deliberately
    NOT the same idea as a session's `kind=pinned`, which is the fabric's word for a long-lived
    session; a `kind=job` session can be pinned and a `kind=pinned` session usually is not.

    One character, ASCII, in its own column: no emoji and no width-2 glyph, because a
    double-width mark would break the column arithmetic the whole table rests on.
    """
    pins = getattr(state, "pins", None) or frozenset()
    return "*" if ("%s/%s" % (resource_name, row_id)) in pins else "-"


# ----- row builders ---------------------------------------------------------


def _build_runners(state):
    rows = []
    for fr in state.runners.values():
        # `os` is promoted to its own column (a first-class fact, like k9s's NODE), and the
        # LABELS column then carries only the *remaining* capability labels — so a colour on a
        # row has a named referent (the STATUS column) and no fact is shown twice.
        labels = dict(fr.labels)
        os_val = labels.pop("os", "") or "-"
        cells = {
            "PIN": _pin_mark(state, "runners", fr.name),
            "NAME": fr.name,
            "STATUS": fr.status,
            "OS": os_val,
            "LOAD": _load1(fr.load1),
            "DISK": _humanize_bytes(fr.disk_free_bytes),
            "JOBS": str(fr.jobs_running),
            "LABELS": labels_mod.format_labels(labels) or "-",
            "BIND": fr.bind or "-",
            "AUTH": fr.agent_auth or "-",
            "AGE": _age(state.now, fr.last_ts),
            "DETAIL": _runner_detail(fr, state.now),
        }
        rows.append(Row(fr.name, _runner_status(fr), fr.last_ts, cells))
    return rows


def _runner_detail(fr, now):
    """A one-line human summary of the runner, the table's rightmost (space-filling) column so
    the grid reaches the right edge with real information rather than dead space. Says what the
    STATUS colour means in words — healthy and busy, stale and for how long, cleanly offline, or
    in the inventory but never heard from."""
    if fr.status == "up":
        n = fr.jobs_running
        return "online and healthy, %d job%s running" % (n, "" if n == 1 else "s")
    if fr.status == "stale":
        return "no health beat for %s - the watch may be stalled" % _age(now, fr.last_ts)
    if fr.status == "offline":
        return "offline - the runner said goodbye cleanly"
    if fr.status == "never-seen":
        return "in the inventory, but never heard from on the bus"
    return "-"


def _build_agents(state):
    """THE LANDING VIEW: every agent conversation running anywhere, ready to be jumped into.

    The operator's reframe, 2026-08-18: "What I want when I go into fab is to see all the agent sessions
    going on, with their project associations and a label, and just hit ENTER and have a wrapped
    Claude Code session open. The control plane for the infrastructure — nodes and stuff — should
    be accessible too, but that's NOT the first thing I want to see."

    So this is what `fab` opens on, and runners/jobs/peers moved behind one keystroke. The table
    answers their four questions in their order: what conversation is this, whose project, which
    agent, which machine, what state.

    TWO SOURCES, ONE TABLE. Managed `fsession`s come off the bus fold; everything else comes from
    the observed inventory (`tui/observe.py`) — the sessions the operator started by hand, which the
    fabric has never heard of and which are most of what they actually work in. A landing view
    built from managed sessions alone would show three placeholder rows and none of their real
    work, which is precisely the complaint. Union, de-duplicated by id, and the MANAGED record
    wins where both describe the same session: it carries the `project=` label, which is a fact,
    against the observed row's inference from a working directory.
    """
    # OBSERVATION OUTRANKS THE BUS ON LIVENESS, and the bus outranks observation on identity.
    # A running process is the ground truth for "is this alive": the bus record for cc-pilot read
    # `envelope-refused` while the session was demonstrably running on the fabric's tmux server,
    # and trusting the record would have hidden a live conversation behind a stale verdict. The
    # bus is still authoritative for the `project=` label, which is a fact somebody declared
    # rather than a directory this thing happens to be sitting in.
    # DE-DUP BY `fsession`, not by id. The two sources id things differently on purpose — the
    # fabric keys a managed session by its subject (`laptop/cc-pilot`) and the observer keys a
    # tmux session by server and tmux id (`laptop:fabric:$0`) so the row survives a rename. They
    # will never collide by accident, so an observed row that IS a managed session says so in
    # `fsession` and that is what joins them.
    observed = {}
    for obs in (getattr(state, "observed", None) or ()):
        key = obs.fsession[len("fsession/"):] if obs.fsession.startswith("fsession/") \
            else (obs.fsession or obs.id)
        observed[key] = obs

    managed = {}
    for sid, fs in state.sessions.items():
        managed[sid] = fs

    rows = []
    for sid in sorted(set(observed) | set(managed)):
        obs = observed.get(sid)
        fs = managed.get(sid)
        if obs is None and _short_state(fs.state, "session-") in _DEAD_SESSION_STATES:
            continue      # the bus says it is over and nothing is running: not a place to jump
        label = (fs.labels or {}) if fs is not None else {}
        project = label.get(PROJECT_LABEL, "") or (obs.project if obs else "")
        rows.append(Row(sid,
                        _agent_status(obs) if obs is not None else _session_status(fs),
                        fs.last_ts if fs is not None else state.now,
                        {
                            "PIN": _pin_mark(state, "agents", sid),
                            "SESSION": (obs.label or obs.name) if obs is not None else fs.name,
                            "PROJECT": project or "-",
                            "AGENT": (obs.agent if obs is not None
                                      else label.get("agent", "")) or "-",
                            "NODE": obs.node if obs is not None else fs.runner,
                            "STATE": obs.state if obs is not None
                                     else _short_state(fs.state, "session-"),
                            "AGE": _age(state.now, fs.last_ts) if fs is not None else "-",
                        }))

    # ORDER BY WHAT THE OPERATOR CAME TO SEE. Sorting on STATE alone floated the wrong rows to the top:
    # `pilot-probe` on a remote node, with no agent and no project, is `started` and so outranked
    # every live Claude conversation on this machine. The conversations are the point of the view,
    # so an actual agent is the primary key: attached agents, then running agents, then everything
    # else. Within a band, project then session name — stable, and it groups a project's
    # conversations together.
    def _rank(row):
        agent = row.cells.get("AGENT", "")
        state = row.cells.get("STATE", "")
        is_agent = agent in _REAL_AGENTS
        if is_agent and state == "attached":
            band = 0
        elif is_agent:
            band = 1
        elif state == "attached":
            band = 2
        else:
            band = 3
        # A row with no project sorts AFTER the named ones in its band rather than before: "-"
        # would otherwise win every comparison and pull the least-identified rows to the top.
        project = row.cells.get("PROJECT", "")
        return (band, project == "-", project, row.cells.get("SESSION", ""))

    rows.sort(key=_rank)
    return rows


#: Agents that make a row a conversation rather than a terminal. A `shell` or `unknown` session is
#: still shown — it may be where someone is about to start work — but it does not outrank a live
#: agent for the top of the list.
_REAL_AGENTS = frozenset(("claude", "codex"))


#: Session states that mean "there is nothing here to jump into". A row in one of these is kept
#: out of the landing view unless something is observably still running under it — the landing
#: view is a list of places to GO, and `fab sessions` remains the full history for anyone who
#: wants the corpses.
_DEAD_SESSION_STATES = frozenset((
    "ended", "refused", "unassigned", "envelope-refused",
))


def _agent_status(obs):
    """Colour for an observed session. A live agent is fine; a session whose agent has gone and
    left only a shell is inert, not an error — nobody failed, the conversation just ended."""
    if obs.state == "dead":
        return "warn"
    if obs.agent in ("claude", "codex"):
        return "ok"
    return "inert"


def _build_sessions(state):
    rows = []
    for sid, fs in state.sessions.items():
        cells = {
            "PIN": _pin_mark(state, "sessions", sid),
            "NAME": fs.name,
            "RUNNER": fs.runner,
            "PROJECT": (fs.labels or {}).get(PROJECT_LABEL, "") or "-",
            "KIND": fs.kind or "-",
            "STATE": _short_state(fs.state, "session-"),
            "AGE": _age(state.now, fs.last_ts),
        }
        rows.append(Row(sid, _session_status(fs), fs.last_ts, cells))
    return rows


#: How long one read of the project registry and its lifecycle fold is reused.
_REGISTRY_TTL_S = 5.0

#: (projects dir, bus path) -> (monotonic time read, snapshot).
_REGISTRY_CACHE = {}


def _registry():
    """`{id: {"STATE", "LANES", "REMOTE"}}` cells for the registered projects.

    {} when the registry or the bus cannot be read, so the table falls back to its label-only
    rows rather than raising. The bus is not read when nothing is registered.
    """
    try:
        key = (projects_mod.projects_dir(), bus.bus_path())
        now = time.monotonic()
        hit = _REGISTRY_CACHE.get(key)
        if hit is not None and now - hit[0] < _REGISTRY_TTL_S:
            return hit[1]
    except Exception:
        return {}
    try:
        records = projects_mod.list_all()
        states = projects_mod.read_states(key[1]) if records else {}
        snapshot = {}
        for record in records:
            pid = record["id"]
            found = projects_mod.get(pid)
            pf = found[1] if found else None
            snapshot[pid] = {
                "STATE": states.get(pid, {}).get("state", projects_mod.DEFAULT_STATE_NAME),
                # A pinned copy with problems (edited on disk) declares nothing.
                "LANES": str(len(pf.lanes()) if pf is not None and pf.ok else 0),
                "REMOTE": str(record.get("remote") or "-"),
            }
    except Exception:
        snapshot = {}
    _REGISTRY_CACHE[key] = (now, snapshot)
    return snapshot


def _build_projects(state):
    """One row per project that is registered, or that the bus has seen a session labelled for.

    WHAT A PROJECT IS HERE, and what it deliberately is not. `gb up` tags every session it
    requests with `project=<name>` (`fabup.PROJECT_LABEL`), so a project's live footprint is
    exactly the set of sessions carrying that label — read straight off the same bus fold every
    other table uses. Registration, lifecycle STATE, declared LANES and REMOTE come from the
    registry (`projects.py`) on this machine, cached briefly; there is no network. A project
    only known from a label reads STATE `-` and REGISTERED `no`.

    JOBS ARE ABSENT ON PURPOSE. A job cannot carry a project identity on the bus: the requester
    wall (CONTRACT §4.1, requester==conductor) means there is nothing to key on, by design. So
    this view is session-oriented, and jobs posted by `gb up` live in the general jobs table
    like any other. A column that guessed at job ownership would be worse than no column.

    ENDED SESSIONS ARE CORPSES, NOT ABSENCES. `gb down` ends a session — `session-ended` is
    appended and tmux is killed — but the bus is append-only, so the record survives and the
    project keeps its row with its sessions shown as ended. A project view that emptied itself
    on `down` would be claiming the work never happened.
    """
    projects = {}
    for fs in state.sessions.values():
        name = (fs.labels or {}).get(PROJECT_LABEL, "")
        if not name:
            continue          # not a project session; it belongs to the sessions table only
        acc = projects.setdefault(name, {"sessions": [], "runners": []})
        acc["sessions"].append(fs)
        if fs.runner and fs.runner not in acc["runners"]:
            acc["runners"].append(fs.runner)

    registry = _registry()
    rows = []
    for name in sorted(set(projects) | set(registry)):
        acc = projects.get(name) or {"sessions": [], "runners": []}
        reg = registry.get(name)
        sessions = acc["sessions"]
        live = [s for s in sessions if _session_is_live(s)]
        errored = [s for s in sessions if s.errored]
        last_ts = max((s.last_ts for s in sessions), default=0)
        cells = {
            "PIN": _pin_mark(state, "projects", name),
            "PROJECT": name,
            "STATE": reg["STATE"] if reg else "-",
            "SESSIONS": str(len(sessions)),
            "RUNNING": str(len(live)),
            "LANES": reg["LANES"] if reg else "0",
            "RUNNERS": ",".join(sorted(acc["runners"])) or "-",
            "AGE": _age(state.now, last_ts),
            "REGISTERED": "yes" if reg else "no",
            "REMOTE": reg["REMOTE"] if reg else "-",
            "DETAIL": (_project_detail(len(sessions), len(live), len(errored), acc["runners"])
                       if sessions else "registered - no sessions"),
        }
        status = "error" if errored else ("ok" if live else "inert")
        rows.append(Row(name, status, last_ts, cells))
    return rows


def _session_is_live(fs):
    """Whether a folded session is still running. Terminal states are `ended` (a clean `fabric
    down` or a natural exit) and `refused` (it never started); anything else — `started`, or a
    session heard about before its state was recorded — counts as live, the same up-if-speaking
    generosity the runner fold applies."""
    return _short_state(fs.state, "session-") not in ("ended", "refused")


def _project_detail(total, live, errored, runners):
    """The project row's human summary — what the STATUS colour means in words."""
    if errored:
        return "%d of %d session%s refused - it never started" % (
            errored, total, "" if total == 1 else "s")
    if not live:
        return "all %d session%s ended - nothing running" % (total, "" if total == 1 else "s")
    where = runners[0] if len(runners) == 1 else "%d runners" % len(runners)
    return "%d of %d session%s running on %s" % (live, total, "" if total == 1 else "s", where)


#: (projects dir, bus path) -> (monotonic time read, inventory rows).
_LANES_CACHE = {}


def _lane_inventory(now):
    """`laneinventory.gather` over this machine's files and bus, [] when any read fails.

    Cached like the project registry: the live screen rebuilds often and the bus is large.
    """
    try:
        key = (projects_mod.projects_dir(), bus.bus_path())
        read_at = time.monotonic()
        hit = _LANES_CACHE.get(key)
        if hit is not None and read_at - hit[0] < _REGISTRY_TTL_S:
            return hit[1]
    except Exception:
        return []
    try:
        rows = laneinventory.gather(now, key[1])
    except Exception:
        rows = []
    _LANES_CACHE[key] = (read_at, rows)
    return rows


def _plain(value):
    """A bus-supplied value as a cell: printable ASCII, `-` when empty."""
    text = "" if value is None else str(value)
    return "".join(c if " " <= c <= "~" else "?" for c in text) or "-"


def _lane_status(row):
    if row["state"] == "failed":
        return "error"
    if row["drift"]:
        return "warn"
    return "ok" if row["state"] in lanes_mod.LIVE_STATES else "inert"


def _lane_ttl(now, until):
    """Time left until the lane's TTL, `expired` once passed, `-` when it has none."""
    if type(until) is not int or until <= 0:
        return "-"
    return "expired" if now >= until else _humanize(int(until - now))


def _build_lanes(state):
    """One row per lane of `laneinventory.build`: every lane the bus knows, reaped and failed
    ones included, plus a row for a copy or key no lane accounts for. A read failure is an
    empty table."""
    rows = []
    for item in _lane_inventory(state.now):
        row_id = "%s@%s" % (item["lane"], item["node"] or "?")
        since = item["since"] or 0
        cells = {
            "PIN": _pin_mark(state, "lanes", row_id),
            "LANE": _plain(item["lane"]),
            "PROJECT": _plain(item["project"]),
            "STATE": _plain(item["state"]),
            "NODE": _plain(item["node"]),
            "ROLE": _plain(item["role"]),
            "PUSH": _plain(item["push"]),
            "HOLDS": _plain(",".join(str(h.get("reason") or "?") for h in item["holds"])),
            "TTL": _lane_ttl(state.now, item["ttl_until"]),
            "DRIFT": ",".join(item["drift"]) or "-",
            "AGE": _age(state.now, since),
        }
        rows.append(LaneRow(row_id, _lane_status(item), since, cells, item))
    return rows


def _build_jobs(state):
    rows = []
    for fj in state.jobs.values():
        cells = {
            "PIN": _pin_mark(state, "jobs", fj.job_id),
            "JOB": fj.job_id,
            "ASSIGNEE": fj.assignee or "-",
            "REQUESTER": fj.requester or "-",
            "STATE": _short_state(fj.state, "job-"),
            "REF": _short_ref(fj.ref),
            "ARTIFACT": fj.artifact or "-",
            "AGE": _age(state.now, fj.last_ts),
            "DUR": _duration(fj.duration_s),
            "DETAIL": _job_detail(fj),
        }
        rows.append(Row(fj.job_id, _job_status(fj), fj.last_ts, cells))
    return rows


def _job_detail(fj):
    """A one-line human reason for the job, the table's rightmost (space-filling) column so the
    grid reaches the right edge with real information. Reads the sticky error first (so a failed
    job that later replayed still says failed), then names the lifecycle state in words a human
    scans — done with its duration, running on its assignee, queued and why it is waiting."""
    if fj.errored or fj.state == "job-failed":
        if fj.assignee and fj.duration_s is not None:
            return "failed on %s after %s - see logs" % (fj.assignee, _duration(fj.duration_s))
        return "failed on %s - see logs" % fj.assignee if fj.assignee else "failed - see logs"
    if fj.state == "job-done":
        if fj.assignee and fj.duration_s is not None:
            return "done on %s in %s" % (fj.assignee, _duration(fj.duration_s))
        return "done in %s" % _duration(fj.duration_s) if fj.duration_s is not None else "done"
    if fj.state == "job-running":
        return "running on %s" % (fj.assignee or "a runner")
    if fj.state == "job-claimed":
        return "claimed by %s, starting up" % (fj.assignee or "a runner")
    if fj.state == "job-queued":
        return "queued, awaiting a runner that matches its selector"
    if fj.state == "job-unassigned":
        return "unplaced - no admitted runner matched its selector"
    if fj.state == "job-refused":
        return "refused by %s" % fj.assignee if fj.assignee else "refused by its runner"
    if fj.state in ("job-cancelled", "job-cancel-requested"):
        return "cancelled by request"
    return _short_state(fj.state, "job-")


def _build_peers(state):
    rows = []
    for fp in state.peers.values():
        cells = {
            "PIN": _pin_mark(state, "peers", fp.fingerprint),
            "FINGERPRINT": fp.fingerprint,
            "NAME": fp.name or "-",
            "ADMITTED": "yes" if fp.admitted else "no",
        }
        rows.append(Row(fp.fingerprint, _peer_status(fp), fp.last_ts, cells))
    return rows


# ----- the registry ---------------------------------------------------------
#
# Adding a resource is one entry here plus one builder above. Columns are ordered exactly as
# PROPOSALS §2 lists them; the renderer recomputes each column's width from the data every
# frame (a fixed-width table looks dead beside one that breathes) so nothing here is a width.

RESOURCES = (
    # FIRST, therefore the landing view. `fab` opens on the conversations, not the control plane
    # — the operator's reframe: the infrastructure "should be accessible too, but that's NOT the first
    # thing I want to see". Runners/jobs/peers are one keystroke away and no further.
    Resource("agents", ("ag", "a"),
             ("PIN", "SESSION", "PROJECT", "AGENT", "NODE", "STATE", "AGE"),
             _build_agents),
    Resource("runners", ("ru",),
             ("PIN", "NAME", "STATUS", "OS", "LOAD", "DISK", "JOBS", "LABELS", "BIND", "AUTH",
              "AGE", "DETAIL"),
             _build_runners),
    Resource("sessions", ("se",),
             ("PIN", "NAME", "RUNNER", "PROJECT", "KIND", "STATE", "AGE"),
             _build_sessions),
    Resource("jobs", ("jo",),
             ("PIN", "JOB", "ASSIGNEE", "REQUESTER", "STATE", "REF", "ARTIFACT", "AGE", "DUR",
              "DETAIL"),
             _build_jobs),
    Resource("peers", ("pe",), ("PIN", "FINGERPRINT", "NAME", "ADMITTED"), _build_peers),
    # `ps` is the alias so `fab ps` — the spelling the fab-up contract names — resolves through
    # the ordinary resource machinery, which means the CLI table, `--json`, the `:` palette and
    # the live screen all get it from one registration rather than a special-cased verb.
    Resource("projects", ("ps", "pr"),
             ("PIN", "PROJECT", "STATE", "SESSIONS", "RUNNING", "LANES", "RUNNERS", "AGE",
              "REGISTERED", "REMOTE", "DETAIL"),
             _build_projects),
    Resource("lanes", ("la",),
             ("PIN", "LANE", "PROJECT", "STATE", "NODE", "ROLE", "PUSH", "HOLDS", "TTL", "DRIFT",
              "AGE"),
             _build_lanes),
)

#: name/alias -> Resource, built once. Both the canonical name and every alias resolve, so
#: `runners` and `ru` are the same lookup — the k9s convention.
_BY_KEY = {}
for _r in RESOURCES:
    _BY_KEY[_r.name] = _r
    for _a in _r.aliases:
        _BY_KEY[_a] = _r


def all_resources():
    """Every registered resource, in the canonical display order (the order they were
    registered, which is PROPOSALS §2's order)."""
    return list(RESOURCES)


def resource_by_name_or_alias(s):
    """The `Resource` for a name or an alias, or None if nothing matches.

    Case- and whitespace-tolerant because this is fed straight from a CLI argument and a
    command palette, where `Runners`, ` ru `, and `runners` are all the same intent. None
    rather than a raise, so the caller (the CLI / palette) decides how to report an unknown
    resource — a k9s tool answers a typo with a usage line, not a traceback.
    """
    if not s:
        return None
    return _BY_KEY.get(str(s).strip().lower())


# ----- cell formatting ------------------------------------------------------


def _short_state(state, prefix):
    """`job-failed` -> `failed`, `session-started` -> `started`. The lifecycle prefix is
    redundant inside a table that is already all jobs or all sessions, and dropping it keeps
    the STATE column narrow. An empty state renders as `-`."""
    if not state:
        return "-"
    if state.startswith(prefix):
        return state[len(prefix):]
    return state


def _age(now, ts):
    """`now - ts` as a compact human age (`5s`, `3m`, `4h`, `2d`), or `-` when there is no
    evidence (ts is 0, e.g. a never-seen runner). Negative deltas (a clock skew, a mirrored
    line stamped slightly ahead) clamp to `0s` rather than printing a nonsense future age."""
    if not ts:
        return "-"
    delta = now - ts
    if delta < 0:
        delta = 0
    return _humanize(delta)


def _duration(seconds):
    """A job's run duration as a compact age, or `-` when it never ran to a measured end."""
    if seconds is None:
        return "-"
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return "-"
    if seconds < 0:
        seconds = 0
    return _humanize(seconds)


def _load1(value):
    """A runner's 1-minute load average as `0.42`, or `-` when the heartbeat carried none. Two
    decimals is the density k9s gives its CPU column — enough to see a box under pressure at a
    glance without a noisy long float."""
    if value is None:
        return "-"
    try:
        return "%.2f" % float(value)
    except (TypeError, ValueError):
        return "-"


def _humanize_bytes(n):
    """Free bytes as a compact `9.2G` / `512M` (k9s's MEM column grammar), or `-` when unknown.
    Binary units (1024) so it agrees with the disk tools an operator would cross-check against;
    one decimal below 10 of a unit, whole numbers above, so the column stays narrow and steady."""
    if n is None:
        return "-"
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "-"
    if n < 0:
        n = 0
    for unit, size in (("T", 1024 ** 4), ("G", 1024 ** 3), ("M", 1024 ** 2), ("K", 1024)):
        if n >= size:
            v = n / size
            return ("%.1f%s" % (v, unit)) if v < 10 else ("%d%s" % (round(v), unit))
    return "%dB" % int(n)


def _short_ref(ref):
    """A commit ref shortened to the 7-char sha operators read (the `git log --oneline` length),
    or `-` when the job never carried one."""
    if not ref:
        return "-"
    return str(ref)[:7]


def _humanize(seconds):
    """Seconds -> `5s` / `3m` / `4h` / `2d`, one unit, floored. Deliberately coarse: a table
    scans better with `4h` than `4h07m`, and the exact figure lives in the drill-in (wave 2)."""
    if seconds < 60:
        return "%ds" % seconds
    if seconds < 3600:
        return "%dm" % (seconds // 60)
    if seconds < 86400:
        return "%dh" % (seconds // 3600)
    return "%dd" % (seconds // 86400)
