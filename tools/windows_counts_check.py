#!/usr/bin/env python3
"""windows_counts_check.py: docs/WINDOWS.md's numbers are RECOUNTED from its own status column, never trusted.

    python3 tools/windows_counts_check.py             exit 1 unless every stated number agrees with the table
    python3 tools/windows_counts_check.py --selftest  the check, proven against planted mismatches

The counts on that page were edited by hand and drifted three times in one day (2026-11-29). So the status
column (the third cell of each numbered row of the table) is counted here, and the page and the README must
say the same:

  * the opening sentence ("Of the N features below, **A work** on Windows, B work in part, C is broken, D are
    not built for Windows; E is unmeasured"): N, A, B, C, D, E;
  * the "**Counts:** A works, B partial, C broken, D n/a, E unknown." line;
  * the README's "A of N features work on Windows";
  * "the K brainstem suites already known to fail" in the ratchet paragraph, against the length of
    brainstem.failing_suites in tools/windows-baseline.json (the same kind of hand count).

A status other than works, partial, broken, n/a or unknown is a finding, as is a table with no rows. Nothing is
rewritten: a finding names the number to change.
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WINDOWS = os.path.join("docs", "WINDOWS.md")
README = "README.md"
BASELINE = os.path.join("tools", "windows-baseline.json")
STATUSES = ("works", "partial", "broken", "n/a", "unknown")
ROW = re.compile(r"^\|\s*(\d+)\s*\|(.*)$")


def _num(token):
    return 0 if token == "none" else int(token)


def table_counts(win):
    """({status: n}, [findings], rows): the status column, counted."""
    counts = dict.fromkeys(STATUSES, 0)
    bad, rows = [], 0
    for line in win.splitlines():
        m = ROW.match(line)
        if not m:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        rows += 1
        status = cells[2].replace("*", "").strip().lower()
        if status in counts:
            counts[status] += 1
        else:
            bad.append("row %s has the status %r (not one of %s)" % (m.group(1), cells[2], ", ".join(STATUSES)))
    return counts, bad, rows


def check(win, readme, baseline):
    """[finding]: every number the two documents state, against the table."""
    out = []
    counts, bad, rows = table_counts(win)
    out += bad
    if not rows:
        return out + ["docs/WINDOWS.md: no numbered table rows found"]
    flat = " ".join(win.split())
    want = "table: %d works, %d partial, %d broken, %d n/a, %d unknown (%d rows)" % (
        counts["works"], counts["partial"], counts["broken"], counts["n/a"], counts["unknown"], rows)

    def stated(label, pattern, expect, text=flat, where="docs/WINDOWS.md", source="the table has"):
        m = re.search(pattern, text)
        if not m:
            out.append("%s: cannot find %s (%s)" % (where, label, want))
        elif _num(m.group(1)) != expect:
            out.append("%s: %s says %s, %s %d (%s)" % (where, label, m.group(1), source, expect, want))

    stated("the opening sentence's total", r"Of the (\d+) features below", rows)
    stated("the opening sentence's works", r"\*\*(\d+) works?\*\* on Windows", counts["works"])
    stated("the opening sentence's partial", r"(\d+|none) works? in part", counts["partial"])
    stated("the opening sentence's broken", r"(\d+|none) (?:is|are) broken", counts["broken"])
    stated("the opening sentence's n/a", r"(\d+|none) (?:is|are) not built for Windows", counts["n/a"])
    stated("the opening sentence's unmeasured", r"(\d+|none) (?:is|are) unmeasured", counts["unknown"])
    m = re.search(r"\*\*Counts:\*\*\s*(\d+) works?, (\d+) partial, (\d+) broken, (\d+) n/a, (\d+) unknown\.", flat)
    if not m:
        out.append("docs/WINDOWS.md: cannot find the Counts line (%s)" % want)
    else:
        for label, got, exp in zip(("works", "partial", "broken", "n/a", "unknown"), m.groups(),
                                   (counts["works"], counts["partial"], counts["broken"], counts["n/a"],
                                    counts["unknown"])):
            if int(got) != exp:
                out.append("docs/WINDOWS.md: the Counts line says %s %s, the table has %d (%s)" % (got, label, exp, want))
    rflat = " ".join(readme.split())
    m = re.search(r"(\d+) of (\d+) features work on Windows", rflat)
    if not m:
        out.append("README.md: cannot find 'N of M features work on Windows' (%s)" % want)
    else:
        if int(m.group(1)) != counts["works"]:
            out.append("README.md: says %s of %s features work on Windows, the table has %d work (%s)" % (
                m.group(1), m.group(2), counts["works"], want))
        if int(m.group(2)) != rows:
            out.append("README.md: says %s of %s, the table has %d rows (%s)" % (m.group(1), m.group(2), rows, want))
    try:
        listed = len(baseline["brainstem"]["failing_suites"])
    except (KeyError, TypeError):
        return out + ["tools/windows-baseline.json: no brainstem.failing_suites list"]
    stated("the ratchet paragraph's suite count", r"the (\d+) brainstem suites already known to fail", listed,
           source="tools/windows-baseline.json lists")
    return out


def load():
    def read(p):
        with open(os.path.join(ROOT, p), encoding="utf-8") as f:
            return f.read()
    return read(WINDOWS), read(README), json.loads(read(BASELINE))


def selftest():
    win, readme, base = load()
    clean = check(win, readme, base)
    assert clean == [], clean
    counts, _bad, rows = table_counts(win)
    assert rows == sum(counts.values()) and rows > 0, (rows, counts)

    def planted(name, w=None, r=None, b=None, want=""):
        got = check(win if w is None else w, readme if r is None else r, base if b is None else b)
        assert got and any(want in g for g in got), (name, want, got)

    works = counts["works"]
    planted("the Counts line", w=win.replace("**Counts:** %d works" % works, "**Counts:** %d works" % (works + 1), 1),
            want="the Counts line says")
    planted("the opening works", w=re.sub(r"\*\*%d works?\*\*" % works, "**%d work**" % (works + 1), win, 1),
            want="the opening sentence's works")
    planted("the opening total", w=re.sub(r"Of the %d features" % rows, "Of the %d features" % (rows + 1), win, 1),
            want="the opening sentence's total")
    planted("the opening n/a", w=re.sub(r"(\d+) are\s+not built", lambda m: "%d are not built" % (int(m.group(1)) + 1), win, 1),
            want="the opening sentence's n/a")
    planted("README works", r=re.sub(r"\b%d of %d features" % (works, rows), "%d of %d features" % (works + 1, rows), readme, 1),
            want="README.md: says")
    planted("README total", r=re.sub(r"\b%d of %d features" % (works, rows), "%d of %d features" % (works, rows + 1), readme, 1),
            want="README.md: says")
    planted("a status flipped in the table (the prose now disagrees)",
            w=win.replace("| **works** |", "| partial |", 1), want="says")
    planted("an invented status", w=win.replace("| **works** |", "| mostly |", 1), want="not one of")
    planted("the ratchet's suite count", b={"brainstem": {"failing_suites": ["a"]}}, want="the ratchet paragraph")
    planted("no table", w="# nothing\n", want="no numbered table rows")
    planted("the Counts line removed", w=re.sub(r"\*\*Counts:\*\*[^\n]*\n", "", win), want="cannot find the Counts line")
    print("windows_counts_check selftest: ok (%d rows counted, the clean tree agrees, 11 planted mismatches caught)" % rows)
    return 0


def main(argv):
    if "--selftest" in argv:
        return selftest()
    win, readme, base = load()
    found = check(win, readme, base)
    counts, _bad, rows = table_counts(win)
    for f in found:
        print(f)
    if found:
        print("windows_counts_check: %d finding(s); the status column is the source" % len(found))
        return 1
    print("windows_counts_check: ok (%d rows: %d works, %d partial, %d broken, %d n/a, %d unknown; the opening "
          "sentence, the Counts line, the README and the ratchet paragraph agree)" % (
              rows, counts["works"], counts["partial"], counts["broken"], counts["n/a"], counts["unknown"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
