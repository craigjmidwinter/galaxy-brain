# Brainstem

**Organize your coding agents into a team that works across your machines.**

Brainstem is [Galaxy Brain]'s coordination layer: the conductor you talk to, the
sessions it delegates to, the asks that come up to you, and the cockpit you
watch it all in. The fabric underneath ships **mechanism**: it runs sessions and
jobs wherever their requirements are satisfied, and it knows nothing about
conductors, managers, projects or asks. Every one of those words is an opinion,
and all of them are here.

> **Names you will meet in here.** Two things in this stack have been renamed
> and the old names are still live, so a stranger cannot tell from a grep which
> spelling is current. Both are stated here rather than swept, because the old
> names appear in places it would be wrong to edit.
>
> - **This repo** was `sett` until 2026-08-21 and `cc-cockpit` before that.
>   `~/workspace/sett` is a symlink to this tree, not a second checkout, and
>   `bin/` ships a `cockpit-*` symlink for most `stem-*` commands — the same
>   file under two names. `stem-*` is the current spelling. Which family is
>   deprecated has not been ruled on, so both keep working.
> - **The fabric** is **Galaxy Brain**; it was `agent-fabric`, and
>   `~/workspace/agent-fabric` is a symlink to `galaxy-brain` exactly as
>   `sett` is to this tree. The GitHub URL redirects, so old links resolve.
>
> **Where the old names stay on purpose.** `agent-fabric` is still a live tmux
> SESSION name, so it appears throughout `bin/` in recorded incidents, in test
> fixtures and in compatibility fallbacks, and `cc-cockpit` is cited for the
> provenance of the agent window. Those are evidence and working code. Renaming
> them would falsify a record the comments exist to carry — the prose is what
> was misleading, not the history.

## Install

**Bootstrap first.** `stem-install` is not on your PATH until `install.sh` puts
it there, so a fresh machine starts one step earlier than the command below:

```
git clone https://github.com/craigjmidwinter/galaxy-brain.git
cd galaxy-brain/brainstem     # brainstem is one layer of the Galaxy Brain monorepo
./install.sh ~/.bashrc        # tmux conf, hook, daemon unit, rc helpers (name YOUR shell's rc)
export PATH="$HOME/.local/bin:$PATH"    # if it is not already there
exec $SHELL -l                # pick up the shell helpers
```

`install.sh` symlinks every command into `~/.local/bin`. It does **not** put
that directory on your PATH — it prints a warning if it is missing and leaves
the edit to you, which is why the `export` above is a real step and not
decoration. It takes your rc file as its first argument if you are not on zsh
(`./install.sh ~/.bashrc`), is idempotent, and backs up every file it edits.

**The daemon keeps itself up.** On macOS `install.sh` loads two launchd agents
(`services/*.plist`). On Linux, when `systemctl --user` answers, it writes
`stemd.service`, `stem-sweep.service` and `stem-sweep.timer` into
`${XDG_CONFIG_HOME:-~/.config}/systemd/user/`, enables them and starts them (measured with a recording `systemctl`: `daemon-reload`, `enable`, `restart stemd.service`, `start stem-sweep.timer`): stemd restarts
on failure under a memory cap (MemoryHigh 768M, MemoryMax 1G), and the sweep
runs every 5 minutes. Re-running rewrites a unit only when it changed, backing
up the old one. With no user systemd (a container, WSL without systemd) it says
so and prints the commands to run by hand. Units stop at logout unless you run
`loginctl enable-linger "$USER"`.

**Codex.** `install.sh` merges its hooks into `~/.claude/settings.json` for
Claude Code, and, when `codex` is on your PATH, also runs
`stem-codex-hook --install`: it adds `SessionStart`, `UserPromptSubmit`,
`Stop` and `SessionEnd` hooks to `~/.codex/hooks.json` and a root `notify` to
`~/.codex/config.toml` (only if you have none; an existing `notify` is never
replaced), keeping your own hooks and backing up each file it changes. Install
Codex later? Run `stem-codex-hook --install` yourself, or re-run `install.sh`;
both are idempotent.

**Then the distribution installer**, which is a different program with a
different job — `install.sh` wires up the machine, `stem-install` renders the
charters and the state home:

```
stem-install --check          # preflight, changes nothing
stem-install                  # install or upgrade
stem-install --drift          # has a live charter drifted from its template?
```

It writes **no policy**, touches **no existing state**, and refuses rather than
half-installing. Authority is granted by a human writing an envelope; an
installer that generated one would be granting authority nobody asked for.

**Trying it without touching a live fleet:** everything reads and writes one
state home, `~/.cockpit` by default and `$CC_COCKPIT_STATE` wherever you point
it. Export it before you run anything and the whole distribution — installer,
daemon and every CLI — lands in scratch instead:

```
export CC_COCKPIT_STATE=/tmp/brainstem-trial
```

## First success

**Two commands from a clean clone, and they change nothing on your machine.**

```
$ git clone https://github.com/craigjmidwinter/galaxy-brain.git
$ cd galaxy-brain/brainstem
$ CC_COCKPIT_STATE=/tmp/brainstem-trial ./bin/stem-install --check
python                 ok   3.14
tmux                   ok   /opt/homebrew/bin/tmux
platform               ok   darwin
dist                   ok   /tmp/brainstem
fabric                 note absent: local-only install
state home writable    ok   /tmp/brainstem-trial
federation bearer      ok   none granted
trusted proxies        ok   none (stemd-trusted-proxies absent)
$ echo $?
0
```

**Exit 0 is first success**, and that is the whole criterion — not a column of
`ok`.

THE `./bin/` PREFIX IS THE POINT. Until 2026-08-25 this section ran
`stem-install --check` with no path, which is a command that does not exist
until `install.sh` has put it on your PATH — so the first thing the README
asked a stranger to do could not be done from the thing the README had just
told them to clone. An outside acceptance run reported exactly that, twice.
Invoked by path it needs no install, no PATH edit and no shell restart: the
repo you cloned is already a working checkout.

`CC_COCKPIT_STATE` is set inline for the same reason. Everything here reads and
writes one state home, `~/.cockpit` by default; pointing it at `/tmp` for this
first run means the preflight cannot touch a real fleet even by accident, and
you can delete the directory afterwards and be back where you started.

On a machine that has never run Galaxy Brain the `fabric` row says `note`,
because Brainstem ran on one machine long before a fabric existed and refusing
to install without one would be inventing a dependency. That row is the normal
first-run result, not a problem to solve. Three labels, and they mean different
things — `ok`, `note` for something reported but not fatal, and `FAIL` for
something that refuses the install and exits 2. Each check is named
individually on purpose: "install failed" is not actionable and "tmux is not on
PATH" is.

**The second success, also from the clean clone:**

```
$ ./run-tests.sh
all green — 88 suites · transport unix
```

It is 88 suites. It needs no network, no tty and no live fleet. Green means the code you cloned
behaves the way its author measured it — a different claim from "it works on
your machine", and worth keeping separate.

**What neither of them proves.** They say the machine can host Brainstem and
that the code is internally consistent. They do not say a fleet works. The next
step up — `stem-status` printing a row per live session — needs actual tmux
sessions with agents in them, which is `ccp <dir>` (a shell function
`install.sh` adds) and a running `stemd`. That loop has never been verified
from a cold clone by anyone but its author, so it is described here rather than
promised.

**Only then the installer.** `install.sh` edits your rc file, your
`~/.tmux.conf`, your `~/.claude/settings.json` and installs launchd agents
(macOS) or systemd user units (Linux). It
is deliberately not the first thing this README asks of you: nothing above
requires it, and a stranger should be able to decide whether Brainstem is worth
installing before installing it.

## What is in here

| | |
|---|---|
| `charters/` | the prompt-layer contracts — `director.md`, `manager.md`. Templates, rendered on install |
| `schema/` | the state conventions: plans, envelopes, `~/.cockpit`, the event kinds Brainstem adds |
| `policy/` | one envelope per project — what a manager may do without asking |
| `bin/` | the mechanical layer: the daemon, the filter, the ask inbox, the digest |
| `web/ui/` | the browser view the daemon serves |
| `deploy/` | LAN serving, RFC1918 only |
| `services/` | launchd units (the Linux systemd units are generated by `install.sh`) |
| `fixtures/` | synthetic panes and bus lines the selftests replay against |
| `docs/history/` | the reasoning that produced the design, kept because it is still cited (in the development repository only; it is not in the public snapshot) |

## The four layers

1. **Role charters.** What a role owns, what it may never do, the shape of its
   answers. Shipped as templates so `--drift` can tell you whether the copy
   being obeyed is the copy you shipped — the only mechanical grip anyone has
   on prose.
2. **State conventions.** `plans/`, `briefs/`, the append-only bus, the cursor,
   the ask inbox. Documented, because an undocumented shape is one that breaks
   silently.
3. **Envelope policy — designed, not built.** The intent is per-project typed
   proposals admitted by code, and **no envelope file means `watch`** so that
   authority is granted rather than inferred. Today the schema exists and
   nothing reads it: `stem-send` never opens a plan or a policy file, so a
   director may dispatch into any idle session, envelope or no envelope. The
   default-to-`watch` rule is a charter rule an agent can ignore, not a
   refusal. [`docs/ENFORCEMENT.md`](docs/ENFORCEMENT.md) has the full table.
4. **The mechanical layer.** The one write gate, the deterministic filter, the
   ask inbox, the digest, the bus-integrity guard.

## Skills and memory

Two plain CLIs, identical under Claude Code and Codex. Both work with nothing
else of Brainstem's running, and neither opens a network connection.

```sh
stem-memory write --scope project --subject "deploy target" "deploys go through coolify"
stem-memory search deploy          # every scope in view, each hit labelled scope / writer / age
stem-skill stage ./my-skill --scope node    # nothing loads it yet
stem-skill admit my-skill --scope node      # pinned by hash, attributed, on the bus
stem-skill materialise                      # now ~/.claude/skills (Claude) and ~/.agents/skills (Codex) have it
```

- **Memory is unioned, never shadowed.** A project memory can't hide a node
  memory. Memories that share a subject and disagree come back together, with
  no winner picked.
- **A skill from a narrower scope wins inside Brainstem** (project, then
  agent, then node): in `stem-skill resolve`, `show` and the index. **Not in
  the harnesses.** On a name collision Claude Code runs the personal (node) copy
  and Codex lists both, and Brainstem reports each collision rather than hiding
  it. The generated index names both sides of every override.
- **Writing a skill does not make it load.** A skill loads only after it has
  been admitted by hash. Anything that appears in a harness skill directory
  without that is reported by the sweep.
- **Agent scope is a retrieval filter, not confidentiality.** Every agent on a
  host runs as the same user and can read the store. It stops one agent's
  memories turning up in another's searches by accident. It does not stop a
  process that goes looking for them.
- **Nothing enforces what an admitted skill may do.** An admitted skill can
  tell an agent to do anything that agent can already do.
  `policy/<project>.yml` and `schema/envelope.schema.json` exist, but no code
  reads them.
- **Where FTS5 is known to work:** Linux on the fleet host (SQLite 3.45.1, Python
  3.12.3, measured 2026-09-27); the suite exercises it on the Ubuntu CI runners, and on macOS when
  the `mac` workflow runs the brainstem suite on a maintainer's Mac. Windows: SQLite 3.45.1 with FTS5, `stem-memory --selftest` rc 0 on a real
  Windows machine (`docs/WINDOWS.md`, row 25).

[docs/SKILLS-AND-MEMORY.md](docs/SKILLS-AND-MEMORY.md) has the full rules and
the list of what is not built.

## The part worth reading first

[`docs/ENFORCEMENT.md`](docs/ENFORCEMENT.md) — **which rules refuse, and which
merely ask.** Forty-one are enforced by code with file:line. Nine are detectors
that report a violation after the fact. Sixteen are charter-only, meaning an agent
that ignores them succeeds and nothing notices — including "RFC1918 only", which
is a property of the network this runs on and not of any code in here.

That document is deliberately unflattering, because an operator who believes a
charter rule is enforced will make a decision assuming a refusal that never
comes.

## Docs

| | |
|---|---|
| [CONCEPTS](docs/CONCEPTS.md) | director, manager, ask, plan, envelope, charter |
| [ENFORCEMENT](docs/ENFORCEMENT.md) | what refuses and what asks |
| [INSTALL](docs/INSTALL.md) | preflight, render, drift, upgrade |
| [CLI](docs/CLI.md) | every command, generated from its own `--help` |
| [API](docs/API.md) | stemd's HTTP routes: method, auth, request and response, the SSE stream, and which routes are unstable |
| [OPERATOR-SURFACE](docs/OPERATOR-SURFACE.md) | the operator loop a client closes (an agent asks, the operator answers): the model of asks, sessions and the board, and the routes and tokens a client reads |
| [Skills and memory](docs/SKILLS-AND-MEMORY.md) | `stem-skill` and `stem-memory`: four scopes, why skills override and memories never shadow, the admission lifecycle, and what nothing enforces |
| [Codex parity](docs/PARITY.md) | the recorded Codex run plus a feature-by-feature static table: what is proven, qualified and unmeasured |
| [PROBES](docs/PROBES.md) | how to write a probe and an alarm here — the rules, and the measurements that found them |
| [READINESS-REPORT](READINESS-REPORT.md) | every claim with the command that reproduces it, and what is NOT proven |
| [SECURITY](SECURITY.md) | the trust boundary, where to report, and the accepted risks |
| [CONTRIBUTING](CONTRIBUTING.md) | how to run the suite and what gets sent back |
| [CHANGELOG](CHANGELOG.md) | notable changes from before the three layers became one repository; releases are in the root [CHANGELOG](../CHANGELOG.md) |
| [docs/COCKPIT](docs/COCKPIT.md) | the cockpit, stemd's main page: the rail and its order, panes, a session's tabs, sending, the Inbox, keys, the phone drawer, themes, and its five writes |
| [docs/CONSOLE](docs/CONSOLE.md) | the read-only operator console page, what it reads and the rule behind its agent tree |
| [docs/REMOTE-SEND](docs/REMOTE-SEND.md) | typing into a session on another machine: how to turn it on (`send-hosts`), what is refused and why, what it does not do yet |
| [branding/BRAND](branding/BRAND.md) | the name, the dead names, and the house voice |
| history | the proposals and design notes that got here: `docs/history/` in the development repository (dated records, not part of a release snapshot) |

Still to come, at the fabric's bar: `ARCHITECTURE`, `CONTRACT`, `EVENTS`,
`ERRORS`, `QUICKSTART`. Named here rather than quietly missing.

## The three repos

| repo | what it is |
|---|---|
| **Galaxy Brain** | the mechanism: sessions, jobs, placement, federation |
| **Mind's Eye** | the interface: tmux layout, the fab navigator, workspace panes |
| **Brainstem** | this: the orchestration distribution |

Python 3 stdlib only, no dependencies (on Python 3.8, the zone-named reset time needs
`pip install backports.zoneinfo`; see [docs/INSTALL.md](docs/INSTALL.md#python-38-one-optional-package)). Every executable carries a `--selftest`,
and `./run-tests.sh` runs all of them. They need no network and no tty, and
they build their own fake tmux and temp state dir rather than touching yours —
with one deliberate exception, stated because a blanket claim would be false:
`stem-events --selftest` also replays `~/.cockpit/events.jsonl` when that
file exists, read-only and without moving the cursor, because the assertion it
makes — that the noise filter never hides an event the director classifies
from — is only worth anything against a real distribution. On a machine that
has never run the cockpit it is skipped without complaint.

## License

[MIT](LICENSE) © 2026 Craig Midwinter.

Python 3 stdlib only (plus the optional `backports.zoneinfo` on 3.8, not vendored) — nothing is vendored, so there is no third-party license
to carry alongside this one. The pane and bus fixtures under `fixtures/` are
synthetic, written from templates that model only the agent UI's own chrome
(placeholder prose, sessions and paths); see `fixtures/MANIFEST.json` for the
provenance of each.

[Galaxy Brain]: https://github.com/craigjmidwinter/galaxy-brain
