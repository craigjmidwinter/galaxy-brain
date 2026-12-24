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

Clone the repository (its URL is in [INSTALL.md's Windows block](INSTALL.md#windows)), then run the rest from the cloned folder. The order matters: galaxy-brain first, minds-eye last.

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
- **brainstem's and minds-eye's** write `.cmd` shims into `%USERPROFILE%\.local\bin` (brainstem's: one per command; minds-eye's: `eye.cmd` and `perch.cmd`). Each shim names the file **in your clone** (minds-eye's also bakes in the psmux path it found), so **keep the cloned
  folder where it is**: moving or deleting it breaks those commands. Neither script creates a state folder.
- **brainstem's also installs Claude Code hooks:** hooks are installed into `%USERPROFILE%\.claude\settings.json`; `-NoHooks` skips it; verify with
  `stem-hook --probe-bus` (exit 0 when events can be written). Without psmux it prints `hooks: skipped (psmux not found)`.
  If the bus probe fails, it prints `hooks: not installed, bus probe failed`, writes nothing, and exits 0: start the stack, then run `install.ps1` again.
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

## Supervision

The quickstart does not set this up, because it starts things. One command, in a PowerShell opened with **Run as
administrator** by the same user who will run the stack (the task and the git setting are written for that user):

```powershell
powershell -ExecutionPolicy Bypass -File galaxy-brain\install\install-windows-stack.ps1 -Elevated
```

**A headless or server box, administered over ssh** (nobody logs on at a desktop): add `-LogonType S4U`.

```powershell
powershell -ExecutionPolicy Bypass -File galaxy-brain\install\install-windows-stack.ps1 -Elevated -LogonType S4U
```

The default, `Interactive`, runs the task only while you are logged on, so on such a box it never runs (last result
`0x41303`, nothing on port 8787). `S4U` runs it whether or not anyone is logged on, with no stored password, and starts it
at boot instead of at logon. What changes: it runs in session 0, so there is no desktop, the psmux sessions the stack
starts are not on your desktop, and it has no network credentials (no access to Windows file shares as you). It needs
`-Elevated`; without it the script changes nothing, prints the command and exits 1. Pass `-LogonType S4U` again on every
reinstall, or the task goes back to `Interactive`. On a machine you sit at, leave the default.

Add `-Bind lan` only if other machines reach this runner directly on your LAN. The script does these, in order, and
prints `DONE <step>` or `SKIP <step> (<why>)` for each. What follows is read from the script, not run for this page.

| Step | What it does |
|---|---|
| `register-task` | first; if it fails, a previous task, launcher and supervisor are left as they were. It registers the scheduled task `Galaxy Brain Native Stack` (at logon, or at boot with `-LogonType S4U`, and every five minutes as a watchdog) as your limited user; it is started once all the steps are done |
| `firewall` | only with `-Bind lan` (loopback needs no rule): opens TCP 8787 (the runner) and 7431 (brainstem's stemd) inbound from `192.168.0.0/16` by default, for `python.exe`, on every network profile. Pass `-TrustedNetwork <cidr>` for your LAN, or `-SkipFirewall` to leave the firewall alone |
| `icacls` | restricts `.fabric` and `.cockpit` to you, SYSTEM and Administrators |
| `safe-directory` | `git config --global --add safe.directory <checkout>`, with forward slashes, unless already listed |

Without `-Elevated` the script registers and starts the task and prints `NEEDS-ELEVATION <step>` for the rest
(`icacls`, `safe-directory`, and with `-Bind lan` the firewall rule), changes none of them, and exits 0. The supervisor
still restricts `.fabric` and `.cockpit` itself on every start. If Windows also refuses the task registration to a standard user, it prints
`NEEDS-ELEVATION register-task (<reason>)`: no task is registered or started, a previous one is left as it was, and the
script still exits 0. That was the outcome for a standard user on the EC2 Windows gate box (70fb91f6). With `-Elevated` in a PowerShell that is not an administrator's
it changes nothing, prints the command to run elevated, and exits 1. On a loopback-only stack, where this installer adds
no firewall rule, `gb preflight` reports the missing rule as a note; with a LAN network declared, or an unreadable
declaration, it is a failure.

A reinstall also prints `stop-old-supervisor`, `write-launcher` and `remove-old-launcher` lines: the running supervisor
is stopped only after the new task is registered.

- **What the task binds.** Its gbd and stemd listen on loopback unless you pass `-Bind lan`. On loopback the supervisor
  holds `.fabric\trusted-networks` to `127.0.0.1/32` alone, removing any other entry on each start, starts stemd with
  `--loopback-only` (which wins over a `lan-token` without touching it), and does not adopt a running stemd that listens
  off loopback (it logs that and stops nothing).
- **The task does not track the supervisor.** Its action is `wscript`, which starts the supervisor and exits at once, so
  `Stop-ScheduledTask` does **not** stop the supervisor. Recovery after a crash comes from the five-minute watchdog
  trigger: it starts another supervisor, which exits if one still holds the instance mutex. `-Uninstall` and a
  reinstall stop the launched supervisor by its command line. gbd and stemd are left running.
- **Link watcher (`-LinkWatch`).** The installer passes it when `.fabric\links` holds any `*.json` (rerun the installer
  after `gb link add`). The supervisor then keeps `gb link watch --interval 60` running hidden, only if `gb link list`
  exits 0; otherwise it logs `link watch: gb link not built in this version` once. It cannot be combined with
  `-TunnelArgsFile`. Windows OpenSSH 9.5 accepts the
  arguments `gb link` builds (`ssh -F /dev/null -G localhost` exited 0 on the EC2 Windows gate box, 2026-12-22); the
  supervisor's link watcher itself has not been run on Windows.
- **The old `install-service.ps1`** (a gbd-only task) is retired. Its `-Uninstall` still removes that task and its
  firewall rule; run it elevated to remove the rule.
- **Remove it:** run `install-windows-stack.ps1 -Uninstall` (elevated, to remove the firewall rule too). Sessions and
  state stay. It prints `DONE`, `SKIP` or `FAILED` for each of the task, the supervisor, the launchers and the firewall
  rule, and exits 1 if anything failed.

## Sends to an attached session are refused

On Windows, `stem-send`, `stem-stop` and stemd (queued sends, key buttons, web keyboard) will not type into a psmux
session that has a client attached, or whose attached state they cannot read. This is on from install, on any Windows
backend. It matters in the usual setup: **while you are attached to the Conductor's session, sends queued to it are
dropped** with a `send-refused` event. They are not held or retried, and a sender without `--wait` saw only that the send
was queued.

The switch is an empty file, `%USERPROFILE%\.cockpit\psmux-attached-ok` (in `CC_COCKPIT_STATE` if you set that). Create
it only after the probe prints `PASS psmux-attached 40/40` with the psmux version you use; run it from the cloned folder:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\win_job_psmux_attached.ps1
New-Item -ItemType File -Force "$env:USERPROFILE\.cockpit\psmux-attached-ok"   # only after a PASS
```

It passed 40 of 40 on the EC2 Windows gate box (psmux 3.3.8, 2026-12-22). It does not measure a send made from inside your
own attached pane. Delete the file to turn the guard back on. Details: [WINDOWS.md](WINDOWS.md), row 20.

## Uninstall and the rest

- galaxy-brain: `powershell -ExecutionPolicy Bypass -File galaxy-brain\install\install.ps1 -Uninstall` removes the installed
  package (`%USERPROFILE%\.local\lib\galaxybrain`) and the `gb`/`gbd` shims **it generated** (a file of the same name that it did not
  generate is left, with a warning), and leaves your state folder alone: identity, token, admissions, inventory, credentials, job history. brainstem's and minds-eye's installers write `.cmd` files into
  `%USERPROFILE%\.local\bin`; delete those to remove them. brainstem's hooks are the `stem-hook` entries in
  `%USERPROFILE%\.claude\settings.json`; delete those too.
- **Keep the runner running at logon:** [Supervision](#supervision), below.
- **More than one machine:** [galaxy-brain/README.md, Quickstart step 4](../galaxy-brain/README.md#quickstart).
- **How well the installers are checked:** [WINDOWS.md](WINDOWS.md), row 2.
