#!/usr/bin/env python3
"""windows_ratchet.py — the Windows CI cell is non-blocking for KNOWN debt, blocking for NEW breakage.

A maintainer's ruling, 2026-10-23: suite-windows stops failing main for the 17 brainstem suites
that have never passed on Windows, but it must not go silent.

  * Every push still runs every layer on Windows and reports '<N> of <M> suites failing'.
  * The job FAILS (red, blocking) when anything gets worse than the recorded baseline in
    tools/windows-baseline.json:
      - a brainstem suite fails that is NOT in the baseline list (checked by NAME, so a
        new break cannot hide behind an old fix that keeps the count at 17);
      - galaxy-brain has more test failures than its baseline;
      - a layer that passes in the baseline (minds-eye) fails;
      - a layer's log carries no result line at all (it crashed or never ran).
  * An improvement passes and says which baseline entry to remove. The flag comes off when
    the brainstem list is empty: katra task 'windows-portability-of-brainstem'.

Usage: windows_ratchet.py --baseline tools/windows-baseline.json \\
           --brainstem B.log --galaxy-brain G.log --minds-eye M.log --boundary X.log
Each log is a step's combined output with a final 'exit=<code>' line.
"""
import argparse
import json
import os
import re
import sys

SUMMARY_FAIL = re.compile(r"(\d+) of (\d+) FAILED: ([^\n]*)")
SUMMARY_OK = re.compile(r"all green\D+(\d+) suites")
UNITTEST_FAIL = re.compile(r"FAILED \(([^)]*)\)")
UNITTEST_OK = re.compile(r"(?m)^OK(?: \(.*\))?\s*$")
EXIT = re.compile(r"(?m)^exit=(\d+)\s*$")


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def exit_code(text):
    m = EXIT.findall(text)
    return int(m[-1]) if m else None


def brainstem_result(text):
    """(failing suite names, total) or None when the suite printed no summary."""
    m = SUMMARY_FAIL.findall(text)
    if m:
        n, total, names = m[-1]
        names = names.split("·")[0]          # drop ' · transport tcp'
        failing = sorted(x for x in names.split() if x)
        return failing, int(total)
    m = SUMMARY_OK.findall(text)
    if m:
        return [], int(m[-1])
    return None


def unittest_failures(text):
    """failures + errors, 0 for OK, or None when there is no result line."""
    m = UNITTEST_FAIL.findall(text)
    if m:
        counts = dict(re.findall(r"(\w+)=(\d+)", m[-1]))
        return int(counts.get("failures", 0)) + int(counts.get("errors", 0))
    if UNITTEST_OK.search(text):
        return 0
    return None


def judge(baseline, logs):
    """(ok, lines). `logs` maps layer -> log text."""
    lines, ok = [], True

    def bad(msg):
        nonlocal ok
        ok = False
        lines.append("REGRESSION: " + msg)

    want = baseline["brainstem"]
    res = brainstem_result(logs.get("brainstem", ""))
    if res is None:
        bad("brainstem printed no suite summary (it crashed or never ran)")
    else:
        failing, total = res
        known = set(want["failing_suites"])
        lines.append("brainstem: %d of %d suites failing on Windows (baseline %d)"
                     % (len(failing), total, len(known)))
        new = sorted(set(failing) - known)
        if new:
            bad("brainstem suites newly failing on Windows: %s" % ", ".join(new))
        fixed = sorted(known - set(failing))
        if fixed:
            lines.append("IMPROVED: now passing on Windows, remove from the baseline: %s"
                         % ", ".join(fixed))
    for layer in ("galaxy-brain", "minds-eye"):
        cap = baseline[layer]["max_failures"]
        n = unittest_failures(logs.get(layer, ""))
        if n is None:
            bad("%s printed no unittest result (it crashed or never ran)" % layer)
            continue
        lines.append("%s: %d failing test(s) (baseline at most %d)" % (layer, n, cap))
        if n > cap:
            bad("%s has %d failing test(s), more than the baseline %d" % (layer, n, cap))
    bnd = exit_code(logs.get("boundary", ""))
    if bnd is None:
        bad("the boundary gate printed no exit code")
    elif bnd == 0:
        lines.append("boundary gate: passes on Windows%s"
                     % (" (IMPROVED: set boundary.may_fail to false)"
                        if baseline["boundary"]["may_fail"] else ""))
    elif baseline["boundary"]["may_fail"]:
        lines.append("boundary gate: fails on Windows (known; baseline)")
    else:
        bad("the boundary gate fails on Windows")
    return ok, lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--baseline", required=True)
    for layer in ("brainstem", "galaxy-brain", "minds-eye", "boundary"):
        ap.add_argument("--" + layer, required=True)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    with open(a.baseline, encoding="utf-8") as f:
        baseline = json.load(f)
    logs = {k: read(getattr(a, k.replace("-", "_")))
            for k in ("brainstem", "galaxy-brain", "minds-eye", "boundary")}
    ok, lines = judge(baseline, logs)
    out = "\n".join(lines + ["", "windows ratchet: %s" % ("OK (no new breakage)" if ok
                                                          else "FAILED (new breakage)")])
    print(out)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("### Windows (experimental)\n\n```\n%s\n```\n" % out)
    return 0 if ok else 1


def selftest():
    base = {"brainstem": {"failing_suites": ["a", "b"]},
            "galaxy-brain": {"max_failures": 1}, "minds-eye": {"max_failures": 0},
            "boundary": {"may_fail": True}}
    good = {"brainstem": "2 of 45 FAILED: a b · transport tcp\nexit=1\n",
            "galaxy-brain": "Ran 9 tests\n\nFAILED (failures=1, skipped=3)\nexit=1\n",
            "minds-eye": "Ran 3 tests\n\nOK\nexit=0\n", "boundary": "boundaries: FAILED\nexit=1\n"}
    assert judge(base, good)[0], judge(base, good)
    worse = dict(good, brainstem="2 of 45 FAILED: a c · transport tcp\nexit=1\n")
    ok, lines = judge(base, worse)
    assert not ok and any("newly failing on Windows: c" in l for l in lines), lines
    assert any("remove from the baseline: b" in l for l in lines), "a swap is seen both ways"
    assert not judge(base, dict(good, **{"galaxy-brain": "FAILED (failures=1, errors=1)\nexit=1"}))[0]
    assert not judge(base, dict(good, **{"minds-eye": "FAILED (failures=1)\nexit=1"}))[0]
    assert not judge(base, dict(good, brainstem="Traceback ...\nexit=1\n"))[0], "no summary"
    assert not judge(base, dict(good, **{"minds-eye": "exit=1\n"}))[0], "no result line"
    better = dict(good, brainstem="1 of 45 FAILED: a · transport tcp\nexit=1\n")
    ok, lines = judge(base, better)
    assert ok and any("remove from the baseline: b" in l for l in lines), lines
    green = dict(good, brainstem="all green — 45 suites · transport tcp\nexit=0\n",
                 boundary="exit=0\n")
    ok, lines = judge(base, green)
    assert ok and any("IMPROVED" in l for l in lines), lines
    print("selftest ok")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    sys.exit(main())
