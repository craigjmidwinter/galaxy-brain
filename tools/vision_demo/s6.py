#!/usr/bin/env python3
"""s6.py: the scenario check for vision S6, "Safe and unattended".

S6 holds when links are pinned TLS with no tunnel, the legacy token is gone, and a dead session is
restarted by code. The acceptance decision (katra/decisions/2026-12-09-gb-vision-acceptance-s1-s6.md, the
S6 row) measures it this way: "S1 still green with the tunnels down. An impostor at the conductor's
address gets no bearer. A killed agent process is back within 2 min with a `session-restarted` line and no
conductor turn. A stranger following only the public docs reproduces S1 on two machines." None of that is
measured yet: S1 is not green, no tunnel has been taken down, no impostor has been tried, no killed agent
has been restarted, and no stranger has reproduced anything. So this check reports what is measured,
which today is nothing, and fails.

Usage:
  python3 tools/vision_demo/s6.py

Output is exactly one line, then exit 1:
  FAIL s6 tls=<off|on> legacy=<present|absent> restart=unmeasured stranger=unmeasured
`tls=on` only when `<GB_STATE>/tls/require` exists; `legacy=present` only when `<GB_STATE>/token` exists.
Both are existence checks only: the files are never opened or read. `GB_STATE` resolves the way
galaxy-brain's state home does: the `GB_STATE` variable, else `FABRIC_STATE`, else `~/.fabric`.
`restart=` and `stranger=` stay `unmeasured` until a dead session is timed back and a stranger reproduces
S1. This script never prints PASS: a PASS needs those measured numbers, and it measures none yet.
Standard library only; it runs nothing and writes nothing.
"""
import os
import sys

DEFAULT_STATE = "~/.fabric"


def state_home(env=None):
    """galaxy-brain's state home: GB_STATE, else FABRIC_STATE, else ~/.fabric (see galaxybrain.state_home)."""
    env = os.environ if env is None else env
    return os.path.abspath(os.path.expanduser(env.get("GB_STATE") or env.get("FABRIC_STATE") or DEFAULT_STATE))


def result(tls_required, legacy_token):
    """The one line and its exit code. Nothing is measured, so it is always FAIL whatever the files are."""
    line = "FAIL s6 tls=%s legacy=%s restart=unmeasured stranger=unmeasured" % (
        "on" if tls_required else "off", "present" if legacy_token else "absent")
    return line, 1


def main(argv=None):
    if argv:
        print("usage: s6.py (no arguments)", file=sys.stderr)
        return 2
    home = state_home()
    line, rc = result(os.path.exists(os.path.join(home, "tls", "require")),
                      os.path.exists(os.path.join(home, "token")))
    print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
