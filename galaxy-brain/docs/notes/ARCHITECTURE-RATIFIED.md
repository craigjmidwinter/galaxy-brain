# The ratified architecture — plan of record

**Ratified by the operator 2026-08-17.** This supersedes the §5-only recommendation in
`PROPOSALS-PROJECT-CONDUCTORS.md`: **the PM tier is IN**, by their explicit ruling — the recorded
reversal that document anticipated. Where anything here conflicts with an earlier proposal, this
governs.

## The operator's summary, verbatim in substance

> The **fabric** is the canvas: multiple agent sessions on multiple nodes, with declared
> requirements. The **cockpit** is our development-workflow implementation on top of it.

Two layers, and the distinction is load-bearing: the fabric knows nothing about "projects" or
"managers" — it runs sessions and jobs where their requirements are satisfied. The cockpit is one
*application* of the fabric, and everything below the horizontal rule is cockpit, not fabric.

## Canonical vocabulary (now the only names used)

| role | was called | what it is |
|---|---|---|
| **Director** | the conductor / primary conductor | the one top-level agent. Interprets the operator, delegates to managers, owns cross-project arbitration |
| **Manager** | project conductor / PM | one per project. Owns that project's roadmap, dispatches subagents and teams, submits jobs |
| **Router** | the bus-conversation router | a **Haiku** session that runs the bus conversation: annotate, batch, tag urgency |

**Engagement paths.** The operator talks **either directly to a manager** (drilling into a project) **or
through the director**, who interprets and delegates. Both are first-class; the UX must serve
both (see the UX proposals).

## What the reversal changes, and what it does not

**Changed:** there is now a real per-project agent tier (the managers). The plan of record's
*"standing agent-to-agent channels (the mesh): rejected until a problem demands them"* is
**reversed here by the operator's explicit ruling** — director↔manager is a standing channel, and it is
in.

**Carried forward unchanged from the converged designs — these were ruled and stay ruled:**

1. **Deterministic filter before the router.** ~80.9% of bus volume is three literal state
   values; a whitelist takes the director's read from 313/day to ~17/day with no model. The
   router (Haiku) earns its place only on the residual (`PROPOSALS-CONDUCTOR.md` §2.1).
2. **The router annotates and batches; it never finalizes or closes an ask.** Anything
   ask-shaped is `uncertain` by construction and escalates; it feeds the existing ask auditor,
   never replaces it (`PROPOSALS-CONDUCTOR.md` §2.3).
3. **Asks travel by id, never prose.** A manager cannot paraphrase an ask; the router cannot mint
   or dismiss one. Both layers may lose *conversation*; neither can lose an *ask*
   (`PROPOSALS-PROJECT-CONDUCTORS.md` §4, `PROPOSALS-CONDUCTOR.md` §4).
4. **Manager job-submission is deterministic-admission envelopes — the narrow OQ4 answer.** A
   manager authors a typed proposal; code admits it against a per-project capability and budget
   envelope, no model rubber-stamping. Outside the envelope, it becomes an ask for the operator
   (`PROPOSALS-PROJECT-CONDUCTORS.md` §5.1).
5. **Cross-project arbitration stays with the director.** It is irreducibly global; a manager
   ranks its own work and no more (`PROPOSALS-PROJECT-CONDUCTORS.md` §5.2).

**One consequence to state plainly, since the reversal reopens it:** the refutation in
`PROPOSALS-PROJECT-CONDUCTORS.md` §4 was strong and is not deleted. The operator has ruled the tier in
over it, which is their call — but §4's warnings (a hierarchy gives fragments more chats to
disappear in; volume is not management load; the split adds producers) become the **risks the
manager tier must be built against**, not arguments retired. Carried-forward point 3 (asks bypass
every layer) is the specific mitigation for §4's strongest objection.

## The recorded reversal, precisely

**Two different meshes, do not conflate them.** The *agent* mesh — standing agent-to-agent channels between sessions — is what the PM-tier ruling reversed (the director↔manager channel is now in). A *network* mesh — an always-on overlay like a tailnet — is a separate thing, and it is what transport requirements **R-a** (no standing VPN membership on the laptop) and **R-b** (no proprietary transport components) guard against (`docs/CONTRACT.md` §16.1). Ruling the agent mesh in does **not** loosen R-a/R-b; the SSH carrier keeps the network non-mesh regardless of how the agents are arranged.

`docs/PLAN-OF-RECORD.md` "Rejected / deferred" says the mesh is *"rejected until a problem demands
them."* The operator has now named the problem (the director juggling cross-project prioritisation while
interpreting every message) and ruled: **PM tier IN, 2026-08-17.** That line in the plan of
record is superseded for the director↔manager channel specifically; standing agent-to-agent
channels between arbitrary sessions remain rejected.

## New UX requirements (design only — see the UX proposal)

Two **complementary** deliverables, not rivals:

1. A **web UI control plane** — see and interact with the fabric: what is running, on which node,
   in what state.
2. A **k9s-shaped CLI** — resource views, drill-in, logs; hop into any session on the fabric
   regardless of host; split the director session against a project's manager, with switchable
   views for a running server's logs or a shell in the project directory.

Both must reconcile with two things on record: cc-cockpit's existing conductor-as-home tmux
probe, and the operator's stated dislike of the nested-tmux smell and their preference for leaving the
terminal. Designed in `PROPOSALS-UX.md`.
