# Ownership and placement

Every live session should belong to a project, and that project's owner is who hears when the
session is stuck. A **placement** records that ownership: one line saying that session S on host
H belongs to project P and is of kind K.

A live session with no placement is itself a finding. It is reported once as `session-unowned`,
because a session nobody owns is a session nobody will notice failing.

## A placement is a bus line

`stem-place` appends one `session-placed` line with source `stem-place`:

```
stem-place HOST SESSION --project P [--kind loop|interactive|job|personal]
stem-place --unplace HOST SESSION
stem-place --list [--json] [--why]
stem-place --list-seed [--json]
```

`--list-seed` only reads: it shows what this host's `stemd` would seed now, and why. The default
kind is `interactive`.

There is no placement table. The current placements are a **fold** over those lines, in file
order, where a later accepted line for the same host and session replaces the earlier one
(`_stem_liveness.fold_placements`). Every collector reads the same fold. `--unplace` writes
`session-unplaced`: a deliberate stop, so the session has no placement and is not paged.

A host's `stemd` can also seed placements from its own panes, so a new host does not start with
every session unowned.

## Kinds

The kind chooses which [stuck rule](liveness.md#the-stuck-rule) applies:

| kind | paged when |
|---|---|
| `loop` | idle past 15 min; dead or gone after 5 min |
| `interactive` | only a dialog past 15 min. A finished interactive pane stays quiet |
| `job` | as `interactive` |
| `personal` | never. Recorded only |

An unknown kind folds as `interactive`.

## Advisory routing, never authority

**A placement decides who is paged. It grants nothing.** Any process that can append to the bus
can write a line with source `stem-place`, so the source list is a typo guard and not
authentication. No access is granted and no gate is skipped because of a placement.

Because of that, the fold enforces its rules **on read, whoever wrote the line**. `stem-place`
refuses the same things at the command line as a courtesy, but it is not the guard:

- **Every routing field is a plain name.** A malformed host, session or project is refused and
  counted, so a forged project name containing a newline never folds.
- **Only a known writer may place.** The writers are `stem-place`, `stemd`, and the seeders.
- **A host places only its own sessions.** A line mirrored from a peer (it carries `origin`) is
  accepted only for that peer's own host, and a local line only for a host this machine serves.
  Otherwise one peer could re-place, or silently unplace, another machine's session.
- **`personal` is never self-declared.** It is accepted only for a session on an
  operator-maintained list. Anywhere else the line is dropped and the previous placement stands.
  Folding it as `interactive` instead would still let a forged line turn off a loop's idle paging.

Each refusal is counted by reason (`stem-place --list --why`), never dropped in silence.

## Changes are visible

When an accepted line changes an existing placement's project or kind, or unplaces it, the
consumer emits a quiet `session-placement-changed` line naming the writer. If someone else's loop
is re-kinded so it stops paging, that is on the record.

## Related

- [Liveness](liveness.md): the classes and the stuck rule that a placement selects.
- [Loops](loops.md): the kind with the strictest rule.
