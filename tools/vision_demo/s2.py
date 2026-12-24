#!/usr/bin/env python3
"""s2.py: the scenario check for vision S2, "Nodes talk back".

S2 holds when turn endings from three nodes reach the conductor's bus without pane polling:
20 turn ends per node, each on the conductor's bus within WINDOW seconds (default 30) of the
turn ending, and 10 of 10 runner->conductor round trips. This script reads the conductor's bus
and says whether that is what the bus shows. Standard library only; it reads one file and
writes nothing.

Usage:
  python3 tools/vision_demo/s2.py --bus PATH [--window 30] [--since ISO]
      --node ROLE=ORIGIN [--node ROLE=ORIGIN ...] [--roundtrip-role runner]

ROLE is the label printed in the result; ORIGIN is the `origin` the conductor's mirror stamps
on that node's lines (galaxybrain/federation.py `mirrored_line`). Three nodes are needed for a
PASS. The round trips are counted for the node whose role is --roundtrip-role (default runner).
Role labels come from the command line only, so no fleet host name lives in this file.

Output is exactly one line, then exit 0 on PASS and 1 on FAIL:
  PASS s2 <role>=N/20 ... roundtrip=N/10 p95=Xs
PASS is printed only when every count meets its target AND latency was measured. A field that
could not be measured prints `?`. It never prints PASS without measured numbers.

WHAT THE BUS CARRIES, read from brainstem/schema/events.md and brainstem/bin/stem-hook:
  * A turn end is state `done` ("a turn ended"; stem-hook Stop, stem-codex-hook Stop). `idle`
    is the composer coming back after it, so counting it too would count one turn twice.
  * `ts` is the ORIGIN's clock, integer epoch seconds, set by the hook when the turn ended.
    The mirror copies a line verbatim plus `origin` and `origin_offset` (a byte offset, not a
    time), so today a mirrored line carries NO conductor-side receive time. Latency is then
    UNMEASURED: arrivals are counted, p95 prints `?`, and the result is FAIL. A line that does
    carry a receive time in RECV_KEYS (epoch seconds, conductor clock) is measured as
    receive - ts, and only a turn end with 0 <= latency <= WINDOW counts.
  * A round trip is the runner's `send-requested` (written on the runner's bus, mirrored here
    with the runner's `origin`) answered by the conductor's own `send-request-outcome` with the
    same `rid`, `outcome` `sent`, written locally (no `origin`).
"""
import argparse
import datetime
import json
import math
import sys

TURN_END = "done"
RECV_KEYS = ("recv_ts",)    # a conductor-side receive time; nothing stamps one today (see above)
TURN_TARGET = 20
ROUNDTRIP_TARGET = 10
NODES_NEEDED = 3


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def read_bus(path):
    """Every JSON object on the bus. Lines split on "\\n" only (a U+2028 inside a JSON string
    is not a line break); a line that does not parse to an object is skipped."""
    with open(path, "rb") as fh:
        data = fh.read()
    out = []
    for raw in data.split(b"\n"):
        if not raw.strip():
            continue
        try:
            ev = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


def recv_time(ev):
    for k in RECV_KEYS:
        if _num(ev.get(k)):
            return ev[k]
    return None


def p95(values):
    """Nearest-rank 95th percentile."""
    s = sorted(values)
    return s[max(0, math.ceil(0.95 * len(s)) - 1)]


def parse_since(text):
    if text is None:
        return None
    dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def evaluate(events, nodes, window, since=None, roundtrip_role="runner"):
    """(passed, line). `nodes` is a list of (role, origin)."""
    by_origin = {o: r for r, o in nodes}
    counts = {r: 0 for r, _ in nodes}
    latencies = []
    unmeasured = False
    requests = {}
    sent_rids = set()
    rt_origin = dict(nodes).get(roundtrip_role)

    for ev in events:
        ts = ev.get("ts")
        if since is not None and not (_num(ts) and ts >= since):
            continue
        state = ev.get("state")
        origin = ev.get("origin")
        if state == TURN_END and origin in by_origin and _num(ts):
            rt = recv_time(ev)
            if rt is None:
                unmeasured = True
                counts[by_origin[origin]] += 1
            elif 0 <= rt - ts <= window:
                latencies.append(rt - ts)
                counts[by_origin[origin]] += 1
        elif state == "send-requested" and rt_origin is not None and origin == rt_origin:
            rid = ev.get("rid")
            if isinstance(rid, str) and rid:
                requests[rid] = True
        elif state == "send-request-outcome" and "origin" not in ev and ev.get("outcome") == "sent":
            rid = ev.get("rid")
            if isinstance(rid, str) and rid:
                sent_rids.add(rid)

    roundtrips = len(set(requests) & sent_rids)
    measured = bool(latencies) and not unmeasured
    p95_text = ("%.1fs" % p95(latencies)) if measured else "?"
    passed = (len(nodes) >= NODES_NEEDED and measured
              and all(c >= TURN_TARGET for c in counts.values())
              and roundtrips >= ROUNDTRIP_TARGET)
    fields = ["%s=%d/%d" % (r, min(counts[r], TURN_TARGET), TURN_TARGET) for r, _ in nodes]
    fields.append("roundtrip=%d/%d" % (min(roundtrips, ROUNDTRIP_TARGET), ROUNDTRIP_TARGET))
    fields.append("p95=%s" % p95_text)
    return passed, "%s s2 %s" % ("PASS" if passed else "FAIL", " ".join(fields))


def node_arg(text):
    role, sep, origin = text.partition("=")
    if not sep or not role or not origin:
        raise argparse.ArgumentTypeError("expected ROLE=ORIGIN, got %r" % text)
    return role, origin


def main(argv=None):
    ap = argparse.ArgumentParser(description="vision S2: nodes talk back (read-only)")
    ap.add_argument("--bus", required=True, help="the conductor's events.jsonl")
    ap.add_argument("--window", type=float, default=30.0, help="seconds from turn end to arrival")
    ap.add_argument("--since", help="ISO time; only lines whose ts is at or after it")
    ap.add_argument("--node", type=node_arg, action="append", default=[], metavar="ROLE=ORIGIN")
    ap.add_argument("--roundtrip-role", default="runner")
    a = ap.parse_args(argv)
    roles = [r for r, _ in a.node]
    if len(set(roles)) != len(roles):
        ap.error("a role is given twice")
    try:
        since = parse_since(a.since)
    except ValueError:
        ap.error("--since is not an ISO time: %r" % a.since)
    try:
        events = read_bus(a.bus)
    except OSError as e:
        print("FAIL s2 cannot read bus: %s" % e.strerror)
        return 1
    passed, line = evaluate(events, a.node, a.window, since, a.roundtrip_role)
    print(line)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
