"""`gb project register | list | show | state | open | evict | evictable`: the command line over
`projects.py` and `projectops.py`.

Nothing printed here is free text out of a project file. Values the file chose are printed only
when they are a single slug-like token or a path; anything else prints as `HIDDEN`, and the
values quoted in validation problems are dropped. The same holds for what a runner wrote on the
bus: only codes, slugs, shas, numbers and paths are printed, and never the remote URL.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import time

from . import bus, buswait, projectfile, projectops, projects

try:
    from .lanes import STALE_S                  # an observation older than this means unobserved
except ImportError:
    # `lanes` belongs to the lanes epic (LN-02). This fallback must equal `lanes.STALE_S`.
    STALE_S = 2700

HIDDEN = "..."

#: `evictable` folds no more of the bus than this, from its end.
EVICTABLE_READ_BYTES = 8 * 1024 * 1024
DAY_S = 86400

_TOKEN_RE = re.compile(r"[A-Za-z0-9._/@:+=,~-]{0,200}")
_WORD_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_QUOTED_RE = re.compile(r"'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"")
_LANE_NAME_RE = re.compile(r"(lane session name )(.*)( must be at most )", re.DOTALL)


# ----- what may be printed -----

def _token(value):
    """`value` when it is a slug or path-like token, else `HIDDEN`. Recurses into containers."""
    if isinstance(value, dict):
        return {_token(k): _token(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_token(v) for v in value]
    if isinstance(value, str):
        return value if _TOKEN_RE.fullmatch(value) else HIDDEN
    return value


def _path(value):
    """A path with its control characters replaced, so it cannot forge lines of output."""
    return "".join(c if c.isprintable() else "?" for c in str(value))


def _remote(value):
    """A git URL without the credentials an https or ssh URL can carry."""
    value = re.sub(r"^(https://)[^/]*@", r"\1", str(value))
    value = re.sub(r"^(ssh://[^/@:]*):[^/]*@", r"\1@", value)
    return _path(value)


def _problem(text):
    """A validation problem with the file's values taken out."""
    text = text.split(", got ", 1)[0]

    def quoted(match):
        word = match.group(1) if match.group(1) is not None else match.group(2)
        return match.group(0) if _WORD_RE.fullmatch(word) else "'%s'" % HIDDEN

    def lane_name(match):
        name = match.group(2)
        return match.group(1) + (name if _WORD_RE.fullmatch(name) else HIDDEN) + match.group(3)

    return _path(_LANE_NAME_RE.sub(lane_name, _QUOTED_RE.sub(quoted, text)))


def _bad_file_message(path, fallback):
    """The file's own problems, each cleaned by itself; the registry joins them raw."""
    try:
        problems = projectfile.load(path).problems
    except (OSError, ValueError):
        problems = []
    if problems:
        return "; ".join(_problem(p) for p in problems)
    return _problem(fallback)


def _when(since):
    if since is None:
        return "-"
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))
    except (OverflowError, ValueError, OSError):
        return str(since)


def _yes(flag):
    return "yes" if flag else "no"


def _who(by):
    # The same slug `projects` records, so it is also safe to paste into a shell.
    by = by or os.environ.get("USER") or os.environ.get("USERNAME") or "unknown"
    return re.sub(r"[^A-Za-z0-9._@:-]", "-", by)[:64]


def _say(stream, line):
    stream.write(line + "\n")


def _dump(stream, value):
    _say(stream, json.dumps(value, indent=2, sort_keys=True))


def _found(pid):
    found = projects.get(pid)
    if found is None:
        raise projects.ProjectRefused("unknown-project", "no registered project %r" % (pid,))
    return found


def _current(states, pid):
    row = states.get(pid) or {}
    return row.get("state", projects.DEFAULT_STATE_NAME), row.get("since"), row.get("by", "")


# ----- verbs -----

def _register(args, out, err):
    path = args.file or projectfile.default_path()
    if not path:
        _say(err, "gb project: no project file found (looked for %s); pass -f"
             % ", ".join(projectfile.DEFAULT_FILENAMES))
        return 2
    ack = [n.strip() for n in args.ack_repo_config.split(",") if n.strip()]
    try:
        record = projects.register(path, _who(args.by), repo_config_ack=ack)
    except projects.ProjectRefused as exc:
        if exc.reason != "bad-file":
            raise
        _say(err, "gb project: refused (bad-file): %s" % _bad_file_message(path, str(exc)))
        return 2
    found = projects.get(record["id"])
    lanes = found[1].lanes() if found else []
    _say(out, "registered %s sha256:%s lanes=%d"
         % (record["id"], record["file_sha256"][:12], len(lanes)))
    return 0


def _list(args, out, err):
    states = projects.read_states()
    rows = []
    for record in projects.list_all():
        found = projects.get(record["id"])
        pf = found[1] if found else None
        state, since, _by = _current(states, record["id"])
        rows.append({
            "id": record["id"],
            "state": state,
            "since": since,
            "remote": _remote(record.get("remote", "")),
            # A pinned copy that does not verify declares nothing.
            "lanes": [_token(lane["name"]) for lane in pf.lanes()] if pf and pf.ok else [],
            "file_sha256": record["file_sha256"],
            "_ok": bool(pf and pf.ok),
        })
    if args.json:
        for row in rows:
            del row["_ok"]
        _dump(out, rows)
        return 0
    table = [("PROJECT", "STATE", "SINCE", "LANES", "REMOTE")]
    table += [(r["id"], r["state"], _when(r["since"]),
               str(len(r["lanes"])) if r["_ok"] else "?", r["remote"] or "-") for r in rows]
    widths = [max(len(row[i]) for row in table) for i in range(4)]
    for row in table:
        _say(out, "  ".join([row[i].ljust(widths[i]) for i in range(4)] + [row[4]]))
    return 0


def _show(args, out, err):
    record, pf = _found(args.id)
    state, since, by = _current(projects.read_states(), args.id)
    ack = _token(record.get("repo_config_ack") or [])
    shown = {
        "id": record["id"],
        "remote": _remote(record.get("remote", "")),
        "file_sha256": record["file_sha256"],
        "source_path": _path(record.get("source_path", "")),
        "registered_at": record.get("registered_at"),
        "registered_by": _token(record.get("registered_by", "")),
        "repo_config_ack": ack,
    }
    roles, lanes = {}, []
    if pf.ok:
        for name, role in pf.roles.items():
            row = {k: _token(v) for k, v in role.items()}
            row["instructions"] = _path(role["instructions"])
            roles[_token(name)] = row
        lanes = [_token(lane) for lane in pf.lanes()]
    problems = [_problem(p) for p in pf.problems]
    if args.json:
        _dump(out, {"record": shown, "state": state, "since": since, "by": _token(by),
                    "roles": roles, "lanes": lanes, "problems": problems})
        return 0
    _say(out, "project %s" % shown["id"])
    _say(out, "state: %s (since %s)" % (state, _when(since)))
    _say(out, "remote: %s" % (shown["remote"] or "-"))
    _say(out, "file_sha256: %s" % shown["file_sha256"])
    _say(out, "source_path: %s" % shown["source_path"])
    _say(out, "registered: %s by %s" % (_when(shown["registered_at"]), shown["registered_by"]))
    _say(out, "repo_config_ack: %s" % (", ".join(ack) or "-"))
    for problem in problems:
        _say(out, "problem: %s" % problem)
    _say(out, "roles:%s" % ("" if roles else " -"))
    for name in sorted(roles):
        role = roles[name]
        _say(out, "  %s instructions=%s harness=%s model=%s worker_class=%s priority=%s"
             % (name, role["instructions"], role["harness"], role["model"] or "-",
                role["worker_class"], role["priority"]))
    _say(out, "lanes:%s" % ("" if lanes else " -"))
    for lane in lanes:
        _say(out, "  %s session=%s role=%s" % (lane["name"], lane["session"], lane["role"]))
        _say(out, "    " + " ".join("%s=%s" % (k, v or "-")
                                     for k, v in sorted(lane["lane"].items())))
        for key in ("select", "labels"):
            if lane[key]:
                _say(out, "    %s: %s" % (key, " ".join("%s=%s" % kv
                                                         for kv in sorted(lane[key].items()))))
        for key in ("requires", "needs"):
            if lane[key]:
                _say(out, "    %s: %s" % (key, " ".join(lane[key])))
    return 0


def _state(args, out, err):
    pid = args.id
    if args.new is None:
        pf = _found(pid)[1]
        state = _current(projects.read_states(), pid)[0]
        row = projects.effects(state, pf)
        _say(out, "%s %s places=%s reaps_idle=%s evicts=%s quiet=%s"
             % (pid, state, _yes(row["places"]), _yes(row["reaps_idle"]), _yes(row["evicts"]),
                _yes(row["quiet"])))
        return 0
    by = _who(args.by)
    try:
        ev = projects.set_state(pid, args.new, by, reason=args.reason)
    except projects.ProjectRefused as exc:
        if exc.reason != "needs-grant":
            raise
        _say(err, "stem-grant check %s project-wake %s --emit-clearance" % (by, pid))
        return 2
    _say(out, "%s: %s -> %s" % (pid, ev["proj"]["from"], ev["proj"]["to"]))
    return 0


# ----- open and evict -----

def _word(value):
    return value if isinstance(value, str) and _WORD_RE.fullmatch(value) else HIDDEN


def _num(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _rules(payload):
    """The closed codes of a refusal: `rules`, else `rule`."""
    rules = payload.get("rules")
    if not isinstance(rules, list) or not rules:
        rules = [payload.get("rule")]
    return [_word(r) for r in rules]


def _await_answer(args, err, request, done, refused):
    """`(payload, exit code, result)` of the answer to `request`, matched on its `req_id`."""
    req_id = request["proj"]["req_id"]
    ev = buswait.wait_for((done, refused), req_id, args.wait, sleep=args.sleep, read=args.read,
                          now=args.now)
    if ev is None:
        _say(err, "requested; no answer from %s in %ds" % (_word(args.node), args.wait))
        return {}, 3, "timeout"
    if ev.get("state") == refused:
        return ev.get("proj") or {}, 1, "refused"
    return ev.get("proj") or {}, 0, "done"


def _not_sent(err, exc):
    _say(err, "gb project: refused (%s): nothing was requested" % exc.code)
    return 2


def _open(args, out, err):
    record, pf = _found(args.id)
    state = _current(projects.read_states(), args.id)[0]
    if not projects.effects(state, pf)["places"]:
        _say(err, "gb project: refused (state): project %s is %s" % (args.id, _word(state)))
        return 2
    try:
        request = projectops.request_open(args.id, "_main", record.get("remote", ""),
                                          args.ref or "HEAD", "", args.node)
    except projectops.ProjectOpsError as exc:
        return _not_sent(err, exc)
    payload, code, result = _await_answer(args, err, request, "project-opened",
                                          "project-open-refused")
    shown = {"id": args.id, "name": "_main", "node": _word(args.node),
             "req_id": request["proj"]["req_id"], "result": "opened" if code == 0 else result}
    if code == 0:
        path = payload.get("path")
        shown.update(sha=_word(payload.get("sha")), created=payload.get("created") is True,
                     branch=_token(str(payload.get("branch") or "")),
                     path=_path(path) if isinstance(path, str) else "",
                     repo_config=[n for n in projects.REPO_CONFIG_NAMES
                                  if n in (payload.get("repo_config") or [])])
    elif code == 1:
        shown["rules"] = _rules(payload)
    if args.json:
        _dump(out, shown)
    elif code == 0:
        _say(out, "opened %s/_main at %s on %s" % (args.id, shown["sha"][:12], shown["node"]))
        _say(out, "path: %s" % (shown["path"] or "-"))
        if shown["repo_config"]:
            _say(out, "repo_config: %s" % ", ".join(shown["repo_config"]))
    if code == 1:
        _say(err, "gb project: open refused on %s: %s" % (shown["node"], ", ".join(shown["rules"])))
    return code


def _evict(args, out, err):
    # No state gate: a project that places nothing is exactly one whose copies get evicted.
    _found(args.id)
    try:
        request = projectops.request_evict(args.id, args.name, args.node)
    except projectops.ProjectOpsError as exc:
        return _not_sent(err, exc)
    payload, code, result = _await_answer(args, err, request, "project-evicted",
                                          "project-evict-refused")
    shown = {"id": args.id, "name": args.name, "node": _word(args.node),
             "req_id": request["proj"]["req_id"], "result": "evicted" if code == 0 else result}
    if code == 0:
        shown.update(sha=_token(str(payload.get("sha") or "")),
                     freed_bytes=_num(payload.get("freed_bytes")))
    elif code == 1:
        shown["rules"] = _rules(payload)
    if args.json:
        _dump(out, shown)
    elif code == 0:
        _say(out, "evicted %s/%s on %s, freed %d bytes"
             % (args.id, args.name, shown["node"], shown["freed_bytes"]))
    if code == 1:
        _say(err, "gb project: evict refused on %s: %s" % (shown["node"], ", ".join(shown["rules"])))
    return code


# ----- evictable -----

def _writer(ev):
    """The node that wrote a runner's line: `origin` when mirrored, else `source` runner/<node>."""
    if "origin" in ev or "origin_offset" in ev:
        return ev.get("origin")
    source = ev.get("source")
    if isinstance(source, str) and source.startswith("runner/"):
        return source[len("runner/"):]
    return None


def _fold_copies(text):
    """`{(node, project, name): {"opened": ts, "observed": payload or None}}` in bus order.

    What is assumed of the bus (PAYLOAD_SPECS "proj" and "lane", docs/EVENTS.md, LN-02):
    `project-opened` carries `proj.id` and `proj.name` but no node, so the node is the line's
    writer. `lane-observed` carries `lane.lane` = "<project>/<name>", `node`, `rules` (the
    `evict.check` codes), `session_live`, `last_commit_ts`, `stream_mtime` and `bytes`; it counts
    only when `node` is its writer. `project-evicted` removes the copy. A `project-opened` also
    drops any earlier observation, which described the copy as it was before.
    """
    copies = {}
    for _raw, ev in bus.iter_events(text):
        if ev is None:
            continue
        state, node = ev.get("state"), _writer(ev)
        if state == "lane-observed":
            payload = ev.get("lane")
            if not isinstance(payload, dict) or payload.get("node") != node:
                continue
            project, _sep, name = str(payload.get("lane") or "").partition("/")
        elif state in ("project-opened", "project-evicted"):
            payload = ev.get("proj")
            if not isinstance(payload, dict) or payload.get("dry"):
                continue
            project, name = payload.get("id"), payload.get("name")
        else:
            continue
        if any(_word(part) == HIDDEN for part in (node, project, name)):
            continue
        key = (node, project, name)
        if state == "project-evicted":
            copies.pop(key, None)
        elif state == "project-opened":
            copies[key] = {"opened": _num(ev.get("ts")), "observed": None}
        else:
            row = copies.setdefault(key, {"opened": 0, "observed": None})
            row["observed"] = dict(payload, ts=_num(ev.get("ts")))
    return copies


def _evictable_rows(copies, days, now):
    """Rows with `safety` "safe" (evictable) or "unknown" (never observed, so not counted). A copy
    whose last observation is stale, reports any rule or a live session, or which was active
    within `days`, is left out."""
    rows = []
    for (node, project, name), copy in sorted(copies.items()):
        seen = copy["observed"]
        row = {"node": node, "project": project, "name": name, "safety": "unknown",
               "last_activity": copy["opened"] or None, "bytes": None}
        if seen is not None:
            if now - seen["ts"] >= STALE_S:
                continue
            if seen.get("rules") != [] or seen.get("session_live") is not False:
                continue
            active = max(copy["opened"], _num(seen.get("last_commit_ts")),
                         _num(seen.get("stream_mtime")))
            row["bytes"] = _num(seen.get("bytes"))
            row["last_activity"] = active or None
            # With no activity time at all the age cannot be judged.
            if active:
                if now - active <= days * DAY_S:
                    continue
                row["safety"] = "safe"
        rows.append(row)
    return rows


def _evictable(args, out, err):
    start = max(0, bus.size() - EVICTABLE_READ_BYTES)
    read = bus.read_from if args.read is None else args.read
    rows = _evictable_rows(_fold_copies(read(start)[0]), args.days, args.now())
    if args.json:
        _dump(out, rows)
        return 0
    table = [("NODE", "PROJECT", "NAME", "LAST_ACTIVITY", "BYTES", "SAFETY")]
    table += [(r["node"], r["project"], r["name"], _when(r["last_activity"]),
               "-" if r["bytes"] is None else str(r["bytes"]),
               "safety: unknown" if r["safety"] == "unknown" else r["safety"]) for r in rows]
    widths = [max(len(row[i]) for row in table) for i in range(5)]
    for row in table:
        _say(out, "  ".join([row[i].ljust(widths[i]) for i in range(5)] + [row[5]]))
    safe = sum(1 for r in rows if r["safety"] == "safe")
    _say(out, "%d evictable, %d unknown" % (safe, len(rows) - safe))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="gb project",
                                     description="The project registry and lifecycle state.")
    sub = parser.add_subparsers(dest="verb", metavar="VERB")

    p = sub.add_parser("register", help="pin a project file on the conductor")
    p.add_argument("-f", "--file", help="the project file (default: .fabric.yml here)")
    p.add_argument("--by", metavar="WHO", help="who registers (default: $USER)")
    p.add_argument("--ack-repo-config", metavar="NAMES", default="",
                   help="comma-separated repo-config files you have read and accept: %s"
                   % ", ".join(projects.REPO_CONFIG_NAMES))
    p.set_defaults(func=_register)

    p = sub.add_parser("list", help="registered projects and their state")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_list)

    p = sub.add_parser("show", help="one project's record, state, roles and lanes")
    p.add_argument("id", metavar="ID")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_show)

    p = sub.add_parser("state", help="print or set a project's lifecycle state")
    p.add_argument("id", metavar="ID")
    p.add_argument("new", metavar="NEW", nargs="?")
    p.add_argument("--reason", metavar="TEXT", default="")
    p.add_argument("--by", metavar="WHO", help="who asks (default: $USER)")
    p.set_defaults(func=_state)

    # PR-07 / PR-10 add verbs below

    p = sub.add_parser("open", help="ask a node to open a project's working copy")
    p.add_argument("id", metavar="ID")
    p.add_argument("--node", required=True)
    p.add_argument("--ref", help="a sha or ref (default: HEAD)")
    p.add_argument("--wait", metavar="SECS", type=int, default=120)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_open)

    p = sub.add_parser("evict", help="ask a node to remove a project's working copy")
    p.add_argument("id", metavar="ID")
    p.add_argument("--node", required=True)
    p.add_argument("--name", default="_main", help="the copy (default: _main)")
    p.add_argument("--wait", metavar="SECS", type=int, default=120)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_evict)

    p = sub.add_parser("evictable", help="list idle copies that are safe to remove (read-only)")
    p.add_argument("--days", metavar="N", type=int, default=7)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_evictable)

    return parser


def main(argv, out=None, err=None, read=None, sleep=time.sleep, now=time.time):
    """`read`, `sleep` and `now` are `buswait.wait_for`'s seams, for tests."""
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    parser = build_parser()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if args.verb is None:
        parser.print_help(err)
        return 2
    args.read, args.sleep, args.now = read, sleep, now
    try:
        return args.func(args, out, err)
    except projects.ProjectRefused as exc:
        _say(err, "gb project: refused (%s): %s" % (exc.reason, _problem(str(exc))))
        return 2
    except OSError:
        _say(err, "gb project: could not read or write the project state or the bus")
        return 2
