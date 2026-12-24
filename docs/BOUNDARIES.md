# Layer boundaries

This repository ships three layers: **Galaxy Brain** (jobs, runners, the bus),
**Brainstem** (sessions, the daemon, asks) and **Mind's Eye** (the workspace).
This page says what each layer owns and, more importantly, what each layer must
refuse. It is the map the import-boundary gate checks against.

## How this page is enforced

`tools/boundaries.py` parses every Python file in the three layers and treats
each cross-layer import, and each string that invokes another layer's command,
as an edge. Every edge is forbidden unless [`tools/boundaries.json`](../tools/boundaries.json)
allows it, and every allow or refusal entry there quotes a phrase from this page
word for word. CI runs:

```
python3 tools/boundaries.py check . --map docs/BOUNDARIES.md
```

which fails if a forbidden edge appears, if a quoted phrase is no longer on this
page, or if this page's bytes no longer match the sha256 pinned in
`tools/boundaries.json`. So a change to this page is a change to the gate: edit
it, run the check, confirm every citation still resolves, and update the pinned
hash in the same commit.

## Two event domains on one transport

There are two event domains. On a host that runs both Galaxy Brain and
Brainstem they may share one JSONL file, but sharing a file does not merge
their ownership.

- **Galaxy Brain events** describe its own jobs, runners, hosted sessions and
  federation. Galaxy Brain owns their constructors, their append path, the
  per-machine bus contract, and its read cursors under its own state home
  (`$GB_STATE`).
- **Brainstem events** describe the local interactive sessions: agent
  lifecycle, classification, delivery, the board and asks. Brainstem owns its
  session bus (`events.jsonl` under its state home, `$CC_COCKPIT_STATE`), every
  consumer cursor on it, and the decision to type a contentless nudge into a
  local subscriber.

Galaxy Brain may select the Brainstem event file as its transport on a host
where both run. That is a shared transport, not a shared control plane: Galaxy
Brain never advances a Brainstem cursor, and Brainstem may render or route a
Galaxy Brain record it finds there without taking ownership of the job, runner
or federation state the record describes.

## What each layer owns and refuses

| Layer | Owns | Refuses |
|---|---|---|
| **Galaxy Brain** (jobs, runners, the bus) | Runner inventory and health; job specs, placement, claims, execution, worktrees, cancellation and results; hosted-session records and their read-only output; its event constructors and append implementation; per-machine buses; read-only federation and its own cursor families; harness choice and authentication for a dispatched job. | It never classifies an interactive composer, never decides that a local agent needs a human, and never implements the board or own a Brainstem subscription. It does not inject keystrokes: its network runner surface is read-only, with no remote keystroke route. It never advances a Brainstem cursor, never arranges the workspace, and does not make Mind's Eye a dependency. |
| **Brainstem** (sessions, the daemon, asks) | Local orchestration and attention: the `stemd` daemon and the `stem-*` commands; pane discovery and harness stamps; composer classification and liveness; safe composer typing and dialog gates; lifecycle events; asks and the board; its session bus and every consumer cursor on it; subscription matching and contentless nudges. | It never places or executes jobs, never owns runner claims or federation, and never writes Galaxy Brain's cursor families. It never turns a nudge into event content or moves a subscriber's cursor on its behalf. It does not compose the visual workspace, and it does not teach Galaxy Brain how a harness footer looks. |
| **Mind's Eye** (the workspace) | Presentation and arrangement: the tmux workspace, its slots, pane borrowing and release, navigation, and read-only rendering of session, board and subscription state. It owns its own layout state and the tmux operations scoped to that arrangement; it asks the lower layers for session facts. | It never decides, dispatches, classifies or acknowledges. It never appends to either bus, advances a cursor, types a nudge or places a job, and it never makes a lower layer depend on it. A panel that shows subscriptions renders Brainstem state; it does not create notification semantics. |

## The allowed directions

The dependency direction is one-way at the presentation seam: Mind's Eye may
read Galaxy Brain and Brainstem surfaces, and neither lower layer imports or
shells out to Mind's Eye. The workspace can therefore be removed without
changing what either lower layer does.

At the orchestration seam, Brainstem may consume Galaxy Brain records that
arrive on the shared transport, and it may read Galaxy Brain through its read
command, `fab <resource> --json`. Brainstem writes events through Galaxy
Brain's bus module, which owns its event constructors and append
implementation, so there is one append path and not two. To learn whether it
is running on the conductor machine, Brainstem may ask Galaxy Brain's federation
module, so the two layers never disagree about which machine this is. To
check an eye device's credential, Brainstem may ask Galaxy Brain's device
verifier, which owns the device store; Brainstem reads that store and never
writes it. Neither layer takes over the other's state machine.

The edges the gate currently allows, each with the phrase above it quotes, are
listed in `tools/boundaries.json`. Anything not listed there is forbidden by
default.

## Placement rules for new mechanisms

When a feature needs something on both sides of a seam, place each mechanism
with the layer that owns its state, and never cross a boundary to reuse a
convenient helper.

- **Subscriptions.** Additional consumers of the session bus are Brainstem's:
  a named cursor per consumer beside the existing one, a durable subscription
  record under Brainstem's state home, and one fixed, contentless nudge typed
  through the existing safe delivery gate. The subscriber advances its own
  cursor only after it has handled the records; the daemon never acknowledges
  for it. A topic is a read-side filter over the one append-only log, never a
  second log. Galaxy Brain changes nothing for this, and Mind's Eye may render
  the registry read-only.
- **The board.** The board's data model (its schema, append operations, fold
  and queries) is separable from the session bus. Its operator experience
  depends on three contracts that stay explicit if it is ever extracted: a
  read-only provider for the ask inbox (the ask fold is not copied), an
  injected append for answer events that persists the answer before signalling,
  and stable read imports for Brainstem's own consumers.
- **Projections and dashboards.** Brainstem owns the read model of sessions,
  asks and board state. Galaxy Brain stays the authoritative source for runner,
  job, session and federation facts, read through `fab <resource> --json`.
  Raw job logs and session streams are outside any default projection, because
  either can contain a credential printed by a child process. A web view is
  presentation: it owns no metric, ask, decision or lifecycle state.
- **Session placement and peers.** Galaxy Brain records where a hosted session
  was placed and carries peer buses to a host read-only, with no write into a
  peer's bus. Brainstem records placement for sessions started outside Galaxy
  Brain and folds both. Galaxy Brain may run a Brainstem watcher as an ordinary
  job, but classifying a composer, and interpreting the result, stays
  Brainstem's. Liveness is classified from a rendered capture on the host that
  runs the pane, never from a raw byte stream.
- **Cross-host delivery.** A sender never types into a remote pane. It
  enqueues, and the target host's own Brainstem delivers through its own safe
  gate. Task and lease records are valid only from their home host.

## What the gate cannot see

The gate parses imports and command invocations. It cannot tell a read
subcommand of an allowed command from a write one, and it cannot see a dynamic
import, an HTTP call or a path built at runtime. It is a floor, not a proof of
isolation; the refusals on this page hold whether or not the gate can see a
particular breach.
