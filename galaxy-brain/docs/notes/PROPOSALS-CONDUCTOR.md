# Proposals — the conductor layer: PM tier, bus router, model tiers

> **VOCABULARY UPDATED 2026-08-17** (`ARCHITECTURE-RATIFIED.md`): the *conductor* is the
> **director**, a *PM* is a **manager**, the *router* is a **Haiku** session. The PM tier is
> ruled IN. The filter-before-router and never-close-an-ask rules here are carried forward
> unchanged.

> **RULED 2026-08-17 — conductor-ruled per the operator's stated preferences**, under his explicit
> delegation (*"I can't reasonably review all of what you've generated… need high level
> questions/concerns brought to me"*). **Accepted**: deterministic filter first, durable ask inbox, cheap-model router only on the residual; escalation bias toward escalate. No mesh reversal is needed — the converged design has no PM tier. A recorded, reversible default: say the word and it
> is reversed. See `ROADMAP.md`.

Design only. Nothing built, nothing installed, no other project's repo touched. Written
2026-08-17 from the operator's spitballing, in the shape of `PROPOSALS-OQ1-3.md`: options, the
simplest honest form, and what each costs.

The operator's motivation, which is the right diagnosis: **the singular conductor juggles
cross-project prioritisation while also interpreting every message.** Those are two jobs with
different cadences, different failure modes, and wildly different costs per token.

---

## 0. Measured ground truth (the live cockpit bus, read-only, 2026-08-17)

The proposals below are priced against readings, not impressions. `~/.cockpit/events.jsonl`,
3,674 events over 11.8 days:

| Reading | Value | Why it matters |
|---|---|---|
| Event rate | **313/day** | the volume the conductor currently reads |
| Conductor wakeups (drain delivered) | **11.9/day** | the thing we are trying to make cheaper |
| `working` + `done` + `idle` | **80.9%** | pure lifecycle churn — a state machine ticking |
| `needs_me` | **24 events total = ~2/day** | the actual signal, 0.65% of the bus |
| `sent` + `queued` | 503 (71% of the non-churn residual) | **the conductor reading echoes of its own outbound sends** |
| Conductor's own events | **66% of the whole bus**, 83% of it its own churn | the conductor mostly watches itself |
| Distinct sessions | 34 | the breadth a PM tier would collapse |

**The number that reframes proposal (2):** signal-to-noise is roughly **1:150**. But the noise is
not subtle — 80.9% of it is three literal state values. A `grep -v` classifies it. Add the
conductor's own `sent`/`queued` echoes and a deterministic filter takes 313/day down to **~17/day
without any model at all.**

That is the single most useful fact in this document, and it is why the router proposal below
comes out narrower than proposed rather than bigger.

---

## 1. The PM tier — one manager per project

**The idea.** Each project gets a "project manager" conductor; the overall conductor converses
with PMs rather than interpreting every project's raw events.

**First, a consistency check that must not be slid past.** The plan of record explicitly
rejected this shape: *"Standing agent-to-agent channels (the mesh): rejected until a problem
demands them."* A PM tier **is** standing agent-to-agent channels. The operator has now named a real
problem, so the rejection may legitimately expire — but this is the moment to say so out loud
and record it as a reversal, not to let a mesh arrive wearing a job title.

### 1.1 Three forms, priced

- **(A) PM as a separate session per project.** A dedicated `claude` session per project, watching
  that project's events and talking to the conductor.
  *Costs:* N more always-on sessions to feed, restart, `/clear` and supervise; each needs its own
  wake mechanism, so the drain-nudge problem is now solved N+1 times; **two agents per project
  that can disagree** — the worker session and its PM — which is the consensus-manufacturing the
  fabric rejected; and a wedged PM is a new silent-failure surface with the same "a wedged judge
  means silence" ceiling as D-21.
- **(B) PM as a ROLE on the existing project session.** The session already doing the work also
  answers PM questions under a defined protocol.
  *Costs:* the session must context-switch mid-task to answer; PM overhead pollutes the working
  context, which is the scarce resource; a session that is `working` or `stalled` **cannot
  answer**, so exactly when a project is in trouble its PM goes quiet; and it is **self-reporting**
  — no independent check, against a system whose best evidence (the fitter fix) says independence
  is an instrument.
- **(C) No PM agent at all — a derived view.** Most of what a PM would say is already on disk:
  plan `on_deck`, brief `next:`, katra work axis, open ledger asks, footer state. This is
  precisely gap 2's glance view (D-6), already designed and unbuilt.
  *Costs:* it cannot converse, cannot answer "why", cannot judge a tradeoff. It reports; it does
  not think.

### 1.2 Simplest honest form

**The protocol is the deliverable; the deployment form is a swap.** Define
`conductor ↔ PM` as a request/response contract first, and the choice between (A) and (B)
becomes an implementation detail you can change later without redesigning anything — the same
move the fabric made with the job spec.

The contract, concretely, and the shape matters:

```
pm.status(project) -> {
  doing:        <one line>          + evidence: <file path or bus offset>
  next:         <one line>          + evidence
  needs_human:  [ {ask_id, one line} ]      ask_ids only — see §4
  blocked_on:   <one line | null>   + evidence
  priority_claim: <int | null>      + rationale
  confidence:   high | low
}
```

**Every field carries evidence, because a PM answer is a CLAIM, not a verdict.** That is the
katra precedent already in the plan (WS7: *"read reconcile state before classifying — as a
claim; verification stays"*) and the bus rule (*facts and measurements, never verdicts*). The
conductor may verify any claim against the cited file. A PM that cannot cite is answering from
vibes, and `confidence: low` is a legitimate answer that costs nothing.

**Recommendation: prototype form (B), the role, and build (C) regardless.** (B) because it costs
one prompt and zero new processes, and the protocol — the actual artifact — gets exercised
immediately. (C) regardless because it is free, already designed, and absorbs the reporting half
of the PM's job permanently; whatever (C) answers, no agent needs to be woken for.

**What would move it to (A):** the first time a project's PM answer is materially wrong *because*
the working session was too deep in its own task to notice — that is self-reporting failing, and
it is the problem separation exists to solve. Watch for it explicitly rather than waiting to be
surprised.

---

## 2. The bus-conversation router

**The idea.** A cheap model (Sonnet/Haiku) sits between the bus and the conductor: routing,
priority and urgency tagging, noise-acking, batching — so expensive conductor wakeups drop.

### 2.1 The measurement changes the shape of this

At 313 events/day with 80.9% being three literal state values, **the first 95% of the router's
job needs no model.** A deterministic filter — drop `working`/`done`/`idle`, drop the
conductor's own `sent`/`queued` echoes — takes the conductor's read from ~313/day to **~17/day**.
Free, auditable, and it cannot hallucinate.

So the honest split:

| Layer | What it handles | Cost |
|---|---|---|
| **Deterministic filter** | ~95% of volume, by state value | ~nothing; a whitelist |
| **Cheap-model router** | the ~17/day residual: ambiguous prose in `msg`/`last_msg`, batching, priority tagging | a model in the loop, and everything in §2.3 |

**Simplest honest option: build the filter first and re-measure before deciding whether the
model is worth it.** It may not be. Seventeen events a day is a quantity a human-tier judge can
read directly, and the filter changes the denominator every other proposal here is priced
against. Deciding on the router before the filter exists is deciding against a measurement we
could just take.

### 2.2 Where the router's output lives

- **(i) Annotate events in place** — impossible, and correctly so: the bus is append-only.
- **(ii) Append `router-*` events citing the original by byte offset** — nothing is mutated, every
  annotation is auditable, and a wrong call is visible in history forever. *Cost:* bus volume
  roughly doubles (313/day → ~630/day), which the filter more than pays for.
- **(iii) A mutable digest file the conductor reads** — cheapest on volume, but it is a mutable
  file in a system whose entire spine is append-only, and a bad annotation leaves no trace.

**Recommend (ii).** Auditability is the property that makes a cheap model tolerable in the loop
at all: you can go back and ask what it said and why.

### 2.3 The hard constraint, and how to hold it

The operator's constraint: **the router annotates and batches but never finalizes a blocked-on-human
classification; ambiguity escalates.** The asymmetry is real and worth stating numerically —
a false "noise" on a `needs_me` costs the operator an item he never sees (measured base rate: ~2/day, so
each one is a meaningful fraction of the signal); a false "escalate" costs one wakeup out of
11.9/day. **Those are not the same mistake and the router must not be tuned as if they were.**

Concretely:

- The router's verdict vocabulary is **`noise` | `informational` | `uncertain`** — and there is no
  verdict that means "resolved" or "not blocking". The escalating verdict is the *only* thing it
  can say about anything ask-shaped.
- Anything matching the manual's notification-worthy patterns is **`uncertain` by construction**,
  regardless of what the model thinks.
- It feeds the **existing** D-4 turn auditor rather than replacing it. The ask protocol stays the
  system of record; the router never mints, closes, or dismisses an ask.
- **Bias to escalate is a setting with a stated default**, not an emergent property of a prompt.

### 2.4 How to know it works before trusting it

**Shadow mode.** Run the router over the live bus with its output consumed by nobody, and compare
against what the conductor actually did. Better still: **replay the 11.8 days of history already
on disk** — the ground truth is there, including all 24 `needs_me` events. The acceptance bar is
a measured false-negative rate on known asks, not a vibe that it seems to work.

*Cost:* a period of paying for a model and getting only evidence. That is the correct price for
putting a cheap model between the operator and the things that need him.

---

## 3. Control-plane model-tier policy

**The idea.** Defaults for conductor tier / router tier / builder tier, settable as preferences,
fitting the existing label/spec machinery.

**Simplest honest option: one operator-owned file, `role -> model`, in the shape `priority`
already uses** (D-5: operator-edited, read-only to software, one line each). Roles: `conductor`,
`pm`, `router`, `builder`. A line carries the model id **and a rationale**, because the next
reader's question is always "why is this one cheap?".

**Where it meets the fabric, and this is the part that makes it real:** a tier is a
*requirement*, so it belongs in the spec and gets validated at placement — exactly like
`selectors` and `requires:`. A job that names a tier a runner cannot serve is **refused at
dispatch with a reason**, not discovered later by reading disappointing output. That is the same
argument as the `requires:` probes (§2.4 of the OQ proposals): failing before the claim is worth
a great deal more than failing eight minutes in.

*Costs, honestly:*

- **Model ids go stale.** A config file naming today's models is a maintenance surface, and the
  failure is silent — the id stops resolving, or quietly maps to something else.
- **A too-cheap tier fails as apparent stupidity, not as misconfiguration.** This is the nasty
  one: nothing errors, the work is just worse, and the diagnosis is "the agent is dumb today"
  rather than "the router is on the wrong tier". Mitigation is reporting, not cleverness — the
  health/preflight surface must state **which tier each role is actually running**, so the
  question is answerable in one command.
- A tier preference is a *default*, and defaults get inherited by things nobody thought about.
  Every spec should record the tier it actually ran at, so the record is per-job rather than
  per-config-at-the-time.

---

## 4. The safety property that governs all three

Adding a PM tier and a router puts **two more layers between the fleet and the operator** — in a rebuild
whose motivating complaint (gap 1) was that *actionable fragments get lost*. That tension is the
main risk in this document and it deserves to be stated rather than designed around.

**The property that makes it survivable: an ask never travels through either layer.** D-4 already
mints every actionable ask through one daemon op into the ledger, with a machine-recognisable id,
and the reply merely *references* `[ask:<id>]`. So:

- The PM protocol carries **ask_ids, never ask prose** (§1.2). A PM cannot paraphrase an ask, and
  therefore cannot lose one.
- The router may tag and batch **events**, and may never mint, close, or dismiss an ask (§2.3).
- The ledger stays the system of record. Both new layers can lose *conversation* — annoying,
  recoverable. Neither can lose an *ask* — unrecoverable, and the thing the operator complained about.

If a design decision ever makes an ask depend on a layer being correct, that decision is wrong,
whatever else it buys.

---

## 5. Sequencing — and why not all at once

All three proposals reduce what the expensive judge must read: the PM tier reduces **breadth**
(N PMs instead of N×M events), the router reduces **volume**, tiers reduce **cost per token**.
They also overlap — a good router lowers the PM tier's value and vice versa — so shipping them
together makes it impossible to attribute the improvement to any of them.

Proposed order, each with a measurement before the next:

1. **The deterministic filter** (§2.1). Free, and it changes the denominator everything else is
   priced against. Re-measure wakeups after a week.
2. **The derived per-project view, (C)** (§1.1). Already designed as D-6, no new agents, absorbs
   the reporting half of the PM job permanently.
3. **The PM protocol in role form, (B)** (§1.2). One prompt, no new processes; the protocol is
   the artifact.
4. **Tier policy** (§3), once there are three distinct roles to tier.
5. **The cheap-model router** (§2), *if* step 1 leaves a residual worth paying a model for — and
   only after shadow-mode replay against the 24 known `needs_me` events.

---

## 6. What this asks of the operator

1. **Confirm the mesh reversal is intended** (§1). The plan of record rejected standing
   agent-to-agent channels; a PM tier is one. It may be time — but it should be a decision.
2. **Agree the filter comes before the router** (§2.1), on the strength of the measured 80.9%.
   This is the one place where the measurement contradicts the proposal as framed, and it saves
   the most work.
3. **Name the escalation bias** (§2.3) — the default the router ships with, given that a missed
   `needs_me` costs one of about two a day and a false escalation costs one wakeup of twelve.

Nothing here is built. Nothing here touches a live session, another project's repo, or the
fleet. Where a proposal contradicts the plan of record it says so, and where a measurement
contradicts the proposal it says that too.
