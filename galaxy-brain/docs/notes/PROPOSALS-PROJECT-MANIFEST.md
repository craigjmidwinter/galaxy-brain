# Proposal — the project manifest

> **RULED 2026-08-17 — conductor-ruled per the operator's stated preferences**, under his explicit
> delegation (*"I can't reasonably review all of what you've generated… need high level
> questions/concerns brought to me"*). **Accepted**: "not yet" for the manifest (repo-native compose/devcontainer files), and stationary-host deployment with no fabric mobility for single-instance services. A recorded, reversible default: say the word and it
> is reversed. See `ROADMAP.md`.

Design only. Nothing built.

**Process.** Drafted, then put through a Codex round with an explicit refutation mandate, which
returned REQUEST_CHANGES with ten findings — including a **trust boundary the draft missed
entirely** and a hazard in the draft's own recommended default. This is the rewrite. The answer
changed from *"a thin binding, default check-only"* to **"not yet, and here is what has to exist
first."**

The operator's question:

> Whether the fabric should have a **project manifest** — a per-project declaration of the
> runtime environment a project needs when it's opened on a new host: docker containers that
> should be running alongside it, startup scripts, services, whatever else "project opened here"
> implies. **"Maybe this is something that's already implemented and planned."**

---

## 1. The honest answer to "is this already implemented?"

**Mostly yes — in the sense that matters.** The *representational capability* exists; what is
missing is convenience, and a lifecycle event the fabric does not have.

Every behaviour the operator described already composes out of existing primitives:

| behaviour | how it works today |
|---|---|
| Environment pre-provisioned by hand | selectors place the job; `requires:` probes check the prerequisites and refuse with the failing probe named |
| Job owns its environment | the job's argv invokes an in-repo script or `docker compose up --wait`, runs, tears down |
| Session owns its environment | the session's argv invokes the devcontainer CLI — **once sessions are wired** (§16.28) |
| Secrets | `needs:` names them; `runner.env` holds them; values never ride a spec |

**And the deeper point, which is the strongest argument against building anything:**
**"project opened on a host" is not a fabric event.** Jobs are ephemeral; session creation is
implemented but wired to nothing. There is no `open`, no `close`, no project identity, and no
session ownership. **A manifest would give durable semantics to a lifecycle that does not exist
yet.**

What is *genuinely* absent, and what PLAN v4 does not cover (its only "manifest" is a credentials
manifest per runner, OQ2, unrelated): nothing in the fabric **provisions**. `requires:` can refuse
a job because Postgres is down; nothing will bring Postgres up. That asymmetry is deliberate — it
is what keeps a runner inert.

---

## 2. Why the draft's own recommended default was hazardous

The first draft recommended "declare and check only", with `requires:` probes derived from the
manifest. The review caught that this is **actively dangerous under dispatch-only placement**:

> Service health is volatile. If Postgres happens to be down when runners evaluate the job, the
> job becomes `unassigned`; there is no continuous reconciliation to notice when Postgres later
> starts. **This converts a recoverable startup condition into a potentially permanent placement
> result.**

It also conflates two different questions that belong at different times:

| question | when | volatility |
|---|---|---|
| "Can this host run this project at all?" | **before the claim** | stable — a container runtime, a Compose version, an architecture |
| "Is this project instance ready right now?" | **after the claim** | volatile — a service being up this second |

**Rule that falls out of this:** pre-claim probes may only test **stable host prerequisites**.
Service readiness is a post-claim concern with an explicit failure/retry result, and **volatile
health must never be derived into placement** without a redispatch mechanism the fabric does not
have.

---

## 3. The option set was wrong — three independent axes, not three options

A/B/C mixed things that vary separately:

| axis | values |
|---|---|
| **owner** | external operator · job · session · a fabric controller |
| **lifetime** | job-scoped · session-scoped · idle-TTL cache · host-persistent |
| **guarantee** | check once · start once · continuously reconcile |

Two corrections this exposes:

- **Session-scoped provisioning was missing** — conspicuously, since the operator's question is
  literally about *opening a project*. That is the cell his idea actually occupies.
- **Host-scoped does not imply continuous reconciliation.** It could be an on-demand cache with
  TTL cleanup and no availability guarantee.

**And the draft overstated the collision with the plan.** *"Placement at dispatch only, no
continuous reconciliation"* forbids a **placement** control loop. A **service** control loop is a
different loop, and the plan does not logically prohibit it. The real decision is not "does this
contradict the plan" but: **is the fabric allowed to own long-lived resources at all?** If no,
host services are externally managed and we say so. If yes, that needs a resource controller with
leases, ownership records, restart policy and garbage collection — not an incidental extension of
placement.

---

## 4. The trust boundary the draft missed entirely

This is the most serious finding, and it kills "just put a manifest in the repo":

**Description belongs in the repository. Authority does not.**

A purely in-repo fabric manifest creates bootstrap and trust problems:

- Placement happens **before** the runner has claimed anything or created a worktree — so who
  reads the manifest, and from what revision?
- **A mutable branch can change requirements between dispatch and execution.**
- **A fork or pull request could request privileged Docker access, or name production secrets.**
- Repository code that controls a Docker socket **effectively controls the host**.

And a specific leak path the draft's "a manifest names variables, never values" did not close:
**`needs:` must remain a request subject to fabric-side authorization, never a grant derived from
repository content.** Compose additionally reads `.env` files automatically and passes runner
environment into containers — so refusing `env` in session specs does not, by itself, keep
credentials out of a container the project asked for.

**The shape that survives:**

- environment description → **standard repo files** (`docker-compose.yml`, `devcontainer.json`),
  **pinned to an immutable commit**, never a branch;
- lifecycle authorization, allowed adapters, capability policy and secret grants → **fabric-side**,
  operator-owned, in the shape `admitted-peers` and `runners` already use;
- if project metadata is cached for dispatch, key it by **repository + commit digest** and verify
  it against the claimed checkout.

---

## 5. Two more things the draft got wrong

**"Derived selectors cannot drift" is false.** Derivation moves the error into fabric inference.
`docker=true` does not establish a compatible Compose plugin, daemon permissions, architecture,
port availability, volume semantics, or an approved security posture — and a devcontainer may
target Podman or a *remote* Docker context, so `docker=true` is not even implied. The fix is
**explicit versioned adapter capabilities** (`compose.v2`) rather than inference from filenames,
with requirements **resolved at submission from an immutable revision and recorded on the job**.

**Compose and devcontainers are not interchangeable adapters.** Compose describes a service
graph; a devcontainer describes the workspace container, mounts, features, users and lifecycle
hooks — and can itself own an underlying Compose project. Invoking both independently duplicates
startup or produces incompatible ownership. If a binding is ever built it needs **typed
adapters**, and the selected adapter must be **the sole lifecycle owner** for that invocation.

**Job-scoped provisioning must never happen before the claim.** Side effects before ownership can
be duplicated when several runners evaluate the same job. Teardown "after the result event" is
also too weak — runners crash, cleanup fails, and concurrent jobs collide on Compose project
names, fixed ports, networks and volumes. The correct order is: **claim and hold a fenced lease →
worktree → provision under a unique invocation identity → run → best-effort cleanup in a finally
phase**, with every created resource labelled by job and lease id, plus orphan garbage collection.

---

## 6. What would have to exist first

Before any provisioning feature is safe, the fabric needs an operational contract it does not
have. None of this is implementation cleanup; it decides whether the feature is safe at all:

- **project-instance identity**, and what a revision change means to a running instance
- **health and readiness semantics**, distinct from placement
- **port allocation and concurrency** — two jobs on one host, same compose project
- **provisioning timeout, cancellation, retry classification**
- **resource quotas, image pulls, volume persistence**
- whether a setup failure is `unassigned`, `refused`, `failed`, or retryable — today those are
  four different bus states with four different meanings
- a state machine: `claimed → preparing → ready → running → cleaning → finished`, with explicit
  retry and orphan states

---

## 7. Recommendation: not yet, and it is not close

**Do not add a project manifest.** the operator's instinct that this might already be covered is right
in the way that matters: the existing primitives already express every behaviour he described,
and what a manifest would add is convenience over a lifecycle — "project opened here" — that the
fabric does not yet have.

**Do instead:**

1. Use **repository-native** `docker-compose.yml` / `devcontainer.json` at conventional paths.
   Invent no format; the fabric should never own one.
2. **If a job provisions from argv, understand that this is NOT safe in the sense §5 defines —
   it is merely available.** The first draft recommended it as safe; that contradicted §5, and
   the contradiction is the finding, not a wording problem. Moving `docker compose up` into argv
   relocates the ownership, collision and cleanup problems into a prompt; it does not solve them.
   Two of §5's requirements **cannot be met today at all**:
   - **No fenced lease over resources.** The `O_EXCL` claim fences the *process* (claim +
     `pid_start`, with adoption on restart). Nothing fences a container, a network, or a volume.
     A runner that loses its claim does not lose its Docker resources.
   - **No orphan collection.** A runner crash between `up` and `down` leaves containers and
     volumes that nothing in this system will ever reap.

   What a job author can do — necessary, not sufficient: a unique project identity
   (`docker compose -p fabric-<job_id>`, so two jobs cannot collide on project name, network or
   named volume); **no fixed published ports**; `down -v` on every exit path; an explicit
   `--env-file`, because Compose reads `.env` automatically and would otherwise hand a container
   credentials the job never declared. One §5 requirement *is* already met: `spec.ref` is a full
   40-hex sha, never a branch, so the checkout is pinned and §4's mutable-branch hazard does not
   apply to a job's own repo. And granting a runner user the Docker socket is a decision to let
   that account control the host — a security choice, not a job detail.

   **For sessions this is not available at all**: session creation is unwired (§16.28).

   **The honest summary:** provisioning from argv is what someone will do anyway, so the gaps are
   written down rather than implied. It is accepted risk with named holes, not a recommendation.

3. Keep `requires:` for **stable host prerequisites only** (§2).
4. Keep `needs:` as a **request the fabric authorizes**, never a grant a repository can derive.

**Revisit when all three are true**, not before:

- session creation is wired and there is a real `open` / `close` lifecycle with project identity;
- the same invocation has been hand-written in argv enough times that the duplication is
  measurable, not anticipated;
- someone has decided whether the fabric may own long-lived resources (§3), because that answer
  determines whether the feature is a pointer file or a resource controller.

**The cost of this position, stated:** the operator does not get "open it on a new host and it works".
He does not get "open it and be told what is missing" either — **there is no `open` in this
system to hang either behaviour on.** What he gets is what exists today: a *job* that names its
prerequisites is refused at placement with the failing probe named, and a job that needs a host
nobody has is recorded `unassigned` rather than lost.
That is a real gap and I am recommending living with it, because the version that closes it
safely is a resource controller with leases and garbage collection, and nothing has yet earned
that.

---

## 8. What this asks of the operator

1. **Accept "not yet", or say the convenience is worth the machinery.** If the latter, §6 is the
   list that must be specified *before* building, not during.
2. **Rule on §3's real question:** may the fabric own long-lived resources? Everything else
   follows from that answer, and it is not answered anywhere in the plan.
3. **Note that §4's trust boundary applies regardless** — the moment any repository content
   influences placement or secrets, it must be pinned to an immutable commit and authorized
   fabric-side. That is true today for `requires:` probes, which are already repository-authored.

---

# Part 2 — single-instance internal services (the operator's clarification)

The operator, voice-typed and lightly cleaned:

> it's an internal service we have a single instance of, that could conceivably be running
> wherever — a manifest saying how to start it and run it, so that when I close my laptop I'm
> still able to access it because it's running on my desktop or on proxmox or whatever —
> assuming some sort of script runs to update whatever routing info we need.

A **different and larger** question than Part 1. They also named **proxmox**, widening the target
class beyond the machines measured so far.

**Reviewed once, returned REQUEST_CHANGES with twelve findings, rewritten. The recommendation
moved from "here is the smallest version, and by the way maybe you don't need it" to "deploy it
on the stationary host; do not build fabric mobility."**

## 9. Measured ground truth (read-only, 2026-08-17)

| reading | value | consequence |
|---|---|---|
| `com.example.job-search` | in launchd, **`RunAtLoad => false`, not running** | the named service is dormant |
| `com.example.job-search-act` | **running, PID 1391, `KeepAlive => true`**, `ACT_PORT 8090` | launchd already gives it restart-always |
| what holds `*:8090` | **that service** — not `cockpitd`, correcting an earlier claim of mine | — |
| bind address | **`*:8090`, all interfaces** | the fabric's bind guard would **refuse** it; §14 |
| `job.example.com`, `cockpit.example.com` | both `203.0.113.40`, **alive, 3.3 ms on the LAN** | a stationary host already serves both names |

**A claim of mine to withdraw.** I said twice that these names were "stale" or "pointed at
nothing". Neither is supported. `203.0.113.40` answers, and **an A record pointing at a
stationary reverse proxy is not stale merely because a backend runs elsewhere.** I do not know
whether that host is the intended front door; that is a question for the operator, not a defect I
measured.

**What launchd already does, and what it cannot.** `KeepAlive` + `RunAtLoad` is restart-always on
one host. It cannot *move* a service. So the fabric's entire marginal value here is **placement
across hosts plus route convergence** — and §16 argues that neither has been shown necessary.

## 10. Three guarantees that the draft conflated

"Single instance" is not one property. It is three, with sharply different costs:

| guarantee | what provides it | what it does NOT give |
|---|---|---|
| **`replicas=1`** — one *desired* instance | a scheduler | any correctness property whatsoever |
| **at-most-one *authorized actor*** | coordination **plus a fencing token** | **literal process uniqueness** — the stale process may keep running, merely unauthorized. Only positive host fencing (STONITH, power, hypervisor stop) makes one *process* |
| **no duplicate external effects** | **application-level idempotency**, or a deduplicating gateway | — |

The services are named `-mail` and `-sweep`: they send and they act, so **two instances
double-send**, and the requirement is correctness rather than tidiness.

**The claim machinery does not provide any of the three.** `O_EXCL` + `pid_start` fences one
`job_id` on one host; a re-placed service is a **new `job_id`**, so the claim says nothing across
placements.

**And a TTL lease is not sufficient either** — the draft's central proposal, and it is wrong. The
old process can pause or partition, lose its lease, and then **resume after the replacement has
started**. Manual and conductor-initiated moves have exactly the same hole: operator intent does
not prove the old actor is dead. What actually works is a **monotonically increasing fencing
token that every consequential operation validates**, or positive host fencing — and for email
specifically, **an idempotency key the sending provider honours**, because "sent successfully,
crashed before commit" defeats a database outbox on its own.

**The k8s analogy overstated things and is withdrawn.** `Deployment(replicas=1)` is a *desired
replica count*, not a distributed-singleton proof: rolling updates deliberately overlap
instances, and a partitioned old pod keeps acting. Putting k8s under a runner would not resolve
double-send either.

## 11. Availability has to be defined before any of this can be chosen

Four requirements are being run together, and they cost wildly different amounts:

1. **survive closing the laptop** ← what the operator actually described
2. survive the workload *process* failing
3. survive one *host* failing
4. survive a network *partition*

(1) is satisfied by a stationary host. (2) is satisfied by launchd/systemd/Compose. (3) and (4)
are where leases, fencing, quorum and redundant ingress arrive, and **nothing observed so far
requires them.**

Correspondingly, `restart` and *failover* are different policies and the draft conflated them:
`restart_on_host` (supervisor, host alive) · `manual_relocate` · `automatic_failover`
(detection + fencing + placement + state + route convergence). Phase 1 can have the first without
committing the fabric to the third.

**`manual_relocate` is not "be careful" — it is this sequence, in this order, and a move that
skips a step is a move that may double-send:**

1. **Quiesce and disable the old supervisor** — stop it *and* prevent it restarting
   (`launchctl bootout`, `systemctl disable --now`), or the supervisor undoes step 2.
2. **Positively verify termination, or fence the host.** Verify the process is gone by pid and
   start-time, or stop the host/VM. **A stop request that timed out is not evidence of death.**
3. **Drain and migrate state, then validate it** — in-flight work finished or explicitly
   abandoned, the pending-send ledger accounted for.
4. **Advance the generation token.** Everything after this point is a new generation.
5. **Start the replacement** and wait for it to report healthy.
6. **Publish the endpoint by compare-and-swap** against the generation, so a late hook from the
   old instance cannot overwrite the new route.
7. **Verify the service through its front door**, not through the runner's own report.

**The old instance must never be restarted or used for rollback under its stale generation.** A
rollback is a new relocation, from step 1.

## 12. What Part 2 missed entirely: state

A *process* is easy to reschedule. Its **database, files, queues, certificates and pending-send
ledger** are not. Host-local state means a relocation either loses work or replays it; shared
state adds its own availability and fencing dependency. Any mobility proposal needs a state
contract first — stateless vs stateful, source of truth, volume ownership, backup/restore,
migration compatibility, in-flight draining, replay behaviour — and **selectors must express
access to the required state, not merely runtime capability.**

## 13. If mobility were built: the boundary, drawn properly

The draft's "fabric says WHERE, an operator hook says HOW" is the right *provider* boundary but a
**fire-and-forget post-start hook is too weak to implement Service semantics.** An old instance's
late hook can overwrite a newer route; a service can be called ready while its route still points
elsewhere.

The fabric would own an **endpoint-publication state machine** — service identity, a monotonic
generation token, desired endpoint plus health, compare-and-swap apply, acknowledgement and
retry, withdrawal and draining, reconciliation after a daemon or hook failure — while an operator
adapter owns *how* it is realised. DNS and proxy specifics stay outside the fabric; the ordering
guarantees do not.

**Routing, honestly, for one-machine tolerance:** a single reverse proxy **does not** provide it —
it moves the single point of failure to the proxy host. Real one-host tolerance needs redundant
ingress behind a movable virtual IP, or an ingress substrate that is not itself one machine.
**DNS is discovery with caching, not an atomic failover mechanism.**

## 14. The bind guard and routing are not reconciled

The service binds all interfaces today, which the guard refuses. If a proxy lives on a *different*
host it must still reach the workload, so loopback-only binding is impossible without a
runner-local tunnel. One ingress model must be chosen explicitly, and for the recommendation in
§16 **this proposal chooses one: bind an approved LAN/tailnet address on the stationary host, and
reach it directly through the existing static A record.** No proxy, no sidecar, no tunnel — the
workload and its front door are the same machine, which is precisely why the stationary answer is
cheap. An A record is *discovery*; the ingress model is "the service listens on an address the
guard permits and DNS names that address."

The other two models exist only if mobility is later built: a loopback bind behind a same-host
proxy, or an approved bind reached by a cross-host proxy. In every case the scheduler must publish
**the address the ingress can actually reach**, not an arbitrary `<addr>:<port>`.

## 15. Where it must refuse to go

No bin-packing, no autoscaling, no rolling updates, no service mesh, and no automatic
health-based failover — failover is exactly where partition-versus-death must be decided, and
deciding it wrong double-sends mail.

## 16. Recommendation: deploy it on the stationary host. Do not build fabric mobility.

The review's formulation is better than the draft's and is adopted:

> **A mobile singleton is the worst combination to build speculatively: mobility creates
> split-brain risk, while singleton side effects make split brain unacceptable. Until there is a
> demonstrated need to survive failure or maintenance of the stationary host, placement mobility
> is negative value rather than latent capability.**

So: **run these services permanently on the stationary host** (`203.0.113.40`, or a proxmox VM
they prefer), supervised by systemd or Compose, with the static A record as the front door — where
static DNS is an **advantage**, not a limitation. The requirement they stated, *"when I close my
laptop I'm still able to access it"*, is fully met by the service not living on the laptop.

**"Zero new machinery" would be too strong**, and the draft said it: relocation still needs
installation, secret placement, state migration, health monitoring, backup and restore, upgrade
procedure and possibly local ingress config. What the stationary answer avoids is **zero new
*distributed fabric* machinery** — no lease, no fencing token, no publication state machine, no
controller.

**Reconsider only when a failure domain is named**, not when it feels limiting: a stated
availability target and recovery-time objective, a scheduled-maintenance requirement, or a
measured cost of stationary-host outage. And if one-host tolerance does become real, **prefer an
existing HA substrate — Proxmox HA, or a small k8s cluster — over recreating cluster semantics
inside the fabric**, which is what the plan already says when it puts k8s *under* a runner. In
every case, duplicate suppression must be an **application invariant**, because no scheduler can
supply it.

## 17. What this asks of the operator

1. **Is `203.0.113.40` the intended front door?** If yes, most of Part 2 evaporates and the
   answer is "install the service there". I withdrew my staleness claim; this is the question
   behind it.
2. **Name the failure domain you actually want**, from §11's four. Only (3) and (4) justify any
   of §13.
3. **If mail/act duplication is unacceptable — and it is — make idempotency an application
   property regardless.** It is the only guarantee that survives partition, and it is worth
   having even with one instance on one host.
