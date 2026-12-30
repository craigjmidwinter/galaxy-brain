# Mind's Eye

[![ci](https://github.com/craigjmidwinter/galaxy-brain/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/craigjmidwinter/galaxy-brain/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Organize your coding agents into a team that works across your machines.**

Mind's Eye is Galaxy Brain's workspace layer, the vantage point you watch the team from. It composes the tmux
workspace you sit in front of: a
navigator panel, a panel pinned to a session you always want visible, a panel that hops through
others, and any number of panels running whatever you like.

    ┌──────────────┬───────────────────────────────────────────────┐
    │ fab agents   │  orchard — the real Claude pane, moved here  │
    │ (navigator)  │  by tmux. Not a copy. Not a re-attach.        │
    └──────────────┴───────────────────────────────────────────────┘

```sh
eye pin conductor                       # the panel that is always there
eye cycle orchard,getvect,wayfinder   # what the hop panel moves through
eye hop --set getvect                   # or send it somewhere specific
eye add notes && eye slot notes --cmd vim ~/notes.md
eye                                     # open it
```

`M-]` / `M-[` hop. `<prefix> j` opens the picker: every live agent session on the fabric — this
machine's and the other nodes' (`eye pick --all` adds non-agent, unconfirmed and snoozed sessions) — and choosing one **repoints
the panel** rather than switching your client away from the workspace. Every one of those
commands applies to the running workspace as well as to the saved layout. The layout persists,
so `eye` puts your panels back.

## What makes it different from a tmux config

eye **drives** tmux rather than wrapping it. A local session is *moved* into the panel with
`join-pane` — one tmux layer, your own prefix, no second client — so typing, resize, colour,
paste, image paste and every key your agent binds behave exactly as they do when you attach
directly. Parity is not a feature that was tested; it is the absence of anything in the way.

**A borrowed panel IS the conversation.** `eye release` parks them back home. eye does this
before any teardown it performs, but it cannot intercept a `tmux kill-session` you type
yourself — run `eye release` first. See [docs/CONTRACT.md](docs/CONTRACT.md) §2.

## The trio

| repo | is |
|---|---|
| **Galaxy Brain** (`galaxy-brain`) | the fabric — runners, sessions, jobs, the bus. Ships `fab`, the generic client. |
| **Brainstem** (`brainstem`) | the orchestration layer. |
| **Mind's Eye** (`minds-eye`) | this. The interface: the workspace composer. |

eye depends on Galaxy Brain; Galaxy Brain never depends on eye. The entire dependency is
[`mindseye/skein.py`](mindseye/skein.py) — seven symbols (`state_home`, `ensure_dir`, `observe`,
`host_for`, `ssh_target`, `ssh_problem`, `navigator_min_cols`) — and eye runs without it, with
session-aware panels quiet. That module keeps a former name of Galaxy Brain (it carried three:
`skein`, then `agent-fabric`, now Galaxy Brain); the file name is internal and is scheduled with
the rest of the legacy namespace below, not left as an oversight.

## Install

```sh
sh install.sh          # from minds-eye/ in the monorepo; into ~/.local, beside Galaxy Brain
                       # (../install.sh at the repo root installs the whole stack)
```

**The command is `eye`.** The installer writes `bin/eye`, a `bin/perch` symlink beside it, and
the library under `lib/mindseye/`; it stamps what it deployed and refuses to overwrite a
deployment this tree does not contain. Three sources share one prefix; see
[docs/INSTALL.md](docs/INSTALL.md).

On native Windows, `./install.ps1` installs `eye.cmd` and requires
[psmux](https://github.com/psmux/psmux); WezTerm and WSL are not dependencies.
Bare `eye` drives psmux through the same tmux command model used on Unix. The
conductor stays on the left and Hop on the right (the board panel that used to
stack over the conductor was retired on 2026-11-05). eye binds no keys on psmux (psmux accepts bindings and does not
dispatch them); with the chords from [docs/KEYS.md](docs/KEYS.md) in your own
`~/.tmux.conf`, `<prefix> j` opens Mind's Eye's fabric-session picker and the
chosen local or remote session replaces the contents of Hop without leaving the
workspace. `eye --browser` explicitly opens the Brainstem web client.

### `perch` is this project's former name

Mind's Eye was called `perch`. The name survives in three places, and the difference between them
is the whole reason it has not been swept:

* **`bin/perch`** — a symlink to `bin/eye`, kept so an existing muscle-memory invocation and any
  script that calls it keep working. Deprecated: documented here, never the advertised command.
* **The installed paths** — `lib/perch/` and the layout file `~/.fabric/perch-layout.json`,
  both now migrating to the live name (below).
* **The tmux option namespace** `@perch-slot-id`, `@perch-home-session`, `@perch-home-window`,
  `@perch-home-index`, `@perch-label`, `@perch-slot`.

The last two are **live state, not text**. Those pane options are stamped on panes that are
borrowed *right now*, and they are how `eye release` finds a pane's way home — rename them
in place and a running workspace loses the provenance for panes it is holding, which is the one
unrecoverable failure this project names ([docs/CONTRACT.md](docs/CONTRACT.md) §2).

**The option namespace is migrating, in three releases rather than one edit** (2026-08-25):

1. **Now:** every option is written under BOTH `@mindseye-*` and `@perch-*`, read
   current-name-first with a legacy fallback, and unset under both on release. An old build and
   a new build can each send home a pane the other borrowed.
2. **Later:** stop writing the legacy name, once no pane anywhere predates step 1.
3. **Later still:** stop reading it.

`tests/test_cli.py::LegacyPerchNamespaceTest` is the guard. It was written before the code and
seen to fail.

**The installed paths migrate on the same three-release rule** (2026-08-25). They used to be
excluded, on the reasoning that a path on disk is not live state. That is true and it was still
the wrong call: the installer is where a *stranger* meets the dead name — every doc says `eye`,
then `sh install.sh` lays down a directory named after a project that no longer exists.

1. **Now:** the library installs to `lib/mindseye/` and `lib/perch` becomes a **symlink** to it,
   so every path already baked into a live machine still resolves. The install stamp is
   `mindseye`, and the legacy `perch` stamp is still written so an *older* installer still sees
   a deployment and still refuses to regress it. The layout is written as
   `~/.fabric/mindseye-layout.json` and read new-name-first, falling back to
   `perch-layout.json`, so an arrangement saved before the migration still opens.
2. **Later:** stop writing the legacy stamp.
3. **Later still:** drop the `lib/perch` symlink.

`tests/test_workspace.py::LegacyLayoutFilenameTest` is that guard, also seen to fail first. The
layout write side deliberately does *not* dual-write — a downgrade costs a re-arrange, and the
alternative is writing a dead name onto machines that never had one.

## Docs

| | |
|---|---|
| [CONTRACT.md](docs/CONTRACT.md) | the invariants, and the scar behind each one |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | the inversion, and the open question it rests on |
| [LAYOUT.md](docs/LAYOUT.md) | the layout schema and the command grammar |
| [KEYS.md](docs/KEYS.md) | the key table, and why nothing global is ever bound |
| [PARITY.md](docs/PARITY.md) | the acceptance bar and how to re-run it |
| [SECURITY.md](SECURITY.md) | the threat model, the sweep, and how to report |
| [READINESS-REPORT.md](READINESS-REPORT.md) | what is measured, what is only asserted |

## Tests

```sh
python3 -m unittest discover -s tests -q    # unit tests, no tmux required (grep -c "def test_" tests/*.py for the count)
sh tests/parity_check.sh                    # the acceptance bar, needs a real agent session
```

## License

[MIT](LICENSE) © 2026 Craig Midwinter.

Mind's Eye as installed is stdlib-only Python: nothing is vendored, so there is no third-party
license to carry alongside this one. The Go version in [`eye-go/`](eye-go/README.md), not installed
yet, vendors its dependencies; [`DEPENDENCIES.md`](eye-go/DEPENDENCIES.md) lists each one's license. The optional sibling dependency (Galaxy Brain,
imported behind a `try/except ImportError` and never required) keeps its own.
