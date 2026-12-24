"""`gb lane`: holds on lanes, and reading the lane fold (LN-03).

`main(argv, out, err)` returns the exit code: 0 done, 1 the bus could not be read or written,
2 refused or bad usage. `bin/gb lane ...` passes its arguments here.

Each verb is one `cmd_<verb>(args, out, err)` and one `add_parser` block. A later verb is added at
the two marked lines and reuses `require_conductor`, `now`, `read_lanes` and `append_event`, which
are also what a test patches (with `is_conductor`). The bus is `bus.bus_path()`; move it with
`GB_BUS`, so that reads and appends stay on one file.

`--until YYYY-MM-DD` holds through the whole of that UTC day: the hold's `until` is the epoch
second at which the next UTC day starts. A day that is already over is refused. Without `--until`
the hold does not expire (`until` 0).

Nothing typed here reaches the bus as free text: `--by` is an id and `--reason` is one of
`lanes.HOLD_REASONS`.
"""
from __future__ import annotations

import argparse
import calendar
import contextlib
import json
import os
import re
import sys
import time

from . import bus, federation, lanes, state_home

_BY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


# ----- what verbs share -------------------------------------------------------

def is_conductor():
    return federation.is_conductor()


def now():
    return int(time.time())


def require_conductor(err):
    """True on the conductor. Otherwise says so on `err`; the verb then returns 2."""
    if is_conductor():
        return True
    err.write("gb lane: run this on the conductor\n")
    return False


def read_lanes(at=None):
    """The fold at `at`. An unreadable bus raises OSError, which `main` turns into exit 1."""
    return lanes.read(bus.bus_path(), now=now() if at is None else at)


def append_event(ev):
    """Append to the bus, or raise OSError: a hold that was not written must not look set."""
    if not bus.append(ev):
        raise OSError("could not append to the bus")


def refuse(err, message):
    err.write("gb lane: %s\n" % message)
    return 2


def _lane_record(lane, err, at=None):
    """The fold's record for `lane`, or None after saying why on `err`."""
    if not lanes.LANE_ID_RE.fullmatch(lane):
        refuse(err, "not a lane id (PROJECT/NAME): %r" % lane)
        return None
    record = read_lanes(at).get(lane)
    if record is None:
        refuse(err, "no such lane: %s" % lane)
    return record


def _clean(value):
    """A bus value as one printable word or phrase; `-` when empty."""
    text = "" if value is None else str(value)
    return "".join(c if c.isprintable() else "?" for c in text) or "-"


def _when(ts):
    if not isinstance(ts, int) or ts <= 0:
        return "-"
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
    except (OverflowError, OSError, ValueError):
        return str(ts)


def _table(out, rows):
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        out.write("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() + "\n")


def _json(out, value):
    out.write(json.dumps(value, indent=2, sort_keys=True) + "\n")


def _until_epoch(text):
    """The epoch second at which the UTC day after `text` starts. Raises ValueError."""
    if not _DATE_RE.fullmatch(text):
        raise ValueError("not a date (YYYY-MM-DD): %r" % text)
    return calendar.timegm(time.strptime(text, "%Y-%m-%d")) + 86400


# ----- verbs ------------------------------------------------------------------

def cmd_hold(args, out, err):
    if not require_conductor(err):
        return 2
    if not _BY_RE.fullmatch(args.by):
        return refuse(err, "--by must be an id (letters, digits, . _ -; at most 64)")
    at = now()
    until = 0
    if args.until is not None:
        try:
            until = _until_epoch(args.until)
        except ValueError:
            return refuse(err, "--until must be a date, YYYY-MM-DD")
        if until <= at:
            return refuse(err, "--until %s is already over" % args.until)
    record = _lane_record(args.lane, err, at)
    if record is None:
        return 2
    # `down` takes a failed lane, so a hold must be able to stop that.
    if record["state"] not in lanes.LIVE_STATES and not record["state"].startswith("failed:"):
        return refuse(err, "%s is not live (state %s)" % (args.lane, _clean(record["state"])))
    ev = lanes.hold_event(args.lane, by=args.by, reason=args.reason, until=until)
    append_event(ev)
    out.write("[hold:%s]\n" % ev["lane"]["hold_id"])
    return 0


def cmd_unhold(args, out, err):
    if not require_conductor(err):
        return 2
    if not _BY_RE.fullmatch(args.by):
        return refuse(err, "--by must be an id (letters, digits, . _ -; at most 64)")
    record = _lane_record(args.lane, err)
    if record is None:
        return 2
    if args.hold_id not in [h["hold_id"] for h in record["holds"]]:
        return refuse(err, "%s has no live hold %r" % (args.lane, args.hold_id))
    append_event(lanes.unhold_event(args.lane, hold_id=args.hold_id, by=args.by))
    out.write("released %s on %s\n" % (args.hold_id, args.lane))
    return 0


def cmd_holds(args, out, err):
    found = [dict(hold, lane=lane) for lane, record in read_lanes().items()
             for hold in record["holds"]]
    found.sort(key=lambda h: (h["until"] == 0, h["until"], h["lane"], h["ts"], h["hold_id"]))
    if args.json:
        _json(out, found)
    elif not found:
        out.write("no live holds\n")
    else:
        _table(out, [("LANE", "HOLD", "REASON", "BY", "UNTIL")] + [
            (h["lane"], h["hold_id"], h["reason"], _clean(h["by"]), _when(h["until"]))
            for h in found])
    return 0


def cmd_list(args, out, err):
    folded = read_lanes()
    shown = folded if args.all else lanes.live(folded)
    records = [shown[lane] for lane in sorted(shown)]
    if args.json:
        _json(out, records)
    elif not records:
        out.write("no lanes\n" if args.all else "no live lanes\n")
    else:
        _table(out, [("LANE", "STATE", "NODE", "SINCE", "HOLDS", "TTL", "RULE")] + [
            (r["lane"], _clean(r["state"]), _clean(r["node"]), _when(r["since"]),
             ",".join(h["reason"] for h in r["holds"]) or "-", _when(r["ttl_until"]),
             _clean(r["rule"]))
            for r in records])
    return 0


def cmd_show(args, out, err):
    record = _lane_record(args.lane, err)
    if record is None:
        return 2
    if args.json:
        _json(out, record)
        return 0
    for key in sorted(record):
        if key in ("holds", "observed"):
            continue
        value = record[key]
        if key in ("since", "ttl_until", "up_ts"):
            value = _when(value)
        out.write("%s: %s\n" % (key, _clean(value)))
    out.write("holds: %s\n" % ("" if record["holds"] else "-"))
    for h in record["holds"]:
        out.write("  %s %s by %s until %s\n" % (h["hold_id"], h["reason"], _clean(h["by"]),
                                                _when(h["until"])))
    observed = record["observed"]
    out.write("observed: %s\n" % ("-" if observed is None
                                  else json.dumps(observed, sort_keys=True)))
    return 0


# --- verbs added by later stories (LN-05 up, LN-06 down, LN-07 inventory, LN-15 import-protect/record) go below this line ---

def up_deps():
    """`laneup`'s deps, with this module's shared helpers (what the tests patch)."""
    from . import laneup
    deps = laneup.default_deps()
    deps.update(read_lanes=read_lanes, append=append_event, now=now)
    return deps


def cmd_up(args, out, err):
    from . import laneup
    if not require_conductor(err):
        return 2
    if not lanes.LANE_ID_RE.fullmatch(args.lane):
        return refuse(err, "not a lane id (PROJECT/NAME): %r" % args.lane)
    if not _BY_RE.fullmatch(args.by):
        return refuse(err, "--by must be an id (letters, digits, . _ -; at most 64)")
    if args.wait < 1:
        return refuse(err, "--wait must be at least 1 second")
    project, name = args.lane.split("/", 1)
    deps = up_deps()
    plan = laneup.plan(project, name, args.node, args.task, deps, by=args.by)
    if "refused" in plan:
        if args.json:
            _json(out, plan)
        else:
            err.write("gb lane: %s\n" % _clean(plan["detail"]))
        return refuse(err, "refused (%s)" % plan["refused"])
    result = laneup.run(plan, deps, dry_run=args.dry_run, wait_s=args.wait)
    if args.json:
        if result["exit"] == 0 and not args.dry_run:
            result["note"] = laneup.NOTE
        _json(out, result)
        return result["exit"]
    if args.dry_run:
        out.write("dry run: nothing appended\n")
        out.write("lane: %s\nnode: %s\npath: %s\nargv: %s\nttl_until: %s\n" % (
            result["lane"], result["node"] or "-", laneup.path_rule(plan),
            json.dumps(result["argv"]), _when(result["ttl_until"])))
        if result["exit"]:
            out.write("would fail at %s (%s)\n" % (result["step"], result["rule"]))
        return result["exit"]
    if result["exit"]:
        err.write("gb lane: up failed at %s (%s)%s\n" % (
            result["step"], result["rule"],
            (": " + _clean(result["detail"])) if result["detail"] else ""))
        if result["rollback"]:
            err.write("gb lane: rollback: %s\n" % result["rollback"])
        return 1
    out.write("lane %s up on %s: session %s in %s at %s\n" % (
        result["lane"], result["node"], result["session"], _clean(result["path"]),
        _clean(result["sha"])[:12]))
    out.write(laneup.NOTE + "\n")
    return 0


_PROTECT_RE = re.compile(
    r"(?:(?P<machine>[^:\s#]+):)?(?P<session>[^\s#:]+)(?:\s+until\s+(?P<date>\S+))?")


def _protect_line(body):
    """(machine or None, session, until epoch or 0) for a protect line without its comment; None if it does not parse.

    The date holds through the whole of its UTC day, as `gb lane hold --until` does.
    """
    match = _PROTECT_RE.fullmatch(body)
    if match is None:
        return None
    until = 0
    if match.group("date"):
        try:
            until = _until_epoch(match.group("date"))
        except ValueError:
            return None
    return match.group("machine"), match.group("session"), until


def _day(ts):
    if not isinstance(ts, int) or ts <= 0:
        return "-"
    try:
        return time.strftime("%Y-%m-%d", time.gmtime(ts))
    except (OverflowError, OSError, ValueError):
        return str(ts)


def cmd_import_protect(args, out, err):
    if not require_conductor(err):
        return 2
    if not _BY_RE.fullmatch(args.by):
        return refuse(err, "--by must be an id (letters, digits, . _ -; at most 64)")
    at = now()
    try:
        with open(args.file, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except UnicodeDecodeError:
        return refuse(err, "not a text file: %s" % _clean(args.file))
    live = lanes.live(read_lanes(at))
    planned = []
    seen = set()
    for raw in lines:
        text = raw.strip()
        if not text or text.startswith("#"):
            continue
        # The free-text reason after `#` is only ever printed here, never put on the bus.
        parsed = _protect_line(text.split("#", 1)[0].strip())
        if parsed is None:
            out.write("unmatched: %s\n" % _clean(text))
            continue
        machine, session, until = parsed
        if until and until <= at:
            out.write("expired: %s\n" % _clean(text))
            continue
        found = [lane for lane in sorted(live)
                 if live[lane]["session"] == session
                 and (machine is None or live[lane]["node"] == machine)]
        if not found:
            out.write("unmatched: %s\n" % _clean(text))
            continue
        for lane in found:
            if lane in seen:
                continue
            seen.add(lane)
            holds = live[lane]["holds"]
            if any(h["reason"] == "protect" and (h["until"] == 0 or h["until"] > at)
                   for h in holds):
                out.write("already protected: %s\n" % lane)
                continue
            planned.append((lane, until))
    for lane, until in planned:
        if args.dry_run:
            out.write("would hold %s (protect, until %s)\n" % (lane, _day(until)))
        else:
            append_event(lanes.hold_event(lane, by=args.by, reason="protect", until=until))
            out.write("held %s (protect, until %s)\n" % (lane, _day(until)))
    if args.dry_run:
        out.write("dry run: would import %d hold(s); nothing appended\n" % len(planned))
    else:
        out.write("imported %d hold(s)\n" % len(planned))
    return 0


def cmd_record(args, out, err):
    at = now()
    record = _lane_record(args.lane, err, at)
    if record is None:
        return 2
    live_holds = [h for h in record["holds"] if h["until"] == 0 or h["until"] > at]
    out.write("lane: %s\n" % _clean(record["lane"]))
    out.write("project: %s\n" % _clean(record["project"]))
    out.write("node: %s\n" % _clean(record["node"]))
    out.write("session: %s\n" % _clean(record["session"]))
    out.write("role: %s\n" % _clean(record["role"]))
    out.write("push: %s\n" % _clean(record["push"]))
    out.write("spec sha8: %s\n" % _clean(record["spec_sha8"]))
    out.write("state: %s\n" % _clean(record["state"]))
    out.write("placed at: %s\n" % _when(record["since"]))
    out.write("ttl: %s\n" % _day(record["ttl_until"]))
    if live_holds:
        for h in live_holds:
            out.write("hold: %s %s by %s until %s\n" % (
                h["hold_id"], h["reason"], _clean(h["by"]), _when(h["until"])))
    else:
        out.write("holds: -\n")
    observed = record["observed"]
    out.write("last observation: %s\n" % ("-" if observed is None
                                          else _clean(json.dumps(observed, sort_keys=True))))
    out.write("take down: gb lane down %s\n" % _clean(record["lane"]))
    return 0


def down_deps():
    """`lanedown`'s deps, with this module's shared helpers (what the tests patch)."""
    from . import lanedown
    deps = lanedown.default_deps()
    deps.update(read_lanes=read_lanes, append=append_event, now=now)
    return deps


def cmd_down(args, out, err):
    from . import lanedown
    if not require_conductor(err):
        return 2
    if not lanes.LANE_ID_RE.fullmatch(args.lane):
        return refuse(err, "not a lane id (PROJECT/NAME): %r" % args.lane)
    if not _BY_RE.fullmatch(args.by):
        return refuse(err, "--by must be an id (letters, digits, . _ -; at most 64)")
    if not lanedown.REASON_RE.fullmatch(args.reason):
        return refuse(err, "--reason must be a slug (a-z, 0-9, -; at most 64)")
    if args.wait < 1:
        return refuse(err, "--wait must be at least 1 second")
    result = lanedown.run(args.lane, down_deps(), by=args.by, reason=args.reason,
                          override_hold=args.override_hold, pin=args.pin, wait_s=args.wait)
    if "refused" in result:
        if args.json:
            _json(out, result)
        else:
            err.write("gb lane: %s\n" % _clean(result["detail"]))
        return refuse(err, "refused (%s)" % result["refused"])
    if args.json:
        _json(out, result)
    elif result["outcome"] == "reaped":
        out.write("reaped %s: freed %d bytes\n" % (result["lane"], result["freed_bytes"]))
    elif result["outcome"] == "held":
        err.write("gb lane: %s is held (%s)\n" % (result["lane"], result["rule"]))
    else:
        err.write("gb lane: down failed at %s (%s)\n" % (result["step"], result["rule"]))
    return result["exit"]


def _previous_drift(path):
    """What the last `--emit` saw; {} the first time or when the file does not parse."""
    try:
        with open(path, "rb") as handle:
            return json.loads(handle.read().decode("utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def cmd_inventory(args, out, err):
    from . import laneinventory, projects
    if args.emit and not require_conductor(err):
        return 2
    try:
        rows = laneinventory.gather(now(), bus.bus_path())
    except OSError as exc:
        return refuse(err, "could not read the inventory: %s" % exc)
    if args.emit:
        path = os.path.join(state_home(), laneinventory.DRIFT_FILE)
        to_emit, current = laneinventory.new_drift(rows, _previous_drift(path))
        for lane, drift_class in to_emit:
            append_event(lanes.drift_event(lane, drift_class=drift_class))
        projects._write_private(path, json.dumps(current, sort_keys=True).encode("utf-8"))
    shown = rows if args.all else [
        r for r in rows if r["state"] in lanes.LIVE_STATES or r["drift"]]
    if args.json:
        _json(out, shown)
    elif not shown:
        out.write("no lanes\n" if args.all else "no live or drifting lanes\n")
    else:
        _table(out, [("LANE", "STATE", "NODE", "PROJECT-STATE", "HOLDS", "DRIFT")] + [
            (_clean(r["lane"]), _clean(r["state"]), _clean(r["node"]), _clean(r["project_state"]),
             _clean(",".join(str(h.get("reason") or "?") for h in r["holds"])),
             ",".join(r["drift"]) or "-")
            for r in shown])
    return 0


# ----- the command line -------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(prog="gb lane", description="Lanes: holds and state.")
    sub = parser.add_subparsers(dest="verb", metavar="VERB")

    p = sub.add_parser("hold", help="keep a live lane from being taken down")
    p.add_argument("lane", metavar="LANE")
    p.add_argument("--by", required=True, metavar="WHO")
    p.add_argument("--reason", required=True, choices=lanes.HOLD_REASONS)
    p.add_argument("--until", metavar="YYYY-MM-DD", help="through the end of that UTC day")
    p.set_defaults(func=cmd_hold)

    p = sub.add_parser("unhold", help="release one hold")
    p.add_argument("lane", metavar="LANE")
    p.add_argument("hold_id", metavar="HOLD_ID")
    p.add_argument("--by", required=True, metavar="WHO")
    p.set_defaults(func=cmd_unhold)

    p = sub.add_parser("holds", help="every live hold, soonest expiry first")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_holds)

    p = sub.add_parser("list", help="live lanes")
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true", help="lanes in every state")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="one lane")
    p.add_argument("lane", metavar="LANE")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)

    # --- verbs added by later stories (LN-05 up, LN-06 down, LN-07 inventory, LN-15 import-protect/record) go below this line ---

    p = sub.add_parser("up", help="start a push: none lane (--resume is not built)")
    p.add_argument("lane", metavar="PROJECT/LANE")
    p.add_argument("--node", metavar="NODE", help="place only on this node")
    p.add_argument("--task", metavar="RELPATH", help="a task file in the repo, named in the prompt")
    p.add_argument("--by", default="conductor", metavar="WHO")
    p.add_argument("--dry-run", action="store_true", help="print the plan; append nothing")
    p.add_argument("--wait", type=int, default=180, metavar="SECS", help="per answer (default 180)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_up)

    p = sub.add_parser("import-protect", help="import a protect list as protect holds")
    p.add_argument("file", metavar="FILE")
    p.add_argument("--by", required=True, metavar="WHO")
    p.add_argument("--dry-run", action="store_true", help="print what would be held; append nothing")
    p.set_defaults(func=cmd_import_protect)

    p = sub.add_parser("record", help="print one lane's placement record (stdout only)")
    p.add_argument("lane", metavar="PROJECT/LANE")
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("down", help="take a lane down; a hold or an unsafe copy stops it")
    p.add_argument("lane", metavar="PROJECT/LANE")
    p.add_argument("--by", default="conductor", metavar="WHO")
    p.add_argument("--reason", default="requested", metavar="SLUG")
    p.add_argument("--override-hold", default="", metavar="HOLD_ID", help="needs --pin")
    p.add_argument("--pin", default="", metavar="PIN_ID", help="the alert pin the owner was shown")
    p.add_argument("--wait", type=int, default=180, metavar="SECS", help="per answer (default 180)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_down)

    p = sub.add_parser("inventory", help="lanes with their drift")
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true", help="also reaped lanes with no drift")
    p.add_argument("--emit", action="store_true",
                   help="append one lane-drift per new (lane, class); conductor only")
    p.set_defaults(func=cmd_inventory)

    return parser


def main(argv, out=None, err=None):
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    parser = build_parser()
    try:
        # argparse writes to the process streams and exits; both are turned back to the caller's.
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if args.verb is None:
        parser.print_help(err)
        return 2
    try:
        return args.func(args, out, err)
    except OSError as exc:
        err.write("gb lane: %s\n" % exc)
        return 1
