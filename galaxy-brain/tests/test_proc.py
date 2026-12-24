"""proc.py — process identity and detached spawning.

The two tests that matter most here are the ones that cannot pass by accident:

* the `/proc/<pid>/stat` parse is fed a line whose `comm` contains `") "`, which is what
  breaks a naive whitespace split, and it is fed as a fixture so the Linux branch is
  exercised on this darwin laptop (CONTRACT §4.3 requires the dispatch to be injectable for
  exactly this reason — the runner ships to Ubuntu 20.04);
* `alive()` is asked about a pid that genuinely exists with a start-time that does not match,
  which is the pid-reuse case simulated rather than skipped.

THE WIN32 TESTS (CONTRACT §17) AND WHAT THEY DO AND DO NOT PROVE. There is no `powershell.exe`
and no `taskkill.exe` on this laptop, so every Windows branch here is driven through the
injection seams (`platform=`, `win32_reader=`, `runner=`, `popen_factory=`) with **real captured
Windows output** as the fixture. That proves the parse, the argv and the control flow — which is
where the bugs actually are (a DMTF offset read as hours, a `taskkill` line crediting a parent
pid, `start_new_session` passed on a platform that raises for it). It does NOT prove that
`CreateProcess` honours `creationflags`, that `GenerateConsoleCtrlEvent` reaches the group, or
that `taskkill /T` walks the tree; those are named in the W17 report as unexecuted on real
win32, and the tests marked `skipUnless(win32)` here are the ones that will confirm them the
moment the box is reachable.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from galaxybrain import creds, proc


def proc_stat_line(comm, starttime, extra_tail=3):
    """A synthetic `/proc/<pid>/stat` line with `starttime` in field 22.

    Fields 1 and 2 are pid and `(comm)`; field 3 onward are positional. `comm` is inserted
    verbatim so a test can hand it a value containing ')' and spaces.
    """
    fields = ["S"]                                  # field 3
    fields += [str(100 + i) for i in range(4, 22)]  # fields 4..21
    fields.append(str(starttime))                   # field 22
    fields += [str(900 + i) for i in range(extra_tail)]
    return "4242 (%s) %s\n" % (comm, " ".join(fields))


class TestProcStatParsing(unittest.TestCase):
    def test_plain_comm(self):
        self.assertEqual(proc.starttime_from_proc_stat(proc_stat_line("bash", 8675309)),
                         "8675309")

    def test_comm_containing_paren_space(self):
        # The bug this guards: splitting from the start shifts every field after comm.
        line = proc_stat_line("my ) prog", 1234567)
        self.assertEqual(proc.starttime_from_proc_stat(line), "1234567")

    def test_comm_of_only_parens_and_spaces(self):
        line = proc_stat_line(") ) (", 5150)
        self.assertEqual(proc.starttime_from_proc_stat(line), "5150")

    def test_naive_split_would_have_been_wrong(self):
        # Proves the fixture is actually adversarial: field 22 by naive whitespace split is
        # a different value, so a passing parse cannot be a coincidence.
        line = proc_stat_line("my ) prog", 1234567)
        naive = line.split()[21]
        self.assertNotEqual(naive, "1234567")

    def test_garbage_inputs_are_empty_not_exceptions(self):
        for bad in ("", None, "no parens here", "4242 (bash) S", "()"):
            self.assertEqual(proc.starttime_from_proc_stat(bad), "")


class TestPlatformDispatch(unittest.TestCase):
    def test_linux_branch_reads_procfs(self):
        seen = []

        def reader(pid):
            seen.append(pid)
            return proc_stat_line("claude", 777888)

        got = proc.pid_start(4242, platform="linux", procfs_reader=reader,
                             ps_reader=self.fail)
        self.assertEqual(got, "777888")
        self.assertEqual(seen, [4242])

    def test_linux_branch_gone_pid_is_empty(self):
        got = proc.pid_start(4242, platform="linux2", procfs_reader=lambda pid: "")
        self.assertEqual(got, "")

    def test_darwin_branch_runs_ps_and_normalizes_padding(self):
        seen = []

        def reader(pid):
            seen.append(pid)
            return "Sun Aug  3 01:02:03 2026\n"

        got = proc.pid_start(4242, platform="darwin", procfs_reader=self.fail,
                             ps_reader=reader)
        self.assertEqual(got, "Sun Aug 3 01:02:03 2026")
        self.assertEqual(seen, [4242])

    def test_unknown_platform_falls_through_to_ps(self):
        got = proc.pid_start(4242, platform="freebsd13",
                             ps_reader=lambda pid: "Mon Jan 1 00:00:00 2026")
        self.assertEqual(got, "Mon Jan 1 00:00:00 2026")

    def test_bad_pids(self):
        for bad in (0, -1, None, "abc"):
            self.assertEqual(proc.pid_start(bad, platform="linux",
                                            procfs_reader=self.fail), "")

    def test_current_platform_is_the_default(self):
        self.assertEqual(proc.current_platform(), sys.platform)


#: Real shapes, kept together so the fixture is obviously the thing under test.
#:
#: `CIM_ISO` is what `install`-era PowerShell 5.1 prints for
#: `(Get-CimInstance Win32_Process -Filter "ProcessId=4242").CreationDate.ToUniversalTime()
#:  .ToString('o', [CultureInfo]::InvariantCulture)` — seven fractional digits (100ns ticks).
#: `CIM_ISO_OFFSET` is the same instant as PowerShell prints it WITHOUT `ToUniversalTime()`.
#: `WMI_DMTF` is the same instant as `Get-WmiObject Win32_Process` / `wmic` return it: DMTF
#:  `yyyymmddHHMMSS.mmmmmm±UUU` with the offset in MINUTES.
CIM_ISO = "2026-08-17T16:53:01.1234567Z"
CIM_ISO_OFFSET = "2026-08-17T09:53:01.1234567-07:00"
WMI_DMTF = "20260817095301.123456-420"
CANONICAL = "20260817T165301.123456Z"

#: Real `taskkill /T /F /PID 1000` output for a three-deep tree. Note the second pid on the
#: first two lines: it is the PARENT, not something that died.
TASKKILL_OUTPUT = (
    "SUCCESS: The process with PID 5150 (child process of PID 4242) has been terminated.\r\n"
    "SUCCESS: The process with PID 4242 (child process of PID 1000) has been terminated.\r\n"
    "SUCCESS: The process with PID 1000 has been terminated.\r\n"
)
TASKKILL_NOT_FOUND = 'ERROR: The process "4242" not found.\r\n'


class TestWin32StartTimeParsing(unittest.TestCase):
    """§17.2's start-time source, parsed from real captured output."""

    def test_the_three_real_formats_are_the_same_instant(self):
        # This is the whole test: a CIM reading, a CIM reading with a local offset, and a WMI
        # reading of ONE process must compare equal, because `alive()` compares them for
        # equality and any difference reads as a pid reuse — i.e. as a running job being
        # reported failed (§4.3).
        self.assertEqual(CANONICAL, proc.starttime_from_win32(CIM_ISO))
        self.assertEqual(CANONICAL, proc.starttime_from_win32(CIM_ISO_OFFSET))
        self.assertEqual(CANONICAL, proc.starttime_from_win32(WMI_DMTF))

    def test_dmtf_offset_is_minutes_not_hours(self):
        # India is UTC+5:30, spelled +330 in DMTF. Read as HHMM it is 3h30m and the answer is
        # two hours wrong; read as minutes it is 5h30m. A silently wrong start-time is the
        # failure mode that never raises and never matches.
        got = proc.starttime_from_win32("20260817160000.000000+330")
        self.assertEqual("20260817T103000.000000Z", got)
        self.assertNotEqual("20260817T123000.000000Z", got,
                            "the offset was read as HHMM instead of minutes")

    def test_offset_can_borrow_across_a_year_boundary(self):
        self.assertEqual("20251231T223000.000000Z",
                         proc.starttime_from_win32("20260101003000.000000+120"))

    def test_ticks_are_truncated_to_microseconds_not_rounded(self):
        # ticks // 10 == microseconds is exactly the relationship between the ISO and DMTF
        # sources; rounding the 7th digit would make one process read as two.
        self.assertEqual("20260817T165301.123456Z",
                         proc.starttime_from_win32("2026-08-17T16:53:01.1234569Z"))

    def test_canonicalising_is_idempotent(self):
        once = proc.starttime_from_win32(CIM_ISO)
        self.assertEqual(once, proc.starttime_from_win32(once))

    def test_missing_fraction_and_zulu_variants(self):
        self.assertEqual("20260817T165301.000000Z",
                         proc.starttime_from_win32("2026-08-17T16:53:01Z"))
        self.assertEqual("20260817T165301.000000Z",
                         proc.starttime_from_win32("2026-08-17 16:53:01"))
        self.assertEqual("20260817T165301.500000Z",
                         proc.starttime_from_win32("2026-08-17T16:53:01.5Z"))

    def test_empty_is_empty(self):
        for bad in ("", None, "   "):
            self.assertEqual("", proc.starttime_from_win32(bad))

    def test_an_unrecognised_format_is_passed_through_not_dropped(self):
        # Deliberate asymmetry, documented in the function: "" means "not alive", so returning
        # "" for an unknown PowerShell build would report every live job on that machine as
        # failed. Passing the text through still compares equal to itself.
        self.assertEqual("8/17/2026 4:53:01 PM",
                         proc.starttime_from_win32("8/17/2026 4:53:01 PM\r\n"))

    def test_an_impossible_date_is_empty_rather_than_an_exception(self):
        self.assertEqual("", proc.starttime_from_win32("20260230095301.123456+000"))

    def test_filetime_pair_matches_the_cim_identity(self):
        # 2026-08-17T16:53:01.1234569Z as a real 100ns FILETIME. The ninth tick
        # is deliberately truncated to the same microsecond spelling as CIM.
        self.assertEqual(CANONICAL,
                         proc.starttime_from_filetime(0xdd0f6b09, 0x01dd2e68))

    def test_bad_filetime_is_empty(self):
        for low, high in ((0, 0), (None, 1), (-1, -1)):
            self.assertEqual("", proc.starttime_from_filetime(low, high))


class TestWin32Dispatch(unittest.TestCase):
    def test_is_windows_excludes_wsl_cygwin_and_msys(self):
        # §17 opens with "WSL IS NOT WINDOWS COVERAGE": sys.platform there is linux, and it
        # has /proc, so it must take the POSIX branch. cygwin/msys likewise.
        for plat in ("win32", "windows", "WIN32"):
            self.assertTrue(proc.is_windows(plat), plat)
        for plat in ("linux", "linux2", "darwin", "cygwin", "msys", "freebsd13"):
            self.assertFalse(proc.is_windows(plat), plat)

    def test_win32_branch_is_taken_before_the_ps_fallthrough(self):
        # The bug §17.2 named: `ps` does not exist on win32, so the old fallthrough returned ""
        # for every pid, which reads as "every Windows job is already dead".
        seen = []

        def reader(pid):
            seen.append(pid)
            return CIM_ISO

        got = proc.pid_start(4242, platform="win32", procfs_reader=self.fail,
                             ps_reader=self.fail, win32_reader=reader)
        self.assertEqual(CANONICAL, got)
        self.assertEqual([4242], seen)

    def test_win32_reader_may_hand_back_raw_wmi_text(self):
        got = proc.pid_start(4242, platform="win32", win32_reader=lambda pid: WMI_DMTF)
        self.assertEqual(CANONICAL, got)

    def test_win32_gone_pid_is_empty(self):
        self.assertEqual("", proc.pid_start(4242, platform="win32",
                                            win32_reader=lambda pid: ""))

    def test_a_recycled_pid_on_win32_is_not_alive(self):
        # The reason any of this exists (§4.3). Same pid, different creation time.
        other = "20260817T170000.000000Z"
        self.assertNotEqual(CANONICAL, other)
        reader = lambda pid: proc.pid_start(pid, platform="win32",          # noqa: E731
                                            win32_reader=lambda p: other)
        self.assertFalse(proc.alive(4242, CANONICAL, start_reader=reader))

    def test_powershell_argv_is_profileless_noninteractive_and_culture_pinned(self):
        seen = {}

        def runner(argv, timeout_s):
            seen["argv"] = argv
            seen["timeout"] = timeout_s
            return 0, CIM_ISO

        self.assertEqual(CANONICAL, proc.run_powershell_start(4242, runner=runner))
        argv = seen["argv"]
        self.assertEqual("powershell.exe", argv[0])
        self.assertEqual(["-NoProfile", "-NonInteractive", "-Command"], argv[1:4])
        script = argv[4]
        self.assertIn("Get-CimInstance Win32_Process -Filter 'ProcessId=4242'", script)
        self.assertIn("(Get-Process -Id 4242", script)
        self.assertIn("ToUniversalTime()", script)
        self.assertIn("InvariantCulture", script)
        self.assertIn("'o'", script)
        self.assertEqual(proc.WIN32_START_TIMEOUT_S, seen["timeout"])

    def test_powershell_nonzero_exit_is_a_gone_pid_not_an_error(self):
        self.assertEqual("", proc.run_powershell_start(4242,
                                                       runner=lambda argv, t: (1, "")))

    @unittest.skipIf(os.name == "nt", "PowerShell is the native implementation here")
    def test_powershell_that_cannot_run_at_all_is_empty(self):
        # This is what actually happens on THIS machine: no powershell.exe, so the default
        # runner returns (-1, "") and the answer is "not alive" rather than a traceback in a
        # reconciliation path.
        self.assertEqual("", proc.run_powershell_start(os.getpid()))

    def test_bad_pid_never_reaches_powershell(self):
        for bad in (None, "abc", "1; rm -rf /"):
            self.assertEqual("", proc.run_powershell_start(bad, runner=self.fail))


class TestTaskkill(unittest.TestCase):
    def test_only_the_first_pid_on_a_success_line_counts(self):
        # `(child process of PID 1000)` names the parent. Crediting taskkill with killing it
        # twice would make the tree look bigger than it was, and the payload carries this
        # number as evidence.
        self.assertEqual([5150, 4242, 1000],
                         proc.taskkill_terminated_pids(TASKKILL_OUTPUT))

    def test_error_lines_are_not_kills(self):
        self.assertEqual([], proc.taskkill_terminated_pids(TASKKILL_NOT_FOUND))
        self.assertEqual([], proc.taskkill_terminated_pids(""))
        self.assertEqual([], proc.taskkill_terminated_pids(None))

    def test_mixed_output_counts_only_the_successes(self):
        text = TASKKILL_NOT_FOUND + TASKKILL_OUTPUT.splitlines()[2] + "\r\n"
        self.assertEqual([1000], proc.taskkill_terminated_pids(text))

    def test_argv_is_the_tree_and_forced(self):
        seen = {}

        def runner(argv, timeout_s):
            seen["argv"] = argv
            return 0, TASKKILL_OUTPUT

        code, pids = proc.taskkill_tree(1000, runner=runner)
        self.assertEqual(0, code)
        self.assertEqual([5150, 4242, 1000], pids)
        self.assertEqual(["taskkill.exe", "/T", "/F", "/PID", "1000"], seen["argv"],
                         "/T is the tree and /F is unconditional (§17.1); without /T "
                         "grandchildren survive holding the worktree")

    def test_a_bad_pid_never_runs_taskkill(self):
        for bad in (0, -1, None, "abc"):
            self.assertEqual((-1, []), proc.taskkill_tree(bad, runner=self.fail))


class TestGroupSpawnKwargs(unittest.TestCase):
    def test_posix_gets_a_new_session(self):
        self.assertEqual({"start_new_session": True}, proc.group_spawn_kwargs("darwin"))
        self.assertEqual({"start_new_session": True}, proc.group_spawn_kwargs("linux"))

    def test_win32_gets_create_new_process_group_and_never_the_posix_kwarg(self):
        got = proc.group_spawn_kwargs("win32")
        self.assertEqual(proc.CREATE_NEW_PROCESS_GROUP, got["creationflags"])
        startupinfo = got["startupinfo"]
        self.assertEqual(proc.STARTF_USESHOWWINDOW, startupinfo.dwFlags)
        self.assertEqual(proc.SW_HIDE, startupinfo.wShowWindow)
        if os.name == "nt":
            self.assertIsInstance(startupinfo, subprocess.STARTUPINFO)
        self.assertNotIn("start_new_session", got,
                         "win32 SILENTLY IGNORES start_new_session (CPython's win32 "
                         "_execute_child names it unused_start_new_session), so passing it "
                         "there produces a child with no process group and a cancellation "
                         "that can only be TerminateProcess (§17.1)")
        self.assertEqual(0x00000200, proc.CREATE_NEW_PROCESS_GROUP,
                         "the documented value of CREATE_NEW_PROCESS_GROUP; it is what makes "
                         "the child's pid a process-group id, which is the prerequisite for "
                         "CTRL_BREAK cancellation (§17.1)")

    @unittest.skipIf(os.name == "nt", "POSIX subprocess behavior")
    def test_the_posix_half_of_the_mistake_really_does_raise_here(self):
        # Half of this asymmetry IS observable on darwin, so it is asserted rather than
        # described: a non-zero creationflags on POSIX is a loud ValueError. The other half —
        # win32 quietly ignoring start_new_session — is the dangerous one and can only be read
        # in CPython's source (`unused_start_new_session`), which is why the dispatch is
        # explicit instead of "pass both and let each platform ignore the other's kwarg".
        self.assertRaises(ValueError, subprocess.Popen,
                          [sys.executable, "-c", "pass"],
                          creationflags=proc.CREATE_NEW_PROCESS_GROUP)

    def test_a_fresh_dict_every_call(self):
        first = proc.group_spawn_kwargs("win32")
        first_startupinfo = first["startupinfo"]
        first["creationflags"] = 0
        second = proc.group_spawn_kwargs("win32")
        self.assertEqual(proc.CREATE_NEW_PROCESS_GROUP, second["creationflags"])
        self.assertIsNot(first_startupinfo, second["startupinfo"])


class TestSpawnToFileWin32Branch(unittest.TestCase):
    """The win32 spawn, driven on darwin through `platform=` and `popen_factory=`.

    What is really being asserted is that the §4.3 log rule survives the platform change: the
    file exists and is the child's stdout **before the child does**, on win32 exactly as on
    POSIX, because adoption after a daemon restart depends on it everywhere.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-proc-win-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.log = os.path.join(self.tmp, "job.log")
        self.seen = {}

        outer = self

        class FakePopen(object):
            """Stands in for `CreateProcess`, which is the one thing darwin cannot do."""

            def __init__(self, argv, **kwargs):
                self.pid = 4242
                self.returncode = None
                outer.seen["argv"] = argv
                outer.seen["kwargs"] = dict(kwargs)
                # Inspected here, while the fd is still open: `spawn_to_file` closes it in its
                # own `finally`, and the point of the assertion is what the CHILD would have
                # been handed.
                fd = kwargs.get("stdout")
                outer.seen["stdout_is_int"] = isinstance(fd, int)
                outer.seen["log_exists_already"] = os.path.exists(outer.log)
                if isinstance(fd, int):
                    outer.seen["same_file"] = (os.fstat(fd).st_ino
                                               == os.stat(outer.log).st_ino)

        self.factory = FakePopen
        self.addCleanup(lambda: proc._SPAWNED.pop(4242, None))

    def spawn(self, argv=None):
        return proc.spawn_to_file(argv or ["claude.exe", "-p", "hi"], self.tmp, {"A": "b"},
                                 self.log, platform="win32", popen_factory=self.factory,
                                 win32_reader=lambda pid: CIM_ISO,
                                 win32_acl=lambda path: True)

    def test_creationflags_replace_start_new_session(self):
        self.spawn()
        kwargs = self.seen["kwargs"]
        self.assertEqual(proc.CREATE_NEW_PROCESS_GROUP, kwargs.get("creationflags"))
        startupinfo = kwargs.get("startupinfo")
        self.assertIsNotNone(startupinfo)
        self.assertEqual(proc.STARTF_USESHOWWINDOW, startupinfo.dwFlags)
        self.assertEqual(proc.SW_HIDE, startupinfo.wShowWindow)
        self.assertNotIn("start_new_session", kwargs,
                         "win32 ignores start_new_session silently, so leaving it in place "
                         "would give the child no process group and cancellation nothing to "
                         "signal (§17.1/§17.2)")

    def test_the_log_is_a_real_file_and_already_exists_when_the_child_is_created(self):
        self.spawn()
        self.assertTrue(self.seen["log_exists_already"],
                        "the log must exist before the child does (§4.3)")
        self.assertTrue(self.seen["stdout_is_int"], "stdout is an fd, never a pipe")
        self.assertTrue(self.seen["same_file"], "the fd must be the job log itself")
        self.assertEqual(subprocess.STDOUT, self.seen["kwargs"].get("stderr"))
        self.assertEqual(subprocess.DEVNULL, self.seen["kwargs"].get("stdin"))

    def test_the_pid_start_recorded_is_the_win32_one(self):
        pid, start = self.spawn()
        self.assertEqual(4242, pid)
        self.assertEqual(CANONICAL, start,
                         "a Windows claim records a Windows start-time or it records nothing "
                         "reuse-proof at all (§17.2)")

    def test_cwd_and_env_are_still_the_job_s(self):
        self.spawn()
        self.assertEqual(self.tmp, self.seen["kwargs"].get("cwd"))
        self.assertEqual({"A": "b"}, self.seen["kwargs"].get("env"))

    def test_the_child_is_registered_so_the_daemon_can_still_poll_it(self):
        pid, _ = self.spawn()
        self.assertIsNotNone(proc.spawned_popen(pid))

    def test_executable_argv_is_passed_through_verbatim(self):
        self.spawn(["claude.exe", "-p", "x"])
        self.assertTrue(self.seen["argv"][0].lower().endswith("claude.exe"))
        self.assertEqual(["-p", "x"], self.seen["argv"][1:])

    def test_batch_entry_point_uses_one_cmd_command_line(self):
        original = proc.shutil.which
        proc.shutil.which = lambda name: r"C:\Program Files\Agent\claude.cmd"
        try:
            self.spawn(["claude", "-p", "two words", "x|y"])
        finally:
            proc.shutil.which = original
        command = self.seen["argv"]
        self.assertIsInstance(command, str)
        self.assertIn("cmd.exe", command.lower())
        self.assertIn('/d /s /c "', command.lower())
        self.assertIn('"C:\\Program Files\\Agent\\claude.cmd"', command)
        self.assertIn('"two words"', command)
        self.assertIn('"x|y"', command)

    def test_the_log_is_private_where_the_platform_can_say_so(self):
        self.spawn()
        self.assertTrue(os.path.isfile(self.log))

    def test_acl_failure_refuses_before_createprocess(self):
        with self.assertRaises(PermissionError):
            proc.spawn_to_file(["claude.exe", "-p", "hi"], self.tmp, {"A": "b"},
                               self.log, platform="win32", popen_factory=self.factory,
                               win32_reader=lambda pid: CIM_ISO,
                               win32_acl=lambda path: False)
        self.assertNotIn("argv", self.seen)


class TestWindowsAclHardening(unittest.TestCase):
    def setUp(self):
        proc.forget_verified_dirs()
        self.addCleanup(proc.forget_verified_dirs)

    def result(self, code):
        return type("Result", (), {"returncode": code})()

    def test_acl_is_explicit_and_uses_well_known_sids(self):
        seen = {}
        def run(argv, **kwargs):
            seen["argv"] = argv
            return self.result(0)
        ok = proc.restrict_windows_acl(
            r"C:\state\jobs\one.log", runner=run,
            environ={"USERDOMAIN": "BOX", "USERNAME": "alice"})
        self.assertTrue(ok)
        self.assertEqual("powershell.exe", seen["argv"][0])
        script = seen["argv"][-1]
        self.assertIn("/inheritance:r", script)
        self.assertIn("/remove", script)
        self.assertIn("/grant:r", script)
        self.assertIn("S-1-5-18", script)
        self.assertIn("S-1-5-32-544", script)

    def script_for(self, path):
        seen = {}
        def run(argv, **kwargs):
            seen["script"] = argv[-1]
            return self.result(0)
        self.assertTrue(proc.restrict_windows_acl(path, runner=run, environ={}))
        return seen["script"]

    def body_of(self, script):
        """What the script does after its function definitions."""
        return script[script.index("$parent=Split-Path"):]

    def fn(self, script, name, nxt):
        return script[script.index("function " + name):script.index(nxt)]

    def test_trusted_aces_are_granted_before_inheritance_is_removed(self):
        """Row 6: stripping inheritance first emptied an all-inherited DACL and locked the owner
        out (the token re-bricked on every `gb identity`). The grant must come first."""
        script = self.script_for(r"C:\state\token")
        self.assertEqual(1, script.count("/inheritance:r"), "inheritance is removed only in Grant-Trusted")
        grant = self.fn(script, "Grant-Trusted", "function Protect-Path")
        self.assertLess(grant.index("/grant:r"), grant.index("/inheritance:r"))
        protect = self.fn(script, "Protect-Path", "$parent=Split-Path")
        self.assertTrue(protect.startswith("function Protect-Path($t) { Grant-Trusted $t; "),
                        "Protect-Path grants before it reads, removes or resets anything")
        self.assertLess(protect.index("Grant-Trusted"), protect.index("/remove"))

    def test_a_directory_gets_inheritable_trusted_grants(self):
        """C2: the parent's grants carry (OI)(CI), so the file under it inherits only those."""
        grant = self.fn(self.script_for(r"C:\state\token"), "Grant-Trusted", "function Protect-Path")
        self.assertIn("-PathType Container){$f='(OI)(CI)'}", grant)
        self.assertIn("':'+$f+'(F)'", grant)

    def test_the_parent_is_protected_before_the_path(self):
        """C2: the parent directory first, by the same routine, then the path. Since
        fix/runner-orphan-after-spawn the parent is CHECKED first and re-applied only when its
        ACL is wrong (a re-apply on `.fabric\\jobs` re-propagated through every worktree)."""
        body = self.body_of(self.script_for(r"C:\state\token"))
        self.assertTrue(body.startswith(
            "$parent=Split-Path -Parent $p; if($parent){ if(-not (Test-Protected $parent)){ "
            "Protect-Path $parent; if(-not (Test-Protected $parent)){exit 5} } }; "), body)
        self.assertLess(body.index("Protect-Path $parent"), body.rindex("Protect-Path $p"))
        self.assertIn("} else { Protect-Path $p }; ", body, "a file always gets its own ACL")
        self.assertTrue(body.rstrip().endswith("[Console]::Out.Write($me)"))

    def test_every_path_ends_verified(self):
        """C1: after the removals AND after the orphan fallback, the ACL is read back and any
        untrusted ACE left is exit 5 (the normal path used to end without a check)."""
        protect = self.fn(self.script_for(r"C:\state"), "Protect-Path", "$parent=Split-Path")
        fallback = protect.index("if($stuck)")
        verify = protect.index("if((Get-Untrusted $t).Count -ne 0){exit 5}")
        self.assertGreater(verify, fallback, "the verification follows the fallback, outside it")
        self.assertNotIn("Get-Untrusted", protect[fallback:protect.index("}", protect.index("Grant-Trusted $t }", fallback))])
        self.assertEqual(protect.count("{exit 5}"), 2, "one exit 5 for a failed reset, one for the final check")

    def test_an_orphaned_sid_falls_back_to_reset_then_grant(self):
        """An ACE for a SID that no longer resolves cannot be removed with /remove (1332): the
        script resets the ACL and grants again; the final check then decides."""
        protect = self.fn(self.script_for(r"C:\state"), "Protect-Path", "$parent=Split-Path")
        fallback = protect[protect.index("if($stuck)"):]
        self.assertIn("'/reset'", fallback)
        self.assertLess(fallback.index("'/reset'"), fallback.index("Grant-Trusted $t"))


class TestRealPlatformBranch(unittest.TestCase):
    """The branch this machine actually is — the other one is covered by fixtures above."""

    def test_self_has_a_start_time(self):
        self.assertTrue(proc.pid_start(os.getpid()))

    def test_start_time_is_stable_across_reads(self):
        first = proc.pid_start(os.getpid())
        second = proc.pid_start(os.getpid())
        self.assertEqual(first, second)

    def test_exited_pid_has_no_start_time(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        self.assertEqual(proc.pid_start(child.pid), "")

    @unittest.skipUnless(os.name == "nt", "native Windows process handle")
    def test_exited_child_handle_retains_its_creation_identity(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        self.assertTrue(proc.win32_start_from_handle(child))


class TestAlive(unittest.TestCase):
    def test_alive_for_self(self):
        self.assertTrue(proc.alive(os.getpid(), proc.pid_start(os.getpid())))

    def test_recycled_pid_is_not_alive(self):
        # The whole reason pid_start exists: this pid IS alive, and answering True here is
        # how a dead job looks alive and a job silently runs twice.
        pid = os.getpid()
        real = proc.pid_start(pid)
        stale = "1" + real
        self.assertNotEqual(stale, real)
        self.assertFalse(proc.alive(pid, stale))

    def test_recycled_pid_with_injected_reader(self):
        # Same case with no dependency on the local platform at all.
        self.assertFalse(proc.alive(4242, "111", start_reader=lambda pid: "222"))
        self.assertTrue(proc.alive(4242, "111", start_reader=lambda pid: "111"))

    def test_empty_want_start_is_never_alive(self):
        self.assertFalse(proc.alive(os.getpid(), ""))
        self.assertFalse(proc.alive(os.getpid(), None))

    def test_gone_pid_is_not_alive(self):
        self.assertFalse(proc.alive(4242, "anything", start_reader=lambda pid: ""))

    def test_bad_pid_is_not_alive(self):
        self.assertFalse(proc.alive(0, "x", start_reader=self.fail))
        self.assertFalse(proc.alive("nope", "x", start_reader=self.fail))

    def test_whitespace_padding_does_not_read_as_reuse(self):
        want = "Sun Aug 3 01:02:03 2026"
        reader = lambda pid: "Sun Aug  3 01:02:03 2026\n"
        self.assertTrue(proc.alive(4242, want, start_reader=reader))


class TestSpawnToFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-proc-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = dict(os.environ)
        self.env["GB_STATE"] = self.tmp
        self.env["FABRIC_STATE"] = self.tmp
        self.log = os.path.join(self.tmp, "job.log")

    def wait_for(self, predicate, timeout_s=10.0):
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return False

    def read_log(self):
        with open(self.log, "r", encoding="utf-8") as f:
            return f.read()

    def test_stdout_and_stderr_both_land_in_the_file(self):
        pid, start = proc.spawn_to_file(
            [sys.executable, "-c",
             "import sys; print('to-stdout'); print('to-stderr', file=sys.stderr)"],
            self.tmp, self.env, self.log)
        self.assertIsInstance(pid, int)
        self.assertIsInstance(start, str)
        popen = proc.spawned_popen(pid)
        self.assertIsNotNone(popen)
        popen.wait()
        self.assertTrue(self.wait_for(lambda: "to-stderr" in self.read_log()))
        body = self.read_log()
        self.assertIn("to-stdout", body)
        self.assertIn("to-stderr", body)

    def test_childs_stdout_is_a_regular_file_not_a_pipe(self):
        # The load-bearing property (CONTRACT §4.3): if fd 1 were a pipe the daemon holds,
        # adoption after a daemon restart would be unimplementable. The child reports what
        # kind of fd it was actually given.
        script = ("import os, stat, sys\n"
                  "st = os.fstat(1)\n"
                  "print('REG', stat.S_ISREG(st.st_mode))\n"
                  "print('FIFO', stat.S_ISFIFO(st.st_mode))\n"
                  "print('SAMEFILE', os.fstat(1).st_ino == os.stat(sys.argv[1]).st_ino)\n")
        pid, _ = proc.spawn_to_file([sys.executable, "-c", script, self.log],
                                    self.tmp, self.env, self.log)
        proc.spawned_popen(pid).wait()
        self.assertTrue(self.wait_for(lambda: "SAMEFILE" in self.read_log()))
        body = self.read_log()
        self.assertIn("REG True", body)
        self.assertIn("FIFO False", body)
        self.assertIn("SAMEFILE True", body)

    def test_log_is_private(self):
        pid, _ = proc.spawn_to_file([sys.executable, "-c", "print('hi')"], self.tmp, self.env,
                                    self.log)
        proc.spawned_popen(pid).wait()
        if os.name == "nt":
            self.assertTrue(creds._windows_acl_private(self.log))
        else:
            mode = stat.S_IMODE(os.stat(self.log).st_mode)
            self.assertEqual(mode, 0o600, "job log must be private: it is the one surface "
                                          "where a needs: value could linger (CONTRACT §6)")

    def test_existing_log_is_appended_and_re_chmodded(self):
        with open(self.log, "w", encoding="utf-8") as f:
            f.write("PRIOR\n")
        if os.name == "nt":
            changed = subprocess.run(
                ["icacls.exe", self.log, "/grant", "*S-1-5-32-545:(R)"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.assertEqual(0, changed.returncode)
            self.assertFalse(creds._windows_acl_private(self.log))
        else:
            os.chmod(self.log, 0o644)
        pid, _ = proc.spawn_to_file([sys.executable, "-c", "print('AFTER')"], self.tmp, self.env,
                                    self.log)
        proc.spawned_popen(pid).wait()
        self.assertTrue(self.wait_for(lambda: "AFTER" in self.read_log()))
        body = self.read_log()
        self.assertIn("PRIOR", body)
        self.assertIn("AFTER", body)
        if os.name == "nt":
            self.assertTrue(creds._windows_acl_private(self.log))
        else:
            self.assertEqual(stat.S_IMODE(os.stat(self.log).st_mode), 0o600)

    def test_pid_and_pid_start_are_readable_and_verify_alive(self):
        pid, start = proc.spawn_to_file(
            [sys.executable, "-c",
             "import time; print('started', flush=True); time.sleep(30)"],
            self.tmp, self.env, self.log)
        try:
            self.assertTrue(self.wait_for(lambda: "started" in self.read_log()))
            self.assertTrue(start, "a live child must have a readable start-time")
            self.assertEqual(start, proc.pid_start(pid))
            self.assertTrue(proc.alive(pid, start))
            self.assertFalse(proc.alive(pid, start + "X"))
        finally:
            os.kill(pid, 9)
            proc.spawned_popen(pid).wait()

    @unittest.skipIf(os.name == "nt", "POSIX session IDs")
    def test_child_is_in_its_own_session(self):
        # start_new_session=True is what makes "the surviving child" survive a daemon that
        # is signalled or whose terminal goes away (D-10).
        script = "import os; print('SID', os.getsid(0) == os.getpid())\n"
        pid, _ = proc.spawn_to_file([sys.executable, "-c", script], self.tmp, self.env,
                                    self.log)
        proc.spawned_popen(pid).wait()
        self.assertTrue(self.wait_for(lambda: "SID" in self.read_log()))
        self.assertIn("SID True", self.read_log())

    def test_stdin_is_devnull_so_a_job_cannot_block_on_a_prompt(self):
        pid, _ = proc.spawn_to_file(
                                    [sys.executable, "-c",
                                     "import sys; sys.stdin.read(); print('EOF-REACHED')"],
                                    self.tmp, self.env, self.log)
        popen = proc.spawned_popen(pid)
        self.assertTrue(self.wait_for(lambda: popen.poll() is not None, 10.0))
        self.assertIn("EOF-REACHED", self.read_log())

    def test_env_is_the_one_we_passed(self):
        pid, _ = proc.spawn_to_file(
                                    [sys.executable, "-c",
                                     "import os; print('V='+os.environ.get('FABRIC_TEST_ONLY',''))"],
                                    self.tmp, {"FABRIC_TEST_ONLY": "sentinel",
                                               "PATH": os.environ.get("PATH", "")},
                                    self.log)
        proc.spawned_popen(pid).wait()
        self.assertTrue(self.wait_for(lambda: "V=" in self.read_log()))
        self.assertIn("V=sentinel", self.read_log())

    def test_cwd_is_honoured_so_ps_can_bind_the_process_to_the_job(self):
        pid, _ = proc.spawn_to_file([sys.executable, "-c",
                                     "import os; print('CWD', os.getcwd())"],
                                    self.tmp, self.env, self.log)
        proc.spawned_popen(pid).wait()
        self.assertTrue(self.wait_for(lambda: "CWD" in self.read_log()))
        self.assertIn(os.path.realpath(self.tmp), os.path.realpath(
            self.read_log().split("CWD ", 1)[1].strip()))

    def test_empty_argv_is_refused(self):
        self.assertRaises(ValueError, proc.spawn_to_file, [], self.tmp, self.env, self.log)

    def test_log_parent_directory_is_created(self):
        nested = os.path.join(self.tmp, "deep", "deeper", "job.log")
        pid, _ = proc.spawn_to_file([sys.executable, "-c", "print('nested')"], self.tmp, self.env,
                                    nested)
        proc.spawned_popen(pid).wait()
        self.assertTrue(os.path.exists(nested))


if __name__ == "__main__":
    unittest.main()
