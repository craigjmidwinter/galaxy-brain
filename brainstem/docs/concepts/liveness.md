# Liveness

Is a session working, waiting on a person, finished, or broken? And if it is stuck, who should
hear about it? Liveness answers both questions with **one rule that every collector shares**, so
a session is judged the same way whichever host is watching it.

The rule lives in one pure module, `bin/_stem_liveness.py`, which has no clock, no bus access and
no I/O. Every collector calls it: the adapter and each host's `stemd`. A second copy of the rule
would drift from the first, and then one host would page for a session another host considers
fine.

## Classes

A session is always in exactly one class. The class comes from the pane classifier (`stemd`'s
footer reading), or from the session no longer being listed at all:

| class | means |
|---|---|
| `working` | the agent is producing output |
| `idle` | at its prompt, waiting for input |
| `dialog` | a permission prompt or other dialog is on screen |
| `dead` | the pane is dead, or no agent process runs under it on two passes in a row |
| `gone` | the session is no longer listed |
| `unknown` | it cannot be read (for example, a person has it attached) |

A class change is recorded as a quiet `session-state` line. It is information, and it wakes
nobody. (The classifier's `never-started` is recorded as `dead`.)

## The stuck rule

Being in a class is not a problem by itself. A session is **stuck** only when its class, its
[placement](placement.md) kind and the time it has spent there combine to mean someone should
act:

| condition | stuck for | after |
|---|---|---|
| `dialog`, on any placed session | always, because a dialog never means "done" | 15 min |
| `idle`, on a `loop` placement | a loop that stops is a stall | 15 min |
| `dead` or `gone`, on a `loop` placement | a crashed loop is the silent stall itself | 5 min |
| `working` with no new output | `working-stale`, sent to the owner only | 60 min |

Two exceptions, and both are deliberate:

- **`personal` sessions are recorded and never paged.** The person who owns one is the person
  who would be paged.
- **A session holding a `doing` task is not idle-stuck.** The task has a clock of its own, and the
  [ledger's ladder](ledger.md#the-clock-and-the-ladder) handles a missed beat. A dialog on that
  session still pages.

A placed `loop` that a person has attached cannot be read (`unknown (attached)`). After an hour of
that, the owner gets a quiet `session-unobservable` (on the same backoff), never a page and never a
`session-stuck`: someone is looking at it.

`working-stale` never wakes the coordinating agent. A long build is not an emergency, and an
alarm that fires on long builds is turned off by the second week.

## Episodes and backoff

A stuck condition is an **episode**. It starts at a class change and ends at the next one. The
first flag fires at the threshold above, and later flags fire 30 minutes, 2 hours and 8 hours
after the **previous flag**. Then the episode goes quiet.

The backoff counts from the previous flag, not from the start of the episode. Counted from the
start, any gap (an install over an old dialog, or the collector itself down for hours) would make
every overdue flag fire on consecutive passes.

## What wakes the coordinator

`session-stuck` wakes the coordinating agent, except for `working-stale`. So do
`session-unowned` (a live session with no placement, once), `host-unreachable` (once per
episode) and `watcher-down`. Everything else on this page, `session-unobservable` included, is quiet information,
readable on the bus by anyone who asks.

## A host that cannot be read

When the collector cannot read a worker VM, its sessions are not news one by one. The
collector writes one quiet `host-not-read` line for the host. Each session's record goes
`unknown` in the collector's own state, and its clocks stop, so the dark time never counts
toward stuck. When the host is read again, the collector writes one quiet `host-read-again`
line and each record takes back the class it had. A session whose class really changed
while the host was dark gets its own `session-state` line, as any change does.

If the failure persists, `host-unreachable` wakes the coordinating agent, once per episode.
That needs three failed passes in a row, and the collector must have really tried the host on
at least two of them. A pass on which the poller held off after an ssh failure (its backoff)
is not a try. One failed ssh is one try, however many passes the backoff covers.

## Related

- [Ownership and placement](placement.md): who a session belongs to, which decides who is paged.
- [The ledger and leases](ledger.md): a task's own clock, which takes over from idle-stuck.
- [Loops](loops.md): the sessions this rule is strictest about.
