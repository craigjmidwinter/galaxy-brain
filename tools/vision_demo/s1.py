#!/usr/bin/env python3
"""s1.py: the scenario check for vision S1, "One conductor, three nodes".

S1 holds when, from the conductor's node, the conductor types into an agent on a macOS node, a Windows
node and a Linux runner, with no per-machine opt-in file. The acceptance decision (katra/decisions/
2026-12-09-gb-vision-acceptance-s1-s6.md, the S1 row) measures it this way: "The security steward's rig,
run at a named sha: 50/50 byte-exact per node; every refusal probe reads "refused"; the fleet kill stops
delivery in under 10 s, and a killed request never revives." None of that is measured yet: no node has
been reached from the conductor on a real machine, no byte has been delivered, and no refusal probe or
fleet kill has run. So this check reports what is measured, which today is nothing, and fails.

Usage:
  python3 tools/vision_demo/s1.py

Output is exactly one line, then exit 1:
  FAIL s1 nodes=0/3 exact=unmeasured refusals=unmeasured kill=unmeasured
`nodes=` counts the three nodes that have passed a delivery; `exact=`, `refusals=` and `kill=` stay
`unmeasured` until the security steward's rig measures them at a named sha. This script never prints
PASS: a PASS needs those measured numbers, and it measures none yet.
Standard library only; it runs nothing and writes nothing.
"""
import sys

NODES = 3


def result():
    """The one line and its exit code. Nothing is measured, so it is always FAIL."""
    line = "FAIL s1 nodes=0/%d exact=unmeasured refusals=unmeasured kill=unmeasured" % NODES
    return line, 1


def main(argv=None):
    if argv:
        print("usage: s1.py (no arguments)", file=sys.stderr)
        return 2
    line, rc = result()
    print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
