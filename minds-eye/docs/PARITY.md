# Mind's Eye — the acceptance bar

The operator: *"what needs to be proven is that I am able to hop into a Claude code or codex session via
fab and have the same level of functionality that I do currently."*

Run: `HARNESS=claude sh tests/parity_check.sh` against a real agent session and an eye workspace
pointed at it. `HARNESS` selects the vocabulary profile and defaults to `claude`.

## Method, and why it is shaped this way

Every probe runs TWICE against the same live session: once driving it directly (the baseline —
what the operator has today) and once through the workspace. **A probe counts as a failure only
when the two DISAGREE** (CONTRACT §5.2).

That distinction is not pedantry. Three of the first probes written "failed" through the
workspace and failed IDENTICALLY on a direct attach — they were bad probes, not lost
functionality, and reporting them would have been a false alarm. Two more "failed" because the
panel was 19 columns wide: the paste indicator and the ctrl+r overlay had nowhere to draw. What
was lost was space, not function.

**Never run it against a conversation someone is using.** The probes type into the prompt and
interrupt generations.

## Which harness this has been proven for

**Both, as of 2026-08-24** — Claude Code from the original pass, and Codex from the run recorded
below. The Codex profile was measured, not inferred: see "The Codex run" for what was captured
and what is still not proven.

The probes split in two, and only one half was ever harness-neutral:

* **Agnostic** — typing arrives, arrows do not corrupt the line, ctrl+u kills the line, colour
  survives, resize propagates and reflows, the inner prefix passes through, detach leaves both
  the session and the layout intact, no prefix collision, hop keys stay out of the root table.
  These measure tmux. They hold for any harness.
* **Vocabulary** — mode cycling, the slash menu, the ctrl+r history filter, the interrupt notice,
  the paste marker, the image marker. Each of these greps for a string that **Claude Code**
  prints. Pointed at Codex they would report BROKEN for a harness that never had the string,
  which is the same false alarm §5.2 exists to prevent.

So the vocabulary lives in a per-harness profile at the top of `parity_check.sh`. The Codex
profile was filled by measurement on 2026-08-24 against a disposable `codex-cli 0.149.0`
session, capturing the pane after each keystroke. Nothing was inferred from the Claude column —
Codex's working marker collides with Claude's `esc to interrupt` while every other state
differs, and the fleet has already shipped one classifier bug from a guessed marker.

| | Claude Code | Codex 0.149.0 |
|---|---|---|
| mode line | `manual mode` / `accept edits` / `plan mode` / `auto mode` / `bypass permissions` | `Plan mode (shift+tab to cycle)`, and **nothing at all** in the default mode |
| slash menu | `/command` at the left margin | same shape, verified |
| ctrl+r | `Filter history` / `to nav` | `reverse-i-search:` |
| interrupt | `Interrupted` | `■ Conversation interrupted - tell the model what to do differently.` |
| multi-line paste | collapsed to `[Pasted text #N +…]` | **rendered literally into the composer** — no marker to grep |
| image paste | `[Image #N]` | `[Image #N]`, identical; a failed clipboard read says `Failed to paste image: no image on clipboard` |
| working marker | `esc to interrupt` | `• Working (5s • esc to interrupt)` — the collision, confirmed live |

The paste row is a behavioural difference rather than a missing string, so the assertion changes
shape for Codex: one paste is proven by the last pasted line sitting in the composer, because
three submissions would have sent the first line and left the prompt showing something else.

## The Codex run — 2026-08-24

`HARNESS=codex INNER=zz-parity-codex OUTER=zz-ws-codex sh tests/parity_check.sh`, against a
disposable Codex session borrowed into a throwaway workspace (`FABRIC_STATE` pointed at a scratch
layout so no live workspace was touched).

**14 parity checks passed, 0 unmeasured, and 3 probes reported BROKEN that are NOT parity
failures under §5.2.** Each of the three was then run by hand against the pane directly:

| probe | nested | direct | §5.2 verdict |
|---|---|---|---|
| shift+tab cycles modes | no change | **no change** | SAME — fails identically direct |
| inner prefix passes through | no copy mode | **no copy mode** | SAME — fails identically direct |
| slash-command menu renders | failed once, passed once | works (8 matches) | **flaky nested**, not established either way |

So: **no confirmed Codex parity failure, and one intermittent probe that needs a repeat run
before anything is claimed about it.**

### Re-run 2026-08-25, with the script doing its own baselining

`14 parity checks passed, 0 broken, 8 same-as-direct, 1 unmeasured` — and every verdict was
reached by the script rather than by a human running baselines afterwards. `shift+tab` and the
inner prefix were graded `SAME` automatically, matching the hand-run findings in the table above;
the slash-command menu was refused as order-sensitive rather than being called broken or passed.
**Zero BROKEN.**

## The harness's own defects, found by running it

Five, found by running it or by auditing it; dates on each:

1. **The resize probe corrupted every probe after it.** It saved `#{pane_width}` of the workspace
   and restored it with `resize-window -x`. A workspace is always split, so the pane is narrower
   than the window and the "restore" shrank the terminal: measured, a 200-column workspace came
   back as **five columns**, and everything downstream failed for want of room to draw. This
   document already recorded two probes "failing at 19 columns" and treated it as a quirk of
   panel size — this was the cause. Now saves and restores the window size, and asserts it.
2. **`cap()` read the wrong pane.** It captured `-t $INNER`, which resolves to whatever window is
   ACTIVE in that session — and the moment eye borrows the agent pane, that is the leftover
   window. Every probe would have been reading a shell. The agent pane is now resolved once, by
   id, from its own `@perch-home-session` provenance stamp (§2.4).
3. **The paste probe pasted into the navigator.** It targeted `list-panes -t $OUTER | head -1`,
   which is pane 0 of the workspace, then looked for the marker in the agent's pane. Now pastes
   into the resolved agent pane.
4. ~~**The probes do not implement §5.2.**~~ **Fixed 2026-08-25.** `both()` now runs each
   keystroke probe twice itself — once through the workspace, once against the agent pane — and
   grades the PAIR: agree-and-worked is `PARITY`, agree-and-failed is `SAME` (the nest lost
   nothing, and the probe or the environment is what needs fixing), and only a genuine
   disagreement is `BROKEN`. Two more defects came out of building it:
   - **`clear_prompt` did not clear.** It fired ctrl+e/ctrl+u and hoped. Under Codex a `/` left
     over from a dismissed menu survives ctrl+u, so the next probe typed `//`, the menu pattern
     missed, and whichever of the two runs went second "failed". It now Escapes, kills the line,
     and *checks* against a per-harness idle pattern, giving up after six attempts and reporting
     the probe unmeasured rather than grading it on a dirty composer. An uncleared composer does
     not produce a wrong answer — it produces a confident wrong answer.
   - **Some probes are order-sensitive.** A TUI that has just shown its slash menu may decline to
     redraw it within a few seconds. Measured: reversing the run order reversed the verdict
     exactly. So on a disagreement the pair is re-run the other way round, and it is `BROKEN`
     only if the disagreement survives both orders. A verdict that follows run order is reported
     as unmeasured, because it is not a measurement.
5. **The harness knew about only one era of the pane namespace.** Fixed 2026-08-25. `inner_pane`
   resolved the agent pane from `@perch-home-session` alone — the fix for defect 2 above, written
   before the `@perch` → `@mindseye` migration existed and never revisited when it began. It is
   correct *today* only because migration step 1 writes both names. At step 2, when the legacy
   write stops, this harness would have found no borrowed pane, fallen back to the session's
   leftover window, and gone straight back to **defect 2 — capturing a shell and comparing it
   against itself — while reporting PARITY.** It fails in the flattering direction at the exact
   moment somebody is relying on it to tell them whether the migration broke anything.

   It now reads `@mindseye-home-session` first with `@perch-home-session` as the fallback,
   `|`-separated with `awk -F '|'` so an unset option cannot shift fields.

   **This is a PRECONDITION of migration step 2, not a nice-to-have.** A verification tool that
   understands one era cannot verify a migration between two. Before the legacy write is dropped
   anywhere, sweep the tree for a legacy name read without its current-name partner — most
   urgently in anything whose job is to check.

## What is proven (Claude Code)

Keystrokes and modifiers (shift+tab mode cycling, arrows, ctrl+u line-kill), the slash-command
menu, ctrl+r history, Esc interrupting a live generation, permission dialogs rendering AND
answering, colour and spinners, resize propagating and reflowing, multi-line bracketed paste
arriving as one paste, image paste from the clipboard, the session's own tmux still reachable,
detach leaving both session and layout intact, no prefix collision, and the hop keys staying out
of the server-global root table.

## What is NOT a gap, but is worth knowing

* **No tmux scrollback for an agent session.** Claude Code runs on the alternate screen, so tmux
  has nothing to scroll. Identical on a direct attach; use the agent's own scrolling and ctrl+r.
* **`allow-passthrough` off** blocks terminal-native image PROTOCOLS (iTerm inline, kitty
  graphics) from crossing tmux. Also true without eye, and unrelated to image PASTE, which
  reads the system clipboard and is verified working.

## What is not yet proven

**Remote Codex, and the flaky slash probe.** The Codex run above was local. The slash-command
menu passed nested once and failed nested once, and needs a repeat before it is called either
way.

**Remote attach.** The `ssh -t` path is unit-tested for command shape but has never been run
against a node that actually hosts an agent session, because none does yet.

## Corrected 2026-08-24

`ctrl+u (line kill)` asserted nothing. It typed the keystroke and printed `PARITY`
unconditionally, so it was a guaranteed pass inside an acceptance suite. It now types a probe
string, kills it, and requires it to be gone.
