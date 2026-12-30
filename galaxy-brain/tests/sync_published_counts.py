#!/usr/bin/env python3
"""Rewrite the published test counts so `tests/test_published_claims.py` passes.

WHY THIS EXISTS. FOUR surfaces state the suite's size — `site/index.html`, which is the
landing page strangers see, one live claim in `README.md`, and an APPROXIMATE one in
`AGENTS.md`'s setup block; and the front page of the whole repository, one level up. All are guarded, because
a number on a front page is more persuasive than prose and letting it rot is worse than never
printing it. But the guard only *detects*; somebody still has to edit two files, and adding a
single test makes both stale.

That cost is not theoretical. Between 2026-08-25's cherry-pick and four branch rebases it was
paid five times, and every one of those rebases conflicted on exactly these lines — a guard
against one kind of drift was manufacturing a different kind of friction. So: one command.

    python3 tests/sync_published_counts.py            # rewrite every surface
    python3 tests/sync_published_counts.py --check    # report, change nothing (exit 1 if stale)

It deliberately does NOT touch the dated capture block in README (`Ran N tests in T`). That
block records what one run printed on a stated date; force-syncing a record to the present is
how a capture stops being evidence. Re-run the suite and paste it if you want it current.
"""
from __future__ import annotations

import os
import re
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(REPO, "site", "index.html")
README = os.path.join(REPO, "README.md")
AGENTS = os.path.join(REPO, "AGENTS.md")
#: The front page of the whole repository. 0.2.1 went out with a stale number there: nothing read it.
FRONT = os.path.join(os.path.dirname(REPO), "README.md")

#: The site's number and the word are split across a line break by the markup.
SITE_RE = re.compile(r"(?P<pre>>)(?P<n>\d[\d,]{2,6})(?P<post>\s*(?:</span>)?\s*\n?\s*tests)")
#: README's single LIVE claim. The capture block is intentionally not matched.
README_RE = re.compile(r"(?P<pre>\*\*)(?P<n>\d[\d,]*)(?P<post> tests pass\*\* on this machine today)")
#: The front page's claim, written with a thousands comma.
FRONT_RE = re.compile(r"(?P<pre>)(?P<n>\b\d[\d,]*)(?P<post> tests in galaxy-brain\b)")
#: AGENTS.md states the size APPROXIMATELY — it orients a new reader, it is not a claim about
#: today. So it is rounded to the nearest hundred rather than tracked exactly, and the guard
#: checks the rounding rather than the number. It read `~1500` while the suite ran 1,718, a 15%
#: understatement, and was found by a Codex session reading AGENTS.md for the first time —
#: which is exactly the reader it exists for, and exactly the drift the other two are guarded
#: against. A third copy of a number is a third thing to drift.
AGENTS_RE = re.compile(r"(?P<pre>\(~)(?P<n>\d[\d,]*)(?P<post> tests, about \d+ min[^)]*\))")


def approximate(n):
    """The nearest hundred — what `~N` in AGENTS.md is supposed to mean."""
    return int(round(n / 100.0)) * 100


def discovered_count():
    """How many tests `unittest` finds. Absolute start dir on purpose.

    A relative `"tests"` happens to work from another directory too — unittest falls back to
    importing it as a package once `top_level_dir` is on `sys.path` — but relying on a
    fallback nobody wrote down is how a tool breaks when someone runs it from elsewhere.
    """
    suite = unittest.defaultTestLoader.discover(
        os.path.join(REPO, "tests"), top_level_dir=REPO)

    def count(item):
        if isinstance(item, unittest.TestSuite):
            return sum(count(child) for child in item)
        return 1

    return count(suite)


def apply_to(path, pattern, actual, check_only, form="{:d}"):
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    matches = list(pattern.finditer(text))
    if not matches:
        return None, "no count found — the surface changed shape; fix this script or the guard"
    stale = [m for m in matches if int(m.group("n").replace(",", "")) != actual]
    if not stale:
        return False, "already %d" % actual
    if check_only:
        return True, "STALE: says %s, should be %d" % (stale[0].group("n"), actual)
    new = pattern.sub(lambda m: m.group("pre") + form.format(actual) + m.group("post"), text)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(new)
    return True, "updated %s -> %d" % (stale[0].group("n"), actual)


def main(argv):
    check_only = "--check" in argv[1:]
    actual = discovered_count()
    changed = False
    broken = False
    # Each surface carries the number it is supposed to state: the published claims track
    # the suite exactly, AGENTS.md states it to the nearest hundred because it says "~".
    surfaces = ((SITE, SITE_RE, actual, "{:d}"),
                (README, README_RE, actual, "{:d}"),
                (FRONT, FRONT_RE, actual, "{:,d}"),
                (AGENTS, AGENTS_RE, approximate(actual), "{:d}"))
    for path, pattern, target, form in surfaces:
        did, message = apply_to(path, pattern, target, check_only, form)
        print("%-18s %s" % (os.path.relpath(path, REPO), message))
        if did is None:
            broken = True
        elif did:
            changed = True
    if broken:
        return 2
    if check_only and changed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
