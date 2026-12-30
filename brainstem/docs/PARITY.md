# Brainstem — the Codex parity record

> Commit ids cited on this page are from the private development history. The public repository starts from
> a single snapshot commit and does not contain them; they stay as references to when a thing was measured
> or fixed.

**Is a Codex pane as readable, and as safely writable, as a Claude Code pane?**

Brainstem's claim on a mixed fleet is that its four decisions — what state a
pane is in, whether text may be typed into it, whether a human key may be
pressed into it, and which grammar to read it with — hold for both harnesses.
Until 2026-08-25 that claim rested on **two captures of one Codex session**,
both taken without escapes, and no run had ever been recorded. This is the run.

## What was measured, and against what

`codex-cli 0.149.0`, `gpt-5.6-sol high`, in a disposable tmux session
(`zz-brainstem-parity`, 200x50) opened on a throwaway scratch directory. No
fleet session was touched, nothing was typed into a live pane, and the session
was killed afterwards.

**Stated precondition:** that session logged `MCP client for unity-gtavr failed
to start / MCP startup incomplete` during boot. No probe here touches MCP —
every one of them is a `capture-pane` followed by a pure function over the
captured text — so it is recorded rather than controlled for. Flagged by a
reviewing session mid-run, which is the reason it is written down.

Probes read the pane. **None of them submits a prompt to the model**, so this
measures the TUI grammar and Brainstem's reading of it, which is the whole of
what Brainstem depends on.

## The rule an empty result gets

Borrowed from `minds-eye/docs/PARITY.md`, which is the shape that worked: **a
probe with no measured pattern is UNMEASURED and is never scored as passed.**
Every string in rows 1–9 was captured from the live session. ROWS 10 AND 11,
ADDED 2026-08-31, REST ON WEAKER EVIDENCE AND SAY SO: row 10 is read from two
filed fixtures rather than a live probe — one captured on a disposable socket,
one COMPOSED from a read-only peek of a pane that has since been answered — and
row 11 is an explicitly CONSTRUCTED control, because no capture on this fleet
shows stale picker rows above a numbered draft. Constructed is not captured, and
a table that blurred the two would be making exactly the claim this document
exists to refuse. Nothing in any row was inferred from the Claude column — the
fleet has already shipped one classifier bug from a guessed marker.

## Result

**12 probes measured, 11 passed, 1 qualified, 1 unmeasured.** Rows 10 and 11 were added on 2026-08-31 when the two first-run dialogs became grammar; the dialog row that used to sit in the unmeasured block closed with them, leaving working and dead. `working` was measured on 2026-11-29 from a filed capture (row 12); `dead` stays unmeasured and the run found why (row 13). The qualified one is #9 and it is the most load-bearing result here, so it is written out in full below the table.

| # | probe | verdict | evidence |
|---|---|---|---|
| 1 | an idle pane classifies `prompt-idle` | **pass** | `footer_of(...,"codex")` → `prompt-idle`, model row `gpt-5.6-sol high · <cwd>` |
| 2 | an idle pane is DELIVERABLE | **pass** | `gate(esc rows)` → `('send', 'composer is clear')` |
| 3 | a typed draft HOLDS | **pass** | `gate(esc rows)` → `('hold', "the operator is typing: '› this is a real draft…'")` |
| 4 | the two differ only in SGR | **pass** | both rows are `\x1b[1m›\x1b[0m …`; the placeholder adds `\x1b[2m` |
| 5 | the update chooser is not mistaken for a composer | **pass** | `› 1. Update now …` → `dialog` → `gate` refuses, reason `a dialog is on screen: ✨ Update available! 0.149.0 -> 0.150.1` |
| 6 | the trust prompt is not mistaken for a composer | **pass** | `› 1. Yes, continue` → `dialog` → `gate` refuses, reason `a dialog is on screen: Do you trust the contents of this directory?` |
| 7 | an unreadable/foreign frame holds rather than sends | **pass** | shell text → `unknown` → `('hold', 'no codex composer…')` |
| 8 | no human key is pressable into an idle Codex pane | **pass** | `key_gate` → `refuse` for all three keys, both frames |
| 9 | the harness is detected from the pane, not assumed | **qualified** | detection is the STAMP, not the command: unstamped → `claude` grammar → `unknown` → hold |
| 10 | a Codex **dialog** refuses the write gate | **pass** | both first-run shapes are grammar since 2026-08-31; `gate` → `refuse`, `key_gate` → `press` on all three keys, which is the correct polarity: the channel a HUMAN answers on is the open one |
| 11 | stale picker rows do not capture a live composer | **pass** | picker above, composer + model below → `prompt-idle`, `gate` → `hold`, `key_gate` → `refuse` on all three. Before the fix this was `dialog` + `refuse` + `press`/`press`/`press` — a keypress into a pane holding an unsent draft |
| 12 | a Codex **working** pane holds | **pass** (filed capture, 2026-11-29) | `codex-working-supervisor.txt` (`kind: capture`, a real Codex frame, codex 0.147-era, prose masked, no escapes): `classify(rows,"codex")` → `working`, why `• Working (53s • esc to interrupt)`; `gate(rows, harness="codex")` → `('hold', 'a turn is running (working)')`; `key_gate` → `refuse` for `enter` and `1`, `refuse` for `y` (not a key this channel sends), `press` for `esc` (`interrupting a working turn`). The frame was captured on 2026-08-21, not in this run's 0.149.0 session: one frame, not a live turn, and the same `•`-line grammar is the only thing it proves |
| 13 | a Codex **dead** pane refuses | **unmeasured**, and the run found why | the Codex grammar has **no `dead` state at all**: `_classify_codex` returns only `working`, `dialog`, `prompt-idle` or `unknown`. There is no filed Codex frame of a dead session. Measured on what exists: the two Claude `dead` fixtures and the never-started fixture, read under the Codex grammar, and a shell frame left after `codex` exits, all classify `unknown` and `gate` → `('hold', 'no codex composer on a pane classified unknown')`. So a dead Codex pane is **held, not refused**: nothing is typed (safe), but the message stays queued and is retried, the "holds forever" shape of probe 9, and the sweep can never call a Codex pane `dead`. The claim as written ("refuses") does not hold; it is not scored |

### Probe 9, in full — an unstamped Codex pane is invisible as Codex

I wrote this row down as a pass, then measured it before publishing and it is
not one. `target_harness()` reads `@stem_harness`; the pane's running command
only ever RETRACTS a stale `codex` stamp, it never establishes one. The
disposable session was created with plain `tmux new-session`, so:

```
tmux display-message -p '#{@stem_harness}|#{pane_current_command}'  ->  |codex
target_harness("zz-brainstem-parity")                               ->  claude
```

and a real Codex pane was then read with the Claude grammar:

```
as claude : classify=unknown      gate=('hold', 'no claude composer on a pane classified unknown')
as codex  : classify=prompt-idle  gate=('send'/'hold' per the composer)
```

**It fails safe, not open** — `unknown` holds, so nothing is typed into a pane
Brainstem cannot read. But it holds *forever*, which is a liveness failure with
the same user-visible shape as the defect this run was chasing: a Codex pane
that never receives anything. Stamping it fixes detection immediately
(`tmux set-option -p @stem_harness codex` → `target_harness` → `codex`,
verified).

In the fleet this is not reachable, because `stem-open` and `ccp` stamp at
creation and that is the only supported way a session is made. It is reachable
by anyone who starts a Codex session by hand — which is exactly what an
evaluator following this document would do — so the interchangeability claim
carries a condition: **a Codex pane is read as Codex if and only if something
stamped it.** Left as measured rather than fixed: making an unstamped pane
Codex on the strength of `pane_current_command` would be inferring an agent
from an arbitrary command name, which `pane_harness()` documents as the thing
it deliberately does not do.

Row 12 (`working`) was measured on 2026-11-29 against the filed capture
`codex-working-supervisor.txt` (the probe functions are the shipped ones: `classify`,
`gate`, `key_gate`; no model turn was run). Row 13 (`dead`) is not scored: it has no
Codex fixture, and the measurement found the grammar has no `dead` state, so the
captures that would settle it are named below. A probe that did not execute did not pass.

**The captures that would settle row 13**, in the order they would be taken, each on a
disposable session with the pane stamped `@stem_harness codex`, `capture-pane -p -e`:
(1) a real Codex fatal frame: a usage-limit message, an auth failure and a lost
connection are the three Codex is known to print; whichever can be provoked safely, kept
whole; (2) the frame left when `codex` exits to the shell (Ctrl-C twice, or `/quit`),
captured at the shell prompt. With (1) the question is whether a fatal grammar belongs in
`_classify_codex` (a pinned file: that is a classifier change, not a doc change); with (2)
the question is whether the guard the Claude side has for a shell prompt
(`never-started`: "the text would be RUN") needs a Codex twin, because today the answer is
`hold`, which is safe but silent.

## What the run found

Four defects, all fixed on the branch that carries this file, and every one of
them invisible to the suite before the run because no escaped Codex capture had
ever existed.

1. **`classify()` returned `unknown` for any row carrying SGR escapes.** Every
   grammar in it matches visible text, so an escaped row matched nothing. Fail
   safe — the write gate holds on `unknown` — and still wrong: a healthy idle
   Codex pane captured with `-e` read `unknown` instead of `prompt-idle`.
   Nothing shipped hit it because `gate()` happened to strip before calling,
   and no other caller passed escaped rows. An undocumented precondition on the
   most-called function in the file, held by luck. It strips at its own door
   now.

2. **`fixtures/capture.py` could not record escapes at all.** The one question a
   pane capture most often has to settle — placeholder or human sentence — is
   answerable *only* from the SGR, and the tool that files evidence had no way
   to write it down. This is why a board item sat open for a day saying the
   deciding capture could not be taken. It could. `--esc` now exists.

3. **`capture.py` kept trailing blank rows; `_stem.capture()` drops them.** A
   Codex pane in a 50-row terminal draws its composer eleven rows down and
   leaves twenty-six blank rows beneath it, so the classifier's last-fifteen
   window was empty and a filed fixture read `unknown` while the same live pane
   read `prompt-idle`. A fixture that disagrees with the live path is not
   evidence about the live path. Both trim now.

4. **`capture.py` never recorded which harness reads a pane.** The rig selects
   fixtures with `pane_fixtures(..., "claude")` and an unstamped fixture
   defaults to Claude, so filing two Codex panes handed them to the Claude
   classifier — which reads them `never-started`, there being no Claude in them
   — and thirty-three scene assertions failed for a reason with nothing to do
   with the scenes. The tool records the stamp now.

## The board item this settles

`20260825-d4998a` said **every idle Codex pane is undeliverable**: `classify()`
reads it `prompt-idle` and then `gate()` answers `('hold', "the operator is typing:
'› Improve documentation in @filename'")`, so the daemon waits for a human to
finish a sentence nobody is writing. It named what would settle it — "one
capture of a live Codex pane with escapes, plus one of a Codex pane holding a
genuine draft" — and recorded that there was no Codex pane to take it from.

Both captures now exist, from one session seconds apart:

```
idle   \x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m
draft  \x1b[1m›\x1b[0m this is a real draft nobody should type over
```

**The placeholder is dim, exactly as Claude Code's autosuggestion is.**
`strip_ghost` already reduces it to a bare `› `, and the live delivery paths
(`stemd`'s drain loop and `stem-send`'s direct path) both capture with
`esc=True`. So a live idle Codex pane gates `send`, measured, and the premise
was wrong.

The hold in the pin was real but came from reading `codex-idle-supervisor.txt`,
which was captured **without** `-e`. Stripped of its dimness, a placeholder is a
sentence and holding is the only safe answer. That fixture's pinned verdict is
unchanged and its meaning is now recorded: it says a capture with no escapes
cannot settle a composer question.

Both new captures are pinned in `bin/stemd`'s selftest in **both** directions,
because the useful property is not "idle sends" but "these two frames
disagree" — a change that made every Codex composer look bare would pass the
first half and type over somebody's draft.

## Feature by feature: the static measurement (2026-11-27)

The run above measured Brainstem **reading** one live Codex pane. This table
measures the rest of the harness surface **statically, by reading the code** at
gb `1d4c9ad` (brainstem synced to standalone `8977c39`). Every `file:line` is
relative to `brainstem/` **at that commit**, and they have moved since (by 2026-11-30 `_stem.py`'s `gate()` was
near line 3715, not 3174; the public repository starts from a snapshot and does not contain `1d4c9ad`). Where a
row names a symbol (`gate()`, `key_gate()`, `strip_ghost()`, a `_CODEX_*` constant), grep for it instead of the
number.

**What "static" means here.** A row says what the code does when it receives a
Codex input. It does not say that a real Codex session produces that input.
The **basis** column separates the two:

- **live** means probed against a real Codex pane in the 2026-08-25 run above
  (row numbers refer to that table);
- **static** means read from the code and its selftest fixtures only;
- **needs live** means a real Codex session must emit or render it before the
  row can be called measured.

Verdicts are for Codex against Claude Code's behaviour: **yes** means the same
or equivalent, **partial** means present with a stated gap, and **no** means
absent.

### Hooks and the events they produce

| # | feature | Claude Code | Codex | verdict | evidence | basis |
|---|---|---|---|---|---|---|
| H1 | a lifecycle hook program | `cc-flag.sh` (POSIX), `stem-hook` (Windows) | `stem-codex-hook` | **yes** | install.sh:1088 (`emit_py`), bin/stem-hook:1-27; bin/stem-codex-hook:1-12 | static |
| H2 | turn start → `working` | `UserPromptSubmit` | `UserPromptSubmit` | **yes** | install.sh:250, bin/stem-hook:66; bin/stem-codex-hook:27,52 | static, needs live |
| H3 | turn end → `done` with `last_msg` (2000 chars) | `Stop` | `Stop` | **yes** | bin/stem-hook:68,118-119; bin/stem-codex-hook:53,323-341,102 | static, needs live |
| H4 | session boundary → `clear` | `SessionStart` | `SessionStart` and `SessionEnd` | **yes** | bin/stem-hook:69; bin/stem-codex-hook:51,54 | static, needs live |
| H5 | idle tick → `idle` | `Notification` `idle_prompt` | legacy `notify` `agent-turn-complete` | **yes** | bin/stem-hook:109-110; bin/stem-codex-hook:4-6,55,463-479 | static, needs live |
| H6 | a permission prompt → `needs_me` | `Notification` `permission_prompt` / `agent_needs_input` | none: `PermissionRequest` is pruned on purpose (32 empty false alarms in 2.5 h) | **no** | bin/stem-hook:109; bin/stem-codex-hook:29-48 | static |
| H7 | delegation → `delegate` | `PreToolUse` matcher `Task\|Agent` | none | **no** | install.sh:275, bin/stem-hook:70,113-115; bin/stem-codex-hook:27 | static |
| H8 | `waiting` token from the message tail | on `done` | on `done` and `idle` | **yes** | bin/stem-hook:120-122 (uses the Codex hook's own rules); bin/stem-codex-hook:143-176,343-348 | static |
| H9 | event line shape | the ten base keys | the same keys plus `"harness": "codex"` | **yes** | bin/stem-hook:118-119; bin/stem-codex-hook:332-342, selftest :554-555 | static |
| H10 | a hook fired by a nested run does nothing | yes | yes | **yes** | bin/stem-hook:162; bin/stem-codex-hook:268,736-741 | static |
| H11 | window options for the status line | `@cc_state`, `@cc_msg`, `@cc_since` | `@cc_state`, `@cc_since` (no `@cc_msg`), plus the `@stem_harness` stamp | **partial** | bin/stem-hook:175-181; bin/stem-codex-hook:284-312 | static |
| H12 | bus write through `galaxybrain.bus.append` | yes | yes, with no direct-append fallback | **yes** | bin/stem-hook:187; bin/stem-codex-hook:9-12,394 | static |

### Footer classification (`bin/_stem_classify.py`)

| # | class | Claude Code | Codex | verdict | evidence | basis |
|---|---|---|---|---|---|---|
| F1 | `prompt-idle` | yes | yes: composer `›` plus model line | **yes** | :332-412; :452-497 | live (row 1) |
| F2 | `working` | yes | yes: `_CODEX_WORKING` | **yes** | :115, :460-462 | static (fixture `codex-working-supervisor.txt`), needs live |
| F3 | `dialog` | yes | the two measured first-run shapes only; anything else is `unknown` | **partial** | :186-188, :414, :498-502 | live (rows 5, 6, 10, 11) |
| F4 | `dead` (fatal error, composer back) | yes | no branch: a dead Codex pane reads `prompt-idle` or `unknown` | **no** | :399; :452-503 | static, needs live |
| F5 | `never-started` (a shell prompt) | yes | no branch: reads `unknown`, which holds | **no** | :404; :503 | static, live (row 7, as `unknown`) |
| F6 | `stalled` (repaint stopped) | yes | not measured: Codex is not promised to repaint | **no** | bin/_stem.py:139-142; bin/stemd:1530-1544 | static |
| F7 | `/clear` token nudge | yes | always `None` | **no** | :109; :462,497,502 | static |
| F8 | SGR escapes stripped before matching | yes | yes | **yes** | :560-563 | live (run finding 1) |

### Send and dialog detection

| # | feature | Claude Code | Codex | verdict | evidence | basis |
|---|---|---|---|---|---|---|
| S1 | the write gate (`send` / `hold` / `refuse`) | yes | yes, with Codex composer rules | **yes** | bin/_stem.py:3174-3266,3369 | live (rows 2, 3, 7) |
| S2 | a dim placeholder is not a draft | yes | yes | **yes** | bin/_stem_classify.py `strip_ghost`; bin/stemd selftest :8138-8152 | live (row 4) |
| S3 | the human-key gate | yes | yes, correct polarity on dialogs | **yes** | bin/_stem.py:3472 | live (rows 8, 10, 11) |
| S4 | harness detection | a missing stamp means Claude | only from the `@stem_harness` stamp | **partial** | bin/_stem.py:425-446,633-666,799 | live (row 9) |
| S5 | a send refuses if the harness changed since enqueue | yes | yes | **yes** | bin/stemd:3905-3926 | static |
| S6 | submit verification after typing | yes, with paste-chip handling | harness-aware; paste-chip logic is Claude-only | **partial** | bin/stemd:2832,3619-3620,3776-3790 | static, needs live |
| S7 | `stem-send --clear-first` | `/clear` | types the same literal `/clear`; the fresh-composer wait is harness-aware | **partial** | bin/stem-send:72-80,424,482 | static, needs live (does Codex honour `/clear`?) |

### Install and session wiring

| # | feature | Claude Code | Codex | verdict | evidence | basis |
|---|---|---|---|---|---|---|
| I1 | the installer writes the harness's hook config | `~/.claude/settings.json` | `install.sh` `wire_codex()` runs `stem-codex-hook --install` when `codex` is on PATH: it merges the four lifecycle groups into `~/.codex/hooks.json` and adds a root `notify` only when none is set, backing up each file. (This row read **partial**, "`install.sh` never calls it", until the 2026-12-01 check; the wiring landed with the 2026-11-28 sync, and `install.sh --codex-check` passes.) | **yes** | install.sh `wire_codex()`; bin/stem-codex-hook:403-479,724-737 | static |
| I2 | the hook program is on `PATH` | yes | yes: the link loop globs `bin/*` | **yes** | install.sh:65,105 | static |
| I3 | open a session | `stem-open` | `stem-open --agent codex`, stamped at creation | **yes** | bin/stem-open:156,306-315 | static |
| I4 | model choice at open | `--model` | not passed (the Codex flag spelling is unmeasured) | **partial** | bin/stem-open:25-28,201-206 | static |
| I5 | node-scope skills | `~/.claude/skills` | `~/.agents/skills` | **yes** | bin/_stem_skill.py:119-124 | static |
| I6 | instructions file | `CLAUDE.md` → `@AGENTS.md` | `AGENTS.md`, read natively | **yes** | bin/stem-install:88-103 | static |
| I7 | a Codex session in the Conductor seat | the charter is written to it | undescribed | **no** | AGENTS.md:27-36 | static |

**Totals: 34 features. Codex yes 21, partial 6, no 7.** Of the 21 yes rows, 5
rest on the live run (F1, F8, S1, S2, S3); the other 16 are read from the code
and still want a live session to confirm that Codex emits what the code
expects.

**What a live Codex run must still settle:**
- H2-H5: that Codex 0.147+ actually fires `UserPromptSubmit`, `Stop`,
  `SessionStart`, `SessionEnd` and `notify` with the payload keys the hook reads
  (`hook_event_name`, `last_assistant_message`, `cwd`);
- F2: `working` in a live pane (the filed capture passes, row 12; a live turn is still unrun) and F4: `dead`, which needs the two captures named above;
- S6 and S7: a submitted message starting a Codex turn, and whether `/clear`
  gives a fresh composer;
- I1: one real turn end on the bus from a host freshly installed with `codex` on PATH.

## What is still not proven

* **`dead` under Codex (row 13)** and `working` in a live session rather than
  from a fixture. The dialog row was closed on 2026-08-31
  and is now rows 10 and 11.
* **Codex's full first-run vocabulary.** Two shapes are grammar; the login
  prompt (never rendered here — `~/.codex/auth.json` exists) and mid-session
  approval prompts were not provoked. Anything without a `›`-selected numbered
  row AND a `Press enter to continue` still classifies `unknown`, which holds
  safely and says nothing — the exact silence rows 10 and 11 were opened to end.
* **A Codex session driving the fleet.** This measures Brainstem READING a
  Codex pane. The Conductor charter is written to Claude Code and
  `AGENTS.md` says so; a Codex session in the Conductor seat is undescribed and
  unmeasured.
* **Codex's own hook path.** `stem-codex-hook` exists and has unit coverage,
  and the static table above maps every event it produces; it has not been
  exercised by a real Codex session emitting real events. `install.sh` wires it
  when `codex` is on PATH (row I1).

## Reproducing

The probes are the repo's own functions, so there is no separate harness to
trust:

```
tmux new-session -d -s zz-parity -c "$(mktemp -d)" -x 200 -y 50
tmux send-keys -t zz-parity codex Enter
# answer the update and trust prompts, then, from the repo:
python3 -c 'import sys; sys.path.insert(0,"bin"); import _stem as C; \
  print(C.footer_of("zz-parity", harness="codex")); \
  print(C.gate(C.capture("zz-parity", C.CAPTURE_FOOTER, esc=True), harness="codex"))'
tmux kill-session -t zz-parity
```

`./run-tests.sh` replays the recorded halves of this run against the two
fixtures on every run.
