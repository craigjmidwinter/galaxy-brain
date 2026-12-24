#!/usr/bin/env python3
"""s5.py: the scenario check for vision S5, "Lanes that scale".

S5 holds when six lane containers come up on one docker host and pass the isolation probes, four
cloud machines come up and go, and the spend is measured against the cap. None of that is measured
yet: the docker provider exists (galaxy-brain/galaxybrain/cloud/docker.py, default off), but no lane
has been started on a real host, no probe has run, and no cloud machine or spend has been measured
for this scenario. So this check reports what is measured, which today is nothing, and fails.

Usage:
  python3 tools/vision_demo/s5.py

Output is exactly one line, then exit 1:
  FAIL s5 docker=<absent|found> lanes=0/6 cloud=0/4 spend=unmeasured
`docker=` says only whether a `docker` program is on PATH: it is looked up, never run. This script
never prints PASS: a PASS needs measured lane, cloud and spend numbers, and it measures none yet.
Standard library only; it runs nothing and writes nothing.
"""
import shutil
import sys

LANES, CLOUD = 6, 4


def result(docker_on_path):
    """The one line and its exit code. Nothing is measured, so it is FAIL whatever is on PATH."""
    line = "FAIL s5 docker=%s lanes=0/%d cloud=0/%d spend=unmeasured" % ("found" if docker_on_path else "absent", LANES, CLOUD)
    return line, 1


def main(argv=None):
    if argv:
        print("usage: s5.py (no arguments)", file=sys.stderr)
        return 2
    line, rc = result(shutil.which("docker") is not None)
    print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
