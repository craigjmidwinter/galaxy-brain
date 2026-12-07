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
        self.assertIn("-Argument $actionArguments", self.text)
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
        self.assertIn("[string] $Supervisor = (Join-Path $PSScriptRoot 'windows-stack-supervisor.ps1')",
                      self.text)
        self.assertIn("[string] $LauncherDir = (Join-Path $env:LOCALAPPDATA 'GalaxyBrain')", self.text)
        uninstall = self.text[self.text.index("if ($Uninstall) {"):self.text.index("exit 0")]
        self.assertLess(uninstall.index("if (-not $SkipFirewall) {"),
                        uninstall.index("Remove-NetFirewallRule"))
        self.assertLess(self.text.index("if ($SkipFirewall) {"), self.text.index("New-NetFirewallRule"))
        self.assertLess(self.text.index("if ($SkipFirewall) {"), self.text.index("} elseif ($admin) {"))
        self.assertNotIn("$supervisor = Join-Path", self.text, "the parameter, not a fixed path")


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


if __name__ == "__main__":
    unittest.main()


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
        self.assertIn("$managed = if ($NoAdopt) { @() } else {", self.sup)
        self.assertIn("if (-not $NoStemd -and (-not $stemd -or $stemd.HasExited)) {", self.sup)

    def test_the_installer_passes_them_only_when_given(self):
        for flag in ("StateRoot", "MutexName"):
            self.assertIn("if ($%s) { $actionArguments += (' -%s \"{0}\"' -f $%s) }" % (flag, flag, flag),
                          self.inst)
        self.assertIn("if ($NoAdopt) { $actionArguments += ' -NoAdopt' }", self.inst)
        self.assertIn("if ($NoStemd) { $actionArguments += ' -NoStemd' }", self.inst)
        # the real install's argument line is unchanged: the extras come after it
        self.assertLess(self.inst.index("-RunnerPort {1} -MindseyePort {2} -TrustedNetwork"),
                        self.inst.index("if ($StateRoot)"))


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
        start = self.inst.index("if ($ScratchRun) {\n    Register-ScheduledTask")
        mid = self.inst.index("} else {", start)
        end = self.inst.index("\n}", mid + 1)
        self.assertNotIn("-Trigger", self.inst[start:mid])
        self.assertIn("-Trigger @($logon,$watchdog)", self.inst[mid:end])
        settings = self._block(self.inst, "if ($ScratchRun) {\n    $settings")
        self.assertIn("-Disable", settings)
        self.assertNotIn("StartWhenAvailable", settings)
        self.assertNotIn("RestartCount", settings)
        # the scratch action: the supervisor through -Command with every stream in supervisor.out,
        # -Scratch passed, and the installer does NOT start the task (the caller starts it once)
        self.assertIn("$inner += ' -Scratch *> ' + (Quote-Single (Join-Path $StateRoot 'supervisor.out'))",
                      self.inst)
        self.assertIn("$actionArguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command \"' + $inner + '\"'",
                      self.inst)
        start = self.inst.index("if ($ScratchRun) {\n    Write-Host \"registered '$TaskName'")
        scratch_end = self.inst.index("} else {", start)
        self.assertNotIn("Start-ScheduledTask", self.inst[start:scratch_end])
        self.assertIn("Start-ScheduledTask -TaskName $TaskName", self.inst[scratch_end:])

    def test_the_scratch_supervisor_cannot_pose_as_the_live_runner(self):
        self.assertIn("$bind = 'lan'", self.sup)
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
