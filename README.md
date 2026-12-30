# Galaxy Brain

**Stop babysitting your coding agents.**

Galaxy Brain watches every Claude Code and Codex session you run, on every machine you own, and knows which ones are
working, which are done, which are stuck on a question, and which have quietly died. A conductor (itself an agent)
uses that to keep the work moving, jobs go to the machine that fits and run once, and only the questions that need a
person come to you. It runs on your own machines, in the tmux sessions you already use. Your agents stay stock
Claude Code and Codex: no SDK, no fork, nothing hosted.

> **On the author's own fleet, 2026-08-16 to 2026-12-08:** 41,816 messages delivered to agents, 10,354 jobs run to
> completion, and 956 questions sent to his inbox. On a busy day, a dozen or more agents. Most of Galaxy Brain was
> written by agents running on it.

![Galaxy Brain in the terminal: one tmux workspace listing nine agent sessions on three computers, each marked running, idle or attached, with one session's conversation open beside the list](docs/img/tmux-workspace.png)

## The problem isn't starting agents. It's knowing what they're doing.

An agent that finished, an agent that crashed and an agent waiting on a permission prompt all look the same from the
next window: a quiet terminal with a cursor. On 2026-08-15 one of ours hit an API error at 13:50 and sat there until
16:30, looking exactly like a session that was done. Past three or four agents, you stop writing software and become
the loop that checks on them.

## How it works

**It reads the screen.** A small daemon looks at the bottom 15 lines of every agent's terminal every two seconds and
decides what it is seeing: working, waiting for you, a dialog on screen, dead, or never started. A working session
that stops producing output is marked stalled. You don't change how you run your agents; Galaxy Brain looks at them
the way you would, and a few Claude Code hooks tell it when a turn starts and ends.

Reading a screen correctly turned out to be the hard part. Claude Code's spinner uses 48 different words, and two of
them, "Razzle-dazzling…" and "Beboppin'…", don't end in "-ing", so busy agents read as idle until 2026-11-04. An idle
agent whose last answer *quoted* "esc to interrupt" read as working and held every message queued for it. Every rule
in [the classifier](brainstem/bin/_stem_classify.py) carries the date of the incident that taught it, and a captured
screen it is tested against.

Everything else is built on knowing that state:

- **A conductor keeps the work moving.** It's one long-running agent session that reads the event log, hands each
  idle session its next task, and stays quiet otherwise. A sweep every five minutes finds sessions that died or
  stalled, and the conductor's instructions tell it to restart them. Those instructions are
  [a file you can read and edit](brainstem/charters/director.md), not hidden code.
- **Galaxy Brain doesn't answer a session's permission dialog by accident.** It reads the screen before it types a message, and again
  before it presses Enter. If a dialog is open, the message is refused and nothing is typed. If one opens while it is
  typing, or the screen can't be read, it holds back Enter and asks you. One small gap is left: a dialog that opens just after
  a check can still receive the keys that follow it. (The conductor itself runs with permission prompts off; see [Try it](#try-it).)
- **Questions are kept, not lost.** An agent's question gets an id the moment it is asked and keeps it until someone
  answers. Galaxy Brain quotes it back word for word, and every open one is in one Inbox.
- **Jobs go to the machine that fits, once.** A job says what it needs (`--select os=windows`, `--select docker=true`);
  a runner that has it claims the job with an exclusive file on disk and runs it in a fresh git worktree. Replaying
  the whole log starts nothing twice.
- **One record of everything.** The event log is a text file, appended to and never rewritten. `grep` works.

What you install is about 205,000 lines of standard-library Python, with no third-party packages required. The
Go version of `eye`, still in progress and not installed, carries its dependencies in its own `vendor/` folder.
4,100 tests in galaxy-brain, 485 in minds-eye and 88 suites in brainstem; CI runs on
Linux under Python 3.8, 3.12 and 3.14.

## A day on the author's fleet

- **08:10** You tell the conductor what matters today.
- **09:30** One session dies mid-task on an API error. Nothing announces it: a dead agent is silent. Within five
  minutes the sweep reads its screen, the conductor sees it and restarts the session.
- **11:00** A change needs testing on Windows. The job says `os=windows`; the Windows PC claims it, runs the suite in
  a fresh worktree, and the result lands in the log.
- **14:20** An agent wants to force-push. That's a permission dialog, so nothing is typed into it. The session shows
  as `dialog`, and the question waits for you, not for a guess.
- **17:00** You read one log: every job, where it ran, how it ended.

## Today, and what's being built

Where this is going: one conductor you talk to, agents on different machines working together directly, and extra
work lanes on cloud machines when yours are full. Here is what of that exists.

| | where it stands |
|---|---|
| **Supervision:** every session on every machine and its state, the conductor, once-only jobs on the machine that fits, one log | In this release. |
| **Agents on different machines messaging each other and working together** | The conductor can send a message to a session on a paired machine: signed, reviewed, and off by default ([REMOTE-SEND.md](brainstem/docs/REMOTE-SEND.md)). It is supported only over an SSH tunnel, until the security fix in [Status](#status-v03-one-operator) ships. Agents on different machines working together, beyond that, is designed, not built. |
| **Extra work lanes on cloud machines** | Partly. `gb lane` starts, holds and takes down lanes on machines you already have, once you write a policy file. Code to start, cap and delete cloud machines on your own account exists, tested only against fakes; adding one to the fleet in one step doesn't work yet. A Docker lane provider is in, off by default and not proven on a real host; a container limits what a lane can reach, and it is not a sandbox. |

## Try it

On macOS or Linux. The first command proves the core works before you install anything: it runs real jobs in a
throwaway directory and writes nothing outside it.

```sh
git clone https://github.com/craigjmidwinter/galaxy-brain.git && cd galaxy-brain
python3 galaxy-brain/bin/gb selftest     # no install; writes nothing outside a temp directory
sh install.sh && exec $SHELL             # installs all three layers into ~/.local (see what it changes, below)
eye pick --list-only                     # every tmux session you have, and the state of each
```

Then log in to Claude Code once (run `claude`), and start a conductor with `cccond`.

> **The conductor runs with permission prompts off.** `cccond` (and `prefix` + `g` inside tmux) starts Claude Code with
> `--dangerously-skip-permissions`: the conductor can run commands, edit files and use the network on this machine
> without asking you first. That is what lets it work unattended, and it means anything that can put text in front of
> it can act as you. Run it only under your own user, on a machine you'd let it change, and never point it at
> untrusted repos, pages or messages. The `yolo` alias and the `ccpy` shell function do the same thing.

The installer edits your Claude Code settings and your shell rc (backing both up first) and starts a user-level
daemon. `sh install.sh --uninstall` puts the files it edited (Claude Code settings, `~/.tmux.conf`, your shell rc)
back as they were before your first install, so later edits to them are lost; a few things need removing by hand
([Uninstall](docs/INSTALL.md#uninstall)).
[Full install, and exactly what it changes](docs/INSTALL.md) · [Windows](docs/INSTALL-WINDOWS.md) ·
[More machines](docs/INSTALL.md#more-machines)

## Status: v0.3, one operator

| | |
|---|---|
| **Solid** | One machine: sessions and their state, the conductor, the Inbox, jobs. macOS and Linux. |
| **Works, with care** | Jobs across your own machines. Runners check that your conductor signed each job. Connect machines over SSH tunnels for now: a machine still sends its credential before it has checked who it is talking to ([SECURITY.md](SECURITY.md)). Don't treat the LAN as a security boundary. |
| **Experimental** | Windows, feature by feature in [docs/WINDOWS.md](docs/WINDOWS.md). Short-lived cloud machines on your own AWS or DigitalOcean account, under a cost cap: off by default, tested against fakes, not yet on a real account. |
| **Off by default** | Sending to a session on another machine, lanes, projects, the key and secret tools, links between machines, signed answers from a viewer, and sends, answers and chat reading from a paired eye device (the server side; no viewer here uses it yet). Each needs a setup step you take yourself ([CHANGELOG.md](CHANGELOG.md)). |
| **Not in this release** | Adding a cloud machine to the fleet in one step. Autoscaling. Answering a question with one click: the cockpit shows questions; you answer them with `stem-answer-sign` or [a small signed client](brainstem/examples/client/README.md). |
| **Not what it's for** | Shared machines, other people's code, or untrusted input. Jobs and the conductor run as you, with no sandbox. |

It has had one operator, who uses it every day. [Roadmap](docs/ROADMAP.md)

## Why not just run more agents?

Tools like claude-squad and Vibe Kanban run several agents side by side on one machine, each in its own worktree, and
they do that well. That's parallel, not organized: you still decide who does what, carry context between them, notice
which one died, and answer every question. Galaxy Brain adds what turns a pile of sessions into a team: it knows each
one's state, a conductor acts on it, jobs go to the machine that fits, and there is one record of what ran where and
what is waiting on you.

---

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
read with a ratchet over known failures (there is no Windows cell in GitHub Actions). 32 of 35 features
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
- [`minds-eye/`](minds-eye/README.md): the interface: `eye`. A Go version, one static binary, is in
  progress in [`minds-eye/eye-go/`](minds-eye/eye-go/README.md); nothing installs it yet.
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
- The public history begins from a single snapshot commit, so commit SHAs cited in older notes under `katra/` and in
  the layers' own changelogs do not resolve here.
