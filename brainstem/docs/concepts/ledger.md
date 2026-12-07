# The ledger and leases

The **work ledger** holds owned work: each task has an owner, a next action, a clock and, when it
cannot move, a named blocker. A **lease** is a task's claim on a scarce machine. Both are folds
over the bus, kept by one pure module (`bin/_stem_task.py`) that both `stemd` and the CLI use.

## The store is the bus

Every `stem-task` verb appends one `task-*` line, and a task's state is a fold over those lines.
Asks work the same way. Nobody edits a task's state field, because there is none. There is no
second database and no dashboard table that could disagree with it. The fold takes `now` only in
its derived views, so two readers of the same bytes always agree, and `stem-task fold --check`
prints a digest that proves they do.

```
stem-task new "title" --next "..." --project P [--steward S] [--owner O]
stem-task start ID --beat 30m | --due 2026-11-30T12:00Z
stem-task beat ID --next "..."
stem-task block ID --on ask:<id>|gate:<g>|lease:<box>|handoff:<ref>|external:<ref>
stem-task done ID | drop ID
stem-task handoff ID --to host/owner      stem-task claim ID
stem-task list [--mine|--late|--all] [--json]
```

States are `todo`, `doing`, `waiting`, `done` and `dropped`. `done` and `dropped` are final, so a
task never moves out of them.

## The rules the fold enforces

Before a write is appended, it is folded into a copy, and it is refused (exit 2, nothing
appended) if the fold would reject it:

- **One writer per task.** A task's home host is part of its id (`T-<host>-<date>-<hex>`). Only the
  home host writes it. A hand-off moves the task only when the receiver **claims** it, so a task is
  never homeless and never has two homes. A line from anywhere else is rejected and counted with
  its byte offset, never silently dropped.
- **A next action, always.** A task without `next` is refused.
- **At most five open tasks per owner.** A sixth is refused. An owner with unlimited open work has
  no priorities.
- **Beats are at least 15 minutes apart.** A clock that can be reset every few seconds measures
  nothing.

## The clock and the ladder

A `doing` or `waiting` task has a clock: a beat interval or a due time. Its owner ends every lap
with `stem-task beat ID --next "..."`. When the clock runs out, the host's sweep moves the task up
a ladder:

1. **late, rung 1:** the owner is told. One fixed nudge is sent first, then the task goes late.
2. **rung 2:** the reviewer named with `--steward` when the task was opened is told, with one fixed
   message.
3. **rung 3:** the coordinating agent is woken.

A beat, a state change, or a blocker of kind `ask`, `gate`, `handoff` or `lease` stops the
ladder. Those blockers are **woken, not polled**: whatever clears them says so. A task blocked
that way for seven days with no change shows as STALE-BLOCKED in `list --late`, because a blocker
nobody is clearing has become the problem.

While a session holds a `doing` task, its idle time is the ladder's job, not the
[stuck rule's](liveness.md#the-stuck-rule). The task already says when it is late.

## Leases

Some machines can run only one heavy job at a time, or only a few. A lease is a task's claim on
such a **box**, in mode `exclusive` or `shared:N`.

- **The box is the arbiter and the first writer.** It writes `lease-wanted`, `lease-taken` (with a
  holder and an `until`), `lease-released` and the first `lease-overdue`, and its relay host puts
  those lines on the bus. A lease line from any other writer, or arriving from a host that is not
  that box's relay, is rejected. The one exception is the second `lease-overdue` (below), which is
  written by the relay host's own sweep. Which boxes are trusted, and which host relays each one, is operator
  configuration: `$CC_COCKPIT_STATE/lease-relays`, one `<box> <relay-host>` per line, owner-only.
  With no such file, no box is trusted and every lease line is rejected.
- **The box's word stands.** If the fold thinks a `lease-taken` conflicts with another live
  lease, the line still stands and the disagreement is counted as a finding. The box decides; the
  fold audits.
- **A renewal replaces; it never adds.** Renewing re-emits `lease-taken` with the same lease id,
  which replaces that holder rather than adding a second one. A relay that repeats a line is
  folded once per (box, sequence number).
- **Overdue escalates.** A lease past its `until` is flagged to the holder first (the box writes
  that line). Later it is flagged to the operator of the host that relays the box: that host's
  sweep writes the second `lease-overdue` line, once per lease, with the rung `operator`.

`stem-task lease-live BOX TASK [--mode exclusive]` exits 0 when the task holds a live lease on
the box, so a gate script can require one before it starts work.

## Moving work in: stem-import

Work that predates the ledger lives in other stores. `stem-import` moves in-flight items into the
ledger, and it is built so that running it is never a gamble:

- **The dry run is the default and writes nothing.** It prints every source with its sha256, what
  would be emitted, the conflicts, and each owner's open-task count. Items quarantined for
  sensitive content are shown by locator only.
- **It reads committed state, never a working tree.** A repository's tasks come from its
  default-branch blob, once per repository, however many worktrees it has.
- **`--apply` writes only through the ledger's own constructors**, checks each line with the
  ledger's accept check, and refuses the whole run (exit 3, nothing appended) on any conflict,
  above all an owner who would hold more than five open tasks. Owners triage their own rows into
  `import` or `archive`. Nothing picks a first five for them.
- **Ids are pure functions of the source**, so a re-run appends nothing.
- **It never edits or chmods an old store.** `cutover` records the read-only date and prints the
  command that makes the old store read-only, for a person to run.

## Related

- [Liveness](liveness.md): idle-stuck yields to a `doing` task.
- [Loops](loops.md): a lap ends with a beat.
