# Writing a probe, and writing an alarm

**Both of these are instruments, and an instrument that cannot fail is worse
than no instrument.** These are rules found by breaking them, each with the
measurement that caught it. They are properties of probes and alarms generally,
not of the ones that produced them.

---

## Probes

### 1. A probe that advances time in units larger than the interval it guards can never test that interval

`fixtures/induce_pipe_thrash.py` stepped its clock by a full grace period per
cycle. Removing the retry guard it was written to defend changed nothing, so
the guard read as unnecessary — but the probe had never once looked *inside* a
grace window, which is the only place that guard acts.

**The failure is indistinguishable from a negative result.** "The mutation
survived" and "the mutation was never exercised" produce the same green.

So: for every interval a guard is written in terms of, the probe needs at least
one cycle SHORTER than it. Ask what the smallest unit the code reasons about
is, and make sure the probe moves in smaller ones.

### 2. A probe that stubs the function under test is asserting its own scaffolding

The same file's shared-window case replaced `piped_panes()` with a lambda
returning the answer it wanted, then asserted about the result. The mutation
that removed the window-of-one rule *inside `piped_panes`* left it green,
because `piped_panes` was never called.

**The ruler was made of the same material as the thing being measured.** Fixed
by faking one layer lower — `C.tmux` returns a synthetic `list-panes` listing,
and the real `piped_panes` parses it.

The general form: stub at the boundary of the system, never between the test
and the thing it is about. If a mutation to the function under test cannot
reach the assertion, the assertion is about the stub.

### 3. Verify by inducing the defect, not by observing health

A fix confirmed only against a working system proves nothing about the broken
case. `fixtures/induce_pipe_break.py` kills the process holding a pane log open
and confirms tmux still reports a pipe; `fixtures/induce_reader_stall.py`
wedges the reader while the log grows.

Both probes' first drafts passed while proving nothing — one killed a wrapper
process while its child went on writing, the other modelled a wedge with clocks
in the wrong epoch. **Assert the precondition you think you have created**, not
just the conclusion: that the writer is gone, that the log has stopped moving,
that the pane is still producing.

### 3b. Moving the observer's clock is only honest for a thing that has stopped

`fixtures/induce_wedge_pane.py` reaches a five-minute horizon inside a 35-second
probe by asking `Fleet.agents(now + 360)` — legitimate, because `quiet_for` is
`now` minus a kernel mtime, so a later question is the same measurement taken
later.

**For a pane that is still writing it is a fabrication**, and the first draft did
it to all three panes at once: the healthy control, painting twice a second, came
back reported stalled for six minutes. The probe caught its own ruler. The
horizon is now asked only of the pane whose byte clock has genuinely frozen, and
the controls keep their answers at real time.

The general form: a synthetic clock is safe against state that has stopped
changing and dishonest against state that has not. Ask which you have before
reaching for it.

### 3c. A defect you cannot induce is not a defect you have tested

Two mechanisms for wedging a pane were tried and both had to be measured out
before a probe could exist at all:

- **SIGSTOP cannot wedge a tmux pane.** tmux resumes the process. A painter that
  stops itself prints its next line immediately; one stopped from outside paints
  straight through four seconds of `kill -STOP`.
- **`ps -o state=` cannot confirm it either** — it reports `Ss+` for a pane
  process while reporting `T` correctly for a plain forked child.

Both are the `#{pane_pid}` disease: **a signal that reads healthy for something
that is not.** The wedge is modelled as a hang instead, and the file says so,
because a probe whose mechanism was never verified is a probe asserting its own
scaffolding one level up from §2.

### 4. Every alarm carries a control

A test that a detector FIRES is half a test. `induce_reader_stall.py` asserts
that a genuinely silent pane is still reported `stalled`, because without it
the fix would pass by having deleted the stall detector entirely.

---

## Alarms

### 5. Prove it stays silent before you prove it can speak

**Assert the quiet cases first, and in that order.** A monitor with false
positives has negative value, not neutral value: seven false `pipe-restored`
events per cycle is how a real pipe failure becomes invisible, and the reader
of that channel nearly dismissed the whole class as noise before checking
mtimes by hand.

`induce_pipe_thrash.py` is written in that order deliberately — two idle cases,
then the wedge.

### 6. A signal with two causes, read as one, is the recurring bug here

It has now appeared three times in the same subsystem:

| the signal | what it was read as | what it also meant |
|---|---|---|
| `#{pane_pipe}` = 1 | our pipe is writing to the file we tail | *something* is piping; the writer may be dead |
| a cold pane log | the pipe is broken | the pane is idle |
| `#{window_activity}` | this pane produced output | *some* pane in this window did |
| `@cc_state` | this session's last turn transition | *some agent* in this window stamped it |
| `#{pane_pid}` | the agent process | the **shell** tmux started; Δcpu 0.0 for a working session |

Each fix replaced the signal with a better one and kept the shape. The question
to ask of any health signal is not "is it true" but **"what else makes it
true"**.

### When the answer is "both directions", stop reaching for a threshold

`@cc_state` earned its row twice over on 2026-08-27. The same class of input
reported sessions WEDGED that were fine — 117 of 205 stalls retracted themselves
— and reported a session WORKING that had finished over an hour earlier:
galaxy-brain, pane byte-identical from 17:45 to 18:53, carrying the hint the
conductor's pane had stamped next door in perch's window `@3`.

**A signal that can be wrong in both directions is not a noisy signal, it is an
uncorrelated one.** The distinction is worth keeping in exactly those words,
because it kills the instinct to tune. Noise you can threshold; an uncorrelated
signal has no threshold to find. It needs a different input, or an honest
refusal to answer — and `survey()` now refuses, because the question "which of
these two agents wrote this window option" has no answer at all.

It also has a consequence for the probes. A false-negative case is not garnish
beside the false-positive ones: **a detector that simply calls everything
`working` passes every wedge test you can write.** That is why
`fixtures/induce_wedge_pane.py` carries an induced IDLE next to its induced
wedge, and why the idle case ships with a control — a shell pane next door must
NOT cost a session its own hint, or the fix would be "drop every hint" wearing a
green suite.

### 7. Announce once per streak, not once per cycle

Repairing a fault that will not clear is fine when it is cheap. Saying so every
cycle is not. Clear the streak on evidence the fault is over — `drain()`
forgets a repair the moment bytes arrive — so the next genuine failure is news
again.

### 8. Report the ambiguity rather than a guess

Where tmux offers no per-pane activity clock, panes sharing a window are given
no clock at all and fall down a "no clock, no claim" path. That costs coverage
exactly where the signal could not support a verdict. Two earlier versions
guessed instead, and both guessed wrong.

---

## A constant that can only fire at exact equality is worse than absent

It advertises a guarantee that something else is actually providing. `stemd`
carried a "has this pane spoken since I last tried" test which the idle gate
and the rate limiter already implied: reaching the repair needs
`now - last_try >= grace` and `now - act <= grace`, which together force
`act >= last_try`. Deleted rather than left looking tested.

**The same shape, found again on 2026-08-27 — and left standing on purpose.**
`gate()` and `key_gate()` both test `f.state in ("working", "stalled")`, and
`classify()`, the only thing either of them calls, returns six values of which
`stalled` is not one. A stall is written by `survey()` onto a row dict
(`r["pane"]`) after the freeze probe and never reaches a `Footer`. So the
`stalled` half of both tests cannot fire.

The behaviour is right anyway, and that is the trap: a stalled pane's footer
*still says working* — that is the definition of stalled — so it classifies
`working` and `esc` is allowed through. The line does nothing while looking
like the thing that makes the stalled case safe.

Written down rather than deleted, because the two available repairs are both
larger than the line. Deleting it leaves a real invariant — a stalled pane may
be interrupted — resting on the coincidence that `classify` cannot see a stall.
Making `Footer` able to say `stalled` gives a second producer to a fact
`survey()` already owns. Both change who decides what `stalled` means, which is
not a decision a dead tuple entry gets to force. **A gate that cannot fail
looks identical to a gate that passes**, and here the difference is only
visible from the producer's side.

This is the same judgement as a check that skips itself when its input is
missing — see the coverage guard in `run-tests.sh`, which greps `README.md` for
a suite count and now treats an ABSENT claim as its own error. Any check that
extracts an expected value from prose has two failure modes, the value being
wrong and the value being missing, and the second defaults to success in almost
every naive spelling of it.

---

## The gap between fixed and live

A daemon cannot safely restart itself: dropping the queue and the byte clocks
is a decision with a cost, and the cost belongs to a person. So every fix to
`bin/stemd` sits committed and **inert** until somebody restarts the process,
and on 2026-08-25 that gap is precisely where a set of false alarms went on
living for half an hour after they had been fixed — twice in one evening.

Closing the gap is not the daemon's call. Making it silent is the failure this
project exists to prevent, so `stemd` reports its own staleness instead:
`--status` says when `bin/stemd` has been written since the running process
loaded it, and `health` carries `code_stale`. The install layout is symlinks
into the repo, so a `git pull` alone is enough to put a running daemon out of
date with nothing saying so.

It deliberately makes no judgement about whether the change matters — a comment
edit counts. The claim is "the code on disk is not the code running", and
deciding whether that difference is worth a restart needs the diff, not a
heuristic.
