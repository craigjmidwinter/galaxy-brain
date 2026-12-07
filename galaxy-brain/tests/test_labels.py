"""Tests for galaxybrain.labels — the inventory a human wrote, and the probes the machine answers.

FABRIC_STATE points at a mkdtemp for every test (CONTRACT §0.2): `read_inventory()` with no
argument resolves `state_home()/runners`, and a test that forgot this would read — and teach
someone to write — the operator's live inventory.

`TestWindowsProbes` drives the `cmd /c` branch (CONTRACT §17.2) on darwin through
`platform=`/`popen_factory=`, because there is no `cmd.exe` here. It pins the interpreter
choice, the process-group kwarg and the never-capture rule; it does not and cannot prove that
`cmd /c where stockfish` behaves on a real box.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import unittest

from galaxybrain import labels, proc


class LabelsTestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-labels-")
        # BOTH spellings saved and restored. setUp sets both because `GB_*` wins; a tearDown
        # that restored only the legacy one left `GB_STATE` pointing at the directory it had
        # just deleted, for every later test in the process.
        self._saved = os.environ.get("FABRIC_STATE")
        self._saved_gb = os.environ.get("GB_STATE")
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp

    def tearDown(self):
        for key, value in (("FABRIC_STATE", self._saved), ("GB_STATE", self._saved_gb)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_runners(self, text, name="runners"):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path


class TestParseLabels(LabelsTestCase):

    def test_basic(self):
        self.assertEqual(labels.parse_labels("os=linux,docker=true"),
                         {"os": "linux", "docker": "true"})

    def test_whitespace_tolerated(self):
        self.assertEqual(labels.parse_labels(" os = linux , gpu = none "),
                         {"os": "linux", "gpu": "none"})

    def test_bare_segment_is_not_read_as_true(self):
        # A typo must not grant a capability.
        self.assertEqual(labels.parse_labels("os=linux,gpu"), {"os": "linux"})

    def test_empty_and_garbage(self):
        self.assertEqual(labels.parse_labels(""), {})
        self.assertEqual(labels.parse_labels(",,"), {})
        self.assertEqual(labels.parse_labels("=linux"), {})
        self.assertEqual(labels.parse_labels("os="), {})
        self.assertEqual(labels.parse_labels(None), {})

    def test_duplicate_key_keeps_the_first(self):
        self.assertEqual(labels.parse_labels("os=linux,os=darwin"), {"os": "linux"})

    def test_value_may_contain_an_equals_after_the_first(self):
        self.assertEqual(labels.parse_labels("k=a=b"), {"k": "a=b"})

    def test_format_round_trips_sorted(self):
        text = labels.format_labels({"os": "linux", "docker": "true"})
        self.assertEqual(text, "docker=true,os=linux")
        self.assertEqual(labels.parse_labels(text), {"os": "linux", "docker": "true"})

    def test_format_of_garbage(self):
        self.assertEqual(labels.format_labels(None), "")


class TestReadInventory(LabelsTestCase):

    def test_reads_the_documented_format(self):
        path = self.write_runners(
            "# fingerprint name labels — operator-verified (D-20)\n"
            "\n"
            "SHA256:AAA host-a os=linux,docker=true\n"
            "SHA256:BBB mac os=darwin\n"
            "SHA256:CCC winbox\n"
        )
        inv = labels.read_inventory(path)
        self.assertEqual(sorted(inv.keys()), ["SHA256:AAA", "SHA256:BBB", "SHA256:CCC"])
        self.assertEqual(inv["SHA256:AAA"]["name"], "host-a")
        self.assertEqual(inv["SHA256:AAA"]["labels"], {"os": "linux", "docker": "true"})
        self.assertEqual(inv["SHA256:CCC"]["labels"], {})

    def test_default_path_is_state_home_runners(self):
        self.write_runners("SHA256:AAA host-a os=linux\n")
        inv = labels.read_inventory()
        self.assertEqual(labels.inventory_path(), os.path.join(self.tmp, "runners"))
        self.assertIn("SHA256:AAA", inv)

    def test_missing_file_is_empty_not_an_error(self):
        self.assertEqual(labels.read_inventory(os.path.join(self.tmp, "nope")), {})
        self.assertEqual(labels.read_inventory(), {})

    def test_malformed_lines_are_skipped_not_fatal(self):
        path = self.write_runners(
            "SHA256:AAA\n"                     # fingerprint with no name: unreportable
            "   \n"
            "#SHA256:XXX commented out os=linux\n"
            "SHA256:BBB mac os=darwin\n"
        )
        inv = labels.read_inventory(path)
        self.assertEqual(list(inv.keys()), ["SHA256:BBB"])

    def test_extra_whitespace_and_tabs(self):
        path = self.write_runners("SHA256:AAA\thost-a\tos=linux, docker=true \n")
        inv = labels.read_inventory(path)
        self.assertEqual(inv["SHA256:AAA"]["labels"], {"os": "linux", "docker": "true"})

    def test_duplicate_fingerprint_keeps_the_first(self):
        # An appended line must not silently re-label an admitted machine.
        path = self.write_runners(
            "SHA256:AAA host-a os=linux\n"
            "SHA256:AAA host-a os=linux,docker=true,gpu=true\n"
        )
        inv = labels.read_inventory(path)
        self.assertEqual(inv["SHA256:AAA"]["labels"], {"os": "linux"})


class TestMatches(LabelsTestCase):

    def test_all_selectors_match(self):
        self.assertTrue(labels.matches({"os": "linux", "docker": "true"},
                                       {"os": "linux", "docker": "true", "gpu": "none"}))

    def test_partial_match_is_not_a_match(self):
        # The named case: a job wanting os+docker does not run on a machine with os only.
        self.assertFalse(labels.matches({"os": "linux", "docker": "true"},
                                        {"os": "linux"}))

    def test_wrong_value_is_not_a_match(self):
        self.assertFalse(labels.matches({"os": "linux"}, {"os": "darwin"}))

    def test_missing_label_is_never_a_wildcard(self):
        self.assertFalse(labels.matches({"docker": "true"}, {}))

    def test_no_selectors_matches_anything(self):
        self.assertTrue(labels.matches({}, {}))
        self.assertTrue(labels.matches({}, {"os": "linux"}))

    def test_non_dicts_do_not_match(self):
        self.assertFalse(labels.matches(None, {"os": "linux"}))
        self.assertFalse(labels.matches({"os": "linux"}, None))

    def test_unmatched_reports_what_failed(self):
        bad = labels.unmatched({"os": "linux", "docker": "true"}, {"os": "darwin"})
        self.assertEqual(bad, [("docker", "true", None), ("os", "linux", "darwin")])

    def test_unmatched_is_empty_on_a_match(self):
        self.assertEqual(labels.unmatched({"os": "linux"}, {"os": "linux"}), [])

    def test_node_is_the_built_in_selector_satisfied_by_the_admitted_name(self):
        self.assertTrue(labels.matches({"node": "mac"}, {}, name="mac"), "no label needed")
        self.assertTrue(labels.matches({"node": "mac", "os": "darwin"}, {"os": "darwin"}, name="mac"))
        self.assertFalse(labels.matches({"node": "mac", "os": "linux"}, {"os": "darwin"}, name="mac"))
        self.assertFalse(labels.matches({"node": "mac"}, {}, name="winbox"), "another runner's name")
        self.assertFalse(labels.matches({"node": "mac"}, {}), "without a name there is only the label")
        self.assertTrue(labels.matches({"node": "rack5"}, {"node": "rack5"}, name="x"), "a hand-set label still matches")
        self.assertEqual(labels.unmatched({"node": "mac"}, {}, name="mac"), [])
        self.assertEqual(labels.unmatched({"node": "mac"}, {}, name="winbox"), [("node", "mac", None)])

    def test_host_is_never_the_name_and_never_an_address(self):
        self.assertFalse(labels.matches({"host": "mac"}, {}, name="mac"))
        self.assertFalse(labels.matches({"host": "192.0.2.10"}, {"host": "192.0.2.10"}, name="mac"))


class TestRunProbes(LabelsTestCase):

    def native(self, posix, windows):
        return windows if os.name == "nt" else posix

    def test_no_probes_is_ok(self):
        self.assertEqual(labels.run_probes([]), (True, None))
        self.assertEqual(labels.run_probes(None), (True, None))

    def test_all_passing(self):
        probes = (["exit /b 0", "ver >nul", "where cmd.exe"] if os.name == "nt" else
                  ["true", "exit 0", "command -v sh"])
        ok, failed = labels.run_probes(probes)
        self.assertTrue(ok)
        self.assertIsNone(failed)

    def test_names_the_failing_probe(self):
        bad = self.native("exit 3", "exit /b 3")
        good = self.native("true", "exit /b 0")
        ok, failed = labels.run_probes([good, bad, good])
        self.assertFalse(ok)
        self.assertEqual(failed, bad)

    def test_missing_binary_is_the_measured_case(self):
        # host-a satisfies os=linux and has no stockfish (PROPOSALS §2.4).
        probe = self.native("command -v stockfish-does-not-exist-xyz",
                            "where stockfish-does-not-exist-xyz")
        ok, failed = labels.run_probes([probe])
        self.assertFalse(ok)
        self.assertEqual(failed, probe)

    def test_first_failure_short_circuits(self):
        marker = os.path.join(self.tmp, "second-ran")
        first = self.native("exit 1", "exit /b 1")
        second = self.native("touch %s" % marker, "echo ran > \"%s\"" % marker)
        ok, failed = labels.run_probes([first, second])
        self.assertFalse(ok)
        self.assertEqual(failed, first)
        self.assertFalse(os.path.exists(marker))

    def test_timeout_counts_as_failure_and_returns_promptly(self):
        started = time.time()
        probe = self.native("sleep 30", "ping -n 30 127.0.0.1 >nul")
        ok, failed = labels.run_probes([probe], timeout_s=1)
        elapsed = time.time() - started
        self.assertFalse(ok)
        self.assertEqual(failed, probe)
        self.assertLess(elapsed, 10)

    def test_non_string_entry_is_a_failure(self):
        ok, failed = labels.run_probes([17])
        self.assertFalse(ok)
        self.assertEqual(failed, "17")

    def test_non_list_is_a_failure(self):
        ok, failed = labels.run_probes("command -v git")
        self.assertFalse(ok)
        self.assertEqual(failed, "command -v git")

    def test_probe_output_is_never_returned(self):
        # A probe may print a secret; only the command text may be reported.
        probe = self.native("echo ghp_deadbeef; exit 1", "echo ghp_deadbeef & exit /b 1")
        ok, failed = labels.run_probes([probe])
        self.assertFalse(ok)
        self.assertEqual(failed, probe)

    def test_probes_see_the_runner_environment(self):
        os.environ["FABRIC_PROBE_CANARY"] = "yes"
        try:
            probe = self.native('test "$FABRIC_PROBE_CANARY" = yes',
                                'if "%FABRIC_PROBE_CANARY%"=="yes" (exit /b 0) else (exit /b 1)')
            ok, _ = labels.run_probes([probe])
        finally:
            os.environ.pop("FABRIC_PROBE_CANARY", None)
        self.assertTrue(ok)

    def test_probe_cannot_hang_on_stdin(self):
        probe = self.native("read line", "set /p line=")
        ok, failed = labels.run_probes([probe], timeout_s=5)
        # /dev/null on stdin gives EOF, so `read` fails immediately rather than blocking.
        self.assertFalse(ok)
        self.assertEqual(failed, probe)

    def test_bad_timeout_value_falls_back(self):
        ok, _ = labels.run_probes([self.native("true", "exit /b 0")], timeout_s="nonsense")
        self.assertTrue(ok)


class TestWindowsProbes(LabelsTestCase):
    """The win32 probe interpreter (CONTRACT §17.2), driven on darwin.

    There is no `cmd.exe` here, so the branch is reached with `platform="win32"` and a fake
    process factory. That is enough to pin the three things that would actually be wrong on the
    box — the interpreter and its flag, the process-group kwarg, and the "output is never
    captured" rule — while the report states plainly that no `cmd /c` has ever run.

    Before this branch existed, every job carrying `requires:` was refused on a Windows runner:
    `Popen(["/bin/sh", ...])` raised OSError, every probe "honestly failed", and the machine was
    safe and useless.
    """

    def setUp(self):
        LabelsTestCase.setUp(self)
        self.calls = []
        self.killed = []

    def factory(self, codes):
        """A Popen stand-in that exits with `codes` in order; `None` means "hang"."""
        outer = self
        pending = list(codes)

        class FakePopen(object):
            def __init__(self, argv, **kwargs):
                self.pid = 4242 + len(outer.calls)
                self.returncode = None
                self._code = pending.pop(0) if pending else 0
                outer.calls.append({"argv": argv, "kwargs": dict(kwargs)})

            def wait(self, timeout=None):
                if self._code is None:
                    raise subprocess.TimeoutExpired(cmd="probe", timeout=timeout)
                self.returncode = self._code
                return self._code

            def kill(self):
                raise AssertionError("win32 must not reach Popen.kill(): it is "
                                     "TerminateProcess and it kills one process out of a tree")

        return FakePopen

    def win_probes(self, requires, codes, timeout_s=10):
        return labels.run_probes(requires, timeout_s=timeout_s, platform="win32",
                                 popen_factory=self.factory(codes),
                                 tree_kill_fn=lambda pid: self.killed.append(pid) or (0, [pid]))

    def test_the_interpreter_choice_is_pinned_and_explicit(self):
        # §17.2: "chosen explicitly and documented, not silently". If somebody swaps this for
        # powershell, the exit-code semantics of every probe change and this test says so.
        self.assertEqual("cmd.exe", labels.WINDOWS_SHELL)
        self.assertEqual("/c", labels.WINDOWS_SHELL_FLAG)
        self.assertEqual(["cmd.exe", "/c", "where stockfish"],
                         labels.probe_argv("where stockfish", platform="win32"))
        self.assertEqual(["/bin/sh", "-c", "command -v stockfish"],
                         labels.probe_argv("command -v stockfish", platform="darwin"))

    def test_a_passing_probe_runs_under_cmd_c(self):
        ok, failed = self.win_probes(["where where.exe"], [0])
        self.assertTrue(ok)
        self.assertIsNone(failed)
        self.assertEqual(["cmd.exe", "/c", "where where.exe"], self.calls[0]["argv"])

    def test_a_failing_probe_is_named_and_stops_the_rest(self):
        ok, failed = self.win_probes(["where a", "where missing", "where c"], [0, 1, 0])
        self.assertFalse(ok)
        self.assertEqual("where missing", failed)
        self.assertEqual(2, len(self.calls), "probes stop at the first failure")

    def test_the_probe_gets_its_own_process_group_not_a_posix_session(self):
        self.win_probes(["where a"], [0])
        kwargs = self.calls[0]["kwargs"]
        self.assertEqual(proc.CREATE_NEW_PROCESS_GROUP, kwargs.get("creationflags"))
        self.assertNotIn("start_new_session", kwargs)

    def test_probe_output_is_still_never_captured(self):
        # A probe may print a secret (`set` prints the whole environment on win32 just as
        # readily as `env` does on POSIX). Structural assertion: no PIPE anywhere.
        self.win_probes(["set"], [0])
        kwargs = self.calls[0]["kwargs"]
        for stream in ("stdin", "stdout", "stderr"):
            self.assertEqual(subprocess.DEVNULL, kwargs.get(stream), stream)

    def test_a_hanging_probe_is_killed_as_a_tree(self):
        ok, failed = self.win_probes(["ping -t 127.0.0.1"], [None], timeout_s=1)
        self.assertFalse(ok, "a probe that cannot answer has established nothing")
        self.assertEqual("ping -t 127.0.0.1", failed)
        self.assertEqual([4242], self.killed,
                         "the tree, via taskkill — os.killpg does not exist on win32 and "
                         "Popen.kill() would leave a piped probe's children running")

    def test_timeouts_are_still_per_probe(self):
        ok, failed = self.win_probes(["where a", "where b"], [0, None], timeout_s=1)
        self.assertFalse(ok)
        self.assertEqual("where b", failed)

    def test_no_interpreter_at_all_is_still_a_refusal(self):
        def explode(argv, **kwargs):
            raise OSError(2, "No such file or directory: cmd.exe")

        ok, failed = labels.run_probes(["where a"], platform="win32", popen_factory=explode)
        self.assertFalse(ok, "unanswerable is unsatisfied, never assumed satisfied")
        self.assertEqual("where a", failed)

    def test_the_posix_branch_is_untouched_by_all_of_this(self):
        # The regression that would matter most: breaking Linux while adding Windows.
        if os.name == "nt":
            self.skipTest("real POSIX shell is unavailable on native Windows")
        ok, failed = labels.run_probes(["true", "exit 4"])
        self.assertFalse(ok)
        self.assertEqual("exit 4", failed)
        self.assertEqual((True, None), labels.run_probes(["command -v sh"]))


if __name__ == "__main__":
    unittest.main()
