# Loops

A **loop** is a session that works unattended, in laps: it takes the next action, records what
comes after it, and goes again. No person watches each lap. So a loop must never fail silently,
and every lap must leave evidence that it happened.

Brainstem treats this as a contract with three parts: the loop says it is a loop, it beats at the
end of every lap, and changes it ships can undo themselves.

## A loop says it is one

A loop is a session [placed](placement.md) with kind `loop`, which turns on the strictest
[stuck rule](liveness.md#the-stuck-rule):

- **idle past 15 minutes pages.** An interactive session that stops at its prompt has finished.
  A loop that stops at its prompt has stalled.
- **dead or gone after 5 minutes pages.** A crashed loop is the silent stall itself, so it gets the
  shortest threshold.
- **a dialog past 15 minutes pages**, as it does for every placed session.

An unplaced session can never be a loop by default. If a session runs laps but is placed
`interactive`, its idle stalls will not page, which is why a re-kind is recorded as
`session-placement-changed` with its writer.

A loop attached by a person cannot be read (`unknown (attached)`). After an hour of that, the owner
gets a quiet `session-unobservable`, never a page: someone is looking at it.

## A lap ends with a beat

The lap boundary is a [ledger](ledger.md) write: `stem-task beat ID --next "..."`. The beat resets
the task's clock and states the next action. A loop that stops beating goes late, then to the
reviewer named with `--steward`, then to the coordinating agent. That is the same ladder as for any task, and it replaces
idle paging for a session holding a `doing` task.

When the loop cannot move, it does not spin. It blocks the task on what it is waiting for
(`--on ask:<id>`, `gate:`, `lease:`, `handoff:`), and the ladder stops until the blocker clears.
A loop waiting on a person mints an ask and names it. It does not keep checking.

## A change a loop ships can undo itself

Under review-after, a lap ships on automated gates and a person reviews later. That is safe only
if a bad install reverts without a person. `stem-pin` is that step for Brainstem's own tools:

```
stem-pin plan    --onto <live-pin-sha> <commit>...     a dry run; touches nothing
stem-pin install --onto <live-pin-sha> <commit>...
stem-pin --repo <repo> install --onto <live-pin-sha> --exact <commit>
stem-pin revert  [--reason manual|suite-regression|smoke]
stem-pin status
```

A **pin** is a detached worktree of the repository at one commit, and the live tools are symlinks
into one pin. `install` refuses on a patch-id mismatch, a conflict, or live links that are not all
on the `--onto` pin. It builds the new pin, then runs the changed tools' selftests. A failure
counts only if the old pin passes the same selftest, so the gate is "no new failures". Then it
moves the links, restarts the daemon and smokes it. **Any smoke failure reverts at once**, restarts
and smokes the reverted state.

A pin can be cut from the standalone Brainstem repository, where the tools are in `bin/`, or from the
galaxy-brain monorepo or a clone of it, where they are in `brainstem/bin/`. `stem-pin` looks at the
tree to find out which, and refuses one that has the tools in both places or in neither. The links
point into the pin's own tools directory, so each tool still finds the files beside it.

`--exact` installs one commit itself, with no cherry-pick. Use it to move from a standalone pin to the
monorepo: neither repository has the other's commits, so there is nothing to pick. Give `--repo` a full
clone, not a partial one, the new commit as all 40 digits, and the live pin's commit as `--onto`. It
refuses a shorter or unknown id, a commit without all nine tools, a live pin that has changes or is not
your own git worktree, and a new pin directory that already exists, whatever is in it. To install a
reverted commit again, remove its pin first with `git worktree remove`. The smoke and the backups are
the same, and `stem-pin revert` goes back to the old pin. Later pins are picks onto the monorepo pin,
with the same `--repo`.

The selftests can run on another host instead. `install --selftests-verified-at RECORD` takes a
runner's JSON evidence record, as a path or as a run id under `$STEM_PIN_RUNS_DIR`. The record
holds `run_id`, `runner`, `host`, `finished_at`, `selftests` (`{tool: {rc}}`), `blobs`
(`{name under bin/: blob sha}`), `tree` and `brainstem_tree`. If it proves the changed tools
passed on the same bytes, install skips the local selftests and runs only the smoke. Every check
must hold:

- the record is a regular file, never a symlink, owned by this user and not group- or
  other-writable, so the runner writes it 0600 or 0640;
- looked up by run id, the runs directory passes the same test (this user's, not a symlink, 0700
  or 0750), and the record's `run_id` is the id asked for;
- it is at most 24 hours old;
- its `tree` is the pin's `bin/` tree, or its `brainstem_tree` is the pin's root tree, or its
  `blobs` is the pin's whole `bin/` map: every file under `bin/` listed with the pin's blob,
  unchanged libraries and tools included, and no file the pin lacks;
- every changed tool has rc 0 in it.

For a monorepo pin, the `bin/` tree is that of `brainstem/bin/`, and the root tree is that of
`brainstem/`.

If any check fails, or the record cannot be parsed, install says why in one line and runs the
local selftests as before. `plan` with the same flag prints the match table file by file.
With `--require-selftests-record` it refuses instead, before it builds anything, and `plan` exits 2: use that on a
live machine that must not run the selftests of every changed tool itself.

Git runs with no hook, no replace ref, and neither the system's nor your own git config. So an identity in
`~/.gitconfig` is not used for a pick: set `GIT_AUTHOR_NAME` and its like, or `user.name` in the repo, else
`stem-pin` commits under its own name. `safe.directory` from there does not count either.

A repo whose own config can run a command, or bring in other config, is refused with `repo-config-refused` and the
names of the keys: filters, `diff` and `merge` drivers, `include` and `includeIf`, configured hooks (`hook.*`),
`core.alternateRefsCommand`, `core.worktree` (a submodule has one), and a partial clone. The shared config and
every `config.worktree` count, and the live
pin's repo is held to the same rule. `git lfs install --local` writes such a filter. A hooks path, `core.fsmonitor`,
`core.sshCommand`, the pager and the editor are replaced on every call, so a repo may name them. No git call of
`stem-pin` can reach a remote, and none checks a signature. An exact install compares every file it checked out
with the commit, byte for byte.

Every outcome is one bus line made of ids, shas and enums: `pin-installed`, `pin-reverted`,
`pin-install-refused`. A failed smoke therefore leaves two lines: the install (the links did move)
and the revert (they moved back).

## The enforcers are loops too

The sweep that moves late tasks up the ladder, and the collectors that apply the stuck rule, run
on every host in passes. They obey the same discipline: one pure rule module, `now` passed in as
an argument, and every decision written to the bus as a line anyone can fold again. A missed pass
delays a page. It never causes a duplicate one, because each rung and each flag fires once per
episode.

## Related

- [Liveness](liveness.md) · [Ownership and placement](placement.md) · [The ledger and leases](ledger.md)
