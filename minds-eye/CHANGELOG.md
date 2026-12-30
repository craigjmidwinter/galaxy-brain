# Changelog

Written for the person using this, not as a commit-log dump. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); newest first.

**This is the history from before the three layers became one repository. Releases since then are in the root
[CHANGELOG.md](../CHANGELOG.md).** Nothing below was released on its own, so it all sits under `[Unreleased]`.

## [Unreleased]

### Added

- **eye-go, read-only: the two-up, the fleet, the mirror, asks, runners, queue, events and session
  detail, gated.** `eye-go` (built with `--tags readonly`) opens the two-up with the fleet on one side and a
  mirror on the other; `:fleet`, `:asks`, `:runners`, `:queue`, `:events` and `:detail` push over it, and
  `eye-go fleet [--all] [--json]`, `eye-go watch`, `focus` and `watchlist` work from the command line. It
  only reads: it links no write path and sends only GET. `tools/eye_gate.sh --tags readonly` now also
  checks the readonly symbols, the minimum loop (`tools/eye_a10_check.sh`, BLOCKED while the answer half
  waits on the write epic), that the fake saw no request but GET across the whole test run, and that no
  stand-in fixture is still marked provisional. `--demo` opens with both panes drawn. Undo:
  `ROLLBACK-epic-eye-read-only.md`. The Python `eye` is unchanged and stays the default.
- **eye-go, the Go eye, core only (not usable yet).** A new module in `eye-go/`: the stemd client, the
  shell and the test harness, checked by `tools/eye_gate.sh`. Nothing is installed and `eye` is unchanged.
- **CI and licence badges on the README.** The workflow has been green since it
  landed and nothing on the front page said so; a stranger's first question is
  whether the thing builds.
- **`AGENTS.md`, and a one-line `CLAUDE.md` that imports it.** Any agent
  entering this tree — Claude, Codex, or a human — now gets the contract rules
  that matter, the borrowed-pane hazard first, and the reason the `perch`
  namespace is not swept.
- **A `perch` section in the README** stating plainly what that name still is:
  a deprecated `bin/perch` symlink, the installed `lib/perch/` and
  `~/.fabric/perch-layout.json` paths, and the `@perch-*` tmux option
  namespace. All of them get a staged migration rather than a find-and-replace.
- **CI** — the unit suite on two interpreters, a `sh -n` gate on both shipped
  shell files, and `ruff`. `tests/parity_check.sh` is deliberately excluded: it
  drives a real agent session and interrupts generations.
- **`ruff.toml`**, matching Galaxy Brain's configuration so three sibling repos
  do not grow three lint personalities. The tree passes it with zero findings.
- **`CONTRIBUTING.md`**, including the five rules that will get a change sent
  back.
- **`SECURITY.md`** — how to report privately, and the threat model stated
  plainly: eye runs as you, the layout file is code execution by design, and a
  borrowed panel is a live conversation whose availability is the thing at
  stake. It records what the sweep checked (no dependencies, no `shell=True`,
  no network, no credentials), the one injection it found and fixed, and — in
  its own section — what was NOT verified.
- **`READINESS-REPORT.md`** — the portfolio sign-off report this repo owed,
  with the commit and date on every claim and an explicit list of what is
  asserted rather than measured. The suite was run locally AND the CI result
  for the same commit was read, because those are different environments and
  only their agreement is evidence.
- **A Codex profile in the parity harness**, measured against a real
  `codex-cli 0.149.0` session rather than inferred: `Plan mode (shift+tab to
  cycle)` with nothing shown in the default mode, `reverse-i-search:`,
  `■ Conversation interrupted`, and `[Image #N]` — identical to Claude's image
  marker, verified.

### Changed

- **The hop list shows only live agent sessions by default, and `--all` now shows everything.** `eye pick` (and `--switch`) used to list every session it could find, and `--all` meant "include snoozed". It now lists the sessions a machine confirmed are running an agent (Claude or Codex), the same rows on macOS, Linux and Windows; `--all` shows the rest too: shells, unconfirmed rows and snoozed sessions. The old `--all` is a subset of the new one.
- **The tmux option namespace began migrating from `@perch-*` to
  `@mindseye-*`** — writing both, reading current-first with a legacy fallback,
  unsetting both on release. Done as three releases rather than one edit
  because those options are stamped on panes borrowed at that moment and are
  the only record of where each conversation came from; a build that read only
  the new names would meet a pane borrowed by the previous build, decide it was
  not one of ours, and leave a live session unable to be sent home. The guard
  test was written first and seen to fail. Verified against real tmux as well
  as in the suite: the fallback format read `@perch-label` off a pane stamped
  by the currently installed build.

- **The installer no longer lays down the dead name.** `install.sh` wrote
  `lib/perch/`, a stamp called `perch` and pointed at a `perch-layout.json`;
  the installed paths had been explicitly excluded from the rename, on the
  reasoning that a path on disk is not live state. That is true and it was
  still the wrong call — the installer is precisely where a NEW user meets the
  old name: every doc says `eye`, they run `sh install.sh`, and out comes a
  directory named after a project that does not exist any more. Now:
  `lib/mindseye/` is canonical with `lib/perch` left as a symlink to it (so
  every path already baked into a live machine still resolves), the stamp is
  `mindseye` with the legacy `perch` stamp still written for one release, and
  the layout is `~/.fabric/mindseye-layout.json`, read new-name-first. A real
  `lib/perch` directory is migrated only on evidence that it is ours; anything
  else there is left alone and reported. `$MINDSEYE_PREFIX` is now the first
  prefix variable consulted, `$PERCH_PREFIX` still the second.
- **The uninstaller understands both eras.** It removes a `bin/eye` or
  `bin/perch` symlink pointing into EITHER libdir — a pre-migration machine's
  links point into `lib/perch`, and calling those somebody else's would leave
  them dangling over a tree the same run deleted — removes the compat link or a
  pre-migration directory on the same ownership evidence, and removes both
  stamps. Its libdir removal is now an `if` block rather than a trailing `&&`
  chain, whose non-zero result under `set -e` is shell-dependent: bash walks
  on, dash may not, and stopping there would skip the stamps and leave the
  regression guard armed against a deployment that is gone.

### Fixed

- **A remote panel attached to this machine instead of the remote one.** After
  a tunnel cutover a runner's `host=` label is `127.0.0.1`, and eye used that
  label as the ssh target. The target is now the line's `ssh=` label, or the
  node's name, and never `host=`; loopback and option-shaped targets are
  refused and eye says which node needs `ssh=`; `--` precedes the target in
  every ssh argv. The fleet-learned cache moved to `mindseye-ssh-targets.json`,
  so addresses an older eye saved from `host=` are not read again.
- **`prefix j` onto a local session did nothing on Windows ("it still keeps
  the session open").** A local session with one window and one pane cannot be
  borrowed without destroying it, so eye refused. The refusal was printed
  where nobody could see it, after the layout had already been saved. Every
  local psmux session on a Windows runner has one pane, so no local pick ever took.
  Such a session is now attached in the panel instead of moved, and hopping
  away leaves it running.
- **A failed release wiped the provenance it had just failed to use.**
  `_release` ran `break-pane` and ignored its exit status, then cleared the
  pane's `@…-home-*` options unconditionally and reported success. When the
  move fails — the home session was killed while its pane was out on loan —
  that turned a *recoverable* stranding into an unrecoverable one: the pane was
  the only copy of that conversation and now nothing on the machine knew where
  it came from (CONTRACT §2.4). Two things then followed from it. `eye release`
  advertised a retry that could never work, because the retry looked for
  provenance that had been erased. And `_retire`, which kills whatever
  `_release` says is not ours, would `kill-pane` that pane the next time its
  slot was repointed — killing a live agent whose home was already gone.
  `_release` now answers one of three states rather than a boolean, keeps the
  provenance on failure, and STRANDED counts as ours everywhere it matters.
- **`release_all` could not report a failure.** It returned a single count, so
  a workspace still holding a conversation with nowhere to go was
  indistinguishable from a clean one — and `eye --reset` called it, ignored the
  result, and ran `kill-session` regardless. That is a detector reporting
  all-clear and then dying: the check standing in front of the irreversible
  step could not say "do not". It returns `(released, stranded)` now.
  `eye --reset` REFUSES the teardown when anything is stranded, keeps the
  workspace it has, and says why and what to do; `eye release` says it out loud
  and exits non-zero, so a script wrapping it does not read a partial release
  as a green light. Its body had no test at all before this — the readiness
  pass found that with a settrace sweep, and the failure branches are what the
  new tests are about.
- **The parity harness read only the legacy pane option.** `inner_pane` asked
  for `@perch-home-session` alone. That works today, because migration step 1
  writes both names — and at step 2, when the legacy write stops, the harness
  would have quietly stopped finding borrowed panes, fallen back to the
  session's leftover window, and gone back to capturing a shell and comparing
  it against itself while reporting parity. It now reads current-first with the
  legacy fallback, `|`-separated so an unset option cannot shift fields.
  Verified by syntax check in two shells and by running the awk selector
  against synthetic rows of each era; the harness itself was NOT run — it types
  into a live agent session.
- **The remote-attach path quoted nothing it handed to the far shell.** `ssh`'s
  remote command is a STRING, so `slot_command` joined its argv with spaces —
  and a session named `x; <anything>` on a remote node ran `<anything>` on that
  node the moment somebody pointed a panel at it. It was easy to miss because
  it is the ONLY place in eye where a name becomes shell syntax; every other
  path builds an argv list and starts no shell. Session names come off the
  fabric, from whoever created the session, so they are quoted rather than
  trusted. `shlex.quote` is a no-op on every ordinary name, so nothing changes
  for any session anyone has actually pointed a panel at. Found by the security
  sweep for `SECURITY.md`; the test was written first and seen to fail.
- **The parity harness now implements CONTRACT §5.2 instead of describing it.**
  Every keystroke probe runs twice — through the workspace and against the
  agent pane — and the PAIR is graded: agree-and-worked is parity,
  agree-and-failed means the nest lost nothing, and only a disagreement is a
  failure. Previously the script asserted the nested result alone and printed
  BROKEN, leaving a human to run the baseline; when three such BROKENs were
  finally checked, none of them was a parity failure.
- **The resize probe was corrupting every probe after it.** It saved a *pane*
  width and restored it as a *window* width. A workspace is always split, so
  the restore shrank the terminal — measured, a 200-column workspace came back
  as five, and everything downstream failed for want of room to draw.
  `docs/PARITY.md` had recorded probes "failing at 19 columns" and filed it as
  a quirk of panel size; this was the cause.
- **`cap()` was reading the wrong pane.** It captured by session name, which
  resolves to whatever window is active — and the moment eye borrows the agent
  pane, that is the leftover window. Probes could have been reading a shell.
  The agent pane is now resolved once, by id, from its own
  `@perch-home-session` provenance stamp.
- **The paste probe pasted into the navigator**, then looked for the marker in
  the agent's pane.
- **`clear_prompt` never checked that it cleared.** Under Codex a `/` left from
  a dismissed menu survives ctrl+u, so the next probe typed `//` and failed. It
  now verifies against a per-harness idle pattern and reports the probe
  unmeasured rather than grading it on a dirty composer.
- **The `ctrl+u` probe asserted nothing** — it typed the keystroke and reported
  PARITY unconditionally, a guaranteed pass inside an acceptance suite.
- **The README named two projects that do not exist.** Its trio table called
  the siblings "skein" and "sett"; they are Galaxy Brain and Brainstem. The
  install section also said the installer writes `bin/perch` while documenting
  every command as `eye`.
- **`docs/LAYOUT.md` referenced `cockpit-board-tui`**, which is the previous
  name of `stem-board-tui`.

### Known

- **No Codex parity failure has been found**, and one probe (the slash-command
  menu) is order-sensitive and is reported unmeasured rather than passed or
  failed. See `docs/PARITY.md`.
- **Remote attach is unproven.** The `ssh -t` path is unit-tested for command
  shape and has never run against a node that actually hosts an agent session.
- **The `perch` migration is at step 1 of 3, for the pane options AND the
  installed paths.** Options are now written under both `@mindseye-*` and
  `@perch-*` and read current-first, so old and new builds can each release a
  pane the other borrowed. The library installs to `lib/mindseye/` with
  `lib/perch` left as a symlink to it, the install stamp is `mindseye` with the
  `perch` stamp still written, and the layout is written as
  `mindseye-layout.json` and read new-name-first. Steps 2 and 3 — stop writing
  the legacy names, then stop reading them — wait until no machine anywhere
  predates step 1.
