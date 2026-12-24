"""_stem_project — project lifecycle (active | snoozed), a fold over the bus.

The operator, 2026-11-04: snooze whole projects until they work on them again, so
their items stop counting as stale or fallen off, then wake them with what
went stale brought to the front. Spec:
~/shared-agent-docs/brainstem/DESIGN-2026-11-04-project-snooze.md (rev 3+).

  registry(home)              the Conductor's projects (briefs/conductor-holds.yml)
  resolve(name, reg)          a session, alias or project name -> project id
  gb_id(pid)                  the gb project id a brainstem id maps to
  fold_projects(lines)        bus lines -> {id: state}, total
  read_projects(path)         that fold over the bus, streamed
  ask_project(rec, reg)       which project an ask belongs to
  resurface(...)              what a wake brings back, ids only

STATE IS EVENTS, as asks are. `project-snoozed` and `project-woken` are
appended by `stem-project`; the newest per project wins; a project with
neither is active. `project-state-changed` (lifecycle, written by
`gb project state` on the conductor node) is folded too: a quiet lifecycle
state reads as snoozed. Nothing here writes a file, so the state cannot drift from
the bus and a crash between two writes cannot leave half a snooze.

ONE WRITER. Lifecycle events are written only on the node that owns the
registry: fabric, the conductor node. A machine with a `conductor.json` is a
runner and is refused (stem-project), so mirrors only read.
"""
import json
import os
import re
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402
import _stem_boardfeed as F  # noqa: E402

SNOOZED, WOKEN = "project-snoozed", "project-woken"
REFUSED = "project-lifecycle-refused"
STATES = (SNOOZED, WOKEN)
LIFECYCLE = "project-state-changed"       # payload under "proj": {id, from, to, by, clearance_id}
QUIET_BUILTIN = ("dormant", "archived")    # the built-in lifecycle states that read as snoozed
MARK = re.compile(rb'"state": "(project-snoozed|project-woken|project-state-changed)"')
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
# A project is infrastructure if any of its members is an INFRA member: the
# fleet's own health depends on it, so a snooze needs --infra, which only a
# person passes (the overview's worker never does).
#
# WHICH SESSIONS ARE INFRASTRUCTURE IS OPERATOR CONFIG, not code:
# `$CC_COCKPIT_STATE/infra-members`, one session name per line, `#` comments.
# It widens what --infra protects, so like lease-relays it counts only as a
# regular file (opened O_NOFOLLOW) owned by this user with no group or other
# write bit; otherwise it is empty and stderr says why. Absent means no project
# is infrastructure, so --infra is never needed. examples/our-fleet/infra-members
# shows the shape.
INFRA_FILE = "infra-members"
AGING_AFTER = C.GROOM_AGING_AFTER   # an open ask past this is "aging" (stem-sweep's ask-aging)
WIRE_TTL = 600                 # a wire action older than this is stale (a security reviewer's condition 2)


def registry(home=None):
    """{id: {"owner", "members", "snoozable", "aliases"}} from the Conductor's
    registry. Every member and every registry alias that points at a member
    resolves to the project."""
    doc, _ = F.read_holds(home or C.state_home())
    projects = doc.get("projects") or {}
    aliases = doc.get("aliases") or {}
    out = {}
    for pid, rec in projects.items():
        members = list(rec.get("members") or [])
        names = set(members) | {pid}
        names |= {a for a, target in aliases.items() if target in names}
        out[pid] = {"owner": rec.get("owner") or "", "members": members,
                    "snoozable": rec.get("snoozable", True), "aliases": sorted(names)}
    return out


def resolve(name, reg):
    """The project id `name` belongs to, or None. A project id wins over a
    member of the same name elsewhere."""
    if name in reg:
        return name
    for pid, rec in reg.items():
        if name in rec["aliases"]:
            return pid
    return None


def gb_id(pid):
    """The Galaxy Brain project id a brainstem project id maps to: lower case, `_` and `.` as `-`. The one
    definition, used by `stem-project export` and by the lifecycle fold."""
    return pid.lower().replace("_", "-").replace(".", "-")


def _registry_ids():
    """The registry's project ids, or none: a registry that cannot be read never breaks a fold."""
    try:
        return list(registry())
    except Exception:  # noqa: BLE001
        return []


def infra_members(home=None):
    """The operator's infra session names, or an empty set (absent, unsafe or unreadable)."""
    path = os.path.join(home or C.state_home(), INFRA_FILE)
    try:
        os.lstat(path)
    except OSError:
        return frozenset()

    def unsafe(why):
        sys.stderr.write("stem-project: %s ignored (%s); no project is infrastructure\n" % (path, why))
        return frozenset()
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))   # N3: no FIFO wait
    except OSError as e:
        return unsafe("cannot open: %s" % (e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return unsafe("not a regular file")
        import _stem_winacl as WACL           # mode bits on POSIX, the ACL on Windows (R18 at 60dac51)
        why = WACL.trust_problem(st, path)
        if why:
            return unsafe(why)
        try:
            with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as f:
                fd = None
                text = f.read(65536 + 1)
        except OSError:
            return unsafe("unreadable")
    finally:
        if fd is not None:
            os.close(fd)
    if len(text) > 65536 or st.st_size > 65536:      # BYTES too: text mode counts characters
        # A PROTECTION list fails closed the other way from an allow-list (the ruling of 2026-12-01): over the cap it
        # is refused whole (a cut last line could be a valid PREFIX of a name), and refused means EVERY project is
        # treated as infrastructure, so every snooze is refused until the file is fixed. Said loudly, by path.
        sys.stderr.write("stem-project: %s is over 64 KiB and was REFUSED; every project is treated as infrastructure "
                         "(snoozes refused) until it is fixed\n" % path)
        return INFRA_ALL
    names = set()
    for line in text.splitlines():
        name = line.split("#", 1)[0].strip()
        if name and ID_RE.match(name):
            names.add(name)
    return frozenset(names)


INFRA_ALL = frozenset(["*"])       # "every project": never a real name, since ID_RE does not match "*"


def infra_over_cap(home=None):
    """Why the infra list protects everything right now ("" when it does not): a cheap size check for stemd's health,
    so the refusal is visible without reading the file. The size limit is the reader's (64 KiB)."""
    path = os.path.join(home or C.state_home(), INFRA_FILE)
    try:
        st = os.lstat(path)
    except OSError:
        return ""
    return ("%s is over 64 KiB: every project is treated as infrastructure" % path) if st.st_size > 65536 else ""


def is_infra(pid, reg, home=None, members=None):
    infra = infra_members(home) if members is None else members
    if "*" in infra:                  # INFRA_ALL: the list was refused, so everything is protected
        return True
    rec = reg.get(pid) or {}
    return bool(infra & set(rec.get("members") or [])) or pid in infra


def fold_projects(lines, out=None, ids=None):
    """{id: {"state": "snoozed"|"active", "since", "by", ...the event's project
    payload}} over bus lines (str or bytes). Newest wins. Total: a line that
    does not parse, or carries no project id, is skipped.

    A lifecycle line (LIFECYCLE) gives {"state", "since", "by", "lifecycle",
    "origin": "lifecycle"}; a mirrored one (top-level `origin`) is skipped. Only
    the QUIET_BUILTIN states are quiet: a custom state is treated as NOT quiet
    here, since brainstem does not read the pinned project file. A later
    snooze or wake keeps the last known `lifecycle`.

    A lifecycle line names a GB id, while snooze and wake lines and every
    reader use brainstem ids. So it is folded under its own id AND under every
    brainstem id whose gb_id() it is: those in `ids` (the registry's, read here
    on the first lifecycle line if not given) and those already in `out`. Two
    brainstem ids with one gb id (`My_Proj`, `my.proj`) both get it."""
    out = {} if out is None else out
    for ln in lines:
        if isinstance(ln, bytes):
            if not MARK.search(ln):
                continue
            ln = ln.decode("utf-8", "replace")
        elif '"project-' not in ln:
            continue
        try:
            ev = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("state") not in STATES + (LIFECYCLE,):
            continue
        lifecycle = ev["state"] == LIFECYCLE
        if lifecycle and "origin" in ev:      # a mirrored line never sets state
            continue
        p = ev.get("proj" if lifecycle else "project")
        pid = p.get("id") if isinstance(p, dict) else None
        if not isinstance(pid, str) or not ID_RE.match(pid):
            continue
        if lifecycle:
            to = p.get("to")
            if not isinstance(to, str):
                continue
            rec = {"state": "snoozed" if to in QUIET_BUILTIN else "active", "since": ev.get("ts"),
                   "by": p.get("by", ""), "lifecycle": to, "origin": "lifecycle"}
            if ids is None:
                ids = _registry_ids()
            for key in {pid}.union(k for k in (*ids, *out) if gb_id(k) == pid):
                out[key] = dict(rec)
            continue
        else:
            rec = dict(p)
            rec["state"] = "snoozed" if ev["state"] == SNOOZED else "active"
            rec["since"] = ev.get("ts")
            if "lifecycle" in out.get(pid, {}):
                rec["lifecycle"] = out[pid]["lifecycle"]
        out[pid] = rec
    return out


def read_projects(path=None, limit=None, ids=None):
    """fold_projects() over the whole bus, streamed: only lifecycle lines are
    parsed and none is held, so this is safe on a 357 MB bus. `limit` stops at
    that byte offset, so a caller that has fixed its own end (the session
    index's offset) gets a fold true to exactly that end and no further.
    `ids` are the brainstem project ids (default: the registry's)."""
    ids = _registry_ids() if ids is None else list(ids)
    out = {}
    pos = 0
    try:
        with open(path or C.events_path(), "rb") as f:
            for ln in f:
                pos += len(ln)
                if limit is not None and pos > limit:
                    break
                if b'"project-' in ln:
                    fold_projects((ln,), out, ids)
    except OSError:
        pass
    return out


PINNED_FILE = "cockpit-pinned"


class PinnedList(object):
    """The sessions the operator pinned above the cockpit's project lanes: `$CC_COCKPIT_STATE/cockpit-pinned`, one session
    per line, `#` comments, owner-only like the trust files (a group-writable file, another user's, a non-regular file, a
    symlink, or one over 64 KiB pins NOTHING). Absent means no pins. Read-only: nothing here writes it. The answer is
    cached by the file's (mtime, ctime, size, inode, mode, owner) so a fleet poll every few seconds re-reads nothing, and a problem is said on
    stderr ONCE per change, not once per poll. Failing to pin is the harmless direction: the rail just orders by recency."""

    def __init__(self):
        self.key, self.names, self.said = None, frozenset(), None
        self.groups = {}       # name -> group (1, 2, ...): a `[name]` header line starts the next group, in file order

    def read(self, home=None, warn=None):
        path = os.path.join(home or C.state_home(), PINNED_FILE)
        say = warn or (lambda m: sys.stderr.write(m + "\n"))
        try:
            lst = os.lstat(path)
        except OSError:
            self.key, self.names, self.said = None, frozenset(), None
            self.groups = {}
            return self.names
        key = (lst.st_mtime_ns, lst.st_ctime_ns, lst.st_size, lst.st_ino, lst.st_mode, lst.st_uid)   # a chmod or chown is a change too
        if key == self.key:
            return self.names
        self.key, self.names, self.groups = key, frozenset(), {}
        problem = None
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except OSError as e:
            fd, problem = None, "cannot open: %s" % (e.strerror or e)
        if fd is not None:
            try:
                st = os.fstat(fd)
                import _stem_winacl as WACL
                if not stat.S_ISREG(st.st_mode):
                    problem = "not a regular file"
                else:
                    problem = WACL.trust_problem(st, path)
                if not problem and st.st_size > 65536:
                    problem = "over 64 KiB"
                if not problem:
                    with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as f:
                        fd = None
                        text = f.read(65536 + 1)
                    if len(text) > 65536:
                        problem = "over 64 KiB"
                    else:
                        # GROUPS: a `[header]` line starts the next group, so the operator can pin, say, the
                        # stewards above the commercial lanes; names before any header are group 1. The rail
                        # orders pinned rows by group, then recency.
                        group, seen, groups = 1, False, {}
                        for line in text.splitlines():
                            n = line.split("#", 1)[0].strip()
                            if n.startswith("[") and n.endswith("]"):
                                if seen:
                                    group, seen = group + 1, False
                                continue
                            if n and ID_RE.match(n) and n not in groups:
                                groups[n], seen = group, True
                        self.groups, self.names = groups, frozenset(groups)
            except OSError:
                problem = "unreadable"
            finally:
                if fd is not None:
                    os.close(fd)
        if problem:
            self.names, self.groups = frozenset(), {}
        if problem != self.said:
            self.said = problem
            if problem:
                say("stemd: %s ignored (%s); no session is pinned" % (path, problem))
        return self.names


def ask_project(rec, reg):
    return resolve(str(rec.get("project") or ""), reg)


def open_project_asks(pid, asks, reg):
    """The project's open asks, oldest first."""
    recs = [r for r in asks.values()
            if r.get("state") != C.ASK_RESOLVED and ask_project(r, reg) == pid]
    recs.sort(key=lambda r: (F.as_ts(r.get("opened")) or 0, str(r.get("id"))))
    return recs


def stale_now(pid, asks, reg, now):
    """Ids of the project's open asks already past AGING_AFTER."""
    return [str(r["id"]) for r in open_project_asks(pid, asks, reg)
            if now - (F.as_ts(r.get("opened")) or now) > AGING_AFTER]


def resurface(pid, snoozed, asks, reg, now, findings=()):
    """What a wake brings back, ids only (spec §9 Q3, Q4):
    [{kind, id, project, opened_at, age_s, why}]. `why` is `stale-at-snooze`
    for an item already past the aging line when the project was snoozed,
    `aged-while-asleep` for one that crossed it during the sleep, and a sweep
    rule for `findings` (step 2). Deduplicated by (kind, id)."""
    at_snooze = set((snoozed or {}).get("stale_at_snooze") or [])
    out, seen = [], set()
    for r in open_project_asks(pid, asks, reg):
        aid = str(r["id"])
        opened = F.as_ts(r.get("opened")) or now
        age = int(now - opened)
        if aid in at_snooze:
            why = "stale-at-snooze"
        elif age > AGING_AFTER:
            why = "aged-while-asleep"
        else:
            continue
        out.append({"kind": "ask", "id": aid, "project": pid, "opened_at": int(opened),
                    "age_s": age, "why": why})
        seen.add(("ask", aid))
    for fnd in findings or ():
        key = (fnd.get("kind") or "finding", str(fnd.get("id")))
        if key not in seen:
            seen.add(key)
            out.append(dict(fnd, project=pid))
    return out


def quieted_findings(pid, since, path=None, open_ids=None):
    """The sweep's groom findings marked `snoozed: <pid>` at or after `since`,
    as resurface items, ids only: [{kind, id, target, why}] (spec §5).

    A finding quieted while the project slept is remembered by the sweep as
    already said, so it is never written again after the wake. Aging recovers
    by itself (its key carries the day count, and resurface adds asks by age),
    so `ask-aging` is left out here; `ask-stale` and `pin-stale` are not, or a
    wake would drop them. An ask-stale finding for an ask no longer open is
    moot and skipped. Streamed: only marked lines are parsed."""
    want = '"snoozed": %s' % json.dumps(pid)
    out, seen = [], set()
    try:
        with open(path or C.events_path(), "rb") as f:
            for ln in f:
                if b'"snoozed"' not in ln:
                    continue
                s = ln.decode("utf-8", "replace")
                if want not in s:
                    continue
                try:
                    ev = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(ev, dict) or ev.get("snoozed") != pid:
                    continue
                st, g = ev.get("state"), ev.get("groom")
                if st not in (C.GROOM_ASK_STALE, C.GROOM_PIN_STALE) or not isinstance(g, dict):
                    continue
                if (F.as_ts(ev.get("ts")) or 0) < (since or 0):
                    continue
                gid = str(g.get("id") or "")
                if not gid or (st, gid) in seen:
                    continue
                if st == C.GROOM_ASK_STALE and open_ids is not None and gid not in open_ids:
                    continue
                seen.add((st, gid))
                out.append({"kind": st, "id": gid, "target": str(g.get("target") or ""),
                            "why": str(g.get("rule") or "")})
    except OSError:
        pass
    return out


def event(state, pid, payload, now, msg):
    return {"ts": int(now), "session": pid, "window": "", "state": state, "msg": msg,
            "cwd": "", "ntype": "", "source": "stem-project", "last_msg": "",
            "project": dict(payload, id=pid)}


# ----- step 2: what a snooze quiets, and what it never does -------------------

# Ask kinds that are a person's hands on something live (docs/INTERACTION-
# REQUESTS.md). They are safety items and keep aging while the project sleeps.
SAFETY_ASK_KINDS = ("approve", "live-control", "enter-secret")


def is_safety(rec, target):
    """Spec §9 Q9: an item is safety when it is an approve, live-control or
    enter-secret ask; an ask or pin tagged `safety`; or a pin of kind `alert`.
    A safety item is never quieted by a snooze."""
    tags = rec.get("tags") or ()
    if "safety" in tags:
        return True
    if target == "ask":
        return rec.get("kind") in SAFETY_ASK_KINDS
    return rec.get("kind") == "alert"


def quieter(home=None, path=None, fleet_names=()):
    """(rec, target) -> the snoozed project an item belongs to, or None. For
    the sweep's groom pass. Reads the registry and folds the bus once, at
    construction; one sweep pass is one decision."""
    reg = registry(home)
    asleep = {pid for pid, st in read_projects(path, ids=reg).items() if st.get("state") == "snoozed"}
    if not asleep:
        return None

    def which(rec, target):
        if is_safety(rec, target):
            return None
        if target == "ask":
            pid = ask_project(rec, reg) or rec.get("project")
        else:
            named = C.groom_named_session(rec.get("text") or "", set(fleet_names))
            pid = resolve(named, reg) or named if named else None
        return pid if pid in asleep else None
    return which
