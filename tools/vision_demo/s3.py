#!/usr/bin/env python3
"""s3.py: the scenario check for vision S3, "Agent to agent".

S3 holds when an agent on one node asks an agent on another node a question by address
(`session@node`) and gets the answer, and the conductor's bus shows both legs. The acceptance decision
(katra/decisions/2026-12-09-gb-vision-acceptance-s1-s6.md, the S3 row) measures it this way: "20/20 round
trips. The bus has request, accepted and outcome lines for each leg, with no message text. An unlisted
pair, an unsigned line, an impostor at a peer's address and a protected session are each refused." None
of that is measured yet: no round trip has run between two real nodes, and no refusal probe has run. So
this check reports what is measured, which today is nothing, and fails.

Usage:
  python3 tools/vision_demo/s3.py

Output is exactly one line, then exit 1:
  FAIL s3 roundtrips=0/20 refusals=unmeasured
`roundtrips=` counts the agent-to-agent round trips measured on real nodes; `refusals=` stays
`unmeasured` until the refusal probes (unlisted pair, unsigned line, impostor, protected session) run.
This script never prints PASS: a PASS needs those measured numbers, and it measures none yet.
Standard library only; it runs nothing and writes nothing.
"""
import sys

ROUNDTRIPS = 20


def result():
    """The one line and its exit code. Nothing is measured, so it is always FAIL."""
    line = "FAIL s3 roundtrips=0/%d refusals=unmeasured" % ROUNDTRIPS
    return line, 1


def main(argv=None):
    if argv:
        print("usage: s3.py (no arguments)", file=sys.stderr)
        return 2
    line, rc = result()
    print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
