# Galaxy Brain

**One place to run all your AI coding agents, across all your computers.**

You tell one agent what you want. It hands the work to other agents on whichever of your computers is free, keeps
track of what each one is doing, and only interrupts you when something needs your decision.

![Galaxy Brain in the terminal: one tmux workspace listing nine agent sessions on three computers, each marked running, idle or attached, with one session's conversation open beside the list](docs/img/tmux-workspace.png)

## The problem

One AI coding agent is easy. By the third or fourth, you're the bottleneck: copying context from one window to
another, deciding who works on what, walking over to check the other computer, and answering every question
yourself in whatever order they arrive.

## What it does

- **Sends work to the right computer.** Say "run the tests on the box in the closet" and it does, then tells you
  when they're done. Your laptop stays free.
- **Shows every agent on one screen, in your terminal.** Which ones are working, which are waiting on you, which
  are stuck, on every computer you own, and you can jump straight into any of them. There's a browser view too, for
  checking in from your phone.
- **Brings you only the decisions.** When an agent needs a person, the question arrives as a card with the choices
  on buttons. You answer once, and the agent that asked gets the answer.
- **Borrows cloud computers when you need more.** Out of room, or want ten test runs at once instead of one after
  another? Start short-lived machines on your own AWS or DigitalOcean account, under a spending cap you set. Each one
  shuts itself down at a deadline you choose. It's off until you turn it on ([how](galaxy-brain/docs/CLOUD.md)).
- **Keeps one record of everything.** Every job, where it ran and how it ended, in one place you can scroll back
  through.

It works with Claude Code and Codex. It runs on your own computers, nothing is hosted, and it's free and open
source (MIT).

## Try it

On macOS or Linux, three commands, and the last one proves it works without touching anything of yours:

```sh
git clone https://github.com/craigjmidwinter/galaxy-brain.git && cd galaxy-brain
sh install.sh && exec $SHELL
gb selftest
```

Windows: start at [docs/INSTALL-WINDOWS.md](docs/INSTALL-WINDOWS.md). The full setup, including adding a second
computer, is in the [Quickstart](#quickstart-macos-linux) below.

**Not there yet.** This is version 0.1. Agents on different computers can't yet message each other directly (they
work together by handing off jobs). A cloud machine you start still has to be added to your fleet by hand: doing that
in one step is built but not yet tested on a real account, and starting machines automatically when work piles up is
on the roadmap. [What works where](#what-runs-where) · [Roadmap](docs/ROADMAP.md)

## Why not just run more agents?

Tools like claude-squad and Vibe Kanban run several agents side by side on one machine, each in its own worktree,
and they do that well. That is parallel, not organized: you still decide who does what, carry context between them
and answer every question. Galaxy Brain adds the three things that turn a pile of sessions into a team: a conductor
(the one agent you talk to) that delegates, the machines it can delegate to, and one shared record of what ran where and what is waiting on you.

---

## Quickstart (macOS, Linux)

**On Windows, start at [docs/INSTALL-WINDOWS.md](docs/INSTALL-WINDOWS.md):** what you need first and the three installers, on one page.

You need `git`, `python3` (3.8 or newer) and `tmux`; `ssh-keygen` is needed for `gb identity`; and a logged-in agent CLI (run `claude` once; `gb preflight` checks it). The installer checks the first four and prints the install command for your package manager (`brew` on macOS; `apt`, `dnf`, `yum`, `pacman`, `zypper` or `apk` on Linux). Optional, for the session picker: `fzf`, `fd`, `zoxide`, `jq`.

### One machine

Start here. Everything in this block runs on a single machine, with no network setup and no second machine.

```sh
git clone https://github.com/craigjmidwinter/galaxy-brain.git galaxy-brain
cd galaxy-brain
sh install.sh          # all three layers, into ~/.local; no sudo (it also starts brainstem's daemon where a user service manager answers: see below)
exec $SHELL            # a new shell, with ~/.local/bin on your PATH
gb identity            # creates this machine's token: local jobs need it too, every authenticated route checks it
gb preflight           # what this machine still needs, one line each (exits 0 when nothing blocks one machine)
gb selftest            # a guaranteed local success: real jobs in a temp state dir, your real bus untouched
eye pick --list-only   # your tmux sessions and each one's state, agent ones first (`eye --help` for more)
```

With no LAN declared, this machine serves loopback only, which is all one machine needs (`gb preflight` says so
as a note, not a failure).

### More machines

Add the next machine once one works. Each machine runs `gb identity` once; you declare your LAN, admit each peer
by its fingerprint (a human act on the admitting machine), and start each daemon on its LAN address. The commands
are in [galaxy-brain/README.md, Quickstart step 4](galaxy-brain/README.md#quickstart), and the full cross-machine
transcript is [galaxy-brain/docs/QUICKSTART.md](galaxy-brain/docs/QUICKSTART.md).

`install.sh` runs each layer's own installer in order and stops at the first that fails. Each one is idempotent and
backs up every file it edits, prints each one with its backup path when it finishes, and `sh install.sh --uninstall` restores them byte-identical. `sh install.sh --help` lists the options.

**What it changes outside this folder,** so you know before you run it:

- **`~/.claude/settings.json`:** brainstem merges its hooks into your Claude Code settings, so a session can report
  when it starts, finishes or waits on you. It keeps every setting and hook you already have, and copies the file to
  `settings.json.bak-<time>` first. It also adds the hook script it points at, `~/.claude/cc-flag.sh`, plus
  `~/.claude/cc-sessions.sh` and a link under `~/.claude/skills`.
- **Your shell rc file** (`~/.zshrc` or `~/.bashrc`, or the one `--rc` names): brainstem's shell helpers, and one
  marked block that puts `~/.local/bin` on your PATH. Backed up first.
- **`~/.local`:** the commands, linked into `~/.local/bin`.
- **State folders:** `~/.fabric` (galaxy-brain) and `~/.cockpit` (brainstem).
- **Services:** brainstem's installer enables and starts its `stemd` daemon and `stem-sweep` timer as user units
  (systemd, when `systemctl --user` answers) or launchd agents (macOS); measured with a recording `systemctl`, it ran
  `daemon-reload`, `enable`, `restart` and `start`. galaxy-brain's installer writes its `gbd` unit and starts
  nothing (see below). On Windows the three installers start nothing.

### Keep it running after a reboot (Linux)

This is outside the One machine block on purpose: `sh install.sh` starts nothing of galaxy-brain's, and the
block stays at eight commands. What the installers leave you with on Linux:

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

**Windows** (experimental; what you need first and what each installer changes: [docs/INSTALL-WINDOWS.md](docs/INSTALL-WINDOWS.md); what works there, feature by feature: [docs/WINDOWS.md](docs/WINDOWS.md)): run the
three PowerShell installers, in this order:

```powershell
git clone https://github.com/craigjmidwinter/galaxy-brain.git galaxy-brain; cd galaxy-brain
powershell -ExecutionPolicy Bypass -File galaxy-brain\install\install.ps1
powershell -ExecutionPolicy Bypass -File brainstem\install.ps1
powershell -ExecutionPolicy Bypass -File minds-eye\install.ps1
```

To keep the runner running at logon on Windows, `galaxy-brain\install\install-windows-stack.ps1` adds a scheduled
task and a LAN firewall rule (galaxy-brain/README.md, "Install"). The quickstart doesn't run it, because it starts
things.

## The cockpit

The cockpit is stemd's page at `:7431/`. Every session in the rail, the conductor, one session's thread with its job
lines and asks, and the Inbox; shown here on invented sample sessions. It comes in a light theme too, and on a phone
the sessions open as a drawer ([what every control does](brainstem/docs/COCKPIT.md)):

![The cockpit: every session in the rail, the conductor, one session's thread with its job lines and an ask, and the Inbox](docs/img/cockpit-desktop-dark.png)

<p><img src="docs/img/cockpit-desktop-light.png" alt="The cockpit in the light theme" width="66%"> <img src="docs/img/cockpit-phone.png" alt="The cockpit on a phone: a session's thread" width="24%"></p>

## What runs where

| | macOS | Linux | Windows |
|---|---|---|---|
| **galaxy-brain** (jobs, runners, the bus) | yes | yes | experimental |
| **brainstem** (sessions, the daemon, asks) | yes | yes | partial: `install.ps1` installs it, but its Windows test suite is not green yet |
| **minds-eye** (the workspace) | yes | yes | experimental (`eye.cmd`) |

Windows is **experimental** for every layer: it runs, but it has had
less testing than macOS and Linux. It is tested by the Windows job scripts on a real Windows host, whose results are
read with a ratchet over known failures (there is no Windows cell in GitHub Actions). 31 of 35 features
work on Windows today; [docs/WINDOWS.md](docs/WINDOWS.md) has the table, row by row. Each layer's
README states what it has measured on each OS, and that is the authority where this table is shorter.

## How it fits together

```
                      you
                       │
            ┌──────────▼──────────┐
            │ minds-eye  (eye)    │  one tmux workspace: see, hop to, and arrange sessions
            └──────────┬──────────┘
            ┌──────────▼──────────┐
            │ brainstem  (stemd)  │  sessions, their state (working / idle / dialog / dead),
            │                     │  asks that need you, nudges
            └──────────┬──────────┘
            ┌──────────▼──────────┐
            │ galaxy-brain  (gb)  │  jobs placed on the machine that fits, runners,
            │                     │  one append-only bus per machine, federated
            └──────────┬──────────┘
          ┌────────────┼────────────┐
       laptop       desktop      server        your machines, each running a runner
```

Each layer has one job and does not reach into the others (`tools/boundaries.py` checks the imports).

## Where things are

- [`galaxy-brain/`](galaxy-brain/README.md): the mechanism: jobs, runners, placement, the bus, federation.
- [`brainstem/`](brainstem/README.md): orchestration: sessions, the daemon, asks, the sweep.
- [`minds-eye/`](minds-eye/README.md): the interface: `eye`.
- [stemd's HTTP API](brainstem/docs/API.md) (every route, its auth and its stability) and [a client written against it](brainstem/examples/client/README.md): list sessions and asks, answer an ask. The runner's own API is [galaxy-brain/docs/API.md](galaxy-brain/docs/API.md).
- [The cockpit](brainstem/docs/COCKPIT.md): stemd's main page at `:7431/`: every session on every machine, the conductor's
  conversation, one session's thread, and the Inbox of what is waiting on you.
- [Operator console](brainstem/docs/CONSOLE.md): a browser page stemd serves at `/ui/console.html`: the fleet on one screen,
  what is waiting on you, one session's screen or transcript (read-only, each off until you tick its box), and a box
  to message a session on the machine stemd runs on. Try it on sample data with `?demo=1`.
- [`docs/ROADMAP.md`](docs/ROADMAP.md): what is planned, by horizon. Planned, not built: structure as config, a
  fleet's roles and project lifecycle states declared in a repo file.
- [`AGENTS.md`](AGENTS.md): what holds across all three layers.
- [`STABILITY.md`](STABILITY.md): what the version number promises: the public API, SemVer in 0.x, deprecation, event schema.
- [`CONTRIBUTING.md`](CONTRIBUTING.md), [`SECURITY.md`](SECURITY.md) (report privately, through GitHub) and the
  [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md). MIT licensed: [`LICENSE`](LICENSE).

**History starts here.** The public repository begins from a single snapshot commit, so commit SHAs cited in the
older notes under `katra/` and in the layers' own changelogs do not resolve in it.
