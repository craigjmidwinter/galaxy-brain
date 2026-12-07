# Proposal — sleep / failover: lease-based claims with fencing

Design only. Queued for the Codex round with the rest. The operator's question, verbatim:

> *"if a node falls asleep on the fabric, will work resume on another node?"*

The question is born from watching it happen: their Mac **napped at 17:24 mid-turn** today. This
proposal is the honest answer to "what would it take", and the honest cost of doing it.

## 0. Today's answer: **no, by design** — and why that is not a bug

Today's at-most-once is **not** the local `O_EXCL` claim file — that only stops one runner from
double-claiming on its own disk. The cluster-wide guarantee is **single-conductor placement**: one
conductor emits one `job-queued` naming exactly one assignee, and a runner only ever claims a job
addressed to it (`placement.validate_assignee`). Two runners never race for the same job because the
job was only ever offered to one. The `O_EXCL` file is belt-and-suspenders on top of that
invariant, not the invariant itself — and **any failover design must preserve single-placement as
its foundation**, because the moment two live `job-queued` records name two assignees for one
logical job, at-most-once is already gone, leases or no leases. The claim is durable and
permanent-until-done; nothing expires it, and nothing re-places it. So if a runner naps mid-job, the
job **waits for that runner to wake** — it does not resume elsewhere.

This is a deliberate safety property, not an oversight. The reason it must be deliberate is the
one fact a distributed system cannot wish away:

> **A sleeping node is indistinguishable from a slow one.** From the conductor's side, "the runner
> napped" and "the runner is 40 seconds into a git clone" produce the *identical* observation:
> silence. Any mechanism that re-places the napped job will also re-place the slow one — i.e.
> **run it twice**.

For a side-effectful job (send an email, post a video, charge a card, push a commit), running it
twice is the disease. So phase 1 ships `restart: never` only (`spec.RESTART_POLICIES = ("never",)`),
and its own code comment already names what a real policy would need: *"durable attempt ids… are
explicitly deferred."* This proposal is that deferral, cashed in.

**The frame that makes the rest correct, stated precisely (Codex sharpened this):** the impossible
combination is *safe automatic failover* **and** *unrestricted execution on the isolated node*. You
cannot have both. A woken laptop's `claude` process just keeps going — you were never reachable to
stop it — so if you *also* reassign its job for availability, two attempts run. You *could* prevent
that double-*execution* by sacrificing availability instead: never reassign without positive
revocation (kill-confirmation / STONITH), which this fleet has no way to do to a sleeping laptop. So
this design keeps availability and gives up on preventing double-*execution*, and instead prevents
double-*commit* at the **commit boundary**:

> Reclaim does not mean "stop the original." It means "place a second attempt, and guarantee that
> **at most one attempt's result is ever committed**." Given automatic failover, double-*execution*
> across a partition is accepted; double-*commit* is what fencing prevents.

That move lets **fabric-committed** idempotent work fail over safely. It does **not** save work whose
effects land *outside* the commit boundary — see §2's honest limit — which is exactly why the
*requester* classifies each job (§3): the fabric cannot know whether a job's effects are external.

## 1. Claims become **leases**

- A claim gains a **lease with an expiry**: `lease_deadline`, in the claim record beside the
  existing `(pid, pid_start, started_at, worktree, assignee)`.
- The runner **renews** the lease while it works — a `job-lease-renewed` heartbeat on its bus,
  federated to the conductor like every other job event (no new transport; §16.28's mirror already
  carries it).
- The conductor (or the always-on director; §5) tracks each in-flight job's deadline from those
  events. A deadline that passes **with no renewal** makes the job **reclaimable**.
- Reclaim = the conductor places a **new attempt** of the same logical job on another eligible
  runner. The `job_id` stays (it is the logical job); the attempt carries a new **fence** (§2).

**The bus carries renewals; it does not enforce them (Codex P0-5).** An append-only log cannot reject
a delayed, reordered, replayed, or forged renewal, and *cannot un-expire an attempt*. So the
**authority** (§5), not the bus, applies the rule: a renewal is honoured **only for the job's exact
current attempt id**, is sequence-numbered per attempt so a stale or duplicate renewal is dropped,
and **a renewal that arrives after the attempt has expired never resurrects it** — the reclaim has
already minted a new attempt, and the old one is dead the instant its deadline passed on the
authority's clock. Runners renewing over a shared bearer token could in principle forge a renewal for
another attempt; the authority's "current attempt id only" check is what contains that, and hardening
fence/attempt *issuance* against a compromised runner is an open item (§6).

**Server time, monotonic, and conservative on restart.** The lease is measured against **the
authority's monotonic clock while its process lives**; skew between machines degrades *liveness*
(early/late reclaim), never *safety* (safety is the fence, not the clock). But a wall-clock jump, an
authority restart that loses timer state, or federation backpressure can all cause a **false
expiry** — expiring a worker that was fine. So on restart the authority **recovers conservatively**:
it does not treat elapsed downtime as elapsed lease, and it re-grants a grace interval before
expiring anything, because a false expiry costs duplicate compute (§4).

## 2. **Fencing** — the waking original cannot complete

Every attempt carries an **attempt id** and a **monotonically increasing fence**, both **issued by
the authority** (§5) and durably installed **before** the attempt is dispatched — the fence is not a
mere ordering hint a runner mints, it *names an authority-authorised attempt*.

**Authorisation is exact, not `≥` (Codex P0-2).** The commit gate accepts a result **iff it is the
job's currently-authorised attempt**:

```
accept(result) requires:  job.state == RUNNING
                     AND  result.attempt_id == job.current_attempt
                     AND  result.fence      == job.current_fence
```

A `fence ≥ current` rule would let a wrongly- or maliciously-minted *future* token commit; exact
match against the authority's current attempt is the rule. The original, waking after reclaim,
reports with the old attempt id/fence → rejected, recorded as `job-superseded`, never overwriting the
winner.

**One linearizable state machine, not two independent checks (Codex P0-3, P0-4).** Expiring attempt
N, installing attempt N+1, accepting a result, and marking the job committed must all **serialize in
one CAS domain** (the authority's per-`job_id` state machine) — otherwise attempt N can commit at the
same instant reclaim mints N+1. And the "two commit points" (result + artifact) must not be two
separate fence checks that can diverge (artifact visible but result rejected, or result accepted but
artifact half-written). The safe shape:

1. A runner **stages its artifact immutably** (content-addressed: the artifact's own sha, which the
   fabric already computes — the first proof's `artifact_sha256`), producing an inert candidate that
   commits nothing.
2. The runner asks the authority to commit a **single manifest** — `{result, artifact ids/shas,
   attempt_id, fence}` — through **one atomic CAS** with the exact-match predicate above.
3. **Consumers follow only the committed manifest pointer**, never a raw `job-done` bus event. A
   `job-done` on the bus is an *observation of an attempt*, not proof of the winner; the authority's
   committed pointer is the truth. (This is a change from today, where the bus event *is* the record;
   §6.)

Git merges, pushes, cross-volume renames, and any downstream publication are **not** covered by this
CAS and each need their own atomic-or-idempotent protocol — or they stay `never` (§3).

**The honest limit of fencing, stated plainly and broadly (Codex P0-4/P1-7):** fencing protects only
resources that *enforce the fence* — the authority's own done-store and content-addressed artifacts.
It does **nothing** for effects a job performs *mid-run* on anything that does not check the fence:
an email sent, a card charged, **a git push, a package published, a lock taken, a database written,
an API called, a credential minted, even a message the job itself posts to the bus.** "Fabric-
committed" is only true if *every externally-visible output* is staged behind the commit gate;
a job that touches anything else is side-effectful and must be classified as such by the requester
(§3). The fabric cannot infer this.

## 3. Driven by the existing `restart:` field — the requester chooses

The `restart` field already exists on every spec; today it accepts only `never`. Widen it to a
three-value policy the requester sets **per job**, because only the requester knows whether
re-execution is safe:

| `restart` | reclaim when… | for jobs that… |
|---|---|---|
| **`never`** (today) | never | have **external side effects** — an email, a payment, a publish. At-most-once, full stop. A napped runner strands them until it wakes; that is the price of never double-acting. |
| **`on-crash`** | the runner's daemon is **provably dead** — `reconcile()` finds the `(pid, pid_start)` gone (a real crash), **not** mere silence | are safe to retry after a genuine crash but must **not** be retried on a nap. This is the conservative failover: it distinguishes "the process died" from "the node went quiet". |
| **`on-lease-expiry`** | the lease expires unrenewed (the full failover) | are **idempotent** or **fabric-committed** (produce an artifact the fabric accepts, with no external effect). The requester asserts re-execution is safe; fencing guarantees single-commit. |

**`on-crash` must be narrowed, because "crash" is three different events (Codex P1-10):**

- **child died, daemon survived** — locally observable and unambiguous: the runner's own
  `reconcile()` sees the child's `(pid, pid_start)` gone and the daemon is alive to report it. This
  is the ONLY case `on-crash` covers cleanly, and it reclaims by the runner itself emitting a
  `job-crashed` the authority acts on.
- **daemon died, child orphaned** — daemon death does **not** prove the work stopped; the `claude`
  child can keep running detached. Treating daemon death as "job stopped" would reclaim a job that is
  still executing → double-execution without even a partition.
- **whole machine gone** — indistinguishable from a nap or a partition without external failure
  detection. Conductor-side "the runner vanished" therefore **degenerates to lease-expiry** (§4) and
  is governed by the lease/fence machinery, not by `on-crash`. Positive proof (a Proxmox VM
  generation id, a boot-id change observed on rejoin, STONITH) could upgrade it later; absent that,
  it is a lease decision.

So `on-crash` = **the locally-observable child-death case only**. And even there, honestly:
**confirmed process death does not make retry safe for a side-effectful job (Codex P1-11)** — the
process may have sent the email and then crashed before recording that it did. `on-crash` still
requires the job to be idempotent or to carry an external idempotency key; it is *not* a free "safe
to retry" for work that is merely "too risky for `on-lease-expiry`." Its real value is narrower and
still worth having: retrying a **fabric-committed** job whose runner's agent process crashed, without
ever mistaking a nap for death.

Also note `(pid, pid_start)` is not by itself proof that *all* execution attributable to an attempt
has stopped — PID reuse, reboots, orphaned/detached descendants, and container boundaries all
complicate it (§6). It is good evidence, not a kill confirmation.

**The policy matrix, stated explicitly so nothing rests on an undefined "most conservative wins"
(Codex P1-13).** The effective behaviour is the pair (job `restart`, runner `lease`):

| runner `lease` \ job `restart` | `never` | `on-crash` | `on-lease-expiry` |
|---|---|---|---|
| **finite** (VM) | at-most-once | reclaim on local child-death only | reclaim on child-death **or** lease-expiry |
| **`exempt`** (napping laptop) | at-most-once | reclaim on local child-death only | at-most-once (**no lease → no lease-expiry reclaim**) |

`lease=exempt` disables **lease-expiry** reclaim specifically; it does **not** disable `on-crash`,
because a locally-observed child death on a laptop is a real crash, not a nap, and is safe to act on
under the same idempotency caveat. That is the whole matrix; there is no other rule.

## 4. The honest cost: a lease turns "no news" into "dead"

A lease timeout **converts silence into a death verdict**. For an always-on VM that goes quiet, that
verdict is usually right. For a **laptop that naps for hours**, it is **wrong** — the machine is
alive, just asleep, and re-placing its work is exactly the error the operator is worried about causing.

So **lease length is a policy knob per runner class**, declared by the runner (a label on its
`runners` line, e.g. `lease=exempt` or `lease=300`):

| runner class | lease | rationale |
|---|---|---|
| **always-on VM** (the proxmox host, the director's home) | **short** — minutes | a silent always-on box probably *is* dead; fast failover is appropriate and cheap. |
| **laptop** (roams, naps by design) | **long, or `exempt`** | a napping laptop is expected behaviour, not a fault. `exempt` = no lease at all → its jobs are at-most-once **regardless of `restart`**, because there is no honest lease length for a machine that sleeps for a day. |

**The interaction is the safety net:** `restart: on-lease-expiry` only ever fires on a runner whose
class *has* a finite lease. A laptop-`exempt` runner never triggers lease-expiry reclaim, so a job
posted `on-lease-expiry` but running on a napping laptop still behaves as at-most-once — the runner
class overrides the optimism. The two knobs compose so the *most conservative* of (job policy,
runner class) wins.

## 5. Connections — cold-start, and today's nap

- **The authority is a single point, and that is a deliberate choice, not an oversight (Codex P0-8).**
  Reclaim safety needs **one** linearizable authority (one clock, one CAS'd done-store). This fleet
  has an obvious one: the **always-on director** on the proxmox VM (the home cold-start already wants
  it to have). The honest consequences, named:
  - **If the authority itself sleeps, reclaim pauses** — no job is reassigned while it is down. That
    is acceptable *precisely because* this authority is the always-on box by definition; a fleet
    whose always-on host is down has bigger problems than delayed failover.
  - **Two authorities must never both reclaim.** Independent local done-stores on two machines = two
    "current" fences = split-brain. So there is exactly one authority, and a **restarted director
    takes a new leader epoch that fences the old one**: any result or reclaim carrying a stale leader
    epoch is rejected, the same way a stale attempt fence is. Genuine authority *failover* (a second
    box taking over) would need leader election / a linearizable shared store — explicitly **out of
    scope** for v1; v1's answer is "one always-on authority, reclaim pauses if it's down."
- **Cold-start pass (`PROPOSALS-COLD-START`).** Cold-start is the *extreme* of sleep: the node was
  fully down, not merely quiet. The same machinery covers it — a rebooted machine's old leases have
  long since expired, so its in-flight jobs were either re-placed (if policy + class allowed) or are
  visibly stranded (if `never`/`exempt`). Fencing is what makes cold-start *safe*: a machine that
  reboots and somehow resumes an old attempt reports with a stale attempt id/fence and is superseded,
  never clobbering a winner placed while it was down.
- **Today's nap, 17:24.** The operator's Mac napping mid-turn is the `no-news` case in miniature. Had the
  Mac been a runner with an in-flight job, the *right* behaviour is precisely `lease=exempt`: **do
  not declare it dead for napping.** The proposal's whole reason to make the lease a per-class knob
  is to get that case right, not to make laptops fail over.

## 6. What this asks of the operator / the Codex round

1. **Is the conductor / always-on director the lease authority?** Under LAN-primary that is the
   natural answer (one clock, a local CAS'd done-store), and it avoids inventing a second service.
   Confirm, or name the service.
2. **Where does the fence get checked — the bus, or a done-store with CAS?** The bus is append-only
   and cannot by itself reject a stale write; the CAS wants a small authoritative done-store keyed by
   `job_id`. Ruling wanted on that store's shape.
3. **Re-placement identity:** same `job_id`, new attempt+fence (this proposal), vs. a fresh `job_id`.
   Same-id keeps the logical job singular in the UI and the bus; the attempt epoch disambiguates.
4. **Lease-renewal cadence and default lengths** per class (VM minutes; laptop long/exempt) — a
   default table, tunable per runner.
5. **`on-crash` semantics precisely:** it reuses `reconcile()`'s existing `(pid, pid_start)`
   liveness, which is *local* to the runner — so `on-crash` reclaim needs the runner's *own* daemon
   to publish "my child died" (a crash it survived), plus a conductor-side path for "the whole
   runner is gone". Two sub-cases; the round should separate them.

6. **Fence/attempt *issuance* hardening under a shared token.** With one symmetric bearer token, a
   buggy or compromised runner could forge a renewal or a higher fence. The authority's exact-current-
   attempt checks contain the *commit*, but issuance itself (who may mint the next attempt) should be
   the authority's alone — worth a ruling, and it connects to the deferred mTLS layer.

## 7. The costs and failure modes, in full (Codex P2 — none smuggled)

Leases add heartbeats, an authority-issued attempt id + fence on every attempt, a linearizable CAS'd
done-store with a committed-manifest pointer, immutable artifact staging, a leader epoch, and a
per-class lease knob. Beyond the machinery, the failure modes this **introduces or must handle**:

- **Duplicate compute and external-API spend during partitions** — a reclaimed-but-still-running
  original burns tokens/quota twice; bound it with a max-attempts cap.
- **Cancelling and cleaning up superseded attempts** — the loser's worktree, child process, and
  staged artifact need GC; staged artifacts need quota limits or they exhaust disk.
- **Consumers must migrate** from reading raw `job-done` bus events to following the committed
  manifest pointer — a real change to how the cockpit and any downstream reader work today.
- **Backup/restore or store rollback must not reuse a leader epoch or a fence** — the transport
  work's monotonic-watermark discipline applies here too, or a restore replays old fences as current.
- **Retry storms** after an authority restart or a federation outage — the conservative-recovery
  grace interval (§1) is the mitigation, and must be tested under split-brain.
- **Idempotency is the requester's assertion and can be wrong** — a job labelled `on-lease-expiry`
  whose effects turn out to be external double-acts silently. There is no fabric check for this; it
  is a documented sharp edge, and the conservative default stays `never`.

**The one safety claim, stated at exactly its true width (Codex P2-15):** *side-effectful work stays
exactly as safe as today* is true **only for `restart: never`**, and only as long as single-conductor
placement (§0) holds. It is **not** true for `on-crash` (which still requires idempotency, per §3),
and fencing repairs nothing an attempt already did in the outside world. The precise claim is:
**fabric-committed, idempotent, or `never` work is safe under this design; everything else is exactly
as safe as the requester's classification of it — no more.**

If the round (or the operator) finds the machinery costs more than the resilience is worth for this fleet's
actual job mix, that is a legitimate verdict: most of today's jobs may be `never`/`on-crash`, in which
case the lease/leader/CAS half is a large build for a small class of idempotent jobs, and the honest
move might be to ship `on-crash` (the cheap, locally-observable half) first and defer full
lease-expiry failover until an idempotent job actually needs it.
