#!/usr/bin/env python3
"""swept_note_check: the release checklist's 9b row cannot claim more files swept than f3_gate sweeps.

    python3 tools/swept_note_check.py [ROOT]     exit 0 when the row's count holds, 1 when it does not
    python3 tools/swept_note_check.py --selftest

The 9b row of the public-release checklist (katra/tasks/2026-11-29-public-release-checklist-...md) says "Swept: N
files", where N is the union of tools/f3_gate.py's SWEPT_CODE, SWEPT_COMMENTS and SWEPT_DOCSTRINGS. This reads N
from the row and compares it with that union.

WHAT FAILS. N greater than the union: the note claims work the gate does not enforce. That is the dangerous drift,
and it is never right.

WHAT ONLY WARNS. N lower than the union by up to TOLERANCE files: the note is a few slices behind. A slice is a
separate change from the note's refresh, and an exact-equality rule would turn main red between them (and make every
slice edit the same checklist line, so parallel slices would conflict on it). Behind by MORE than TOLERANCE fails, so
the note cannot be left to rot.

The checklist lives in katra/, which the public cut leaves out; with no such file there is nothing to check and this
exits 0 saying so.

Stdlib only, Python 3.8.
"""
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import f3_gate  # noqa: E402

NOTE = "katra/tasks/2026-11-29-public-release-checklist-every-open-gate-and-its-owner.md"
TOLERANCE = 10
_SWEPT = re.compile(r"Swept:\s*(\d+)\s+files")


def union():
    return len(set(f3_gate.SWEPT_CODE) | set(f3_gate.SWEPT_COMMENTS) | set(f3_gate.SWEPT_DOCSTRINGS))


def check(root, have=None):
    """(exit code, message)."""
    have = union() if have is None else have
    path = os.path.join(root, NOTE)
    if not os.path.isfile(path):
        return 0, "swept_note_check: no checklist here (katra is not in this tree): nothing to check"
    with open(path, encoding="utf-8") as f:
        rows = [l for l in f.read().split("\n") if l.startswith("| 9b |")]
    if len(rows) != 1:
        return 1, "swept_note_check: expected one '| 9b |' row in the checklist, found %d" % len(rows)
    m = _SWEPT.search(rows[0])
    if not m:
        return 1, "swept_note_check: the 9b row has no 'Swept: N files' count"
    n = int(m.group(1))
    if n > have:
        return 1, "swept_note_check: the 9b row says %d files swept, f3_gate sweeps %d: the note overstates" % (n, have)
    if have - n > TOLERANCE:
        return 1, ("swept_note_check: the 9b row says %d files swept, f3_gate sweeps %d (more than %d ahead): "
                   "refresh the row" % (n, have, TOLERANCE))
    if n < have:
        return 0, "swept_note_check: ok, the row says %d, f3_gate sweeps %d (the row is %d behind, within %d)" % (
            n, have, have - n, TOLERANCE)
    return 0, "swept_note_check: ok, the row and f3_gate agree on %d swept files" % n


def selftest():
    with tempfile.TemporaryDirectory() as d:
        assert check(d)[0] == 0 and "nothing to check" in check(d)[1]
        p = os.path.join(d, NOTE)
        os.makedirs(os.path.dirname(p))

        def row(text):
            with open(p, "w", encoding="utf-8") as f:
                f.write("| 8 | x |\n| 9b | status. %s Left: 3 |\n" % text)
        row("Swept: 50 files (the union).")
        assert check(d, 50)[0] == 0 and "agree" in check(d, 50)[1]
        assert check(d, 55)[0] == 0 and "5 behind" in check(d, 55)[1]
        assert check(d, 50 + TOLERANCE)[0] == 0
        assert check(d, 50 + TOLERANCE + 1)[0] == 1, "too far behind must fail"
        assert check(d, 49)[0] == 1 and "overstates" in check(d, 49)[1], "an overstated note must fail"
        row("no count here")
        assert check(d, 5)[0] == 1 and "no 'Swept" in check(d, 5)[1]
        with open(p, "w", encoding="utf-8") as f:
            f.write("| 8 | x |\n")
        assert check(d, 5)[0] == 1, "a missing 9b row must fail"
    assert union() > 0
    return True


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--selftest"]:
        selftest()
        print("swept_note_check: selftest ok")
        return 0
    root = argv[0] if argv else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rc, msg = check(root)
    print(msg)
    return rc


if __name__ == "__main__":
    sys.exit(main())
