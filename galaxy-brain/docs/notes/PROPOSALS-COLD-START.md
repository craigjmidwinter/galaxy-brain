# Proposal — COLD START

Design only. Named pass, sequenced **after first-proof** (`ROADMAP.md`). The operator's requirement,
verbatim:

> restart my machine, connect to the fabric, continue the work.

Reviewed once by Codex, **REQUEST_CHANGES with fifteen findings**, three of them factual errors of
mine. This is the rewrite. The headline correction: **"the director comes back knowing what every
project was doing" is narrowed to what is honestly achievable — the last durable *checkpoint*, its
age, and its stated uncertainty — because a brief-only director cannot know post-reboot reality,
only the last thing that was written down.**

## 0. Measured ground truth (this machine, read-only 2026-08-17)

| reading | value |
|---|---|
| live tmux sessions | **11** |
| **real projects** | **9** — `agent-fabric cc-cockpit orchard user-site getvect job-search willow-toolbox audio-studio wayfinder` (11 minus `conductor` = the director, minus `the operator` = a scratch shell). *The draft said 10; that was an arithmetic error the review caught.* |
| briefs | all 9 projects have `briefs/<name>.md` |
| plans | 7 `*.yml`; `job-search` and `audio-studio` are brief-only |
| ledger | `~/.cockpit/ledger.md`, 216 lines |
| launchd today | **`com.the operator.cockpitd` loaded and running** (pid 69178) — a precedent and a coexistence to manage |

**The canonical artifact this pass produces is a migration manifest, not a prose count** (finding
3): one row per session — name, role, brief path, optional plan, repo, disposition — generated and
checked, so acceptance tests against data, not against a sentence.

## 1. The recovery-point objective, stated first because everything depends on it

The draft hand-waved *"the brief covers this if it was written"*, which means "we lose everything
since some unspecified manual checkpoint" — not a recovery design (finding 2). So COLD START
defines an **RPO**:

> **Per project-consumer: every transition whose checkpoint write has been fsync'd survives; at
> most the one transition in flight *for that project* at reboot needs reconciliation.**

The bound is **per project-consumer, not global** — projects are independent, so "the single
in-flight transition" is one *per project*. **That bound is only justified if transitions for one
project are serialized** — a project-consumer applies one transition at a time, so there is exactly
one in flight to reconcile; concurrent transitions within a project would break the claim, and are
therefore forbidden.

"Survives" is non-circular because the commit protocol is named, and **`fsync` alone is not it** —
overwriting a checkpoint file in place can tear it and destroy the previous good copy. The protocol
is **atomic**: write the new checkpoint to a temp file → `flush` + `fsync` the file → `rename` over
the old one → `fsync` the containing directory. A crash at any point leaves *either* the old
checkpoint *or* the new one intact, never a torn one. A transition survives **iff its checkpoint
completed that protocol before the crash**; the one that did not is by definition the in-flight one.
Checkpointing is **synchronous at every relevant transition** — a delegated action completing,
before awaiting the operator, after a recorded external effect — never deferred.

Achieving that needs **structured checkpoints, not brief mtime** (finding 5). Each project carries
a checkpoint — `checkpoint_at`, last-incorporated bus event watermark, last completed action,
active action, pending external effects, repo fingerprint (`branch`/`HEAD`/dirty), and explicit
**unknowns**. "Freshness" then means *checkpoint coverage*, not file age — a recently-touched brief
can be semantically stale and an old one complete, so a timestamp proves nothing.

**This is the meeting point with the operator's side.** He is auditing the sessions' *unwritten* state;
this pass makes the *written* state a structured checkpoint. The two meet at the watermark: the
director reports, per project, the last event it incorporated and what it flags unknown — and
The operator's audit fills or confirms the unknowns.

## 2. What actually survives a reboot — corrected, because the draft was wrong

Finding 4: the draft claimed unsaved worktree state does not survive. **False.** A reboot flushes
and kills processes; it does not wipe the disk. So, separated properly:

| state class | survives reboot? | recovery |
|---|---|---|
| committed git | yes | read at `HEAD` |
| **dirty worktree — uncommitted tracked edits, the index, untracked files on disk** | **yes** | a restarted manager sees the **working tree**, not just `HEAD` — and must **capture branch/HEAD/index/worktree/untracked/submodules before acting**, or it risks overwriting surviving work |
| **application memory only** — process heap, a session's in-RAM turn context | **no** | gone; the brief covers it if written |
| **kernel-buffered, un-fsync'd writes** | **usually yes** on an *orderly* shutdown (the OS flushes), **no** on a hard crash / power loss | *ambiguous*; reconcile against the fsync'd checkpoint |
| **on-disk temp files** | **frequently yes** (persist until cleared) | present but not authoritative; ignore unless a checkpoint references one |
| **editor recovery / autosave** (`.swp`, autosave) | **often yes** | a nominally "unsaved" buffer may be recoverable — do not assume lost, do not treat as authoritative |
| in-flight turn context (what a session was "thinking") | **no** | the brief covers it *if written*; the delta since the last checkpoint is the loss |
| the tmux session, panes, scrollback | **no** | pane logs are history, not resumable state |
| **queued / claimed-but-unacknowledged events, pending asks, subprocesses, leases, port-forwards, claude resume ids** | **varies** | each gets a row in the recovery matrix (§2.1) |

### 2.1 The recovery matrix

| state class | durable location | checkpoint boundary | ambiguous-completion | reconciliation | loss accepted? |
|---|---|---|---|---|---|
| in-flight turn context | — (RAM) | — | n/a | re-read brief | **yes** — delta since checkpoint |
| dirty worktree | repo on disk | continuous (fs) | n/a | capture branch/HEAD/index/untracked before acting | no |
| queued/claimed unacked events | bus + `.claim`/`.done` | on write, fsync'd | claim with no done → §3 | pid+pid_start liveness, adopt or fail | no |
| pending asks | ledger (CAS) | on ledger commit | an answer that may have committed | ledger watermark; renderer reconstructs | no |
| **external side effects** (job posted, mail sent) | an **intent record written *before* the effect**, then the result event after | intent fsync'd *before* attempting; result after | **the dangerous row** | see below | no |
| subprocesses / leases / port-forwards | — | — | n/a | recreate from spec | yes |
| tmux panes / scrollback | pane logs (history) | — | n/a | none; not resumable | yes |
| claude resume ids | only if in the checkpoint | on checkpoint write | n/a | if unstored, respawn fresh from brief | yes if unstored |

The dangerous row is external side effects, and the draft got its ordering backwards. **Recording
the event only *after* the effect leaves an undetectable crash window** between "mail sent" and
"we wrote that it was". So the order is inverted: **persist an intent record with an idempotency key
*before* attempting the effect**, fsync'd, then perform it, then record the result. On recovery, an
intent with no result is the ambiguous case — and it is resolved by a **definitive probe** where the
downstream system offers one (did the job id appear on the bus? did the provider accept the
idempotency key?), and **otherwise marked `uncertain`/manual and surfaced to the operator — never replayed
blindly**, because a replay is exactly the double-send. An idempotency key only helps if it reaches
a system that enforces it; when it does not, honesty is the only safe move.

## 3. Crash consistency, which is more dangerous than lost context (finding 11)

Session creation is `pull → validate → check needs → run requires → create`. A reboot between any
two stages can lose the request or **repeat a side effect** (`requires` run twice, a duplicate
session). So the pull loop persists a state machine — `received → validated → prerequisites-running
→ ready → created → acknowledged` — every transition idempotency-keyed, with a reconciliation rule
per stage. This is a hardening of the already-wired §16.28 pull path, and it is the part of COLD
START that protects correctness rather than convenience.

## 4. Deliverable 1 — `fabric up`, and the launchd reality

`fabric up` is an **idempotent reconciler** (finding 12), not a fleet-spawner:

1. verify/kick the installed `fabricd` service and **wait for readiness** — an actual health
   request through the fabric surface, not `launchctl print` (finding 9: launchd knowing the job
   ≠ the socket bound and the director able to connect);
2. create **exactly one** director from a **versioned director spec** (§4.2) under a singleton lock;
3. load the project inventory (the manifest);
4. report, per project, the checkpoint and its uncertainty;
5. **managers stay lazy** — one starts only on a new manager-addressed event *after the recovery
   watermark*, or an explicit drill-in. Replayed historical traffic must not spawn the fleet
   (finding 12).

### 4.1 launchd, done correctly (findings 7, 8)

- A **`LaunchAgent` comes up after login, not at machine boot** — so "auto-start on reboot" for a
  user agent means "after the operator logs in", and the acceptance must say so. Installed in
  `~/Library/LaunchAgents`, unique label, `bootstrap gui/<uid>`, enabled, **absolute exec paths, a
  defined working dir and environment, no dependence on shell rc files.** (A pre-login
  `LaunchDaemon` in `/Library/LaunchDaemons` is the alternative, and it must then solve
  home-dir/keychain/user-session access deliberately — heavier, and probably not what the operator wants
  for an interactive-adjacent tool.)
- **The bind guard + `KeepAlive` interaction can strand fabricd** (finding 8): if the tailnet is
  not up at login and the daemon exits *cleanly* because it refuses to bind, "restart only on
  failure" never retries; if it exits *non-zero* it flaps. **Fix: fabricd stays alive in a
  waiting/degraded state when it cannot bind, and binds when the interface appears** — network
  readiness at login is inherently racy, so waiting is the daemon's job, not launchd's.

### 4.2 The director bootstrap contract

The director is a versioned spec, not "its own brief" waved at:

```
director_spec v1: { version, identity: <peer fingerprint>, cwd: <conductor dir>,
                    registry: <the project manifest path>, tmux_name: "director",
                    brief: briefs/conductor.md, requires: [<preconditions>] }
```

- **Inputs validated before any tmux is created:** the registry resolves, the brief exists, claude
  auth is present (§6 `agent_auth`), the cwd exists. A missing input is a named refusal, not a
  half-started director.
- **Singleton lock:** `state_home()/director.lock`, `O_EXCL`, recording pid + `pid_start` (the
  claim pattern reused). A **stale owner** (lock present, pid dead or start-time mismatched) is
  reclaimed exactly as job claims reconcile — **race-safely**: reclaim is itself an `O_EXCL`
  create of a replacement lock, so two concurrent `fabric up`s cannot both win. A **live** owner
  makes a second `fabric up` a no-op that reports the running director rather than spawning a rival.
- **Compatibility:** an unknown `version` is refused with the version named, never best-effort
  parsed — the director is the one session a wrong guess corrupts the whole fleet through.

## 5. The bus must be shown durable before the director trusts it (finding 6)

"Federated/mirrored" is not "durable". Before the director reports "last bus state" as truth, the
authoritative journal needs a named commit point (fsync), event ids, ordering scope, a replay
cursor, retention, and duplicate handling — designed concretely on top of what
`bus.py`/`federation.py` already have:

- **Store & commit point:** `events.jsonl` is the journal; the commit point is an **`fsync` after
  the append**. Today `bus.append` writes without fsync — that is the single change the RPO
  requires, and an event is "durable" only past it.
- **Ordering & ids:** byte offset is the order; `(origin, origin_offset)` is the cross-federation
  identity *and* the dedup key (already built).
- **Publish/ack:** a consumer's cursor advances only after it acts (read-first-act-ack-last,
  already the rule); the director's **incorporated-watermark** is that cursor.
- **Truncated-tail recovery — and it needs one more step than the draft implied.** `read_from`
  leaves a half-written trailing line for a *reader*, but a later `append` would concatenate onto
  that partial line and produce a corrupt record. So **recovery on startup truncates the journal to
  the last complete newline-terminated record before the first new append** — the partial tail is
  discarded (it was the un-fsync'd in-flight transition), and appends resume from a clean boundary.
  Cursor and checkpoint files persist via the **same atomic temp→fsync→rename→dir-fsync protocol**
  as §1, not a bare write.
- **Retention:** append-only forever in phase 1 (2.19 MB after months), so no cursor-vs-retention
  race.

So "up to date" is the incorporated-watermark — a concrete offset, not a vibe.

## 6. Coexistence with cockpitd — unsafe until ownership is defined (finding 10)

Different labels and ports fix process/bind conflicts, **not** the shared `~/.cockpit` bus. If both
daemons consume `session-requested` they can double-execute `requires`, create duplicate sessions,
acknowledge each other's events, or form a federation loop. **Fix: an explicit migration mode —
one daemon is the sole writer and session-request consumer, the other read-only — with rollback
criteria for the cutover.** This is the single most likely way COLD START corrupts something, so it
is a gate, not a footnote.

## 7. Acceptance — objective, not self-reported (findings 1, 15)

The draft's acceptance was "the director prints ten plausible summaries", which proves nothing.
Made objective:

1. **Before reboot:** plant a distinct expected fact and an event watermark in every project
   checkpoint. Record the current boot id.
2. `sudo reboot`. Log in.
3. Confirm `fabricd` is up **without the operator manually starting it** (logging in is required for a user
   `LaunchAgent`, §4.1) — via a real health request, and assert the persisted **`kern.boottime`**
   changed, so the test cannot pass without a real reboot.
4. `fabric up`.
5. Assert: exact project membership matches the manifest (all 9); each project's checkpoint id and
   planted fact are recovered; each reports its next action and its **uncertainty flags**; **no
   managers were eagerly spawned**; and at least one lazily-started manager recovers on a
   post-watermark event.

**Acceptance is "reports the last durable checkpoint, its age, and its known uncertainty" — not
"knows the true pre-reboot state"**, because the latter is not achievable from durable state alone,
and claiming it would be the dishonesty the whole fabric is built against.

## 8. What this asks of the operator

1. **Confirm the narrowed acceptance:** the director reports the last durable checkpoint + age +
   uncertainty per project, not omniscient pre-reboot state. Everything real follows from this.
2. **The coexistence cutover (§6):** fabricd and cockpitd side-by-side with one sole-writer, or a
   clean cutover — their call, because it is the risky one.
3. **launchd model (§4.1):** user `LaunchAgent` (after-login, simpler) vs pre-login `LaunchDaemon`
   (heavier). The literal ask ("restart my machine… continue") is satisfied by the LaunchAgent if
   "restart and log in" is acceptable.
4. Note that the checkpoint discipline (§1) is what makes their unwritten-state audit and this
   durable-state pass meet at one watermark.
