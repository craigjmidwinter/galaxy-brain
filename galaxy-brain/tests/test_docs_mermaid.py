"""Mermaid blocks in docs/ must not contain the syntax GitHub rejects.

WHY THIS EXISTS. `docs/ARCHITECTURE.md` shipped ten diagrams that a purpose-built structural
linter passed and GitHub then refused to render — one of them, anyway. The cause was a
**semicolon inside an unquoted sequenceDiagram note**: mermaid treats `;` as a statement
separator, so the note ended early and the remainder was parsed as a message expecting an
arrow. The linter had checked colons and never thought about semicolons.

The lesson is the general one: a diagram is only verified when a renderer has rendered it, and
until this repo has one in CI, this test pins the specific failure that was actually observed
rather than pretending to be a parser.
"""
from __future__ import annotations

import glob
import os
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def mermaid_lines():
    """(path, lineno, text) for every line inside a ```mermaid fence under the repo."""
    found = []
    # Recursive under docs/ on purpose: nineteen papers moved to docs/notes/ on 2026-08-25
    # and a non-recursive glob would have silently narrowed this guard's reach. None of them
    # carries a diagram today — the point is that adding one later is still checked.
    for path in sorted(glob.glob(os.path.join(REPO, "docs", "*.md"))
                       + glob.glob(os.path.join(REPO, "docs", "*", "*.md"))
                       + glob.glob(os.path.join(REPO, "*.md"))):
        inside = False
        with open(path, "r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, 1):
                stripped = line.strip()
                if stripped.startswith("```mermaid"):
                    inside = True
                    continue
                if inside and stripped.startswith("```"):
                    inside = False
                    continue
                if inside:
                    found.append((os.path.relpath(path, REPO), number, line.rstrip("\n")))
    return found


class TestMermaidRenders(unittest.TestCase):

    def test_there_are_diagrams_to_check(self):
        """A silent zero-scan would make every other assertion here vacuous."""
        self.assertTrue(mermaid_lines(), "no mermaid blocks found — did the fences change?")

    def test_no_semicolon_outside_a_quoted_label(self):
        """`;` is a mermaid statement separator. Inside `"..."` it is text; outside it truncates.

        This is the exact break GitHub reported on ARCHITECTURE.md 5b.
        """
        bad = []
        for path, number, text in mermaid_lines():
            if ";" not in text:
                continue
            # A label/edge-text quote makes it literal. Count quotes before the first `;`.
            before = text[:text.index(";")]
            if before.count('"') % 2 == 0:      # not inside a quoted run
                bad.append("%s:%d %s" % (path, number, text.strip()[:100]))
        self.assertEqual([], bad,
                         "semicolon outside a quoted label truncates the statement:\n"
                         + "\n".join(bad))
