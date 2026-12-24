"""Every `.ps1` this repo ships is parsed by a real PowerShell, when one is present.

WHY THIS EXISTS. `install/install.ps1` has carried this in its own header since it was
written::

    #  Worse: it has never been PARSED either. There is no PowerShell on the machine
    #  it was written on, so not one line has been checked by anything but a human
    #  reading it. Treat the first run as an experiment, not an installation, and
    #  expect a syntax error before you expect a working install.

`docs/INSTALL.md` §6 repeats the prediction, and the sibling guard in `test_doc_links.py`
says in as many words that "this repo cannot run PowerShell". All three were true. None of
them is a property of the code — they are a property of the *laptop*, and the laptop is the
thing that changed: `brew install powershell` puts PowerShell 7.6.5 on macOS, and the
parser it ships is the same `System.Management.Automation.Language.Parser` that Windows
runs. A claim that rested on a missing tool stops resting on anything the moment the tool
is installed.

Measured 2026-08-27, PowerShell 7.6.5 on darwin/arm64: **all seven scripts parse with zero
errors**, so the header's prediction was wrong about syntax. That is a boring result and it
is the point — it was never *known*, and now it is checked on every run rather than
predicted.

Two properties, both taken from the tokenizer in `tests/ps_lint.ps1` rather than from a
regex:

  * **it parses.** Nothing subtler is claimed. Parsing is not running, and none of these
    scripts has still ever been run on Windows; `Get-Service`, `New-Service`, the registry
    and the firewall cmdlets do not exist on this platform to be exercised. What this
    kills is the first-contact syntax error, which is the failure the header predicted and
    the cheapest one to still be shipping.

  * **no string literal carries a byte above 0x7F.** This generalises `install.ps1`'s ASCII
    rule (see `WindowsInstallerIsAsciiAndDocumentedTest`) from that one file to every
    script, and *narrows* it at the same time: comments may hold an em dash, because a
    comment never reaches a console, while a string may be printed into a legacy Windows
    code page and become mojibake in the middle of an error message. Telling those apart
    needs a tokenizer; a byte scan cannot, which is why the existing rule could only ever
    be all-or-nothing on a single hand-audited file.

    It found two on its first run, both in `install/windows-bootstrap-fix.ps1`, both inside
    `Say '...'` calls that print to the operator's console — line 78's "Do not keep pasting
    — send me the lines above." and line 113's "(a browser window will open — that step is
    yours)". Fixed to hyphens in the same commit. Every other non-ASCII byte in that
    directory is in a comment and is left alone.

**These tests SKIP when `pwsh` is absent**, which includes CI. That is deliberate and it is
a real limitation, not a hedge: this guard runs on a developer machine with the dev-only
tool installed, exactly as `ruff` does (AGENTS.md). A skip is honest about having checked
nothing; the alternative — reimplementing a PowerShell parser in Python to keep CI green —
would check something that is not PowerShell.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINTER = os.path.join(REPO, "tests", "ps_lint.ps1")

#: Resolved once. `None` means no PowerShell on this machine and every test below skips.
PWSH = shutil.which("pwsh") or shutil.which("powershell")

SKIP_WHY = (
    "no PowerShell on this machine, so nothing was checked. Install it (macOS: "
    "`brew install powershell`) to run these; see this module's docstring for why a "
    "Python reimplementation would be worse than a skip."
)


def _report():
    """Run the linter and return its JSON, or raise with the raw output on failure."""
    proc = subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-File", LINTER],
        cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace").strip()
    if proc.returncode != 0 or not out:
        raise AssertionError(
            "tests/ps_lint.ps1 did not produce a report (exit %s).\nstdout: %s\nstderr: %s"
            % (proc.returncode, out or "<empty>", err or "<empty>"))
    try:
        return json.loads(out)
    except ValueError as exc:
        raise AssertionError("tests/ps_lint.ps1 emitted non-JSON: %s\n%s" % (exc, out))


@unittest.skipIf(PWSH is None, SKIP_WHY)
class PowerShellScriptsParseTest(unittest.TestCase):

    def test_the_linter_actually_found_the_scripts(self):
        """A linter that reports on an empty set passes vacuously and guards nothing.

        `tests/install_guard.sh` is in the tree with a hardcoded `SRC` pointing at another
        repository, where it runs and PASSES against the wrong tree (gap 5c). That is the
        failure this assertion refuses to repeat: the count is checked before the verdict,
        so an empty report is a failure rather than a pass.
        """
        report = _report()
        shipped = {n for n in os.listdir(os.path.join(REPO, "install"))
                   if n.endswith(".ps1")}
        self.assertTrue(shipped, "install/ ships no .ps1 at all -- has the layout moved?")
        missing = sorted(shipped - set(report))
        self.assertEqual([], missing,
                         "ps_lint.ps1 reported on no such file, so these went unchecked: %s"
                         % missing)

    def test_every_powershell_script_parses(self):
        report = _report()
        broken = {name: r["parse_errors"] for name, r in report.items() if r["parse_errors"]}
        self.assertEqual(
            {}, broken,
            "PowerShell cannot parse these, so the first run on Windows fails before it "
            "starts:\n%s" % json.dumps(broken, indent=2, sort_keys=True))

    def test_no_printable_string_leaves_ascii(self):
        report = _report()
        bad = {name: r["nonascii_strings"] for name, r in report.items()
               if r["nonascii_strings"]}
        self.assertEqual(
            {}, bad,
            "a string literal here can be printed to a Windows console still running a "
            "legacy code page, where these bytes become mojibake in the middle of a "
            "message somebody is reading to find out what went wrong. Use ASCII in "
            "strings; comments are exempt and unaffected:\n%s"
            % json.dumps(bad, indent=2, sort_keys=True))


def bare_counts(source):
    """[(line, text)] for every `(...).Count` / `.Length` on a PIPELINE RESULT that is not wrapped in `@(...)`.

    Under Set-StrictMode, Windows PowerShell 5.1 has no `.Count` on `$null`, and a pipeline or a script block that
    emits nothing returns `$null`, not an empty array. So `(& $untrusted).Count -ne 0` THROWS in exactly the case
    that means success (nothing left): the real Windows run of install.ps1 hit it after the ACL was fixed and the
    install aborted before gbd.cmd and gb.cmd were written (a maintainer, row 2). `@(...)` makes it an array that always has
    a Count. The paren group counts as a pipeline result when it holds `& $x`, a pipe, or a cmdlet call."""
    out = []
    for m in re.finditer(r"\)\.(?:Count|Length)\b", source):
        depth, i = 0, m.start()
        while i >= 0:
            if source[i] == ")":
                depth += 1
            elif source[i] == "(":
                depth -= 1
                if depth == 0:
                    break
            i -= 1
        if i < 0:
            continue
        inner = source[i + 1:m.start()]
        wrapped = i > 0 and source[i - 1] == "@"
        pipeline = re.search(r"&\s*\$\w+|\||\b(?:Get|Where|Select|Sort|ForEach|Measure)-\w+", inner)
        if pipeline and not wrapped:
            out.append((source.count("\n", 0, i) + 1, source[max(0, i - 8):m.end()].replace("\n", " ")))
    return out


class StrictModeCountTest(unittest.TestCase):
    """No `.Count` on a bare pipeline result in a script that runs under Set-StrictMode (see `bare_counts`)."""

    def test_the_check_finds_the_bug_that_aborted_a_real_install(self):
        self.assertEqual(len(bare_counts("if ((& $untrusted).Count -ne 0) { throw 'x' }")), 1)
        self.assertEqual(len(bare_counts("if (@(& $untrusted).Count -ne 0) { throw 'x' }")), 0)
        self.assertEqual(len(bare_counts("$n = (Get-ChildItem $p | Where-Object { $_ }).Count")), 1)
        self.assertEqual(len(bare_counts("$n = @(Get-ChildItem $p | Where-Object { $_ }).Count")), 0)
        self.assertEqual(len(bare_counts("$n = ($a + $b).Count")), 0, "plain arithmetic is not a pipeline")

    def test_no_strict_script_has_one(self):
        bad = []
        for dirpath, _dirs, files in os.walk(REPO):
            for name in files:
                if not name.endswith(".ps1"):
                    continue
                path = os.path.join(dirpath, name)
                with open(path, "r", encoding="utf-8") as handle:
                    text = handle.read()
                if "Set-StrictMode" not in text:
                    continue
                bad += ["%s:%d %s" % (os.path.relpath(path, REPO), n, t) for n, t in bare_counts(text)]
        self.assertEqual([], bad, "a bare (...).Count under Set-StrictMode throws on a null result; wrap it in @(...)")

    def test_the_acl_check_that_failed_on_real_windows_is_wrapped(self):
        with open(os.path.join(REPO, "install", "install.ps1"), "r", encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("@(& $untrusted).Count -ne 0", text)


class WindowsNativeStackFirewallContractTest(unittest.TestCase):
    """The native stack has a reproducible, LAN-scoped firewall contract."""

    def setUp(self):
        path = os.path.join(REPO, "install", "install-windows-stack.ps1")
        with open(path, "r", encoding="utf-8") as handle:
            self.text = handle.read()

    def test_the_rule_is_scoped_to_the_fabric_ports_network_and_interpreter(self):
        self.assertIn("-LocalPort @($RunnerPort,$MindseyePort)", self.text)
        self.assertIn("-RemoteAddress $TrustedNetwork", self.text)
        self.assertIn("-Program $python", self.text)
        self.assertIn("'192.168.0.0/16'", self.text)

    def test_the_task_and_firewall_receive_the_same_ports_and_network(self):
        self.assertIn("-RunnerPort {1} -MindseyePort {2} -TrustedNetwork", self.text)
        self.assertIn("$actionArguments = (", self.text)
        self.assertIn("$command = 'conhost.exe --headless powershell.exe ' + $actionArguments", self.text)
        supervisor_path = os.path.join(REPO, "install", "windows-stack-supervisor.ps1")
        with open(supervisor_path, "r", encoding="utf-8") as handle:
            supervisor = handle.read()
        self.assertIn("[string] $TrustedNetwork", supervisor)
        self.assertIn("-Value $TrustedNetwork", supervisor)

    def test_the_supervisor_points_brainstem_at_psmux(self):
        # stemd on Windows picks WezTerm unless COCKPIT_TMUX is set, and was blind on
        # host-b for exactly that reason (0 agents / 52,972 surveys, 2026-09-28).
        # The export must come AFTER GB_TMUX is resolved and BEFORE stemd starts.
        supervisor_path = os.path.join(REPO, "install", "windows-stack-supervisor.ps1")
        with open(supervisor_path, "r", encoding="utf-8") as handle:
            supervisor = handle.read()
        self.assertIn("$env:COCKPIT_TMUX = $env:GB_TMUX", supervisor)
        export = supervisor.index("$env:COCKPIT_TMUX = $env:GB_TMUX")
        self.assertGreater(export, supervisor.index("$env:GB_TMUX ="))
        self.assertLess(export, supervisor.index("bin\\stemd"))

    def test_a_non_elevated_install_reports_that_it_did_not_change_the_firewall(self):
        self.assertIn("WindowsBuiltInRole]::Administrator", self.text)
        self.assertIn("firewall rule not changed", self.text)

    def test_uninstall_removes_only_the_stack_specific_rule(self):
        self.assertIn("$firewallName = 'Galaxy Brain native stack (LAN)'", self.text)
        self.assertIn("Remove-NetFirewallRule", self.text)


    def test_a_scratch_run_can_leave_the_live_stack_alone(self):
        """Row 4 (tools/check_windows_stack_task.ps1): -Supervisor, -LauncherDir and -SkipFirewall
        default to the real install, and -SkipFirewall gates BOTH the rule's removal on
        -Uninstall (found by display name alone, so it would hit the live rule) and its creation."""
        self.assertIn("[string] $Supervisor = ''", self.text)
        self.assertIn("if (-not $Supervisor) { $Supervisor = Join-Path $PSScriptRoot 'windows-stack-supervisor.ps1' }",
                      self.text)
        self.assertIn("[string] $LauncherDir = (Join-Path $env:LOCALAPPDATA 'GalaxyBrain')", self.text)
        uninstall = self.text[self.text.index("if ($Uninstall) {"):self.text.index("exit 0")]
        self.assertLess(uninstall.index("if ($SkipFirewall) {"),
                        uninstall.index("Remove-NetFirewallRule"))
        self.assertLess(self.text.index("if ($SkipFirewall) {"), self.text.index("New-NetFirewallRule"))
        self.assertLess(self.text.index("if ($SkipFirewall) {"), self.text.index("} elseif ($admin) {"))
        self.assertEqual(self.text.count("$Supervisor = Join-Path"), 1, "only the empty parameter's default")
        self.assertNotIn("$supervisor = Join-Path", self.text, "the parameter, not a fixed path")


class WindowsNativeStackNoConsoleTest(unittest.TestCase):
    """The task launches through wscript and a headless console host, so no window flashes on the
    watchdog. Measured on Windows by tools/check_windows_console_flash.ps1."""

    def setUp(self):
        path = os.path.join(REPO, "install", "install-windows-stack.ps1")
        with open(path, "r", encoding="utf-8") as handle:
            self.text = handle.read()

    def test_the_task_executes_wscript_and_never_powershell(self):
        self.assertEqual(re.findall(r"-Execute\s+'([^']*)'", self.text), ["wscript.exe"])
        self.assertIn("('//B //Nologo \"{0}\"' -f $launcher)", self.text)

    def test_the_launcher_is_one_hidden_headless_vbscript_statement_in_ascii(self):
        self.assertIn("$launcher = Join-Path $launcherDir 'start-native-stack.vbs'", self.text)
        self.assertIn("'conhost.exe --headless powershell.exe '", self.text)
        self.assertIn("""'CreateObject("WScript.Shell").Run "' + $command.Replace('"', '""') + '", 0, False'""",
                      self.text)
        self.assertIn("""[IO.File]::WriteAllText($newLauncher, $statement + "`r`n", [Text.Encoding]::ASCII)""",
                      self.text)

    def test_the_four_absolute_arguments_are_always_baked_in(self):
        self.assertIn("\n$actionArguments += (' -GalaxyRoot \"{0}\" -BrainstemRoot \"{1}\" "
                      "-RunnerName \"{2}\" -StateRoot \"{3}\"' -f `", self.text)
        for name in ("GalaxyRoot", "BrainstemRoot", "StateRoot"):
            self.assertIn("$%s = Resolve-Absolute $%s\n" % (name, name), self.text)
        for name in ("GalaxyRoot", "BrainstemRoot", "RunnerName"):
            self.assertIn("\n    [string] $%s = " % name, self.text)
        self.assertIn("if (-not $StateRoot) { $StateRoot = $HOME }", self.text)

    def test_uninstall_removes_the_launcher_and_the_cmd_is_not_written(self):
        start = self.text.index("if ($Uninstall) {")
        uninstall = self.text[start:self.text.index("exit 0", start)]
        self.assertIn("Stop-LaunchedSupervisor", uninstall)
        self.assertIn("Remove-LauncherFile 'remove-launcher' $launcher", uninstall)
        self.assertIn("Remove-LauncherFile 'remove-old-launcher' $oldLauncher", uninstall)
        self.assertNotIn("Set-Content", self.text)
        self.assertNotIn("WriteAllText($oldLauncher", self.text)
        self.assertNotIn("@echo off", self.text)
        self.assertIn("Remove-LauncherFile 'remove-old-launcher' $oldLauncher", self.text[self.text.index("exit 0", start):])

    def test_the_flash_check_needs_admin_and_uses_a_scratch_task(self):
        job = os.path.join(REPO, os.pardir, "tools", "check_windows_console_flash.ps1")
        if not os.path.isfile(job):
            self.skipTest("tools/ is the monorepo root's; not in a standalone galaxy-brain")
        with open(job, encoding="utf-8") as handle:
            text = handle.read()
        self.assertLess(text.index("Write-Output 'NEEDS-ADMIN'"), text.index("& $installer -TaskName"))
        self.assertIn("exit 3", text)
        for word in ("-ScratchRun", "-SkipFirewall", "Enable-ScheduledTask", "Start-ScheduledTask",
                     "MainWindowHandle", "'OpenConsole'", "PASS console-flash visible=0 runs=",
                     "FAIL console-flash visible=", "-Uninstall -TaskName"):
            self.assertIn(word, text)


class WindowsNativeStackPsmuxContractTest(unittest.TestCase):
    """The native supervisor selects psmux without owning a local conductor."""

    def setUp(self):
        path = os.path.join(REPO, "install", "windows-stack-supervisor.ps1")
        with open(path, "r", encoding="utf-8") as handle:
            self.text = handle.read()

    def test_psmux_is_the_tmux_backend(self):
        self.assertIn("$env:GB_SESSION_BACKEND = 'tmux'", self.text)
        self.assertIn("$env:GB_TMUX", self.text)
        self.assertIn("marlocarlo.psmux", self.text)

    def test_supervisor_does_not_create_a_competing_local_conductor(self):
        self.assertNotIn("Repair-Conductor", self.text)
        self.assertNotIn("ensure-windows-conductor.py", self.text)
        self.assertNotIn("wezterm", self.text.lower())


class WindowsOneElevatedStepTest(unittest.TestCase):
    """WN-02: -Elevated, the link watcher and the retired gbd-only installer. Text checks; the
    behaviour is measured on the Windows box."""

    def _read(self, *parts):
        with open(os.path.join(REPO, *parts), encoding="utf-8") as handle:
            return handle.read()

    def setUp(self):
        self.inst = self._read("install", "install-windows-stack.ps1")
        self.sup = self._read("install", "windows-stack-supervisor.ps1")
        self.old = self._read("install", "install-service.ps1")

    def test_the_new_parameters(self):
        self.assertIn("\n    [switch] $Elevated,", self.inst)
        self.assertIn("\n    [switch] $LinkWatch\n)", self.sup)

    def test_every_step_says_done_or_skip_and_in_order(self):
        order = [self.inst.index('"DONE register-task ($LogonType)"')]
        order += [self.inst.index("'DONE %s'" % step)
                  for step in ("firewall", "icacls", "safe-directory")]
        self.assertEqual(order, sorted(order))
        self.assertIn("'SKIP firewall (loopback bind", self.inst)
        self.assertIn("} elseif ($Bind -ne 'lan') {", self.inst)
        self.assertIn("'SKIP safe-directory (already listed", self.inst.replace('"', "'"))
        self.assertLess(order[-1], self.inst.index("Start-ScheduledTask -TaskName $TaskName\n"))

    def test_without_elevated_it_prints_needs_elevation_and_does_not_add_the_rule(self):
        self.assertIn("'NEEDS-ELEVATION firewall'", self.inst)
        self.assertIn("$admin = [bool]$Elevated", self.inst)

    def test_elevated_without_an_administrator_stops_before_anything_with_the_command(self):
        check = self.inst.index("if ($Elevated) {")
        self.assertLess(check, self.inst.index("if ($Uninstall) {"))
        block = self.inst[check:self.inst.index("\n}", check)]
        self.assertIn("WindowsBuiltInRole]::Administrator", block)
        self.assertIn("Get-RerunCommand $PSBoundParameters", block)
        self.assertIn("powershell -ExecutionPolicy Bypass -File", self.inst[:check])
        self.assertIn("exit 1", block)

    def test_the_acl_function_is_the_supervisors(self):
        def function(text):
            start = text.index("function Protect-StateDirectory {")
            return text[start:text.index("\n}", start)]
        self.assertEqual(function(self.inst), function(self.sup))

    def test_safe_directory_uses_forward_slashes(self):
        self.assertIn(r"$safe = $checkout.Replace('\', '/')", self.inst)
        self.assertIn("config --global --add safe.directory $safe", self.inst)

    def test_link_watch_and_the_tunnel_file_are_mutually_exclusive(self):
        both = self.sup.index("if ($LinkWatch -and $TunnelArgsFile) {")
        self.assertLess(both, self.sup.index("New-Object System.Threading.Mutex"))
        self.assertIn("mutually exclusive", self.sup[both:both + 200])

    def test_the_watcher_starts_only_when_gb_link_list_exits_0(self):
        start = self.sup.index("if ($LinkWatch) {")
        block = self.sup[start:self.sup.index("\n}", start)]
        self.assertIn("-Arguments @('link','list')", block)
        self.assertIn("$probe.ExitCode -eq 0", block)
        self.assertIn("$want += 'linkwatch'", block)
        self.assertEqual(self.sup.count("'link watch: gb link not built in this version'"), 1)
        self.assertIn("-Arguments @('link','watch','--interval','60')", self.sup)
        self.assertIn("'linkwatch' { return ($Row.Name -like 'python*'", self.sup)

    def test_the_installer_passes_link_watch_when_a_link_is_configured(self):
        self.assertIn("Join-Path $state 'links') -Filter '*.json'", self.inst)
        self.assertIn("if ($linkWatch) { $actionArguments += ' -LinkWatch' }", self.inst)
        self.assertIn("if ($linkWatch) { $inner += ' -LinkWatch' }", self.inst)

    def test_install_service_is_a_stub_that_still_uninstalls(self):
        self.assertIn("'install-service.ps1 is retired: use install-windows-stack.ps1'", self.old)
        self.assertIn("exit 2", self.old)
        self.assertLess(self.old.index("if (-not $Uninstall) {"), self.old.index("Unregister-ScheduledTask"))
        self.assertIn("$taskName = 'gbd'", self.old)
        self.assertIn("'agent-fabric fabricd (LAN)'", self.old)
        self.assertIn("Remove-NetFirewallRule", self.old)
        for gone in ("Register-ScheduledTask ", "New-NetFirewallRule", "Start-ScheduledTask"):
            self.assertNotIn(gone, self.old)


class PsmuxServersProbeTest(unittest.TestCase):
    """WN-10's probe judges "the server is gone" by processes, and leaves none behind (the gate box)."""

    def setUp(self):
        path = os.path.join(REPO, os.pardir, "tools", "win_job_psmux_servers.ps1")
        if not os.path.isfile(path):
            self.skipTest("tools/ is the monorepo root's; not in a standalone galaxy-brain")
        with open(path, encoding="ascii") as handle:
            text = handle.read().replace("\r\n", "\n")
        self.text = text
        self.source = text[text.index("$probeSource = @'\n") + 18:text.index("\n'@\n")]

    def _functions(self, own_pid=9999):
        start, end = self.source.index("def alive("), self.source.index("def asked(")
        # a stand-in os: the probe skips its own pid, and the real one can equal a made-up pid below
        scope = {"os": types.SimpleNamespace(getpid=lambda: own_pid)}
        exec(self.source[start:end], scope)
        return scope

    def test_the_tree_follows_parents_and_never_a_reused_pid(self):
        scope = self._functions()
        rows = {10: (1, "psmux.exe", 100), 11: (10, "powershell.exe", 110), 12: (11, "python.exe", 120),
                13: (10, "old.exe", 50), 21: (20, "powershell.exe", 210),   # 20 has exited
                30: (1, "psmux.exe", 300), 31: (30, "powershell.exe", 310)}
        tracked = {10: 100, 20: 200}
        scope["grow"](rows, tracked)
        self.assertEqual({10, 11, 12, 20, 21}, set(tracked), "another server and its pane are never ours")
        self.assertEqual([10, 11, 12, 21], scope["alive"](rows, tracked))
        reused = {10: (1, "other.exe", 900), 14: (10, "child.exe", 910)}
        tracked = {10: 100}
        scope["grow"](reused, tracked)
        self.assertEqual({10: 100}, tracked)
        self.assertEqual([], scope["alive"](reused, tracked))

    def test_the_probe_never_tracks_itself(self):
        tracked = {10: 100}
        self._functions(own_pid=11)["grow"]({10: (1, "psmux.exe", 100), 11: (10, "python.exe", 110),
                                              12: (10, "powershell.exe", 120)}, tracked)
        self.assertEqual({10: 100, 12: 120}, tracked)

    def test_no_cim_and_the_pids_are_psmux_own(self):
        for word in ("CimInstance", "WmiObject"):
            self.assertNotIn(word, self.text)
        for word in ('"#{pid}"', '"#{pane_pid}"', "CreateToolhelp32Snapshot", "pid_source=%s", '"snapshot"'):
            self.assertIn(word, self.source)
        create = self.source.index('sessions.create("wn10", name, spec)')
        self.assertLess(create, self.source.index("record(label)", create))
        self.assertLess(self.source.index("record(label)", create), self.source.index("sessions.end(name"))

    def test_leftovers_fail_and_are_killed_in_a_finally(self):
        compile(self.source, "probe.py", "exec")
        self.assertIn("servers-left=%d", self.source)
        cleanup = self.source[self.source.rindex("    finally:\n"):]
        # os.kill, not taskkill (access-denied for a standard user on the gate box, and its failure was
        # swallowed while "killed" was printed); every kill is verified, and a survivor fails the probe
        self.assertIn("os.kill(pid, 9)", cleanup)
        self.assertNotIn('["taskkill"', cleanup)
        self.assertLess(cleanup.index("os.kill(pid, 9)"), cleanup.index("survivors = alive(look(), tracked)"))
        self.assertIn('problems.append("cleanup-failed pids=%s"', cleanup)
        self.assertLess(cleanup.index("if survivors:"), cleanup.index("(verified gone)"))
        self.assertNotIn('"kill-server"', self.source)


class WindowsTaskStepWithoutElevationTest(unittest.TestCase):
    """A standard user is denied the ScheduledTasks cmdlets (CIM): without -Elevated that is
    NEEDS-ELEVATION and exit 0, and start-native-stack.vbs.new is never left behind."""

    def setUp(self):
        with open(os.path.join(REPO, "install", "install-windows-stack.ps1"), encoding="ascii") as f:
            inst = f.read().replace("\r\n", "\n")
        self.inst = inst
        self.block = inst[inst.index("$newLauncher = $launcher + '.new'"):
                          inst.index("# Keep one stack-specific rule")]

    def test_the_whole_task_step_is_inside_the_try(self):
        start = self.block.index("    try {\n")
        caught = self.block.index("    } catch {\n")
        for cmd in ("New-ScheduledTaskAction", "New-ScheduledTaskTrigger", "New-ScheduledTaskPrincipal",
                    "New-ScheduledTaskSettingsSet", "Register-ScheduledTask"):
            self.assertNotIn(cmd + " -", self.inst[:self.inst.index(self.block)], cmd)
            self.assertTrue(start < self.block.index(cmd) < caught, cmd)

    def test_the_catch_says_needs_elevation_only_without_elevated(self):
        catch = self.block[self.block.index("    } catch {\n"):self.block.index("if ($registered) {")]
        fail = catch.index("if ($Elevated -or -not $denied) {")
        self.assertLess(fail, catch.index("'FAILED register-task "))
        self.assertLess(catch.index("            throw\n"),
                        catch.index('"NEEDS-ELEVATION register-task ($reason)"'))

    def test_nothing_old_is_touched_unless_registered_and_new_is_removed_in_a_finally(self):
        swap = self.block.index("if ($registered) {")
        for step in ("Stop-ScheduledTask", "Stop-LaunchedSupervisor", "Move-Item", "Remove-LauncherFile"):
            self.assertGreater(self.block.index(step), swap, step)
        final = self.block[self.block.index("\n} finally {\n"):]
        self.assertIn("Remove-Item -LiteralPath $newLauncher -Force", final)
        self.assertLess(self.block.index("try {\n"), self.block.index("WriteAllText($newLauncher"))
        tail = self.inst[self.inst.index("if (-not $registered) {"):]
        self.assertLess(tail.index("exit 0"), tail.index("Start-ScheduledTask"))


if __name__ == "__main__":
    unittest.main()


class SupervisorNoDoubleStartTest(unittest.TestCase):
    """The stack runs from ONE task (at startup, as the user, S4U). A second copy for the same
    user and state (a stray manual start, an old task, a copy in an interactive logon) must
    never start a second gbd, stemd or tunnel, in either order, nor stop or replace the other's.
    Executed end to end by tools/check_windows_stack_no_double_start.ps1 on a Windows host; this
    pins the structure that job depends on, so it cannot quietly come apart where no Windows
    host runs."""

    def setUp(self):
        with open(os.path.join(REPO, "install", "windows-stack-supervisor.ps1"), encoding="utf-8") as f:
            self.sup = f.read()
        self.loop = self.sup[self.sup.index("    while ($true) {"):]

    def test_each_component_lock_is_a_lock_file_and_a_global_mutex_keyed_by_the_state(self):
        self.assertIn("[IO.FileShare]::None", self.sup)
        self.assertIn("$lockDir = Join-Path $state 'stack-locks'", self.sup)
        self.assertIn("('Global\\GalaxyBrainStack-' + $Name + '-' + $stackKey)", self.sup)
        self.assertIn("$stackKey = [IO.Path]::GetFullPath($state)", self.sup)
        self.assertIn("[System.Threading.AbandonedMutexException]", self.sup)
        # a mutex this token cannot open was made by someone else: it counts as held
        lock = self.sup[self.sup.index("function Enter-ComponentLock"):self.sup.index("$tunnelArgs = ''")]
        self.assertLess(lock.index("[IO.FileShare]::None"), lock.index("Global\\GalaxyBrainStack-"))
        self.assertIn("if (-not $owned) {", lock)

    def test_the_lock_is_taken_before_the_scan_and_the_scan_before_any_start(self):
        lock = self.loop.index("if (-not (Enter-ComponentLock $name)) {")
        scan = self.loop.index("Get-CimInstance Win32_Process -Filter $processFilter -ErrorAction Stop")
        adopt = self.loop.index("if ($running.Count -eq 1) {")
        port = self.loop.index("GetActiveTcpListeners()")
        start = self.loop.index("$proc = Start-Component $name")
        self.assertLess(lock, scan)
        self.assertLess(scan, adopt)
        self.assertLess(adopt, port)
        self.assertLess(port, start)
        # an unreadable process list starts nothing that pass
        self.assertIn("starting nothing this pass", self.loop)
        self.assertLess(self.loop.index("starting nothing this pass"), self.loop.index("break"))

    def test_more_than_one_running_starts_none(self):
        many = self.loop.index("if ($running.Count -gt 1) {")
        self.assertIn("starting none, stopping none", self.loop[many:many + 400])

    def test_nothing_is_ever_stopped(self):
        for word in ("Stop-Process", "taskkill", ".Kill(", "Stop-ScheduledTask"):
            self.assertNotIn(word, self.sup)

    def test_adoption_is_scoped_to_this_stacks_ports_and_tunnel(self):
        self.assertIn("(Test-PortArgument $line $RunnerPort)", self.sup)
        self.assertIn("(Test-PortArgument $line $MindseyePort)", self.sup)
        self.assertIn("-and $line -cmatch $tunnelPattern)", self.sup)
        self.assertNotIn("brainstem-main", self.sup)

    def test_the_tunnel_is_off_unless_named_and_must_be_adoptable(self):
        self.assertIn("[string] $TunnelArgsFile = ''", self.sup)
        self.assertIn("if ($tunnelArgs) { $want += 'tunnel' }", self.sup)
        self.assertIn("-TunnelMatch is not an -R forward on the tunnel argument line", self.sup)

    def _tunnel_block(self):
        return self.sup[self.sup.index("if ($TunnelArgsFile) {"):self.sup.index("$want = @('gbd')")]

    def test_the_args_file_is_accepted_at_one_protected_path_only(self):
        # whoever can write the args file runs code as the user (ssh ProxyCommand), so it is read
        # only from the state directory Protect-StateDirectory restricts, and never through a link
        blk = self._tunnel_block()
        self.assertIn("$argsAt = [IO.Path]::GetFullPath((Join-Path $state 'gb-tunnel.args'))", blk)
        self.assertIn("[string]::Equals([IO.Path]::GetFullPath($TunnelArgsFile), $argsAt,", blk)
        self.assertIn("the only accepted path is $argsAt", blk)
        self.assertIn("[IO.FileAttributes]::ReparsePoint", blk)
        # the check runs before the file is read, and the file is read from $argsAt, not the parameter
        self.assertLess(blk.index("the only accepted path is"), blk.index("Get-Content -LiteralPath $argsAt"))
        self.assertNotIn("Get-Content -LiteralPath $TunnelArgsFile", self.sup)
        # and the state directory is protected before any of it
        self.assertLess(self.sup.index("Protect-StateDirectory -Path $state\n"), self.sup.index("if ($TunnelArgsFile) {"))

    def test_tunnel_match_is_the_r_spec_as_a_whole_argument(self):
        blk = self._tunnel_block()
        self.assertIn("if ($TunnelMatch -notmatch '^(?:[^\\s:]+:)?\\d+:[^\\s:]+:\\d+$') {", blk)
        self.assertIn("$tunnelPattern = '(?:^|\\s)\"?-R\"?\\s*\"?' + [regex]::Escape($TunnelMatch) + '\"?(?=\\s|$)'", blk)
        self.assertIn("if ($tunnelArgs -cnotmatch $tunnelPattern) {", blk)
        # a looser identity (any substring of the line) is gone
        self.assertNotIn("IndexOf($TunnelMatch", self.sup)
        # the pattern, applied the way the supervisor applies it, takes only the -R argument
        import re
        def pattern(spec):
            return r'(?:^|\s)"?-R"?\s*"?' + re.escape(spec) + r'"?(?=\s|$)'
        line = ('-N -i "C:\\p\\.ssh\\key" -L 127.0.0.1:18787:127.0.0.1:8787 '
                '-R 127.0.0.1:18788:127.0.0.1:8787 user@10.0.0.2')
        self.assertTrue(re.search(pattern("127.0.0.1:18788:127.0.0.1:8787"), line))
        for loose in ("127.0.0.1:18788:127.0.0.1:878", "18788:127.0.0.1:8787", "127.0.0.1:18787:127.0.0.1:8787"):
            self.assertFalse(re.search(pattern(loose), line), loose)
        self.assertFalse(re.search(pattern("127.0.0.1:18788:127.0.0.1:8787"),
                                   "ssh -L 127.0.0.1:18788:127.0.0.1:8787 user@10.0.0.2"))

    def test_gbd_binds_loopback_unless_lan_is_asked_for_by_name(self):
        self.assertIn("[ValidateSet('127.0.0.1', 'lan')]\n    [string] $Bind = '127.0.0.1',", self.sup)
        self.assertNotIn("$bind = 'lan'", self.sup)
        self.assertIn("@('--bind',$bind,'--port'", self.sup)

    def test_loopback_holds_trusted_networks_to_127_0_0_1_only(self):
        start = self.sup.index("$trusted = Join-Path $state 'trusted-networks'")
        blk = self.sup[start:self.sup.index("# NO DOUBLE START.")]
        lan, rest = blk.split("} else {", 1)
        # -TrustedNetwork is appended ONLY on a LAN bind
        self.assertIn("if ($bind -eq 'lan') {", lan)
        self.assertIn("Add-Content -LiteralPath $trusted -Value $TrustedNetwork", lan)
        self.assertNotIn("$TrustedNetwork", rest)
        # on loopback every entry but 127.0.0.1/32 is dropped and the file rewritten to it alone
        self.assertIn("$droppedTrusted = @($entries | Where-Object { $_ -ne '127.0.0.1/32' })", rest)
        self.assertIn("if ($droppedTrusted.Count -or $entries.Count -ne 1) {", rest)
        self.assertIn("Set-Content -LiteralPath $trusted -Value (@($comments) + @('127.0.0.1/32'))", rest)
        self.assertEqual(self.sup.count("Add-Content -LiteralPath $trusted"), 1)
        self.assertIn("'trusted-networks: loopback bind, removed '", self.sup)
        # the rule keys on the bind actually used, after -Scratch may have forced loopback
        self.assertLess(self.sup.index("$bind = '127.0.0.1'"), start)

    def _stemd_start(self):
        start = self.sup.index("        'stemd' {\n            $stemdArgs")
        return self.sup[start:self.sup.index("        'tunnel' {", start)]

    def test_stemd_gets_loopback_only_unless_lan_is_asked_for_by_name(self):
        blk = self._stemd_start()
        self.assertIn("$stemdArgs = @('--port',[string]$MindseyePort)", blk)
        self.assertIn("if ($bind -ne 'lan') { $stemdArgs += '--loopback-only' }", blk)
        self.assertIn("-Arguments $stemdArgs -LogName 'stemd'", blk)
        # the flag is added on exactly one condition and appears nowhere else as an argument
        self.assertEqual(self.sup.count("'--loopback-only'"), 1)
        # it keys on the bind actually used (after -Scratch forced loopback), never on $Bind alone
        self.assertNotIn("$Bind -ne 'lan'", self.sup)
        self.assertLess(self.sup.index("$bind = '127.0.0.1'"), self.sup.index(blk))
        # that the flag can only narrow is stemd's own selftest (part rest, 7a), not this layer's

    def test_on_loopback_a_stemd_listening_off_loopback_is_not_adopted(self):
        adopt = self.loop.index("if ($running.Count -eq 1) {")
        adopted = self.loop.index("$how = if ($mine[$name] -eq $running[0].ProcessId)", adopt)
        blk = self.loop[adopt:adopted]
        self.assertIn("if ($name -eq 'stemd' -and $bind -ne 'lan') {", blk)
        self.assertIn("$wide = Get-OffLoopbackListeners (Get-ComponentPorts $name)", blk)
        # unreadable and wide each refuse, log, and go on to the next component: no start, no stop
        self.assertIn("if ($null -eq $wide) {", blk)
        self.assertIn("if ($wide.Count) {", blk)
        self.assertIn("REFUSED adoption: running pid ", blk)
        self.assertEqual(blk.count("continue"), 2)
        self.assertEqual(blk.count("starting none, stopping none"), 1)
        self.assertNotIn("Start-Component", blk)
        fn = self.sup[self.sup.index("function Get-OffLoopbackListeners"):self.sup.index("$said = @{}")]
        self.assertIn("[System.Net.IPAddress]::IsLoopback($_.Address)", fn)
        self.assertIn("} catch { return $null }", fn)
        # an empty list stays a list, so "none off loopback" is never read as "unreadable"
        self.assertIn("return ,([string[]]@(", fn)

    def test_the_installer_passes_bind_only_when_given(self):
        with open(os.path.join(REPO, "install", "install-windows-stack.ps1"), encoding="utf-8") as f:
            inst = f.read()
        self.assertIn("[ValidateSet('127.0.0.1', 'lan')]\n    [string] $Bind = '',", inst)
        self.assertIn("if ($Bind) { $actionArguments += (' -Bind \"{0}\"' -f $Bind) }", inst)

    def test_the_job_runs_both_orders_in_scratch(self):
        job = os.path.join(REPO, os.pardir, "tools", "check_windows_stack_no_double_start.ps1")
        if not os.path.isfile(job):
            self.skipTest("tools/ is the monorepo root's; not in a standalone galaxy-brain")
        with open(job, encoding="utf-8") as f:
            text = f.read()
        self.assertLess(text.index("$h = Start-Sup $o 'headless' -NoStemd"), text.index("$l = Start-Sup $o 'logon'"))
        o2 = text.index("# ---- order 2")
        self.assertLess(text.index("$l = Start-Sup $o 'logon'", o2), text.index("$h = Start-Sup $o 'headless' -NoStemd", o2))
        self.assertIn("$taken = @(8787, 7431, 18787, 18788)", text)
        self.assertIn("'\" -Scratch' +", text)
        self.assertIn("$_.CommandLine.Contains($id) -and $_.ProcessId -ne $PID", text)
        self.assertIn("THE LIVE gbd PROCESSES CHANGED", text)
        self.assertNotIn("Stop-Process", text)
        # the job's tunnel args live at the one accepted path, matched by their -R spec
        self.assertIn("$o.ArgsFile = Join-Path $o.Fabric 'gb-tunnel.args'", text)
        self.assertIn("$_.CommandLine.Contains('-R ' + $o.Spec)", text)
        for case in ("'argsfile_elsewhere'", "'match_not_r_spec'", "'match_not_on_line'"):
            self.assertIn(case, text)
        self.assertIn("-Trusted '192.168.0.0/16'", text)
        self.assertIn("want only 127.0.0.1/32", text)
        # order 5 and the argument check: stemd is started --loopback-only, a wide one is refused
        self.assertIn("function Expect-LoopbackOnly($o, [string] $Step) {", text)
        self.assertEqual(text.count("Expect-LoopbackOnly $o 'after_logon'"), 2)
        self.assertIn("# ---- order 5", text)
        self.assertIn("s.bind(('0.0.0.0', port))", text)
        self.assertIn("*stemd: REFUSED adoption: running pid $($wide.Id) listens on 0.0.0.0:", text)
        self.assertIn("Expect-NoLog $o $s5 'solo' '*stemd: running pid * (adopted)*'", text)
        self.assertIn("if ($wide.HasExited) { Fail 'o5: the wide stemd was stopped' }", text)
        self.assertIn("' gb-ndst-wide-' + $id", text)
        # -SkipWideBind (review N2): off by default, skips exactly order 5 (the job's only non-loopback bind),
        # says so on its own line and in the verdict, and every other order asserts no scratch listener is wide
        self.assertIn("param(\n    # Skip order 5, the one case that binds 0.0.0.0 (a firewall prompt on a desktop). Off by default.\n"
                      "    [switch] $SkipWideBind,\n", text)
        o5 = text.index("# ---- order 5")
        gate = text.index("    if ($SkipWideBind) {\n        Say 'skipped' 'o5 (-SkipWideBind)", o5)
        self.assertLess(gate, text.index("$wide = Start-Process", o5))
        self.assertLess(gate, text.index("s.bind(('0.0.0.0', port))"))
        # every 0.0.0.0 the job binds or waits for sits inside the gate's else branch
        import re
        end = text.index("} catch {", gate)
        hits = [m.start() for m in re.finditer(r"'0\.0\.0\.0'", text)]
        self.assertEqual(len(hits), 2)
        self.assertTrue(all(gate < h < end for h in hits), hits)
        self.assertIn("PASS (o5 SKIPPED by -SkipWideBind: the wide-bind refusal was NOT exercised)", text)
        self.assertLess(text.index("if ($SkipWideBind) { Say 'verdict' 'PASS (o5 SKIPPED"), text.index("Say 'verdict' 'PASS'\n"))
        for step in ("'o1'", "'o2'", "'o3'"):
            self.assertIn("Expect-NoWideBind " + step, text)
        self.assertIn("-not [System.Net.IPAddress]::IsLoopback([System.Net.IPAddress]::Parse([string]$_.LocalAddress))", text)


class StemdDaemonLockSupervisorTest(unittest.TestCase):
    """Review N6 on acce96e7: stemd now refuses a second daemon on its state home (exit 3). The supervisor
    must (a) APPEND to stemd.log / stemd.error.log, never truncate them, so a refused start cannot wipe the
    holder's lines, and (b) back off after a start it made exited 3: no start while the lock file is held,
    one log line per change of state, a look only every 60 s. (a) is executed here: the launcher the .ps1
    hands python is run as is, against a log that already has a holder's line in it."""

    def setUp(self):
        with open(os.path.join(REPO, "install", "windows-stack-supervisor.ps1"), encoding="utf-8") as f:
            self.sup = f.read()
        self.loop = self.sup[self.sup.index("    while ($true) {"):]

    def _launcher(self):
        blk = self.sup[self.sup.index("$appendLauncher = "):self.sup.index("function Start-HiddenPython")]
        parts = re.findall(r'"([^"]*)"', blk)
        self.assertTrue(parts)
        return "".join(parts)

    def test_stemd_is_started_appending_and_the_append_branch_redirects_nothing(self):
        start = self.sup.index("        'stemd' {\n            $stemdArgs")
        stemd = self.sup[start:self.sup.index("        'tunnel' {", start)]
        self.assertIn("-Arguments $stemdArgs -LogName 'stemd' -Append", stemd)
        fn = self.sup[self.sup.index("function Start-HiddenPython"):self.sup.index("# -Bind lan:")]
        app = fn[fn.index("    if ($Append) {\n        return Start-Process"):]
        app = app[:app.index("\n    }\n") + 6]
        self.assertNotIn("RedirectStandard", app)
        self.assertIn("@('-X','utf8','-c',$appendLauncher,$stdout,$stderr,$Script) + $Arguments", fn)
        launcher = self._launcher()
        self.assertEqual(launcher.count("os.O_APPEND"), 1)   # one opener, o(p), used for both streams
        self.assertIn("((1,o(a[1])),(2,o(a[2])))", launcher)
        self.assertNotIn("O_TRUNC", launcher)
        self.assertNotIn('"', launcher)          # it travels inside one quoted argument
        self.assertIn("runpy.run_path(s,run_name='__main__')", launcher)

    def test_the_launcher_appends_and_runs_the_script_as_its_own_main(self):
        import tempfile
        launcher = self._launcher()
        with tempfile.TemporaryDirectory() as d:
            out, err = os.path.join(d, "stemd.log"), os.path.join(d, "stemd.error.log")
            for path in (out, err):
                with open(path, "w", encoding="utf-8") as f:
                    f.write("holder line\n")
            os.makedirs(os.path.join(d, "bin"))
            # not named for a brainstem program: tools/boundaries.py reads such a path join as a cli edge
            script = os.path.join(d, "bin", "fake_daemon")
            with open(script, "w", encoding="utf-8") as f:
                f.write("import os, sys\n"
                        "print('out', __name__, sys.argv[1:], sys.path[0] == os.path.dirname(os.path.realpath(__file__)))\n"
                        "sys.stderr.write('refused\\n')\n"
                        "raise SystemExit(3)\n")
            r = subprocess.run(["python3", "-X", "utf8", "-c", launcher, out, err, script, "--port", "7431"],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertEqual(r.stdout, "")
            with open(out, encoding="utf-8") as f:
                self.assertEqual(f.read(), "holder line\nout __main__ ['--port', '7431'] True\n")
            with open(err, encoding="utf-8") as f:
                self.assertEqual(f.read(), "holder line\nrefused\n")

    def test_a_log_it_cannot_open_goes_to_the_null_device_and_the_exit_code_survives(self):
        # review U4 on bda1201f: a log path that cannot be opened (here: a directory) must not kill the launcher
        # with exit 1, or a refusal (exit 3) would never arm the back-off
        import tempfile
        launcher = self._launcher()
        with tempfile.TemporaryDirectory() as d:
            unopenable = os.path.join(d, "a-directory")
            os.makedirs(unopenable)
            err = os.path.join(d, "stemd.error.log")
            ran = os.path.join(d, "ran")
            os.makedirs(os.path.join(d, "bin"))
            script = os.path.join(d, "bin", "fake_daemon")
            with open(script, "w", encoding="utf-8") as f:
                f.write("import sys\n"
                        "open(%r, 'w').write('yes')\n"
                        "print('to the null device')\n"
                        "sys.stderr.write('refused\\n')\n"
                        "raise SystemExit(3)\n" % ran)
            r = subprocess.run(["python3", "-X", "utf8", "-c", launcher, unopenable, err, script],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertNotIn("Traceback", r.stderr)
            with open(ran, encoding="utf-8") as f:
                self.assertEqual(f.read(), "yes")
            with open(err, encoding="utf-8") as f:
                self.assertEqual(f.read(), "refused\n")      # the stream that could be opened still appends

    def test_u1_a_refused_twin_does_not_delay_the_restart_of_the_holder_it_later_adopts(self):
        """Review U1 on bda1201f, the 12-10 shape, pass by pass:
          1. this supervisor starts stemd T; another stemd H already holds the lock and T exits 3;
          2. H is seen running and adopted;
          3. H really crashes;
          4. the next pass must START one (within the 10 s pass), not wait 60 s on T's old exit 3.
        Step 2 must forget T and drop any wait; step 3 must be noticed and end any delay; and the back-off
        can only be armed from a $procs entry, so a forgotten T can never arm it."""
        scan = self.loop.index("$running = @($rows | Where-Object { Test-Component $name $_ })")
        clear = self.loop.index("            if ($running.Count -ge 1) {")
        many = self.loop.index("            if ($running.Count -gt 1) {")
        one = self.loop.index("            if ($running.Count -eq 1) {")
        adopted = self.loop.index("Write-ComponentState $name ('running pid ' + $running[0].ProcessId")
        backoff = self.loop.index("                $last = $procs[$name]")
        start = self.loop.index("$proc = Start-Component $name")
        # step 2 happens on every pass that sees a holder, before every branch that can `continue` on it
        self.assertLess(scan, clear)
        self.assertLess(clear, many)
        self.assertLess(many, one)
        self.assertLess(one, adopted)
        self.assertLess(adopted, backoff)
        self.assertLess(backoff, start)
        blk = self.loop[clear:many]
        seen = blk[:blk.index("} elseif ($seenHolder.ContainsKey($name)) {")]
        gone = blk[blk.index("} elseif ($seenHolder.ContainsKey($name)) {"):]
        self.assertIn("$lockWait.Remove($name)", seen)
        self.assertIn("$pids = @($running | ForEach-Object { [int]$_.ProcessId })", seen)
        self.assertIn("if ($procs[$name] -and -not ($pids -contains $procs[$name].Id)) { $procs.Remove($name) }", seen)
        self.assertIn("$seenHolder[$name] = $pids", seen)
        self.assertNotIn("continue", seen)
        # step 3: the holder's pid is gone, said once, and any wait is dropped
        self.assertIn("' is gone; the next start is not delayed'", gone)
        self.assertIn("$seenHolder.Remove($name)", gone)
        self.assertIn("$lockWait.Remove($name)", gone)
        self.assertNotIn("continue", gone)
        # step 4: only a $procs entry that exited 3, or a pending wait, holds a start back
        bo = self.loop[backoff - 60:start]
        self.assertIn("if ($last -and $last.HasExited -and $last.ExitCode -eq 3) {", bo)
        self.assertIn("if ($lockWait.ContainsKey($name)) {", bo)
        self.assertIn("$seenHolder = @{}", self.sup)

    def test_the_command_line_is_still_adopted_as_stemd(self):
        # what Test-Component matches, applied to the command line the append branch builds
        line = ('"C:\\py\\python.exe" "-X" "utf8" "-c" "%s" "C:\\u\\.fabric\\stemd.log" "C:\\u\\.fabric\\stemd.error.log" '
                '"C:\\u\\bs\\bin\\stemd" "--port" "7431" "--loopback-only"' % self._launcher())
        self.assertIn("$line -match '\\\\bin\\\\stemd(?![\\w.-])'", self.sup)
        self.assertTrue(re.search(r"\\bin\\stemd(?![\w.-])", line))
        self.assertTrue(re.search(r'--port"?\s+"?7431(?![0-9])', line))
        self.assertFalse(re.search(r"\\bin\\stemd(?![\w.-])", self._launcher()))

    def test_a_start_that_exited_3_backs_off_while_the_lock_file_is_held(self):
        busy = self.loop.index("if ($busy.Count) {")
        start = self.loop.index("$proc = Start-Component $name")
        blk = self.loop[busy:start]
        self.assertIn("if ($name -eq 'stemd') {", blk)
        self.assertIn("if ($last -and $last.HasExited -and $last.ExitCode -eq 3) {", blk)
        self.assertIn("$lockWait[$name] = [DateTime]::UtcNow.AddSeconds($stemdLockRecheck)", blk)
        self.assertIn("if ([DateTime]::UtcNow -lt $lockWait[$name]) { continue }", blk)
        self.assertIn("if (Test-StemdLockHeld) {", blk)
        # every branch that does not start ends in continue, and says so only through the de-duplicating writer
        self.assertEqual(blk.count("Write-ComponentState $name ('not started: "), 3)
        self.assertNotIn("Write-SupervisorLog", blk[blk.index("if ($name -eq 'stemd') {"):])
        self.assertNotIn("Start-Component", blk)
        self.assertIn("$stemdLockRecheck = 60", self.sup)
        # the exit code is readable later only if the handle was taken at start
        after = self.loop[start:start + 400]
        self.assertIn("$null = $proc.Handle", after)
        self.assertIn("$procs[$name] = $proc", after)
        # de-duplication is what makes it "once per change of state"
        self.assertIn("if ($said[$Name] -ne $Line) { $said[$Name] = $Line; Write-SupervisorLog", self.sup)

    def test_the_lock_probe_shares_the_file_and_never_holds_it(self):
        fn = self.sup[self.sup.index("function Test-StemdLockHeld"):self.sup.index("$said = @{}")]
        self.assertIn("Join-Path $cockpit 'stemd.daemon.lock'", fn)
        self.assertIn("[IO.FileShare]::ReadWrite", fn)
        self.assertNotIn("FileShare]::None", fn)
        self.assertLess(fn.index("$fs.Lock(0, 1)"), fn.index("$fs.Unlock(0, 1)"))
        self.assertIn("$fs.Dispose()", fn[fn.index("} finally {"):])
        self.assertIn("$env:CC_COCKPIT_STATE = $cockpit", self.sup)


class CheckScriptOrder6FenceTest(unittest.TestCase):
    """Review N1 on acce96e7: order 6 of tools/check_windows_stack_no_double_start.ps1 starts the REAL stemd.
    It must be fenced from live state, the live bus and live psmux BEFORE that start, and must refuse to run
    when the fence does not hold."""

    def setUp(self):
        job = os.path.join(REPO, os.pardir, "tools", "check_windows_stack_no_double_start.ps1")
        if not os.path.isfile(job):
            self.skipTest("tools/ is the monorepo root's; not in a standalone galaxy-brain")
        with open(job, encoding="utf-8") as f:
            self.text = f.read()
        a = self.text.index("    # ---- order 6:")
        self.o6 = self.text[a:self.text.index("} catch {\n    Fail ('exception: '", a)]

    def test_the_fence_is_set_and_checked_before_every_real_stemd_start(self):
        starts = [m.start() for m in re.finditer(r"Start-Process -FilePath \$python -ArgumentList \('-X utf8 \"' \+ \$realStemd", self.o6)]
        self.assertEqual(len(starts), 1)
        start = starts[0]
        for k in ("USERPROFILE = (Join-Path $fence 'home'); HOME = (Join-Path $fence 'home')",
                  "GB_STATE = (Join-Path $fence 'fabric'); FABRIC_STATE = (Join-Path $fence 'fabric')",
                  "CC_COCKPIT_STATE = $st6; COCKPIT_TMUX = (Join-Path $fence 'no-tmux.cmd')",
                  "foreach ($k in $want6.Keys) { [Environment]::SetEnvironmentVariable($k, $want6[$k], 'Process') }",
                  "foreach ($k in @('GB_BUS', 'FABRIC_BUS', 'TMUX', 'TMUX_PANE', 'GB_TMUX')) {",
                  "$env:STEM_CONTROL_PORT = [string](Free-Port)"):
            self.assertIn(k, self.o6)
            self.assertLess(self.o6.index(k), start, k)
        # checked once after it is set, and again right before the start, inside the per-case block
        first = self.o6.index("$fenceWhy = Test-O6Fence $want6")
        again = self.o6.index("$fenceWhy = Test-O6Fence $want6", first + 1)
        self.assertLess(self.o6.index("foreach ($k in $want6.Keys)"), first)
        self.assertLess(again, start)
        self.assertNotIn("Start-Process", self.o6[:again])

    def test_it_fails_closed_and_puts_the_environment_back(self):
        self.assertIn("if ($fenceWhy) { throw \"o6: NOT RUN: the fence does not hold: $fenceWhy\" }", self.o6)
        self.assertIn("if ($fenceWhy) { throw \"o6 $($c.Label): NOT RUN: the fence does not hold: $fenceWhy\" }", self.o6)
        # a throw lands in the script's catch, which records a fail: the verdict cannot be PASS
        self.assertIn("} catch {\n    Fail ('exception: ' + (Scrub ([string]$_)))", self.text)
        self.assertIn("if ($fails.Count) { Say 'verdict' ('FAIL '", self.text)
        saved = self.o6.index("foreach ($v in $fenceVars) { $saved6[$v] = [Environment]::GetEnvironmentVariable($v, 'Process') }")
        self.assertLess(saved, self.o6.index("foreach ($k in $want6.Keys)"))
        fin = self.o6[self.o6.rindex("    } finally {"):]
        self.assertIn("foreach ($v in $fenceVars) { [Environment]::SetEnvironmentVariable($v, $saved6[$v], 'Process') }", fin)
        for v in ("'USERPROFILE'", "'HOME'", "'GB_STATE'", "'FABRIC_STATE'", "'CC_COCKPIT_STATE'", "'STEM_CONTROL_PORT'",
                  "'COCKPIT_TMUX'", "'GB_BUS'", "'FABRIC_BUS'", "'TMUX'", "'TMUX_PANE'", "'GB_TMUX'"):
            self.assertIn(v, self.o6[:self.o6.index("$saved6 = @{}")])

    def test_the_fence_check_tests_each_part(self):
        fn = self.text[self.text.index("function Test-O6Fence($Want) {"):self.text.index("function Kill-One")]
        # review U3 on bda1201f: the scratch root is absolute, checked first
        rooted = fn.index("if (-not [IO.Path]::IsPathRooted($scratch) -or [IO.Path]::GetFullPath($scratch) -ne $scratch) {")
        self.assertLess(rooted, fn.index("foreach ($k in $Want.Keys) {"))
        self.assertIn("return 'the scratch path is not absolute'", fn)
        self.assertIn("if ($have -ne $Want[$k]) { return \"$k is not its scratch value\" }", fn)
        self.assertIn("is outside this run's scratch", fn)
        self.assertIn("is still set", fn)
        self.assertIn("if (Test-Path -LiteralPath $Want.COCKPIT_TMUX) { return 'COCKPIT_TMUX names a file that exists' }", fn)
        self.assertIn("& $script:mux.Source list-sessions", fn)
        self.assertIn("return ''", fn)
        self.assertEqual(fn.count("return ''"), 1)


class InstallPs1OneBusTest(unittest.TestCase):
    """Windows rows 10/15: install.ps1 makes the cockpit directory before gbd can start, so
    bus_path() never writes ~/.fabric's events.jsonl first and moves mid-run."""

    def setUp(self):
        with open(os.path.join(REPO, "install", "install.ps1"), "r", encoding="utf-8") as handle:
            self.text = handle.read()

    def test_the_cockpit_directory_exists_before_anything_runs(self):
        made = self.text.index("New-Item -ItemType Directory -Path $Cockpit")
        self.assertLess(self.text.index("Protect-StateDirectory -Path $State"), made)
        self.assertLess(made, self.text.index("# copy the code"))
        self.assertIn("Protect-StateDirectory -Path $Cockpit", self.text)

    def test_only_for_the_default_state_dir_and_it_honours_cc_cockpit_state(self):
        # bus_path() consults the cockpit only for the DEFAULT state dir; a custom one keeps
        # its bus inside itself, so the installer must not make a cockpit for it
        guard = self.text.index("$defaultState = Join-Path $HOME '.fabric'")
        self.assertLess(guard, self.text.index("New-Item -ItemType Directory -Path $Cockpit"))
        self.assertIn("if ($env:CC_COCKPIT_STATE) { $env:CC_COCKPIT_STATE } else "
                      "{ Join-Path $HOME '.cockpit' }", self.text)


class SupervisorScratchParametersTest(unittest.TestCase):
    """Row 4's end-to-end job (tools/check_windows_stack_gbd.ps1): the supervisor can run in scratch
    beside a live stack. Each scratch parameter defaults to the real stack, unchanged."""

    def setUp(self):
        with open(os.path.join(REPO, "install", "windows-stack-supervisor.ps1"), encoding="utf-8") as f:
            self.sup = f.read()
        with open(os.path.join(REPO, "install", "install-windows-stack.ps1"), encoding="utf-8") as f:
            self.inst = f.read()

    def test_defaults_are_the_real_stack(self):
        self.assertIn("[string] $StateRoot = $HOME", self.sup)
        self.assertIn("[string] $MutexName = 'Local\\GalaxyBrainNativeStack'", self.sup)
        self.assertIn("New-Object System.Threading.Mutex($true, $MutexName, [ref]$createdNew)", self.sup)
        self.assertIn("$state = Join-Path $StateRoot '.fabric'", self.sup)
        self.assertIn("$cockpit = Join-Path $StateRoot '.cockpit'", self.sup)

    def test_the_children_get_the_state_root_and_the_switches_gate_what_they_say(self):
        self.assertIn("$env:GB_STATE = $state", self.sup)
        self.assertIn("$env:CC_COCKPIT_STATE = $cockpit", self.sup)
        self.assertLess(self.sup.index("$env:GB_STATE = $state"), self.sup.index("bin\\gbd"))
        # -NoAdopt: only a process this supervisor started counts as running; -NoStemd: no stemd
        self.assertIn("if ($NoAdopt) {\n                $running = @($running | Where-Object { $mine[$name] -and $_.ProcessId -eq $mine[$name] })",
                      self.sup)
        self.assertIn("if (-not $NoStemd) { $want += 'stemd' }", self.sup)

    def test_the_installer_passes_them_only_when_given(self):
        self.assertIn("if ($MutexName) { $actionArguments += (' -MutexName \"{0}\"' -f $MutexName) }", self.inst)
        self.assertIn("if ($NoAdopt) { $actionArguments += ' -NoAdopt' }", self.inst)
        self.assertIn("if ($NoStemd) { $actionArguments += ' -NoStemd' }", self.inst)
        # the real install's argument line is unchanged: the extras come after it
        self.assertLess(self.inst.index("-RunnerPort {1} -MindseyePort {2} -TrustedNetwork"),
                        self.inst.index("if ($MutexName)"))


class ScratchTaskCannotFireTest(unittest.TestCase):
    """Row 4's job under the real Windows machine's final run conditions: the scratch task is
    DISABLED with NO trigger (-ScratchRun), started once by the job; the supervisor's -Scratch gbd
    binds 127.0.0.1, never 8787, in a scratch profile/state/bus with no peers, runners or
    conductor record; it is stopped by its own pid tree; port 8787 and the live gbd pids are
    unchanged. Without the switches the real install is unchanged."""

    def setUp(self):
        with open(os.path.join(REPO, "install", "install-windows-stack.ps1"), encoding="utf-8") as f:
            self.inst = f.read()
        with open(os.path.join(REPO, "install", "windows-stack-supervisor.ps1"), encoding="utf-8") as f:
            self.sup = f.read()
        job = os.path.join(REPO, os.pardir, "tools", "check_windows_stack_gbd.ps1")
        if not os.path.isfile(job):
            self.skipTest("tools/ is the monorepo root's; not in a standalone galaxy-brain")
        with open(job, encoding="utf-8") as f:
            self.job = f.read()

    def _block(self, text, start):
        b = text[text.index(start):]
        return b[:b.index("\n}")]

    def test_scratch_run_registers_disabled_without_a_trigger_and_the_default_keeps_both(self):
        start = self.inst.index("        if ($ScratchRun) {\n            Register-ScheduledTask")
        mid = self.inst.index("} else {", start)
        end = self.inst.index("\n        }", mid + 1)
        self.assertNotIn("-Trigger", self.inst[start:mid])
        self.assertIn("-Trigger @($startTrigger,$watchdog)", self.inst[mid:end])
        begin = self.inst.index("if ($ScratchRun) {\n            $settings")
        settings = self.inst[begin:self.inst.index("\n        }", begin)]
        self.assertIn("-Disable", settings)
        self.assertNotIn("StartWhenAvailable", settings)
        self.assertNotIn("RestartCount", settings)
        # the scratch action: the supervisor through -Command with every stream in supervisor.out,
        # -Scratch passed, and the installer does NOT start the task (the caller starts it once)
        self.assertIn("$inner += ' -Scratch *> ' + (Quote-Single (Join-Path $StateRoot 'supervisor.out'))",
                      self.inst)
        self.assertIn("$actionArguments = '-NoProfile -ExecutionPolicy Bypass -Command \"' + $inner + '\"'",
                      self.inst)
        start = self.inst.index("if ($ScratchRun) {\n    Write-Host \"registered '$TaskName'")
        scratch_end = self.inst.index("} else {", start)
        self.assertNotIn("Start-ScheduledTask", self.inst[start:scratch_end])
        self.assertIn("Start-ScheduledTask -TaskName $TaskName", self.inst[scratch_end:])

    def test_the_scratch_supervisor_cannot_pose_as_the_live_runner(self):
        self.assertIn("[string] $Bind = '127.0.0.1'", self.sup)
        blk = self._block(self.sup, "if ($Scratch) {")
        self.assertIn("$RunnerPort -eq 8787", blk)
        self.assertIn("$StateRoot -eq $HOME", blk)
        for f in ("'admitted-peers'", "'runners'", "'conductor.json'"):
            self.assertIn(f, blk)
        for line in ("$env:HOME = $StateRoot; $env:USERPROFILE = $StateRoot",
                     "$env:GB_BUS = Join-Path $state 'bus.jsonl'",
                     "Remove-Item Env:GB_CONDUCTOR, Env:FABRIC_CONDUCTOR",
                     "$RunnerName = 'scratch-' + $RunnerPort", "$bind = '127.0.0.1'"):
            self.assertIn(line, blk)
        self.assertIn("@('--bind',$bind,'--port'", self.sup)
        self.assertLess(self.sup.index("if ($Scratch) {"), self.sup.index("Start-HiddenPython -Script (Join-Path $GalaxyRoot 'bin\\gbd')"))

    def test_the_job_checks_every_condition(self):
        self.assertIn("-NoAdopt -NoStemd -ScratchRun", self.job)
        self.assertIn("elseif ($triggers -ne 0) {", self.job)
        self.assertIn("elseif ([string]$task.State -ne 'Disabled') {", self.job)
        self.assertIn("elseif ($pre.Count) {", self.job)
        self.assertLess(self.job.index("elseif ($pre.Count) {"), self.job.index("Start-ScheduledTask -TaskName"))
        self.assertIn("if ($p -eq 8787) { continue }", self.job)
        self.assertIn("$_ -ne '127.0.0.1'", self.job)
        fin = self.job[self.job.index("} finally {"):]
        self.assertIn("& $taskkill /F /T /PID $p.ProcessId", fin)
        self.assertLess(fin.index("$taskkill"), fin.index("Gbd-Processes"))
        for word in ("scratch_supervisor_left", "scratch_task_removed", "scratch_gbd_left", "peer_files_after"):
            self.assertIn(word, fin)
        self.assertIn("if ($owner8787After -ne $owner8787Before) {", self.job)
        self.assertIn("if (-not $owner8787IsLive) {", self.job)
        self.assertLess(self.job.index("if (-not $owner8787IsLive) {"), self.job.index("& $installer -TaskName"))
        self.assertIn("PORT 8787 IS NOT OWNED BY A LIVE gbd AFTER THE RUN", self.job)
        self.assertIn("THE LIVE gbd PROCESSES CHANGED", self.job)
        for word in ("task_last_result", "supervisor_out_tail", "Replace($env:USERPROFILE, '%USERPROFILE%')"):
            self.assertIn(word, self.job)
        self.assertIn("& $installer -TaskName $taskName -LauncherDir $scratch -SkipFirewall", self.job)
        self.assertIn("& $installer -Uninstall -TaskName $taskName -LauncherDir $scratch -SkipFirewall", fin)


class WindowsGateScriptsTest(unittest.TestCase):
    """tools/windows_gate.ps1 and tools/ec2_windows_bootstrap.ps1 (WN-05), read as text: no PowerShell needed."""

    def setUp(self):
        tools = os.path.join(REPO, os.pardir, "tools")
        self.src = {}
        for name in ("windows_gate.ps1", "ec2_windows_bootstrap.ps1"):
            with open(os.path.join(tools, name), "rb") as handle:
                self.src[name] = handle.read().decode("ascii")   # fails on any non-ASCII byte
        self.gate = self.src["windows_gate.ps1"]
        self.boot = self.src["ec2_windows_bootstrap.ps1"]

    def test_no_bare_count(self):
        for name, text in self.src.items():
            self.assertEqual([], bare_counts(text), name)

    def test_every_download_is_pinned_and_checked_before_use(self):
        urls = re.findall(r"(?m)^\$\w+Url = '([^']+)'", self.boot)
        hashes = re.findall(r"(?m)^\$\w+Sha256 = '([0-9a-f]{64})'", self.boot)
        self.assertEqual((2, 2), (len(urls), len(hashes)))
        self.assertTrue(all(u.startswith("https://") for u in urls), urls)
        for use in ("Get-Pinned $PythonUrl $PythonSha256 $pkg", "Get-Pinned $PsmuxUrl $PsmuxSha256 $zip"):
            self.assertIn(use, self.boot)
        self.assertLess(self.boot.index("Get-Pinned $PythonUrl"), self.boot.index("Expand-Archive -LiteralPath $pkg"))
        self.assertLess(self.boot.index("Get-Pinned $PsmuxUrl"), self.boot.index("Expand-Archive -LiteralPath $zip"))

    def test_python_comes_from_the_nuget_zip_and_runs_no_installer(self):
        # The per-user MSI cannot reach the Windows Installer from a session-0 (ssh) logon: measured on the
        # gate box, exit 1601. Python is unpacked from python.org's NuGet package instead.
        self.assertIn("https://api.nuget.org/v3-flatcontainer/python/", self.boot)
        self.assertNotIn("Start-Process", self.boot)
        self.assertNotIn("InstallAllUsers", self.boot)

    def test_the_gate_feeds_the_ratchet_what_it_parses(self):
        for flag in ("--baseline", "--brainstem", "--galaxy-brain", "--minds-eye", "--boundary"):
            self.assertIn(flag, self.gate)
        for name in ("G", "B", "M", "X"):
            self.assertIn('Add-LogLine $logs[\'%s\'] "exit=$code"' % name, self.gate)
        for line in ('"WINDOWS-GATE PASS $Sha"', '"WINDOWS-GATE FAIL $Sha"', "galaxy-brain: DEFERRED (exit 3)"):
            self.assertIn(line, self.gate)


def param_blocks(source):
    """The text of every `param(...)` block, comments removed, parentheses balanced."""
    code = re.sub(r"<#.*?#>", "", source, flags=re.S)
    code = "\n".join(re.sub(r"(^|\s)#.*$", "", line) for line in code.split("\n"))
    blocks = []
    for m in re.finditer(r"\bparam\s*\(", code, re.I):
        depth, i = 1, m.end()
        while i < len(code) and depth:
            depth += {"(": 1, ")": -1}.get(code[i], 0)
            i += 1
        blocks.append(code[m.start():i])
    return blocks


class NoScriptRootInParamBlockTest(unittest.TestCase):
    """Windows PowerShell 5.1: a [CmdletBinding()] script run by `powershell -File` sees an EMPTY
    $PSScriptRoot in its param defaults, so every documented install command threw (the gate box)."""

    def test_the_check_finds_it(self):
        bad = "[CmdletBinding()]\nparam(\n  # a (comment\n  [string] $R = (Split-Path -Parent $PSScriptRoot)\n)\n"
        self.assertIn("$PSScriptRoot", param_blocks(bad)[0])
        self.assertNotIn("$PSScriptRoot", param_blocks("param([int] $N = 1)\n$x = $PSScriptRoot")[0])

    def test_no_param_block_uses_the_script_root(self):
        top = os.path.dirname(REPO)
        bad, seen = [], 0
        for dirpath, dirs, files in os.walk(top if os.path.isdir(os.path.join(top, "tools")) else REPO):
            # .git, and any nested checkout or worktree (a directory with its own .git entry): not this tree
            dirs[:] = [d for d in dirs
                       if d != ".git" and not os.path.exists(os.path.join(dirpath, d, ".git"))]
            for name in files:
                if not name.endswith(".ps1"):
                    continue
                with open(os.path.join(dirpath, name), encoding="utf-8") as handle:
                    blocks = param_blocks(handle.read())
                seen += len(blocks)
                if any(re.search(r"PSScriptRoot|PSCommandPath", b, re.I) for b in blocks):
                    bad.append(name)
        self.assertGreater(seen, 0)
        self.assertEqual([], bad, "resolve the default in the script body, not in param()")


class WindowsAdminCheckGuardTest(unittest.TestCase):
    """WN-05: a check that needs elevation prints NEEDS-ADMIN and exits 3, before it creates anything."""

    GUARDED = ("check_windows_console_flash.ps1", "check_windows_stack_task.ps1",
               "check_windows_stack_gbd.ps1", "check_windows_stack_no_double_start.ps1")

    def _read(self, name):
        path = os.path.join(REPO, os.pardir, "tools", name)
        if not os.path.isfile(path):
            self.skipTest("tools/ is the monorepo root's; not in a standalone galaxy-brain")
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    def test_each_has_the_same_guard_before_anything_is_created(self):
        guard = ("if (-not $windowsPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {\n"
                 "    Write-Output 'NEEDS-ADMIN'\n    exit 3\n}")
        for name in self.GUARDED:
            text = self._read(name).replace("\r\n", "\n")
            self.assertIn(guard, text, name)
            before = text[:text.index(guard)]
            for word in ("New-Item", "Start-Process", "& $installer", "Register-ScheduledTask"):
                self.assertNotIn(word, before, name)

    def test_no_double_start_has_an_overall_timeout(self):
        text = self._read("check_windows_stack_no_double_start.ps1")
        self.assertIn("[int] $TimeoutSec = 600", text)
        self.assertIn('throw "timeout: ', text)
        run = text[text.index("$liveBefore = Live-Gbd"):text.index("Fail ('exception: '")]
        self.assertNotIn("Start-Sleep", run, "waits in the run go through Pause-InTime")
        self.assertIn("Pause-InTime", run)

    def test_the_task_check_removes_its_scratch_directory_even_if_uninstall_throws(self):
        text = self._read("check_windows_stack_task.ps1").replace("\r\n", "\n")
        self.assertIn("    } finally {\n        Remove-Item -Recurse -Force $scratch", text)


class WindowsGateSeesACrashTest(unittest.TestCase):
    """The gate box (2026-12-22): python access-violated under the galaxy-brain suite, the job script still
    exited 0, and the gate reported "printed no unittest result". A crash is now its own verdict: the job
    script records python's real exit code and exits 4, and the gate names it CRASHED, distinct from
    DEFERRED (3). Read as text; PowerShell 5.1, pure ASCII."""

    def setUp(self):
        with open(os.path.join(REPO, "..", "tools", "check_windows_gb_suite.ps1"), "rb") as f:
            self.raw_job = f.read()
        with open(os.path.join(REPO, "..", "tools", "windows_gate.ps1"), "rb") as f:
            self.raw_gate = f.read()
        self.job, self.gate = self.raw_job.decode("ascii"), self.raw_gate.decode("ascii")

    def test_pure_ascii_and_no_bare_count(self):
        for name, raw in (("job", self.raw_job), ("gate", self.raw_gate)):
            self.assertTrue(all(b < 128 for b in raw), name)
        self.assertEqual([], bare_counts(self.job))
        self.assertEqual([], bare_counts(self.gate))

    def test_the_job_records_pythons_real_exit_code_right_after_the_run(self):
        run = self.job.index("-X faulthandler -m unittest discover -s tests")
        rc = self.job.index("$rc = $LASTEXITCODE", run)
        self.assertLess(rc, self.job.index('"python_exit=" + $rc', rc))
        self.assertLess(rc, self.job.index("Pop-Location", run), "read before anything else runs")

    def test_a_crash_is_any_code_but_unittests_or_no_result(self):
        self.assertIn("($rc -ne 0 -and $rc -ne 1) -or $ran -eq 0", self.job)
        self.assertIn("$ran = @($lines | Where-Object { $_ -match '^Ran \\d+ tests' }).Count", self.job)
        self.assertIn('"verdict=CRASHED python exit " + $rc', self.job)
        self.assertIn('"fault=" + $v', self.job)

    def test_the_job_exits_4_on_a_crash_after_the_session_check_and_deferred(self):
        self.assertIn("$crashed = $false", self.job)
        tail = self.job[self.job.index("$after = Get-DefaultSessions"):]
        self.assertLess(tail.index("if ($deferred) { exit 3 }"), tail.index("if ($crashed) { exit 4 }"))
        self.assertNotIn("exit 4", self.job[:self.job.index("$after = Get-DefaultSessions")])

    def test_the_gate_names_a_crash_with_pythons_code_and_fails_the_layer(self):
        failed = self.gate.index("$galaxyFailed = $true")
        deferred = self.gate.index("galaxy-brain: DEFERRED (exit 3)", failed)
        crashed = self.gate.index("elseif ($code -eq 4)", deferred)
        self.assertIn("Where-Object { $_ -like 'python_exit=*' }", self.gate[crashed:])
        self.assertIn('"galaxy-brain: CRASHED (exit $pyExit)', self.gate[crashed:])
        # WN-05's contract: the layer still ends with the exit line the ratchet parses
        self.assertLess(crashed, self.gate.index('Add-LogLine $logs[\'G\'] "exit=$code"'))
        self.assertIn("-not $galaxyFailed", self.gate)


class WindowsElevatedOnlyStepsTest(unittest.TestCase):
    """WN-91 S2: icacls and the global git safe.directory entry happen only with -Elevated."""

    def setUp(self):
        with open(os.path.join(REPO, "install", "install-windows-stack.ps1"), encoding="ascii") as f:
            self.inst = f.read().replace("\r\n", "\n")

    def test_safe_directory_is_written_only_past_the_elevated_test(self):
        chain = self.inst[self.inst.index("if ($ScratchRun) {\n    Write-Host 'SKIP safe-directory"):]
        gate = chain.index("} elseif (-not $Elevated) {\n    Write-Host 'NEEDS-ELEVATION safe-directory'")
        self.assertLess(gate, chain.index("config --global --add safe.directory"))
        self.assertEqual(1, self.inst.count("config --global --add safe.directory $safe"))

    def test_icacls_runs_only_with_elevated(self):
        block = self.inst[self.inst.index("if ($Elevated) {\n    foreach ($dir in @($state,"):]
        block = block[:block.index("\n}\n")]
        self.assertLess(block.index("Protect-StateDirectory -Path $dir"), block.index("'DONE icacls'"))
        self.assertLess(block.index("} else {"), block.index("'NEEDS-ELEVATION icacls'"))
        self.assertEqual(1, self.inst.count("Protect-StateDirectory -Path"))


class WindowsStopSupervisorGuardTest(unittest.TestCase):
    """WN-91 N8: an empty argument text from a damaged .vbs must not match every powershell.exe."""

    def test_nothing_is_matched_before_the_argument_text_is_checked(self):
        with open(os.path.join(REPO, "install", "install-windows-stack.ps1"), encoding="ascii") as f:
            inst = f.read()
        fn = inst[inst.index("function Stop-LaunchedSupervisor {"):]
        guard = fn.index("if ($wanted -notmatch '\\.ps1.* -runnerport \\d') {")
        self.assertLess(guard, fn.index("Get-CimInstance Win32_Process"))
        self.assertIn("return", fn[guard:fn.index("Get-CimInstance Win32_Process")])
        pattern = r"\.ps1.* -runnerport \d"
        for bad in ("", " ", "-noprofile"):
            self.assertIsNone(re.search(pattern, bad))
        for good in (r"-file c:\x\windows-stack-supervisor.ps1 -runnerport 8787",
                     r"-command & 'c:\x\stub.ps1' -runnerport 9000"):
            self.assertIsNotNone(re.search(pattern, good))


class WindowsInstallerSaysEveryChangeTest(unittest.TestCase):
    """WN-91 S1: every state change prints a line, and a failed registration leaves the old install."""

    def setUp(self):
        with open(os.path.join(REPO, "install", "install-windows-stack.ps1"), encoding="ascii") as f:
            self.inst = f.read().replace("\r\n", "\n")

    def test_the_lines_are_there(self):
        for line in ("'SKIP stop-old-supervisor (none running)'", '"DONE stop-old-supervisor (pid ',
                     '"SKIP $Step (not there)"', '"DONE $Step"', '"FAILED $Step ', "'DONE write-launcher'",
                     "'DONE remove-task'", "'SKIP remove-task (not registered)'", '"FAILED remove-task ',
                     "'DONE remove-firewall'", "'SKIP remove-firewall (-SkipFirewall)'",
                     "'SKIP remove-firewall (no rule)'", '"FAILED remove-firewall ',
                     "'FAILED register-task "):
            self.assertIn(line, self.inst)

    def test_uninstall_does_not_claim_a_removal_that_failed(self):
        block = self.inst[self.inst.index("if ($Uninstall) {"):self.inst.index("# A scratch run names")]
        self.assertIn("Remove-NetFirewallRule -ErrorAction Stop", block)
        self.assertNotIn("Remove-NetFirewallRule -ErrorAction SilentlyContinue", block)
        self.assertLess(block.index("if ($failed) {"), block.index("removed scheduled task"))

    def test_nothing_old_is_touched_before_the_task_is_registered(self):
        body = self.inst[self.inst.index("$newLauncher = $launcher + '.new'"):]
        done = body.index('"DONE register-task ($LogonType)"')
        for step in ("Stop-ScheduledTask", "Stop-LaunchedSupervisor", "Move-Item -LiteralPath $newLauncher",
                     "Remove-LauncherFile", "Start-ScheduledTask"):
            self.assertGreater(body.index(step), done, step)
        self.assertNotIn("Unregister-ScheduledTask", body)
        self.assertIn("-Force -ErrorAction Stop", body[:done])
        self.assertIn("            throw\n        }", body[:done])


class WindowsTaskProbeScratchStateTest(unittest.TestCase):
    """WN-91 S3: the task probe names a scratch state root and never takes the elevated step."""

    def test_the_probe_passes_a_scratch_state_root(self):
        path = os.path.join(REPO, os.pardir, "tools", "check_windows_stack_task.ps1")
        if not os.path.isfile(path):
            self.skipTest("tools/ is the monorepo root's; not in a standalone galaxy-brain")
        with open(path, encoding="ascii") as f:
            text = f.read().replace("\r\n", "\n")
        start = text.index("$out = & $installer -TaskName $taskName")
        call = text[start:text.index("Out-String", start)]
        self.assertIn("-StateRoot $scratch", call)
        self.assertIn("-SkipFirewall", call)
        self.assertNotIn("-Elevated", call)


class WindowsTaskLogonTypeTest(unittest.TestCase):
    """The default principal stays Interactive; S4U (a headless box) is asked for by name, needs
    -Elevated, and starts at boot."""

    def setUp(self):
        with open(os.path.join(REPO, "install", "install-windows-stack.ps1"), encoding="ascii") as f:
            self.inst = f.read().replace("\r\n", "\n")

    def test_the_parameter_defaults_to_interactive(self):
        self.assertIn("[ValidateSet('Interactive', 'S4U')]\n    [string] $LogonType = 'Interactive',", self.inst)
        self.assertIn("New-ScheduledTaskPrincipal -UserId $who -LogonType $LogonType -RunLevel Limited", self.inst)

    def test_s4u_without_elevated_stops_before_anything_with_the_command(self):
        start = self.inst.index("if ($LogonType -eq 'S4U' -and -not $Elevated -and -not $Uninstall) {")
        block = self.inst[start:self.inst.index("\n}", start)]
        self.assertIn('$(Get-RerunCommand $PSBoundParameters) -Elevated"', block)
        self.assertIn("exit 1", block)
        for change in ("Register-ScheduledTask ", "New-Item", "WriteAllText", "if ($Uninstall) {"):
            self.assertLess(start, self.inst.index(change), change)

    def test_each_logon_type_has_its_start_trigger(self):
        start = self.inst.index("if ($LogonType -eq 'S4U') {\n            $startTrigger")
        block = self.inst[start:self.inst.index("\n        }\n", start)]
        s4u, interactive = block.split("} else {")
        self.assertIn("New-ScheduledTaskTrigger -AtStartup", s4u)
        self.assertIn("New-ScheduledTaskTrigger -AtLogOn -User $who", interactive)


class WindowsChecksLogonTypeTest(unittest.TestCase):
    """The checks that register a scratch task default to S4U and pass it to the installer."""

    CHECKS = ("check_windows_stack_task.ps1", "check_windows_stack_gbd.ps1",
              "check_windows_console_flash.ps1")

    def test_each_passes_the_logon_type_and_stays_out_of_the_git_config(self):
        tools = os.path.join(REPO, os.pardir, "tools")
        if not os.path.isdir(tools):
            self.skipTest("tools/ is the monorepo root's; not in a standalone galaxy-brain")
        for name in self.CHECKS:
            with open(os.path.join(tools, name), encoding="ascii") as f:
                text = f.read().replace("\r\n", "\n")
            self.assertIn("[ValidateSet('Interactive', 'S4U')] [string] $LogonType = 'S4U'", text, name)
            self.assertIn("if ($LogonType -eq 'S4U') { $logonArgs.Elevated = $true; "
                          "$logonArgs.SkipSafeDirectory = $true }", text, name)
            self.assertIn("logon_type", text, name)
            call = text[text.index("& $installer -TaskName"):]
            self.assertIn("@logonArgs", call[:call.index("| Out-")], name)

    def test_the_installer_can_leave_the_git_config_alone_when_elevated(self):
        with open(os.path.join(REPO, "install", "install-windows-stack.ps1"), encoding="ascii") as f:
            inst = f.read().replace("\r\n", "\n")
        self.assertLess(inst.index("} elseif ($SkipSafeDirectory) {"),
                        inst.index("config --global --add safe.directory $safe"))


class PassThruExitCodeTest(unittest.TestCase):
    """Windows PowerShell 5.1: a `Start-Process -PassThru` object reports ExitCode $null unless its
    handle was opened before the process exited (the empty exit= of the B0-3 run)."""

    FILES = ("check_windows_stack_no_double_start.ps1", "check_windows_stack_task.ps1",
             "check_windows_stack_gbd.ps1", "check_windows_console_flash.ps1", "windows_gate.ps1")

    @staticmethod
    def unheld(text):
        """Variables assigned from Start-Process -PassThru, whose ExitCode is read (directly, or
        through the function that returns them), with no .Handle on the next code line."""
        # join continuations (a trailing backtick or +) so each statement is one line
        joined = re.sub(r"`\n\s*", " ", text.replace("\r\n", "\n"))
        lines = re.sub(r"\+\n\s*", "+ ", joined).split("\n")
        bad, seen = [], 0
        for i, line in enumerate(lines):
            m = re.match(r"\s*\$(\w+) = Start-Process\b.*-PassThru", line)
            if not m:
                continue
            name = m.group(1)
            following = next(x for x in lines[i + 1:] if x.strip() and not x.strip().startswith("#"))
            # $foreign and $wide are only ever asked HasExited
            if not re.search(r"\$%s\.ExitCode" % name, text):
                continue
            seen += 1
            if not re.match(r"\s*\$null = \$%s\.Handle\b" % name, following):
                bad.append(name)
        return bad, seen

    def test_the_check_finds_it(self):
        bad = "$p = Start-Process x `\n  -PassThru\n$p.WaitForExit()\n$p.ExitCode\n"
        self.assertEqual((["p"], 1), self.unheld(bad))
        self.assertEqual(([], 1), self.unheld(bad.replace("$p.WaitForExit()", "$null = $p.Handle")))

    def test_every_read_exit_code_has_its_handle(self):
        tools = os.path.join(REPO, os.pardir, "tools")
        if not os.path.isdir(tools):
            self.skipTest("tools/ is the monorepo root's; not in a standalone galaxy-brain")
        total = 0
        for name in self.FILES:
            with open(os.path.join(tools, name), encoding="ascii") as f:
                bad, seen = self.unheld(f.read())
            self.assertEqual([], bad, name)
            total += seen
        self.assertGreaterEqual(total, 3)   # Start-Sup, order 6, the gate
