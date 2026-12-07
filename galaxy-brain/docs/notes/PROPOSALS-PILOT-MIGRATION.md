# Proposal — PILOT MIGRATION: orchard onto the cockpit/fabric (a test, with rollback)

The operator's named pass, verbatim: *"when possible, move a project like orchard on to the cockpit/fabric
to test."* The operative word is **test** — this is an **instrumented pilot with a rollback**, not a
cutover. The current orchard session keeps working until the pilot proves itself.

**Why orchard is the deliberate pick** (their recorded criterion): it is *"the only project that runs
with no human at all"* (`orchard.yml`, and `autonomy: dispatch`). A pilot needs a subject whose
success is measurable without a human in the loop — orchard is exactly that.

**Sequenced "when possible."** The pilot has honest prerequisites and gates: step 1 is done; the
manager tier and ask-inbox that step 2 exercises are still being built in cc-cockpit; and step 3 has
an open repo/assets question. The pass moves as those land — the roadmap entry says so.

---

## Step 1 — exercise fabric SESSIONS for real ✅ DONE 2026-08-17

The unproven middle layer, and the pilot's prerequisite: a session **is** the substrate a manager
runs on, so nothing above it is real until a session is. Exercised end to end on the live fleet:

- `fabric session request pilot-probe2 --select os=linux -- bash -lc '…'` → placement chose
  host-f → the runner created the tmux session on its next tail and emitted **`session-started`**,
  federated back to the laptop's bus.
- The **read-only stream works over the fabric**: `GET /api/sessions/pilot-probe2/stream?from=0`
  (authenticated) returned the pane's live output. The human attach path prints its line
  (`ssh -t host-f tmux attach -t pilot-probe2`). `session end` killed the tmux cleanly.

**It caught a real bug, now fixed:** every `fabric session request` **without `--cwd`** sent
`cwd=""`, which the runner's `_spec_problems` rejected ("cwd must be a non-empty string when given")
— so *no* default-directory session could ever start. The runner now treats an empty/omitted cwd as
"use the default dir", matching `dispatch`'s own validator and `create()`'s own `spec.get("cwd") or
""`. Regression test in `tests/test_sessions.py`. This is precisely the value of exercising the layer
before betting a project on it.

## Step 1.5 — the prerequisite the pilot forces: **the laptop must be a runner**

Named honestly because it blocks step 2. Today the laptop is **conductor-only**: it has no
`conductor.json`, so it *is* the conductor, mirrors runners, and **tails nobody — it claims nothing**.
A orchard manager session that must run *on the laptop* (step 2) therefore has no runner to land on
there. The laptop must also become a **runner in its own inventory**. Two shapes, to rule on:

1. **A second, loopback runner daemon on the laptop** with a `conductor.json` pointing at the
   laptop's own bus (`127.0.0.1`). Clean separation (conductor vs runner are different processes),
   at the cost of two daemons on one box. Loopback is always an allowed bind, so no transport change.
2. **The conductor also claims work addressed to itself** — one daemon that conducts *and* runs its
   own self-addressed sessions/jobs. Fewer moving parts, but it blurs the conductor/runner split the
   whole design leans on, and needs care that the conductor doesn't mirror or tail itself into a loop.

Shape (1) is the lower-risk pilot choice (it changes nothing about the existing roles; it just adds a
runner that happens to be the same machine). Either way, **this is the second unproven thing after
sessions**, and it is a step, not an assumption.

## Step 2 — the orchard MANAGER as a fabric session (on the laptop runner)

Run the manager **on the laptop first, deliberately**: the repo (`~/workspace/orchard`),
the YouTube/Cartesia credentials, the katra state, and the launchd publish jobs **all live on the
laptop**. Same box, new *management substrate* — so the migration tests **the fabric, not the
network**. Nothing crosses a machine boundary in step 2; that isolates what is actually under test.

- **The spec is derived, not hand-typed:** from `~/.cockpit/plans/orchard.yml` + `briefs/orchard.md`,
  exactly as the cold-start mapping derives the director spec (`PROPOSALS-COLD-START` §"the director is
  a versioned spec"): `{ session: orchard, kind: pinned, command: <claude with the manager brief>,
  cwd: ~/workspace/orchard, needs: [...], requires: [<preconditions>] }`. One versioned
  document, hashed, not a brief waved at.
- **The manager is a `pinned` session** (a standing agent for the project), not a `job` (a one-shot).
  This is the first real exercise of the **manager tier** the architecture ruled in — so it is gated
  on cc-cockpit landing that tier and the ask-inbox, and the pilot is how they get exercised.
- **Credentials stay §6 needs-gated:** the session declares `--needs CARTESIA_API_KEY`,
  `--needs YOUTUBE_...` (NAMES only, never values); the runner refuses the session if it does not hold
  them in its `runner.env` (0600). The manager never receives credential *values* through the spec —
  the bus is replayed forever.

**Rollback:** the existing orchard session (whatever runs it today) stays up. The fabric-hosted
manager runs *alongside*, observed, until it demonstrably does the job. If it misbehaves,
`fabric session end orchard` on the laptop and the old path is untouched.

## Step 3 — orchard WORKLOADS as fabric jobs (where requirements fit)

orchard's heavy, parallelisable work — **renders** (portrait/cinematic) and **cross-checks** (the
mating-line verification against `python-chess`/`stockfish`) — are natural fabric **jobs** with
selectors: `os=linux`, and a `cpu`/tooling selector so placement only picks a runner that can do it.

**The honest gate on host-f eligibility is the repo/assets question, and it is unanswered:** a job
on host-f needs the orchard **repo and its assets** there, and needs the tooling (host-f has
**no stockfish**, measured). Three options, none chosen yet:

- **Clone** the repo to host-f per job (worktree from a reachable git remote) + install stockfish —
  works for code-and-engine cross-checks, poor for multi-GB render assets.
- **Sync** assets to host-f (rsync/object store) — real infra, and the manifest question (which
  `PROPOSALS-PROJECT-MANIFEST` is meant to answer) is exactly "how does a project declare its runtime
  environment so a runner can reconstruct it." Premature to build here.
- **Laptop-only** until the manifest question matures — cross-checks and renders run as jobs **on the
  laptop runner** (stockfish present, assets present), proving the *job* path without the *cross-machine
  assets* path. This is the conservative pilot default: prove job dispatch first, defer the assets
  problem to the manifest pass.

So step 3's pilot form: **jobs on the laptop runner first** (selectors satisfied locally, no asset
movement); host-f becomes eligible only once the repo/assets question is answered honestly — which
is the manifest pass, not this one.

## Step 4 — what does NOT move, and why (named explicitly)

| stays put | why |
|---|---|
| **Credentials** (Cartesia, YouTube) — values | §6: the fabric never distributes credential values; they live in the runner's `runner.env` (0600), gated by `needs:` NAMES. Moving a *value* onto a spec would put it on the replayed-forever bus. |
| **The existing launchd timers** — `com.the operator.orchard-opswatch`, `orchard-shorts-publish`, `orchard-tick` | These are the machine's own scheduled publish/ops jobs. They are the *rollback path* and the live production cadence; the pilot runs *beside* them, never replaces them, until it proves out. A fabric that also fired them would double-publish. |
| **Published-channel state** — the YouTube channel, uploaded videos, the live Shorts | External, irreversible, and outside any fabric commit boundary (cf. `PROPOSALS-SLEEP-FAILOVER` §2's external-effects limit). The pilot must not re-publish or re-touch published content; a render is fabric-committed, an *upload* is not. |
| **Katra / project memory writes** | Read-side only in the current cockpit ruling; the pilot consumes brief+plan+katra, it does not change how they are written. |

## Step 5 — what "test" measures (instrumentation), and rollback

The operator's word is *test*, so the pilot is **instrumented**, and success is stated in advance:

- the manager session **stays up** across a laptop nap/wake (connects to `PROPOSALS-SLEEP-FAILOVER`:
  a `pinned` manager on a laptop is exactly the `lease=exempt` case — a nap must not kill it);
- an ask the manager raises **reaches the operator through the inbox** (exercises the ask tier as it lands);
- a workload dispatched as a **job** produces its artifact and reports `job-done` (the proven path);
- **no double-publish, no credential on the bus, no touch of published state** — the safety
  invariants, checked, not assumed.

**Rollback is the whole safety model:** at every step the pre-pilot orchard keeps running, and the
back-out is one command (`fabric session end`, disable the fabric job, leave the launchd timers
untouched). The pilot proves itself *before* anything is cut over — and cutover is a *separate*,
later decision, not part of this pass.

## Coordination

The pilot is the acceptance test for the **manager tier + ask-inbox** cc-cockpit is building: step 2
cannot run until that tier lands, and running it is how the tier earns its keep. Sequence the pilot's
steps to those deliverables — step 1 (done) and step 1.5 (laptop-as-runner) can proceed now; step 2
lands with the manager tier; step 3 (laptop-only jobs) can proceed in parallel; host-f workloads
wait on the manifest pass.
