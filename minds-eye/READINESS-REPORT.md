# Mind's Eye — Readiness Report

## Derived against `1c06bf9` — 2026-08-25

**Every measurable claim below was produced against this exact commit.** The
only thing this report's own commit adds on top of `1c06bf9` is this file and
one correction to `AGENTS.md` (item 3 below); no code, no test, no gate moved.

**Amended at `2cbf9ff`, same day**, after the operator accepted the report and directed
that gap 1 be closed now that it had been recorded. Only that gap's entry and
the parity-harness finding changed; every measurement above them still names the
commit it was taken at. The suite is **219 tests** as of `2cbf9ff` — the 207
figure below is `1c06bf9`'s and is left as it was measured rather than
back-dated, which is the whole discipline this report is written under.

The repo is 29 commits old — first commit `4c9d518`, 2026-08-18 — so the tree
this report describes is eight days of work, not a mature project. Read the
gaps in that light.

### The two environments, run separately, then compared

The operator's instruction for this pass, via the portfolio reviewer: *CI green is real evidence and not
a sign-off pass; run the suite yourself AND cite CI; if they disagree, that
disagreement is the most valuable thing in the report.* The precedent is
Galaxy Brain, which reported 1,721 tests green from a local run while CI ran the
same 1,721 and failed on both interpreters.

| | local, this machine | CI, run `32918276286` |
|---|---|---|
| tip measured | `1c06bf9` | `1c06bf9` |
| interpreter(s) | CPython 3.14.7, and 3.13 | CPython 3.11.16 and 3.13.15 |
| unit suite | **207 tests, OK** (both) | **207 tests, OK** (both) |
| `ruff check --config ruff.toml .` | all checks passed | all checks passed |
| `sh -n` on both shipped shell files | clean; `dash -n` also clean | clean |
| `branding/contrast.py --check` | exit 0 | success |
| `branding/build.py --check` | exit 0 | success |
| jobs green | n/a | **6 of 6** |

**They agree — same count, same result, on four interpreter versions between
them.** That agreement is worth exactly what it is: the suite is hermetic
(stdlib-only, no network, no tmux, no fixtures on disk), which is precisely the
kind of suite that agrees across environments. It is not evidence that the parts
CI cannot reach work, and those are listed under "not verified" below.

Badge, for the reader who wants it live rather than quoted. Since the monorepo move, Mind's Eye
runs in the stack's one CI (`.github/workflows/ci.yml` at the repository root); the standalone
repository's `test.yml` that this report first quoted no longer runs:
[![ci](https://github.com/craigjmidwinter/galaxy-brain/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/craigjmidwinter/galaxy-brain/actions/workflows/ci.yml)

### What a stranger sees, checked as a stranger

Measured 2026-08-25 from a **fresh `git clone` of the published remote** into a
temp directory, not from this working tree — Galaxy Brain's report records
"green here" and "green for a reader" being 44 commits apart, so this is checked
rather than assumed.

* clone tip `1c06bf9`, `python3 -m unittest discover -s tests` → **207, OK**
* `ruff check --config ruff.toml .` → all checks passed
* `sh install.sh --prefix <throwaway>` → installs; the installed `bin/eye
  --help` exits 0
* nothing else was needed: no dependency step, no build step, no config

## What was NOT verified, and is therefore marked rather than restated

Stating these as passing would be the failure this section exists to prevent.

* **`tests/parity_check.sh` was not run in this pass.** It types into a live
  agent session and interrupts generations. Its recorded results
  (`docs/PARITY.md`: Codex, 2026-08-24 and a 2026-08-25 re-run) are dated
  measurements against earlier trees, carried as history — **not** a statement
  about `1c06bf9`. This pass *changed* that script (see item 2) and verified the
  change by syntax check in two shells plus the awk selector against synthetic
  rows; the harness itself did not run.
* **Remote attach has never run against a real remote node**, under either
  harness. The `ssh -t` path is unit-tested for command shape only.
* **No `--force` / regression-refusal path was exercised against a genuinely
  divergent commit.** The installer's guard was exercised for its normal paths
  (below); the refusal branches were read, not run.
* **No fuzzing, no third-party audit.** `SECURITY.md`'s sweep is an hour of
  targeted reading, per the fleet standard.
* **Nothing here is a statement about Galaxy Brain or Brainstem.** Both are
  reported red at the time of writing; that is relayed, not observed from this
  repo.

## The three items from the sign-off pass

### 1. Readiness report — this file

Was the gap. Closed by this commit.

### 2. `SECURITY.md` — added at `3958c03`

Grounded in what this thing actually is rather than boilerplate: no network, no
credentials, no dependencies, every subprocess an argv list. Two facts stated
plainly rather than buried — **the layout file is code execution by design**
(a slot hosts a command and eye runs it; the same trust as `~/.bashrc`, worth
knowing on a shared or multi-agent machine), and **a borrowed panel is a live
conversation**, whose *availability* is the thing at stake.

**The sweep found one real bug and it is fixed** (`3958c03`). `slot_command`
built the remote case as `ssh -t <host> "<string>"` and joined its argv with
plain spaces. ssh hands that string to a shell on the far host, so a remote
session named `x; <anything>` ran `<anything>` on that node the moment an
operator pointed a panel at it. It is the only place in the codebase where a
name becomes shell syntax; everything else builds argv lists and starts no
shell, which is why it survived. Session names come off the fabric, from
whoever created the session, so they are quoted now rather than trusted.
Severity **low** — it needs an attacker who can name a session on a node you
already `ssh` into, and an operator who then selects it. Guard test written
first and seen to fail.

### 3. The installer's dead-name paths — fixed at `3958c03`

The `@perch-*` migration was staged across three releases; the installed paths
were explicitly excluded from it, on the reasoning that a path on disk is not
live state. That reasoning is correct and the conclusion was still wrong,
because **the installer is where a stranger meets the dead name**: every doc
says `eye`, they run `sh install.sh`, and out comes `lib/perch/`, a stamp called
`perch`, and a layout named after a project that no longer exists.

Now on the same three-release rule as everything else that carries the name:

| | live name | pre-migration name | until |
|---|---|---|---|
| library | `lib/mindseye/` | `lib/perch` → symlink to it | release 3 |
| install stamp | `.install-stamps/mindseye` | `perch`, still written | release 2 |
| layout | `~/.fabric/mindseye-layout.json` | `perch-layout.json`, read-only fallback | release 3 |

The two asymmetries are deliberate. The **legacy stamp is still written**,
because an older installer reads only that name and a stamp it cannot find is a
regression guard silently disarmed. The **layout is written under one name
only**, because a downgrade there costs a re-arrange, and dual-writing would put
a dead name onto machines that never had one.

Exercised end to end on 2026-08-25 against `3958c03`, into throwaway prefixes:

| scenario | result |
|---|---|
| fresh install | `lib/mindseye/` real, `lib/perch` → symlink, both stamps written, `bin/eye` and `bin/perch` resolve |
| upgrade from a pre-migration install (laid down by `59abeae`'s own `install.sh`) | real `lib/perch` migrated to a symlink; `lib/perch/bin/eye` **still runs** afterwards |
| uninstall of an upgraded prefix | both bin links, the libdir and the compat link removed; both stamps removed; nothing else touched |
| install over a `lib/perch` that is **not** ours | left alone and reported, install proceeds; the foreign file survived both install and uninstall |
| `eye slots` with only a legacy layout | read it |
| `eye slots` with both files | preferred the live one, legacy file untouched by the next write |

`LegacyLayoutFilenameTest` is the guard for the read/write rule; it was written
before the code, and 5 of its 7 cases were seen to fail.

## What this pass found that was not on the list

**Three stale claims, all in files an agent or a reader is told to trust.** They
are recorded because a disclosure contradicted elsewhere is worse than an absent
one.

1. **`AGENTS.md` said "no linter configured and no CI in this repo yet. Both are
   open gaps."** Both landed on 2026-08-25 — `ruff.toml` and
   `.github/workflows/test.yml`, six jobs. Corrected at `3958c03`.
2. **`AGENTS.md` and `CONTRIBUTING.md` said the suite is 196 tests.** It is 207
   at `1c06bf9` (was 199 at `59abeae`, before this pass added 8). Corrected at
   `3958c03`. `CONTRIBUTING.md` also prescribed the honest-report form as
   *"196 tests, green on 3.13 and 3.14"*, which is now the interpreters this
   report actually names.
3. **`AGENTS.md` said "No Codex session has ever been run through the parity
   harness. Until one has, 'equal peers' is an assertion here, not a
   measurement."** That was true when written and became false on 2026-08-24,
   when `docs/PARITY.md` recorded a Codex run against a real `codex-cli 0.149.0`
   session — 14 passed, and a 2026-08-25 re-run with 0 broken. **The repo's
   headline harness-parity claim was understating its own evidence, in the one
   file every agent reads first.** Corrected in this report's commit; the
   genuinely open part (remote Codex, and one order-sensitive probe) is kept and
   labelled open.

**One latent bug in the acceptance harness, fixed at `1c06bf9` — and its fix is
a PRECONDITION of migration step 2, not a nice-to-have.**

`parity_check.sh` resolved the agent pane from `@perch-home-session` alone. That
is correct *today* only because migration step 1 writes both names. At step 2 —
stop writing the legacy name — it would have found no borrowed pane, silently
fallen back to the session's leftover window, and gone straight back to
capturing a shell and comparing it against itself, **reporting parity while
doing so**.

Read the shape of that failure rather than the line of shell. This is a
*verification* tool, and it fails **in the flattering direction, at the exact
moment somebody is relying on it** — the run where you check whether dropping
the legacy write broke anything is the run it starts lying on. A half-migrated
codebase whose acceptance harness understands only one era cannot verify the
migration; it can only bless it. That is a trap set specifically for whoever
completes the sequencing.

So it is stated as a gate rather than a fix, in the three places the sequencing
is actually read: `docs/PARITY.md` (defect 5), `AGENTS.md`'s migration table,
and here. **Before the legacy write is dropped anywhere, sweep the whole tree
for a legacy name read without its current-name partner — most urgently in
anything whose job is to check.** The sweep is part of step 2. The portfolio reviewer owns the
sequencing across the trio and has been told the same; the shape is not specific
to this repo, and any tool in the trio that verifies a dual-written namespace by
reading one name has the same defect.

## Ranked gaps against `1c06bf9`

Nothing here blocks the repo being read, cloned, installed or reviewed. They are
ordered by what they would cost.

1. ~~**`release_all` has an untested body.**~~ **CLOSED — and it was hiding two
   real defects.** Held open for one commit deliberately, so the gap could be
   shown to have existed; closed immediately after, on the operator's instruction, at
   `2cbf9ff`. Measured with a `sys.settrace` sweep on 2026-08-25: 36 of 105
   functions in `mindseye/` were never entered, most of them the deliberate
   seams the tests swap (`_run`, `_tmux_out`, `pane_ids`) — that is the design
   working, not a gap, and the number was not chased. `release_all` was
   different: its *callers* were tested through a swapped seam, so the rule
   standing between a mistake and the one unrecoverable failure this project
   names was asserted at the call site and nowhere else.

   Twelve tests, written first and seen to fail, most of them on the failure
   branch — because a `release_all` that works when everything is already fine
   proves nothing about the case it exists for. Two defects came out:

   * **`_release` cleared a pane's provenance after a `break-pane` that
     failed**, and reported success. `break-pane` fails exactly when the home
     session was killed while the pane was out on loan — so that pane is the
     only copy of the conversation, and wiping its `@…-home-*` options turned a
     recoverable stranding into one nothing on the machine could ever undo
     (CONTRACT §2.4). The retry `eye release` advertises could never have
     worked, because it looked for provenance that had been erased; worse,
     `_retire` kills whatever `_release` calls not-ours, so the next repoint of
     that slot would have run `kill-pane` on a live agent (§2.1).
   * **`release_all` had no way to report a failure at all** — one count, so a
     workspace still holding a stranded conversation looked exactly like a clean
     one. `eye --reset` called it, ignored the result, and ran `kill-session`
     anyway. The check standing in front of the irreversible step could not say
     *do not*.

   Now: `_release` answers RELEASED / STRANDED / NOT_OURS and keeps provenance on
   failure; `release_all` returns `(released, stranded)`; `eye --reset` refuses
   the teardown while anything is stranded and says what to do; `eye release`
   says it out loud and exits non-zero. Residual, and stated rather than fixed:
   `pane_ids` answers `[]` both for an empty workspace and for a tmux it could
   not reach, so `(0, 0)` is not by itself proof there was nothing to release.
2. **Remote anything is unproven.** `ssh -t` command shape is unit-tested; no
   run against a node hosting a real session, under either harness. This is also
   where the security finding lived, which is not a coincidence: unexercised
   paths are where the bugs sit.
3. **The parity harness is not in CI and cannot be.** By design — it drives a
   real agent session. The consequence is real anyway: the acceptance bar is
   re-measured only when a human remembers to, and item 2 above shows what
   rots in between.
4. **The migration is at step 1 of 3 on every axis** — pane options, libdir,
   stamp, layout. Steps 2 and 3 have no trigger recorded beyond "no machine
   anywhere predates step 1", which is not a check anyone can run.
5. **No release, no tag, no version.** `main` is the only supported version.
   Stated in `CHANGELOG.md` and `SECURITY.md` rather than implied.

## Recommendation

**GO for open-source readability and for a reader cloning it — not for a release
announcement**, which is moot anyway: there is nothing to announce, as there is
no tag. A stranger can clone this, run its suite, read why every guard exists,
install it into a throwaway prefix and uninstall it cleanly, all verified above.
The docs are unusually honest about what is not proven, and after this pass they
are honest in both directions rather than only pessimistic.

The one thing to fix before this repo is held up as an example is gap 1: the
verb that protects the invariant this whole project is organised around should
have a test of its own.

*The operator decides.*
