# Concepts — Galaxy Brain

For a reader who has never seen this system. It explains what a job, a runner, a claim, and
federation are, and where the k8s analogy that shapes the vocabulary stops being true.

Authority: `docs/CONTRACT.md` is the interface; this file describes what it specifies and
why. Where the two disagree, the contract wins and this file is wrong. D-numbers cite
`notes/PLAN.md`; measured facts cite `notes/PROPOSALS-OQ1-3.md` §0.

---

## 1. The one-paragraph model

The operator owns several machines that are not interchangeable: a Mac laptop that roams and sleeps,
a Windows desktop with Premiere on it, and a LAN host or two beyond those. Work that could run anywhere is currently hostage to
whichever machine the operator happens to be sitting at. **Galaxy Brain is a job queue that lets a
piece of work name what it needs from a machine, and then run on a machine that has it.** A
conductor decides where each job goes; a runner on that
machine picks the job up, does it in an isolated git worktree, and reports the result. The
queue is not a service — it is events appended to a text file that each machine already
keeps, read by byte offset.

Everything else in this document is a consequence of three facts: **the machines are not
fungible**, **no machine may expose an execution surface to the internet**, and **the layer
that exercises judgment stays in one place.**

---

## 2. The three layers

### Substrate — one runner per machine

A **runner** is one long-lived daemon on one machine. It hosts two kinds of work:

- **pinned sessions** — tmux sessions welded to hardware or to a native application. The
  genuinely pinned set is small: willow (Premiere, Windows/Mac hardware), anything
  capture- or GPU-attached.
- **jobs** — a headless agent run (`claude -p` by default; §12) or a declared command, in an
  isolated worktree. Everything else.

Each machine that does work runs one `gbd`, the runner daemon, the Windows box included.

### Fabric — a job queue on the existing bus

Runners advertise **capability labels** (`os=linux`, `docker=true`, `premiere=true`). A
**job spec** names a repo, a commit, a prompt, and what it needs from a machine. The
conductor places the job; the assigned runner claims and runs it; the result lands on the bus
addressed to the requester. No new file format, no broker, no database. This repo is this
layer.

### Control plane — the conductor, unchanged and centralized

Plans, ledger, briefs, verification, judgment. **It stays centralized on purpose, and the
fabric must not dissolve it.** the operator's words: "I do find the conductor abstract layer to be
really useful currently despite needing refinement and more features."

The reason to keep arbitration central is evidence, not taste. On 2026-08-16 the fable fitter
bug was fixed by two agents kept deliberately **independent** and reconciled by an arbiter.
Independence is an instrument. A mesh of agents talking to each other manufactures consensus
and destroys that instrument, which is why standing agent-to-agent channels are rejected
until a problem demands them. The conductor's own state is entirely files plus the bus, which
makes it the most restartable component in the system — centralizing it costs less than it
looks like it should.

---

## 3. Why the machines can never be pods

This is the load-bearing constraint, so it goes early.

**There is no macOS container runtime.** Docker on a Mac is a Linux VM; it cannot run a
macOS process. And Premiere automation needs the native OS with a real window server and a
real GPU. So two of the operator's three machines cannot host a container that does their actual
work.

Therefore: **k8s semantics are in, k8s implementation is out.** The vocabulary — declare
what you need, let a scheduler match it, treat the workload as replaceable — is right and is
adopted. The machinery is not available on the hardware. k8s is an analogy and never a
dependency.

The door is left open in exactly one direction: if the `docker=true` Linux slice ever grows
enough to need real bin-packing, k8s slots **underneath one runner**. The job spec is the
interface, and nothing above the runner changes.

### The comparison table, with where each analogy breaks

| k8s | Galaxy Brain | where the analogy breaks |
|---|---|---|
| **Pod** | **Job** | A pod is a container with its own filesystem, network, and cgroup limits. A job is a **native OS process** in a git worktree. Its only isolation is the worktree and a filtered environment; it shares the machine's PATH, installed toolchain, and everything else the runner user can read. There are no resource limits at all. |
| **Node** | **Runner** | Nodes in a pool are fungible; **runners are not, and there is no pool.** One machine is a shared host also running unrelated workloads; the Mac holds the operator's composer and credentials; the Windows box holds Premiere. "Drain a node and reschedule" has no meaning here. |
| **Label selector** | `selectors:` | k8s has set operators (`In`, `NotIn`, `Exists`), weighted affinity, and taints. Matching here is one rule: **every selector key must equal the runner's label string.** Nothing else. And the labels are **not self-reported** — see §4. |
| **kubelet** | **Runner daemon** | The kubelet is *pushed to*: the API server tells it to start a pod. **No inbound route to a runner can cause execution or mutation** (D-10). The runner pulls its instructions from a bus it reads. Its entire inbound surface is an authenticated read-only bus fetch plus health. This inversion is a design property, not an implementation detail. It is not a security boundary on its own: a runner checks that its pinned conductor signed each job, but it sends its credential before it has authenticated the server it pulls from (the known issue in [SECURITY.md](../../SECURITY.md)). |
| **Scheduler** | **Conductor placement** | The k8s scheduler runs continuously and re-places pods on eviction, node loss, and resource pressure. **Placement here happens once, at dispatch, and is final** (§6). Nothing watches a placed job's machine afterwards. |
| **etcd** | **The bus** (append-only JSONL) | etcd is a replicated consistent store with watches, leases, and compare-and-swap. The bus is a **per-machine append-only text file** read by byte offset and mirrored in one direction. No consensus, no leader, no CAS, and **no global ordering across machines** — only per-machine file order. |
| **kubectl** | `gb` CLI | Built — see `docs/CLI.md`. |

Concepts with **no analogue here at all**, named so nobody reaches for them:

- **Deployment / ReplicaSet / desired-state controller.** `restart: never` is the only
  policy. Nothing reconciles a running job toward a spec.
- **Service, DNS, Ingress.** Jobs do not address each other. The mesh is rejected.
- **PersistentVolumeClaim.** The worktree is the whole story. It stays on the runner after
  the result event (that is where the artifact is), and nothing deletes it: `gb jobs archive`
  moves a finished job's records and names any worktree it left.
- **Namespace, ResourceQuota, RBAC.** A job is posted by the conductor, or by a session
  through the operator's admission envelope (`gb submit`), which on a single-user machine is a
  cooperative bound and an audit trail, not a security boundary (§11).
- **Horizontal autoscaling, eviction, preemption, priority classes.**

---

## 4. Capability labels versus `requires:` probes

Both exist, and each does something the other cannot.

**Labels** describe a machine, coarsely and stably: `os=darwin`, `os=linux`, `os=windows`,
`docker=true`, `gpu=true`, `premiere=true`. They live in **one authoritative file on the
conductor machine** — `state_home()/runners`, one `<fingerprint> <name> <k=v,k=v>` line per
runner — and they are **operator-verified claims from the out-of-band announce bundle. A
runner's self-report never overrides the file** (D-20). This is the reverse of kubelet
registration, and deliberately so: a machine that can name its own capabilities can lie its
way into work it should not have.

The cost of that choice is that labels are **hand-maintained**, so they must stay coarse or
they rot.

Two matching rules with sharp edges. **A missing label is a mismatch, never a wildcard** —
absence of a claim is not a claim, and the alternative's failure mode is a `docker=true` job
landing on the machine that has no docker precisely because nobody wrote the label down. And
**an empty selector set matches every runner**, which is safe only because the conductor must
also name an `assignee` and validate it: empty means "I do not care where", not "run
everywhere".

**One selector needs no label: `node=<name>`.** It is built in and matches the runner admitted under that name (the second
column of its `runners` line), so a job can be aimed at one machine without hand-writing a label that could drift from the
inventory. When a runner bears the name, the name decides: only that runner is eligible, and a stray `node=` label on
another machine cannot widen it. When nobody bears the name, a hand-set `node` label is still honoured (older fleets), and
when neither exists the job is recorded as `job-unassigned` with the reason `no runner named X`. Every other selector still
applies (`node=mac --select os=linux` fails on a darwin `mac`). **`host=` stays a connection key**, never a selector: a name is
not a host and an address is not a claim (see `CONNECTION_KEYS`).

**`requires:` probes** describe a *precondition*, precisely, and are checked on the machine
itself. Each entry is a shell command run via `/bin/sh -c` that must exit 0
(`command -v stockfish`, `python3 -c 'import chess'`).

Why both: a runner can lack `stockfish`, carry an old `python3`, or have no `node` on PATH,
and no coarse label can express any of that. A job placed on selectors
alone would satisfy every selector and then fail eight minutes in on a missing binary. The
probe turns that into `job-refused` naming the exact probe that failed, before a worktree
exists.

The honest cost: **one more field, and a spec author who forgets it gets the eight-minute
failure anyway.** What it buys is that the label file never degrades into a package manifest
that has to be re-verified by hand on every machine forever.

`needs:` is the third member of this family and works the same way — it names **credential
names** the job requires (`^[A-Z][A-Z0-9_]*$`), checked against the runner's `runner.env`
before a worktree exists. Names go on the bus. **Values never do.**

---

## 5. A job, and its full lifecycle

### The spec

A **job** is a spec plus its execution. The spec (CONTRACT §4.1) carries:

| field | meaning |
|---|---|
| `job_id` | `<yyyymmdd>-<hhmmss>-<6 hex>`, UTC. Sortable, greppable, filename-safe. It names the bus events, the claim file, the log file, and the worktree path. |
| `requester` | Who asked: `"conductor"`, or a session subject `fsession/<runner>/<name>` posting through the admission envelope (§11). |
| `assignee` | `{"name", "fingerprint"}`. The conductor decides this; the runner reads its own name. |
| `repo`, `ref` | `repo` is a git directory on the runner (never a URL). **`ref` must be a full 40-hex commit sha, never a branch.** A branch makes D-18's "checked-out commit == spec ref" a tautology that passes while proving nothing. |
| `prompt` / `prompt_file` / `command` | Exactly one non-empty. A prompt runs an agent; a `command` runs a declared argv (a suite, a build) under no agent at all. |
| `agent` | **Which agent runs a prompt job** — `claude` (the default, and what `""` means), `codex`, or any kind the registry knows. Meaningless on a `command` job and refused there. See §12. |
| `selectors`, `requires`, `needs` | §4. |
| `artifact` | Relative path the job must produce. No `..`, no leading `/`. |
| `timeout_s` | 1..86400. |
| `restart` | `"never"` in phase 1, and it means it. |

### The state machine

```
  the conductor                                        the assigned runner
  ─────────────                                        ───────────────────
  a spec is placed
        │
        ▼
  ┌────────────┐   no runner satisfies      ┌────────────────┐
  │ job-queued │ ─────────────────────────► │ job-unassigned │  terminal. recorded on the
  └────────────┘   every selector           └────────────────┘  bus, never silently
        │                                                       dropped, never executed
        │  the assignee finds its fingerprint on the bus            (D-20)
        │  ─────────────────────────────────────────────►
        │
        │                        probe `requires:`, check `needs:`
        │                        (before any worktree exists)
        │                                  │
        │                        fails ────┴────► ┌─────────────┐
        │                                          │ job-refused │  terminal. names the
        │                                          └─────────────┘  probe or the missing
        │                                                           credential NAME
        │                        all probes exit 0, all needs held
        │                                  │
        │                                  ▼
        │                        O_EXCL create jobs/<job_id>.claim
        │                                  │
        │            already exists ───────┴──► start nothing, emit nothing.
        │            (cursor replay, or a                 The claim is arbitration between
        │             second daemon)                      a runner and its own restarts.
        │                                  │ created
        │                                  ▼
        │                           ┌─────────────┐  worktree created at the spec ref;
        │                           │ job-claimed │  child spawned with stdout+stderr
        │                           └─────────────┘  going STRAIGHT TO A FILE
        │                                  │
        │                                  ▼
        │                           ┌─────────────┐
        │                           │ job-running │
        │                           └─────────────┘
        │                              │        │
        │      exit 0, artifact present │        │ non-zero exit, timeout,
        │                               ▼        ▼ or missing artifact
        │                        ┌──────────┐  ┌────────────┐
        │                        │ job-done │  │ job-failed │
        │                        └──────────┘  └────────────┘
        │                              │              │
        │                              └──────┬───────┘
        │                                     │  jobs/<job_id>.done is written FIRST,
        │  ◄──── read federation ─────────────┘  then the result event. The bus is never
        │        (§9)                            the only record of an outcome.
```

Reconciliation, on runner-daemon restart:

```
  for each jobs/<job_id>.claim with no matching .done:
        │
        ▼
  alive(pid, pid_start)?          ← BOTH must match. A bare pid is not enough:
        │                            pids are reused, and adopting a stranger's
        │                            process is worse than failing the job.
        ├── yes ──► ADOPT. Poll the pid, read the child's OWN log file, emit
        │           exactly one result event when it ends.
        │
        └── no ───► job-failed, citing the recorded pid and pid_start as evidence.
```

### Why the child's output goes to a file from the first instant

After a daemon restart the surviving child has been reparented to init and **is no longer
waitable** by the new daemon. So "adopt the still-running child" is only implementable if
its output was never in a pipe the old daemon held. The child writes to
`jobs/<job_id>.log` (0600, `O_APPEND`) from the first instant; adoption means poll the
pid, read that file, emit the result once.

This is the one place PLAN D-10 asserts an outcome without requiring the thing that makes it
possible. The contract requires it (§4.3).

**The promise, stated exactly: at most one attempt, never silent duplication.** A crash after
the claim and before the start is zero executions plus an honest `job-failed`. Delivery is
at-least-once; execution is at-most-once. Replaying the cursor from zero starts nothing.

The cost of the log file is named rather than hidden: it is the **one surface where a leaked
credential value could linger**, since it has to persist for adoption to work. It is 0600
under the job directory, and the acceptance canary scan (T6.4) searches it explicitly for
both the raw value and its base64. **It is NOT pruned** (corrected 2026-09-27): nothing in `galaxybrain/` deletes a job
log and there is no delete API (`API.md`), so a log persists until someone deletes it by
hand. This said "with a fixed retention" / "retention-pruned"; no code ever did. The
host-b key exposure of 2026-09-16 is the case where that difference matters.

---

## 6. Placement at dispatch only

**The conductor chooses a runner once, when the job is dispatched. Nothing re-evaluates that
choice afterwards.** There is no continuous reconciliation loop, no controller comparing
observed state to desired state, no eviction.

The conductor's placement duties, in order:

1. Compute eligible runners: every `selectors` key must match the inventory labels.
2. Validate that the chosen `assignee` itself satisfies every selector — a spec that names
   an ineligible assignee is refused at placement, not at run time — and, once any peer is
   admitted, that it is an admitted one: a machine not admitted cannot claim from this bus.
3. If nothing is eligible, record **`job-unassigned` on the bus** and stop. Never silently
   dropped, never executed (D-20).
4. For an agent job, refuse to place it on a runner **whose agent auth expires inside the
   job's `timeout_s`, or that could not be measured** — judged from that runner's own
   `/api/health`, which `gb post` fetches. This one began as a measurement: on 2026-08-17 one
   runner's Claude OAuth record showed a refresh expiry of 2026-08-09 and no part of the plan
   knew (CONTRACT §6 tells the rest: that machine was working with an emptied record, which
   now reads `unverifiable` and is permitted). The check turns a 3am auth failure into a
   placement refusal that names its reason.

What this costs, plainly:

- **The conductor must be up for a placed job to start.** Placing is a local `gb post` on the
  conductor; the runners then pull its bus from the conductor's `gbd`. One point of dispatch.
  That cost is already paid — nothing dispatches without the conductor today.
- **Placement is final. A job assigned to a machine that then dies waits for a human**,
  because `restart: never` means what it says.

Why no reconciliation loop: `restart: always` is the cockpit sweep generalized, and it gets
added when something actually needs it, not before. A reconciler that can restart work is
also a reconciler that can start work twice, and at-most-one-attempt is the property the
whole claim mechanism exists to protect.

---

## 7. Ephemerality means restartable-from-spec, never live migration

A job is disposable. If it dies, the correct recovery is **to run the spec again from the
beginning** — not to move a running process somewhere else.

k8s works the same way: it kills and reschedules; **it does not migrate.** Live migration of
anything is explicitly out (CONTRACT §8).

Sessions get their durability from the same idea. A brief already *is* a restart spec:
orchard survived two `/clear`s in one day on its brief. The proven prototype of the job
shape is the fable fitter agent (2026-08-16) — spawned into an isolated worktree, worked,
reported, vanished.

---

## 8. The worktree law

**Standing fabric law (D-14): jobs work in worktrees; only the interactive session merges.**

- The **runner** creates the worktree. A spec cannot opt out; there is no field for it.
- The worktree path contains the `job_id`, so an outside `ps` can bind a running process to a
  posted spec without trusting anything the runner says about itself (D-18).
- The worktree is checked out at the spec's 40-hex `ref`, and the checked-out sha is verified
  against it.
- The worktree stays on the runner after the result event, with the artifact in it; nothing
  deletes it (`gb jobs archive` moves the records and leaves it).

The disease it prevents has a name: a host-a job and the laptop session writing the same
git and build state, producing divergent artifacts and a day of wrong explanations. The law
exists at spec level *before* any job that could break it, and the first proof is
deliberately report-only, so nothing merges.

---

## 9. Read federation, and what it costs

Every machine appends **only to its own** `events.jsonl`. Nobody writes to anybody else's
bus. The conductor-side daemon **mirrors** remote buses into its own (D-12).

How a mirror works:

- Fetch the peer's bus over an authenticated read-only GET, by **byte offset** —
  `GET /api/bus?from=<offset>`, `Authorization: Bearer <token>`. The same offsets
  `bus.read_from` uses; there is no second notion of position.
- A mirrored line is the source line's JSON with two keys added: `origin` (peer name) and
  `origin_offset` (that line's first byte in the source file).
- **Identity is `(origin, origin_offset)`.** Loop prevention is by construction: **if a line
  already carries `origin`, it is never mirrored again.**
- Dedup is a comparison, not a set: the cursor record carries `last_mirrored_offset` and the
  mirror refuses any line whose `origin_offset` is not strictly greater. Monotone offsets
  make exactly-once one integer compare, with no in-memory set to bound.
- The per-origin cursor is written temp-and-rename **after** the mirrored lines are flushed,
  so a crash re-mirrors rather than loses.

**One sharp edge.** `bus.read_from()` silently resets to 0 when the file shrinks below the
cursor. That is correct for a local UI reader and **wrong for a mirror**: after a rotation
every replayed line would present an already-seen `origin_offset`, the monotone rule would
reject all of it, and every post-rotation event would be lost in silence. So the cursor record
also stores the origin's size at cursor time; an observed shrink emits **`federation-reset`**
for the operator and **stops** mirroring that origin rather than guessing. A bus file that
was **replaced** stops it the same way, by its **generation** (an identity minted with the
file, `events.jsonl.generation`), whatever the sizes say. Phase 1 additionally forbids rotation
outright — the bus is append-only forever; sealing a full one on purpose is `docs/TASKS.md`
task 15.

**What read federation costs: only the federated reader sees remote events.** A requester on
machine A cannot see machine B's results unless A federates B. That is fine while the
conductor is the only requester — and it is precisely why sessions-as-requesters stays gated.

**The seam, named and not solved.** When sessions become requesters, the choice is
every-machine-federates-every-machine (n² cursors) or the conductor **relays** results toward
the requester. The second is cheaper and already implied by "results addressed to the
requester", but it collides with the never-re-mirror rule. The resolution will be two verbs:
a **mirror** is verbatim and origin-stamped; a **relay** is a new local event that *cites* the
original identity. Whoever un-gates sessions-as-requesters should read this paragraph first.

---

## 10. The security boundary, and the attach/detach split that follows

### The boundary

> **Known issue, under repair ([SECURITY.md](../../SECURITY.md)):** a machine sends its credential before checking who answered at a
> peer's address, so a server there can capture it. It cannot hand a runner work: a runner runs a job only when the
> conductor it pinned has signed it. Until the fix ships, do not rely on the items below as a boundary across
> machines: keep to one machine, or carry federation over SSH tunnels (or WireGuard, or Tailscale).

- **The trusted LAN only. No public exposure.** Enforced in code, not documented as a wish
  (CONTRACT §16.1, settled 2026-08-17): the bind guard permits loopback always, plus any CIDR
  the operator has declared in `trusted-networks`, and **raises `BindRefused` for `0.0.0.0`,
  `::`, and any globally-routable address. No flag overrides it.** Reaching that LAN from
  outside it is the operator's own WireGuard, set up independently of Galaxy Brain. An earlier
  design scoped this to a tailnet instead; that is superseded (CONTRACT §16.1-OLD).
- **No inbound route causes execution or mutation.** The runner fetches instructions; no request
  *to* it starts work. It checks what it fetches: a job, a cancel or a session
  request runs only with a valid signature from the conductor the runner pinned. The open known
  issue above is the credential, which leaves before the server is authenticated.
- **Admission is the operator's own act.** Each machine generates its keypair locally
  (`state_home()/peer/`, key 0600, **the private key never leaves the machine**). Announce is
  an out-of-band bundle — fingerprint, machine name, label claims — that the operator carries and
  verifies themselves, because no network step exists before admission. Admit is the operator's
  `gb admit`, which appends a line to `admitted-peers`. Removal is `gb revoke`; the next
  request refuses.
- **The bearer is defence in depth and nothing more.** It is a per-node credential, one per
  direction and revocable (the fleet's shared token only while the legacy switch is on): it
  authenticates the caller to the runner, nothing authenticates the runner to the caller,
  and without TLS it is replayable by anyone on the path. Over the trusted LAN the path *is*
  the LAN and that is acceptable. Over the public internet it would not be — which is the
  strongest technical argument for keeping the bind guard unconditional, independent of
  anything else.
- **No secret value ever goes on the bus, in a log, in an artifact, or in an error string.**
  The bus is replayed forever in front of anyone.
- **`Unreachable` is never a job failure.** The laptop sleeps and roams by design; the first
  proof requires the lid closed mid-run. A runner that cannot reach the conductor keeps
  working and queues its results on its own bus.

### The attach/detach split

The operator needs the cockpit to attach to and detach from sessions running in the fabric. The
standing constraint is that **no runner exposes keystroke entry off-box.** Both hold, by
splitting attach in two (CONTRACT §7):

- **Cockpit attach is read-only.** A detachable stream of a fabric session's output (tmux
  `pipe-pane` into a ring buffer, served as SSE or chunked). **Attach and detach are observer
  lifecycle only** — `session-attached` and `session-detached` say that someone started or
  stopped *reading*. No route accepts input. This is what the cockpit visualizes.
- **Human attach is the operator's own credentialed hands**: `ssh -t <runner> tmux attach`. Not an
  exposed API route, not the fabric typing into anything.

Writing into a fabric session over the network stays **unbuilt** in this layer: no runner route
accepts input (the screen route added since, `GET /api/sessions/<name>/screen`, is read-only). Brainstem's
remote typing, through each machine's own stemd and its own gate, is designed, built and off by default
(`brainstem/docs/REMOTE-SEND.md` in the repository). Wave 2 builds only the read-only half. **Do not
add an input parameter "for later."**

---

## 11. What phase 1 does not do

A labelled list, from CONTRACT §8, so nobody helpfully adds one of these. It is kept as phase 1 wrote it;
three rows have moved since, and say so in **Since**.

| not built | why |
|---|---|
| **Sessions as requesters** | The authorization question is unanswered, so `requester` must be the literal string `"conductor"` and anything else is refused at parse. This is a wall, not a policy. There is no disabled code path pretending otherwise. **Since:** a session subject `fsession/<runner>/<name>` is accepted as a requester (the narrow OQ4 amendment); `spec.parse` checks only its format, and what it may post is the admission envelope's job (`galaxybrain/envelope.py`, CONTRACT §4.1). |
| **Containerized orchard** | Open question. The pipeline is containerizable onto any `docker=true` runner (python/stockfish/ffmpeg/API calls) and is pinned today only by habit and credentials — but that is a plan, not a build. |
| **The Windows runner** beyond a jobs-only shape | Open question, scoped to willow's validation needs. No tmux there. **Since:** Windows runs interactive sessions through psmux, a tmux-compatible multiplexer; feature by feature in the repository's `docs/WINDOWS.md`. |
| **Live migration of anything** | Ephemerality means restartable from spec (§7). |
| **A mesh of agent-to-agent channels** | Rejected until a problem demands it. Independence is an instrument (§2). |
| **Write federation** | Every machine appends only to its own bus (§9). |
| **Any UI** | The cockpit's UI half is explicitly not this repo's to build. `docs/EVENTS.md` is the interface it consumes. **Since:** still true of this layer; the UI lives in brainstem (its bundled UI and operator console) and minds-eye. |
| **Stateless consults** (a fresh `claude -p` in a target project's context) | A possible later primitive, separable, read-only in spirit. Deferred, not rejected. |
| **k8s as implementation** | §3. Revisit only if the `docker=true` Linux slice grows to need real bin-packing. |

---

## 12. Agent-agnostic by construction

**The platform schedules *agents*, not one vendor's agent.** "Run this prompt somewhere that can
run it" is the fabric's job; *which* coding agent executes the prompt — Claude, Codex, the next
one — is a property of the job and of the runner, not a truth wired into the platform. This was
true mechanically from the start (a `command` job already runs any argv, so `codex exec …` ran on
day one) and is now first-class for **prompt** jobs too.

Three things make it real, and they are the *same* three the platform already had for Claude,
generalised past one name:

1. **A pluggable registry** (`galaxybrain/agents.py`). Each agent kind is one entry declaring
   three facts placement needs: how to **invoke** it non-interactively in a worktree, how to
   **probe** its presence and auth on a runner, and how to **judge** a target's reported auth for
   a given job. Adding an agent is adding one entry; nothing else in the fabric names a vendor.

2. **Auth is measured per kind, judged at placement.** A runner's `/api/health` (and its
   `runner-health` on the bus) carries an `agents` block — `{kind: {present, auth}}` — beside the
   Claude-specific `agent_auth`. The conductor **refuses to place a job on a runner where its
   agent is absent or unauthed, naming the reason** ("codex is not present on this runner; install
   the codex CLI, or select a runner that has it"). This is CONTRACT §6/§16.14's discipline —
   *measured on the runner, judged on the conductor, an unmeasured agent is never approved* —
   applied to every kind, not just Claude.

3. **The smallest possible spec surface.** A prompt job gains one optional field, `agent:`
   (`""` → `claude`, so every spec written before this keeps its exact meaning and hash-shape).
   No new job kind, no parallel pipeline. `gb post --agent codex …`, or `agent: codex` on a
   job in `.fabric.yml`. A `command` job needs nothing — it already names its own argv — so
   setting `agent` there is refused as a confusion rather than silently ignored.

**Claude carries zero regression.** The claude path is byte-for-byte what it was: the argv the
registry produces for `claude` is exactly `claude -p <prompt> --permission-mode acceptEdits`, and
the claude auth gate is the unchanged `creds` verdict on the top-level `agent_auth`. Agnosticism
was added *beside* the proven agent, not by rewriting it — the one policy constant
(`acceptEdits`) is named once and asserted equal to the registry's in the tests.

What this is **not**: it is not a promise that any agent runs any prompt well, and it is not a
sandbox. Placement guarantees the agent is *present and authed* where the job lands; whether the
prompt suits that agent is the author's call, and the isolation is still the disposable worktree
(§8), the same for every kind.

---

## 13. Glossary

| term | meaning |
|---|---|
| **bus** | A per-machine append-only JSONL file, one event per line, read by byte offset. Resolves to `$GB_BUS` (`$FABRIC_BUS` accepted as a fallback), else the cockpit's `events.jsonl` if this machine has a cockpit, else `state_home()/events.jsonl`. |
| **claim** | `jobs/<job_id>.claim`, created `O_CREAT|O_EXCL|O_WRONLY`. Records `job_id, pid, pid_start, started_at, worktree, assignee, spec_sha256`. Arbitration between a runner and its own restarts — not between runners. |
| **conductor** | The control plane. Plans, places jobs, mirrors remote buses, exercises judgment. One of them, centralized. |
| **done record** | `jobs/<job_id>.done`, written **before** the result event, so the bus is never the only record of an outcome. |
| **federation** | One-directional mirroring of a remote bus into the local one, by byte cursor, identity `(origin, origin_offset)`. |
| **fingerprint** | `SHA256:<base64>`, ssh-style, of a machine's public key. The key in `admitted-peers` and `runners`. |
| **job** | One spec, one execution attempt, one worktree, one log file, one terminal event. |
| **`pid_start`** | The process start time — Linux field 22 of `/proc/<pid>/stat`, darwin `ps -o lstart=`. What makes a claim reuse-proof; a bare pid is not. |
| **runner** | One daemon on one machine, hosting pinned sessions and jobs. |
| **selector** | A `k=v` requirement in a spec. All of a spec's selectors must match the runner's inventory labels. |
| **`state_home()`** | `$GB_STATE` (`$FABRIC_STATE` accepted as a fallback), else `~/.fabric`. Deliberately not `~/.cockpit`: a runner machine has never heard of the conductor. |
| **worktree** | `jobs/<job_id>/`, a git worktree at the spec's ref. Where the job works. |
