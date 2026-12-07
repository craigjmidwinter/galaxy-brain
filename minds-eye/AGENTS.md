# AGENTS.md — Mind's Eye

Canonical, **harness-neutral** operating guide for any coding agent (Claude,
Codex, or a human) working in this repository. `CLAUDE.md` imports this file
and adds only genuinely Claude-specific notes; there is no second maintained
copy. If you are reading one of the two, you are reading the same thing.

## What this is

Mind's Eye composes the tmux workspace you sit in front of: a navigator panel,
a panel pinned to a session you always want visible, a panel that hops through
others, and any number of panels running whatever you like. The command is
`eye`.

It **drives** tmux rather than wrapping it. A local session's pane is *moved*
into a panel with `join-pane` — one tmux layer, the operator's own prefix, no
second client — so typing, resize, colour, paste and every key the agent binds
behave exactly as on a direct attach.

Read before changing anything:

1. **`docs/CONTRACT.md`** — the binding rules, numbered. Every one of them
   exists because something broke. Cite the section you are satisfying.
2. **`docs/ARCHITECTURE.md`** — what this is and is not, and the inversion the
   design rests on.
3. **`docs/LAYOUT.md`** — the slot model and the layout file.
4. **`docs/PARITY.md`** — the acceptance bar and how it is measured.

## The trio

| repo | is |
|---|---|
| **Galaxy Brain** (`galaxy-brain`) | the fabric — runners, sessions, jobs, the bus. Ships `fab`. |
| **Brainstem** (`brainstem`) | the orchestration layer — classification, guarded typing, cockpit verbs. |
| **Mind's Eye** (`minds-eye`) | this. The interface: the workspace composer. |

eye depends on Galaxy Brain; Galaxy Brain never depends on eye (CONTRACT §1.1).
The entire dependency is `mindseye/skein.py` — five symbols — and eye runs
without it, with session-aware panels quiet (§1.4). A new import goes through
that file or it does not go in.

## Setup & commands (green on a clean checkout)

Stdlib-only Python 3. Nothing is vendored and there is nothing to install to
work on it.

```sh
python3 -m unittest discover -s tests        # 374 tests, ~10 s. Must be green before you commit.
sh -n install.sh                             # the installer is shell; syntax-check it after any edit
sh install.sh --prefix /tmp/eye-check        # a real install into a throwaway prefix
sh tests/parity_check.sh                     # ACCEPTANCE ONLY — see the warning below
```

**`tests/parity_check.sh` types into a live agent session and interrupts
generations.** Never run it against a conversation someone is using. It is the
acceptance bar, not part of the unit suite.

`ruff.toml` configures the linter (`ruff check --config ruff.toml .`). CI is the
monorepo's one workflow, `.github/workflows/ci.yml` at the repository root: it runs
this suite on Linux 3.12 and 3.14, macOS 3.12, Python 3.8 and Windows (the ratchet),
ruff, and the two brand gates (job `minds-eye-brand`). The per-repo `test.yml` this
paragraph used to name went with the merge into one repository.

## Where the work goes — katra

`katra/`, at the repository root, is the ledger and chronicle for all three layers:
`epics/`, `tasks/`, `entries/`, with this layer's artifacts tagged `layer:minds-eye` (the
root `AGENTS.md`: one roadmap). It arrived here on 2026-08-27, later than it should have — see the entry of that date
for the cause, which is worth reading because the shape of it recurs.

**Open work lives there, not in a report.** `READINESS-REPORT.md` says what is
unproven; `katra task list` says what anyone is going to do about it. Before
starting something, check whether a task already frames it; when you finish
something that was a task, `katra task done <slug>`.

    katra task list                  # what is open
    katra epic rollup                # status per epic, computed from its tasks
    katra new "Title"                # start an entry; it stamps itself at commit

Entries are written **as the work happens**, not reconstructed afterwards. Two
minds-eye epics are open: finishing the `perch` migration, and proving what this layer
currently only asserts (it also shares the stack's public-release epic).

**The blocking commit gate is deliberately OFF here** (`katra setup --no-gate`),
so a commit with no active draft is not refused. The fleet rule is that the
choice is recorded, not which choice; the reasoning is in
`katra/decisions/2026-08-27-the-katra-commit-gate-is-off-in-this-repo.md`. If you
turn it on, supersede that decision rather than editing it.

## Invariants a change must not break

From `docs/CONTRACT.md`, which is authoritative — this is the short list, not a
replacement for reading it.

1. **A borrowed pane IS the conversation** (§2.1). It is moved, not copied and
   not re-attached. There is no second copy anywhere. Losing it loses the
   operator's live session.
2. **Release before any teardown eye performs** (§2.2), and a pane that cannot
   be borrowed safely is not borrowed at all (§2.3).
3. **Provenance travels with the pane** (§2.4) in tmux PANE options, so nothing
   ever consults a table that can go stale. See the namespace note below.
4. **Never bind into a server-global key table** (§3.1) — not `root`, not
   `prefix`. Never address a numbered pane or window (§3.2); `pane-base-index
   1` is a real configuration.
5. **A malformed layout costs the offending slot, never the workspace** (§4.1),
   and writes are temp-and-rename (§4.2).
6. **eye does not know what a note is** (§4.4). A slot hosts a command. The
   moment eye grows an opinion about what runs in one, it has become something
   else.
7. **Parity with a direct attach is the bar** (§5.1), and a probe that fails
   identically on a direct attach is not a parity failure (§5.2).

## The `perch` namespace — do not sweep it

This project was called `perch`. The name survives in three places and they are
not the same kind of thing:

* `bin/perch` — a **symlink to `bin/eye`**, kept for compatibility. Deprecated,
  documented, never advertised.
* `lib/perch/` and `~/.fabric/perch-layout.json` — installed paths, now
  migrating too.
* `@perch-slot-id`, `@perch-home-session`, `@perch-home-window`,
  `@perch-home-index`, `@perch-label`, `@perch-slot` — the tmux option
  namespace.

**The last two are live state, not text.** Those options are stamped on panes
that are borrowed right now and are how `eye release` finds a pane's way home.
Renaming them in place strands the provenance of panes a running workspace is
holding — CONTRACT §2's unrecoverable failure.

**The tmux option namespace is mid-migration.** Every option is written under
both `@mindseye-*` and `@perch-*`, read current-first with a legacy fallback,
and unset under both on release, so an old build and a new build can each send
home a pane the other borrowed. Two later releases drop the legacy write and
then the legacy read. If you touch any of this, `LegacyPerchNamespaceTest` is
the guard and it was seen to fail before the code existed — keep it that way.

**The installed paths are mid-migration too**, on the same rule (2026-08-25).
They were previously excluded, on the reasoning that a path on disk is not live
state. True, and still the wrong call: the installer is where a *stranger* meets
the dead name — every doc says `eye`, then `sh install.sh` lays down a directory
named after a project that no longer exists.

| | live name | pre-migration name | for how long |
|---|---|---|---|
| library | `lib/mindseye/` | `lib/perch` → **symlink** to it | dropped in release 3 |
| install stamp | `.install-stamps/mindseye` | `perch`, **still written** | dropped in release 2 |
| layout | `~/.fabric/mindseye-layout.json` | `perch-layout.json`, **read only** | read until release 3 |

**A PRECONDITION of step 2, on every axis: every tool that READS the namespace
must read both names first.** `tests/parity_check.sh` did not — it resolved the
agent pane from `@perch-home-session` alone, which is correct only while step 1
dual-writes. The moment the legacy write stops, it would have found no borrowed
pane, fallen back to the session's leftover window, and compared a shell against
itself *while reporting parity*: a verification tool failing in the flattering
direction at the exact moment someone is relying on it to sequence the
migration. Fixed 2026-08-25. Before step 2 lands, grep the whole tree —
including anything that only READS, and especially anything that VERIFIES —
for a legacy name used without its current-name partner. That sweep is part of
step 2, not a nice-to-have.

The legacy stamp is still written because an OLDER installer reads only that
name, and a stamp it cannot find is a regression guard that is silently
disarmed. The layout, by contrast, is written under the live name only: a
downgrade there costs a re-arrange, and dual-writing would put a dead name on
machines that never had one. `LegacyLayoutFilenameTest` is that guard, also seen
to fail before the code existed.

`mindseye/skein.py` keeps a former name of Galaxy Brain (`skein` →
`agent-fabric` → Galaxy Brain), as does the shared stamp directory
`lib/agentfabric/.install-stamps/` — which is Galaxy Brain's to rename, not
this repo's. Neither is scheduled here.

Prose, docs, messages and the advertised command are a different matter: those
say `eye`, Galaxy Brain and Brainstem, and a stale name in them is a bug.

## Harness parity

Every fleet project must be first-class under **both Claude Code and Codex**.
For this repo that is **measured for local sessions, and open for remote ones**.

`parity_check.sh` carries a per-harness vocabulary profile, and Codex's was
filled by measurement against a real `codex-cli 0.149.0` session rather than
inferred — Codex's working marker collides with Claude's `esc to interrupt`,
which is exactly the sort of thing a guess gets wrong. Recorded runs
(`docs/PARITY.md`):

| run | result |
|---|---|
| Codex, 2026-08-24 | 14 passed, 0 unmeasured, 3 BROKEN — all three then shown by hand to fail identically on a direct attach, i.e. §5.2 SAME, not parity failures |
| Codex, 2026-08-25 re-run | 14 passed, **0 broken**, 8 same-as-direct, 1 unmeasured, every verdict reached by the script itself |

*What this paragraph used to say — "no Codex session has ever been run through
the parity harness" — was true when it was written and became false on
2026-08-24. It sat here stale until the readiness pass on 2026-08-25. A stale
disclosure is worse than an absent one: it is a claim about a measurement that
exists.*

Still open, and stated as open:

* **Remote Codex is exercised but not measured.** Both `parity_check.sh` runs
  were local. The sentence here used to say the `ssh -t` path "has never run
  against a node that actually hosts an agent session, under either harness";
  that became false on 2026-09-25, when a psmux workspace on host-b composed
  two remote slots against `fabric` — the Codex Conductor pinned and a Codex
  supervising session on Hop — and both rendered live content, with `eye hop` repointing Hop
  between them. So the path runs, from Windows, against real agent sessions.
  What is still missing is the *measurement*: no `parity_check.sh` run has ever
  targeted a remote slot, under either harness, so nothing says a remote pane
  behaves like a direct attach — only that it comes up.
* **No keystroke has been dispatched on psmux.** eye's chords are proven to be
  HELD by psmux (read back from its own `list-keys`); whether a held binding
  FIRES is unmeasured, because `send-keys -K` appears to be a no-op there and
  `bind-key -n` will not register to serve as a control. The physical chord is
  the operator check. See the katra entry of 2026-09-25 and
  `PREFIX_PATH_SHELLS`, which is where the four psmux capability gaps are
  recorded.
* **The slash-command menu probe is order-sensitive** and is reported
  UNMEASURED rather than passed or failed.

A change that touches borrowing, keys, or the pane lifecycle should say which
harnesses it was exercised against, and `parity_check.sh` probes should be
written so a Codex run is possible rather than assuming Claude's TUI.

## Git transport (fleet rule)

Commits are **unsigned**; push over HTTPS with existing `gh` credentials. The
signing key is a hardware token and physical touch is never an automation
dependency. If a remote is SSH, that is a configuration snag to report, not a
reason to wait.
