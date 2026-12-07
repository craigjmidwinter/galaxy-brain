# Cockpit rebuild — inputs from real use

The operator's structured read, 2026-08-17, after the heaviest day of use the system has had.
Captured as requirements for the cockpit/fabric rebuild — not a work queue.

## Keep (the load-bearing decisions)

- **Claude Code primitives as the foundation.** "The thing I liked that we are doing is
  really sticking to Claude code primitives — ie the conversation/session as the
  fundamental mechanisms instead of rolling our own mostly." The rebuild continues this:
  transcripts over pane scraping, sessions over invented processes, briefs/plans as files.
- **The conductor layer.** "I do find the conductor abstract layer to be really useful
  currently despite needing refinement and more features." Centralized judgment,
  verification, arbitration — confirmed again by the fabric discussion (independent agents
  + arbiter beat a mesh).

## Gap 1 — conversation/bus separation

"Conductor chat is shared with the message bus and it can lead to conversation fragments
quickly being lost by me, some of which need to be actioned by me and I just miss them,
or replies to my conversation get lost because another project agent chimes in and
derails."

Requirement: the operator's conversation with the conductor is a **distinct surface** from event
telemetry. Events never render as chat turns; their thread reads continuously. Anything
needing their action lands in the asks/ledger surface, which is the system of record — not
the chat scroll. (Mechanism side already designed: GROUND-UP deletes the doorbell in
favour of a contentless drain nudge.)

## Gap 2 — status visibility and priority management

"The project management piece where I've got at a glance status isn't really present.
It's maybe not the best approach but the underlying problem for it was better status
visibility and priority management which is kinda lacking right now."

Requirement: one view answering, without opening anything: what is each project doing,
what is next, what needs me, in what order. Built as a **read over existing files**
(plans/on_deck, briefs, katra work axis, ledger) — no parallel task store. Priority is
the one dimension with no current home; it needs the smallest honest representation, not
a tracker.

## Gap 3 — surface the other Claude primitives

"The part that I think is still a gap is that we're missing a way to surface and
integrate other Claude primitives like the loop or tasks or teams or sub agents."

Concrete case from the same day: a background fable subagent ran a 20-minute fitter lap
in a worktree and shipped the winning fix — invisible on the floor throughout.

Requirement: background tasks/subagents, loops, and in-session task lists are visible
per-session (badge → expandable detail), read from Claude Code's own on-disk state
(task outputs, worktrees, transcript JSONL). Where a primitive leaves no disk trace, that
absence is recorded as input to the SDK-based-conductor question in GROUND-UP §8.

## Relationship to the fabric

These are the cockpit half of the rebuild. The fabric (README.md here) is the substrate
half. They meet at the bus: the fabric adds job events; the cockpit renders them like
everything else. Neither half blocks the other.
