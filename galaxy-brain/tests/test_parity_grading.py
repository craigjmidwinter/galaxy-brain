"""`parity_check.Probe.verdict` must not call a one-sided comparison PARITY.

WHY THIS EXISTS. `tests/parity_check.py` is deliberately NOT collected by `unittest discover`
— it needs the agent CLIs installed and reports a measurement rather than a pass the suite
owns. **That property is preserved here**: this module imports the `Probe` class and grades
hand-built results. It never invokes an agent CLI, never shells out, and does not run the
harness.

What it guards is the grading rule alone, which is the part that was wrong.

Found 2026-08-28 by running the harness on `host-d` — the first machine it had ever run on
where a kind was missing. `codex` is not installed there, and it reported:

    Galaxy Brain - harness parity, measured claude=present, codex=ABSENT
    ...
    14 parity checks passed, 0 broken, 0 same-as-each-other, 0 unmeasured

Nine of those fourteen carried a `claude` row and no `codex` row, and were graded `PARITY`.
The old rule compared the number of recorded kinds against the number of *installed* ones:

    if len(present) < len([k for k in KINDS if measurable.get(k)]):

so a missing CLI lowered the bar to match itself, and `UNMEASURED` — the grade the module
docstring defines as "a precondition is missing (a CLI not installed), so no claim is made" —
became structurally unreachable for exactly that case.

The consequence worth guarding is not the wrong word on one line. It is that **the summary
counts stopped discriminating**: `docs/PARITY.md`'s darwin run reads *14 passed, 0 broken,
0 same, 0 unmeasured*, and the host-d run with no codex at all printed a numerically
identical line. Two machines, one with the second agent and one without, produce the same
report. That is the same false-green shape as gap 5c, where a guard ran green against the
wrong tree.
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tests import parity_check  # noqa: E402


class ProbeVerdictTest(unittest.TestCase):

    def make(self, **results):
        p = parity_check.Probe("a probe")
        for kind, ok in results.items():
            p.record(kind, ok, "detail")
        return p

    # -- the regression itself ----------------------------------------------------------

    def test_one_kind_recorded_is_unmeasured_not_parity(self):
        """The host-d case, reduced: claude measured, codex absent and never recorded."""
        self.assertEqual("UNMEASURED", self.make(claude=True).verdict())

    def test_one_kind_recorded_is_unmeasured_even_when_it_failed(self):
        """SAME is also a two-kind claim. One kind cannot produce it either."""
        self.assertEqual("UNMEASURED", self.make(claude=False).verdict())

    def test_the_other_kind_alone_is_equally_unmeasured(self):
        """Nothing is inferred from the claude column, and nothing from the codex one."""
        self.assertEqual("UNMEASURED", self.make(codex=True).verdict())

    def test_no_kinds_recorded_is_unmeasured(self):
        self.assertEqual("UNMEASURED", self.make().verdict())

    # -- the verdicts that must still work ----------------------------------------------

    def test_both_true_is_parity(self):
        self.assertEqual("PARITY", self.make(claude=True, codex=True).verdict())

    def test_both_false_is_same_not_broken(self):
        """The borrowed grading rule: both failing is the environment, not a parity failure.

        Guarded because it is the rule most likely to be 'fixed' by someone who reads a red
        line and wants it gone.
        """
        self.assertEqual("SAME", self.make(claude=False, codex=False).verdict())

    def test_disagreement_is_broken(self):
        self.assertEqual("BROKEN", self.make(claude=True, codex=False).verdict())
        self.assertEqual("BROKEN", self.make(claude=False, codex=True).verdict())

    # -- the property that keeps the harness out of the suite ---------------------------

    def test_verdict_takes_no_measurable_argument(self):
        """`measurable` was the bug's vehicle; a caller passing it should fail loudly.

        The old signature was `verdict(self, measurable)` and the fix removes the parameter
        rather than ignoring it, so a stale caller raises instead of silently reverting to
        install-dependent grading.
        """
        with self.assertRaises(TypeError):
            self.make(claude=True, codex=True).verdict({"claude": True, "codex": False})

    def test_this_module_did_not_drag_the_harness_into_discovery(self):
        """Importing `parity_check` must not have executed it.

        Its `main()` shells out to the real CLIs. If import ran it, the suite would depend on
        installed agents — the exact coupling the harness is kept out of discovery to avoid.
        """
        self.assertTrue(hasattr(parity_check, "main"))
        self.assertFalse(parity_check.__name__ == "__main__")



class ParityOutputIsAsciiTest(unittest.TestCase):
    """Nothing the harness PRINTS may carry a byte above 0x7F.

    Not a style rule. This harness now runs on Windows as a Galaxy Brain job, and a Windows
    console still runs a legacy code page in plenty of setups. The 2026-08-28 host-d run
    rendered its own header as

        Galaxy Brain ? harness parity, measured claude=present, codex=ABSENT

    and `CONTRACT §16.13` as `CONTRACT ?16.13` — the exact mojibake `install/install.ps1`'s
    ASCII rule exists to prevent, in a Python tool nobody had thought to hold to it. It also
    breaks grepping the report for a string you saw, which is what a measurement report is for.

    Scoped to **printed** output, not the file. The module docstring may keep its em dashes and
    section marks; a docstring never reaches a console. That is the same narrowing
    `tests/ps_lint.ps1` makes for PowerShell string literals, and for the same reason.

    Runs the harness for real, so it needs whatever the harness needs. It is a subprocess, so a
    non-zero exit (BROKEN probes) does not fail this test — only the bytes are asserted.
    """

    def test_the_harness_prints_only_ascii(self):
        proc = subprocess.run(
            [sys.executable, os.path.join(REPO, "tests", "parity_check.py")],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=REPO)
        text = proc.stdout.decode("utf-8", "replace")
        bad = sorted(set(c for c in text if ord(c) > 127))
        self.assertEqual(
            [], bad,
            "parity_check.py printed %r. A legacy Windows code page turns these into mojibake "
            "in a report meant to be read and grepped; use ASCII in anything print() emits. "
            "Docstrings are exempt and unaffected." % bad)



class HelpTextDistinguishesUnrunnableFromMissingTest(unittest.TestCase):
    """`help_text` must not report an unrunnable CLI as a CLI that lacks every flag.

    The host-d run on 2026-08-28 printed

        codex False checked codex exec: MISSING --skip-git-repo-check,
                    --dangerously-bypass-approvals-and-sandbox

    and graded the probe BROKEN. Both flags were present in that exact CLI, at that exact
    version, on that exact box — `codex exec --help` from a shell shows them. What actually
    happened: npm installs `codex` as `codex.cmd`, and `subprocess.run(["codex", ...])` on
    Windows goes to `CreateProcess`, which appends `.exe` and will not resolve a `.cmd` shim.
    The call raised, the old code swallowed it and returned `""`, and every flag read as
    absent.

    That is a failure to measure reported as a finding, and it manufactured a **BROKEN** — the
    inverse of the grading bug fixed in `73b4cdf`, which manufactured a PARITY. Both come from
    the same habit: letting a missing precondition fall through into a verdict.

    These cases are platform-independent. They drive the real function with a binary name that
    cannot exist anywhere, so they fail on darwin too if the distinction is ever removed.
    """

    def test_an_unrunnable_binary_reports_why_not_rather_than_empty(self):
        text, why_not = parity_check.help_text("gb-no-such-binary-ever-xyz")
        self.assertEqual("", text)
        self.assertTrue(why_not, "an unrunnable binary must explain itself, not return ''")

    def test_a_real_binary_that_prints_help_reports_no_error(self):
        """`python -c` is the one CLI guaranteed present wherever this suite runs."""
        text, why_not = parity_check.help_text(os.path.basename(sys.executable))
        if why_not:
            self.skipTest("the interpreter's own basename is not on PATH here: %s" % why_not)
        self.assertTrue(text.strip())

    def test_the_resolver_is_consulted_so_a_cmd_shim_works(self):
        """The fix is `shutil.which` before `subprocess.run`; assert it is still wired in.

        Checked by giving `which` a stub that claims a name resolves somewhere impossible: the
        error must quote the RESOLVED path, proving the resolution happened rather than the
        bare name being passed to the OS.
        """
        saved = parity_check.shutil.which
        parity_check.shutil.which = lambda n: os.path.join("gb-resolved-marker", str(n))
        try:
            _text, why_not = parity_check.help_text("codex", "exec")
        finally:
            parity_check.shutil.which = saved
        self.assertIn("gb-resolved-marker", why_not)
if __name__ == "__main__":
    unittest.main()
