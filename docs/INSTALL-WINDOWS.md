# Install on Windows

Windows is **experimental**: it runs, with less testing than macOS and Linux. What works there, feature by feature, is
in [WINDOWS.md](WINDOWS.md). This page is the shortest path from a clean Windows machine to a working single machine.

## What you need first

The installers check some of these and refuse with a message when one is missing. They install none of them for you.

| You need | Why | How |
|---|---|---|
| **Windows PowerShell 5.1** or newer | runs the installers (the real-machine install run was on Windows PowerShell 5.1) | already on Windows 10 and 11 |
| **Python 3.8 or newer**, with `python.exe` on PATH | everything is Python. galaxy-brain's installer refuses anything older than 3.8; the Windows host's runs use 3.12, so 3.8 itself is tested on Linux, not on Windows | [python.org](https://www.python.org/downloads/windows/), tick "Add python.exe to PATH" |
| **git** | to clone this repository | [git-scm.com](https://git-scm.com/download/win) |
| **psmux** | the session layer (the Windows stand-in for tmux). The galaxy-brain and minds-eye installers refuse without it | `winget install --id marlocarlo.psmux --exact` (CI and the live runs used psmux 3.3.8; other versions are untested) |
| **Claude Code**, logged in once (run `claude`) | only for jobs that run an agent; the install does not need it, and `gb preflight` reports it | see Claude Code's own install page |

Check the first three in a new PowerShell window: `python --version`, `git --version`, `$PSVersionTable.PSVersion`.

## Install

Clone the repository (its URL is in the [README](../README.md#keep-it-running-after-a-reboot-linux)'s Windows block), then run the rest from the cloned folder. The order matters: galaxy-brain first, minds-eye last.

```powershell
git clone <the repository URL, as in the README's Windows block> galaxy-brain; cd galaxy-brain
powershell -ExecutionPolicy Bypass -File galaxy-brain\install\install.ps1
powershell -ExecutionPolicy Bypass -File brainstem\install.ps1
powershell -ExecutionPolicy Bypass -File minds-eye\install.ps1
```

The scripts: [galaxy-brain/install/install.ps1](../galaxy-brain/install/install.ps1),
[brainstem/install.ps1](../brainstem/install.ps1), [minds-eye/install.ps1](../minds-eye/install.ps1).

**What they change, so you know before you run them.** Not the same three things from each script:

- **galaxy-brain's** copies the Python package into `%USERPROFILE%\.local\lib\galaxybrain`, writes the `gb` and `gbd` `.cmd` shims into `%USERPROFILE%\.local\bin`, and creates the state folder
  `%USERPROFILE%\.fabric`, restricted to you, SYSTEM and Administrators (its ACL is read back and the install stops if an untrusted entry remains).
- **brainstem's and minds-eye's** write only `.cmd` shims into `%USERPROFILE%\.local\bin` (brainstem's: one per command; minds-eye's: `eye.cmd` and `perch.cmd`). Each shim names the file **in your clone** (minds-eye's also bakes in the psmux path it found), so **keep the cloned
  folder where it is**: moving or deleting it breaks those commands. Neither script creates a state folder.
- None of them starts anything (no daemon, no scheduled task, no service) and none edits your PATH; they print the command and leave it to you.

On a real Windows machine (gb de9ee8fd, 2026-11-29, [WINDOWS.md](WINDOWS.md) row 2) the user PATH and the scheduled-task count were the same after the installs as before.

**Put the shims on your PATH**, once, then open a new window:

```powershell
$user = [Environment]::GetEnvironmentVariable('PATH', 'User')
[Environment]::SetEnvironmentVariable('PATH', ("$user".TrimEnd(';') + ";$env:USERPROFILE\.local\bin"), 'User')
```

This adds one folder to your *user* PATH (not the machine one) and keeps what was already there.

## Check it worked

In the new window:

```powershell
gb --version           # galaxy-brain is installed and on PATH
gb identity            # this machine's token (local jobs need it too)
gb preflight           # what this machine still needs, one line each; exits 0 when nothing blocks one machine
gb selftest            # a guaranteed local success, in a temp state folder; your real state is untouched
eye pick --list-only   # your psmux sessions (start psmux first), with each one's state
```

`gb preflight` may print notes (no LAN declared, no agent login yet). A note is not a failure; with no LAN declared this
machine serves loopback only, which is all one machine needs.

## Uninstall and the rest

- galaxy-brain: `powershell -ExecutionPolicy Bypass -File galaxy-brain\install\install.ps1 -Uninstall` removes the installed
  package (`%USERPROFILE%\.local\lib\galaxybrain`) and the `gb`/`gbd` shims **it generated** (a file of the same name that it did not
  generate is left, with a warning), and leaves your state folder alone: identity, token, admissions, inventory, credentials, job history. brainstem's and minds-eye's installers write only `.cmd` files into
  `%USERPROFILE%\.local\bin`; delete those to remove them.
- **Keep the runner running at logon:** `galaxy-brain\install\install-windows-stack.ps1` registers a scheduled task
  (`Galaxy Brain Native Stack`) and a firewall rule. The quickstart does not run it, because it starts things; read
  [galaxy-brain/README.md, "Install"](../galaxy-brain/README.md) first. What the script does, read from it (not run for this page):
  - **the rule opens TCP 8787 (the runner) and 7431 (Mind's Eye's daemon) inbound from `192.168.0.0/16` by default**, for `python.exe`, on every
    network profile. That range is an assumption about your LAN: pass `-TrustedNetwork <cidr>` for yours, or `-SkipFirewall` to leave the firewall alone;
  - the firewall step **needs an elevated PowerShell**. Not elevated, it prints a warning, registers the task without the rule, and tells you to
    rerun it elevated;
  - `-Uninstall` removes the task and the rule and leaves sessions and state intact.
- **More than one machine:** [galaxy-brain/README.md, Quickstart step 4](../galaxy-brain/README.md#quickstart).
- **How well the installers are checked:** [WINDOWS.md](WINDOWS.md), row 2.
