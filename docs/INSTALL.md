# Installing Galaxy Brain (macOS, Linux)

On Windows, start at [INSTALL-WINDOWS.md](INSTALL-WINDOWS.md): what you need first and the three installers, on one
page.

## What it changes outside this folder

Read this before you run anything. `install.sh` runs each layer's own installer in order and stops at the first that
fails. Each one is idempotent and backs up every file it edits, prints each one with its backup path when it
finishes. `sh install.sh --uninstall` puts the files it edited (Claude Code settings, `~/.tmux.conf`, your shell rc)
back as they were before your first install, so later edits to them are lost; a few things need removing by hand
([Uninstall](#uninstall)). `sh install.sh --help` lists the options.

- **`~/.claude/settings.json`:** brainstem merges its hooks into your Claude Code settings, so a session can report
  when it starts, finishes or waits on you. It keeps every setting and hook you already have, and copies the file to
  `settings.json.bak-<time>` first (or creates the file if you have none). It also adds the hook script it points at, `~/.claude/cc-flag.sh`, plus
  `~/.claude/cc-sessions.sh` and a link under `~/.claude/skills`.
- **Your shell rc file** (`~/.zshrc` or `~/.bashrc`, or the one `--rc` names): brainstem's shell helpers, and one
  marked block that puts `~/.local/bin` on your PATH. Backed up first.
- **`~/.tmux.conf`:** one marked block of brainstem's tmux settings and key bindings. It changes your tmux prefix from
  `Ctrl-b` to `Ctrl-a`, and `prefix` + `g` starts (or goes to) the conductor with permission prompts off. Backed up
  first.
- **Codex, if `codex` is on your PATH:** brainstem merges its hooks into `~/.codex/hooks.json`, and adds a `notify`
  line to `~/.codex/config.toml` only when none is set.
- **`~/.local`:** the commands, linked into `~/.local/bin`.
- **State folders:** `~/.fabric` (galaxy-brain) and `~/.cockpit` (brainstem).
- **Services:** brainstem's installer enables and starts its `stemd` daemon and `stem-sweep` timer as user units
  (systemd, when `systemctl --user` answers) or launchd agents (macOS); measured with a recording `systemctl`, it ran
  `daemon-reload`, `enable`, `restart` and `start`. galaxy-brain's installer writes its `gbd` unit and starts
  nothing (see [Keep it running after a reboot](#keep-it-running-after-a-reboot-linux)). On Windows the three
  installers start nothing.

## What you need

`git`, `python3` (3.8 or newer) and `tmux`; `ssh-keygen` for `gb identity`; and a logged-in agent CLI (run `claude`
once; `gb preflight` checks it). The installer checks the first four and prints the install command for your package
manager (`brew` on macOS; `apt`, `dnf`, `yum`, `pacman`, `zypper` or `apk` on Linux). Optional, for the session
picker: `fzf`, `fd`, `zoxide`, `jq` (without `fzf`, `ccs`, `ccf` and `ccnew`, and `prefix` + `j`, `f` and `N`, do not work).

## One machine

Start here. Everything in this block runs on a single machine, with no network setup and no second machine.

```sh
git clone https://github.com/craigjmidwinter/galaxy-brain.git galaxy-brain
cd galaxy-brain
python3 galaxy-brain/bin/gb selftest   # before installing anything: real jobs in a temp directory, nothing written outside it
sh install.sh          # all three layers, into ~/.local; no sudo (it also starts brainstem's daemon where a user service manager answers)
exec $SHELL            # a new shell, with ~/.local/bin on your PATH
gb identity            # creates this machine's token: local jobs need it too, every authenticated route checks it
gb preflight           # what this machine still needs, one line each (exits 0 when nothing blocks one machine)
eye pick --list-only   # your tmux sessions and each one's state, agent ones first (`eye --help` for more)
```

With no LAN declared, this machine serves loopback only, which is all one machine needs (`gb preflight` says so
as a note, not a failure).

## Start a conductor

The conductor is the one agent session you talk to. It reads the event log, hands sessions their next task, and
brings you the questions that need you. What it is told to do is [a file you can read and
edit](../brainstem/charters/director.md).

```sh
claude                 # log in to Claude Code once; `gb preflight` says whether this machine is logged in
tmux                   # the conductor lives in a tmux session
cccond                 # start (or return to) the conductor
stemd --status         # brainstem's daemon is up and watching your sessions
```

> **The conductor runs with permission prompts off.** `cccond` (and `prefix` + `g` inside tmux) starts Claude Code with
> `--dangerously-skip-permissions`: the conductor can run commands, edit files and use the network on this machine
> without asking you first. That is what lets it work unattended, and it means anything that can put text in front of
> it can act as you. Run it only under your own user, on a machine you'd let it change, and never point it at
> untrusted repos, pages or messages. The `yolo` alias and the `ccpy` shell function do the same thing.

To start work in a project as an ordinary session (with Claude Code's normal prompts), use `ccp ~/path/to/project`.

## More machines

Add the next machine once one works. Each machine runs `gb identity` once; you declare your LAN, admit each peer
by its fingerprint (a human act on the admitting machine), and start each daemon on its LAN address. The commands
are in [galaxy-brain/README.md, Quickstart step 4](../galaxy-brain/README.md#quickstart), and the full cross-machine
transcript is [galaxy-brain/docs/QUICKSTART.md](../galaxy-brain/docs/QUICKSTART.md).

> **Links between machines.** Use `gb link` with an ssh tunnel today: `gb link add PEER --mode ssh-tunnel` declares it (with `--ssh` and `--forward`), then `keygen`, `trust-host`, `up` and `status`; point each peer's address at the loopback end. Install the printed `authorized_keys` line in a dedicated tunnel account on the far machine, or set `AllowStreamLocalForwarding no` for that account in its sshd (a `Match User` block): no key option stops unix-socket forwarding. A WireGuard or Tailscale link you set up yourself also works. Pinned TLS is designed (`galaxy-brain/docs/notes/DESIGN-link-auth-2026-12-22.md`) and not built. Plain HTTP over the LAN is not recommended. **Known issue, under repair ([SECURITY.md](../SECURITY.md)):** a machine sends its credential before it has authenticated who answered at a peer's address, so do not treat the LAN as a security boundary.

## Keep it running after a reboot (Linux)

`sh install.sh` starts nothing of galaxy-brain's. What the installers leave you with on Linux:

- brainstem's installer enables `stemd.service` and `stem-sweep.timer` as systemd **user** units when
  `systemctl --user` answers.
- galaxy-brain's installer **writes** `fabricd.service` (the `gbd` daemon) and does **not** enable it. Run
  `gb preflight` first, then:

```sh
systemctl --user enable --now fabricd      # start gbd now, and each time the user manager starts
loginctl enable-linger "$(id -un)"         # keep user units up with nobody logged in: what makes them come back at boot
loginctl show-user "$(id -un)" --property=Linger     # expect Linger=yes
```

Without lingering, a systemd user unit stops at logout and comes back at the next login, not at boot. To check
all three units before a reboot, and again after it (the second run refuses a boot id it has already seen, so it
cannot pass on the same boot): `sh tools/check_i1_systemd.sh`, reboot, `sh tools/check_i1_systemd.sh --after-reboot`.

**macOS** is different: `sh install.sh` loads brainstem's two launchd agents (`org.galaxybrain.stemd` and
`org.galaxybrain.stem-sweep`) itself. galaxy-brain's `org.galaxybrain.fabricd` plist is written to
`~/Library/LaunchAgents` but **not loaded**; after `gb preflight` is clean, load it with
`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.galaxybrain.fabricd.plist`. These are user
LaunchAgents, so they start when you log in.

## Windows

Experimental. What you need first and what each installer changes: [INSTALL-WINDOWS.md](INSTALL-WINDOWS.md); what
works there, feature by feature: [WINDOWS.md](WINDOWS.md). Run the three PowerShell installers, in this order:

```powershell
git clone https://github.com/craigjmidwinter/galaxy-brain.git galaxy-brain; cd galaxy-brain
powershell -ExecutionPolicy Bypass -File galaxy-brain\install\install.ps1
powershell -ExecutionPolicy Bypass -File brainstem\install.ps1
powershell -ExecutionPolicy Bypass -File minds-eye\install.ps1
```

To keep the runner running at logon on Windows, `galaxy-brain\install\install-windows-stack.ps1 -Elevated` adds a
scheduled task (and, with `-Bind lan`, a firewall rule): [INSTALL-WINDOWS.md, "Supervision"](INSTALL-WINDOWS.md#supervision).
This page doesn't run it, because it starts things.

## Uninstall

`sh install.sh --uninstall` puts `~/.claude/settings.json`, `~/.tmux.conf` and your shell rc file back as they were
before your first install, from the copies that install made, so any change you made to them since is lost (copy
them first to keep it). It also removes the commands, the hook scripts and the service files, and prints what it
did. Remove these by hand:

- **A `~/.claude/settings.json` the installer created** (you had none) is left in place, still holding brainstem's
  hooks, which run `~/.claude/cc-flag.sh`, a script the uninstall deleted. Delete the file, or remove those hooks.
- **If Codex was wired:** `~/.codex/hooks.json` and the `notify` line in `~/.codex/config.toml` still call
  `stem-codex-hook`, which the uninstall removed; remove those entries, or restore the backups the installer made
  beside them.
- **A running stemd and its stem-sweep timer are not stopped.** Stop them (`systemctl --user stop stemd.service
  stem-sweep.timer`, then `systemctl --user reset-failed`; or `launchctl bootout gui/$(id -u)/org.galaxybrain.stemd`
  and `launchctl bootout gui/$(id -u)/org.galaxybrain.stem-sweep` on macOS), or log out.

Your state folders, `~/.fabric` and `~/.cockpit`, are kept on purpose; delete them yourself if you want them gone.
