# Cockpit / fabric rebuild — plan of record

Status: draft v4 (final round), 2026-08-17. Author: planning lead. Round-1:
all 16 findings conceded. Round-2: six remaining findings resolved per
arbitration (ask protocol, at-most-one attempt, instantiated binding chains,
route invariant, admission bootstrap, label placement). The operator's C-1–C-4
answers folded in. The conductor commits after convergence.

## 0. Scope

**What this is.** One plan covering both halves of the rebuild: the cockpit half
(GROUND-UP made real: doorbell deletion, conversation/bus separation, glance
view, primitives surfacing, native shell, katra read-side) and the fabric half
(`docs/PLAN-OF-RECORD.md`, formerly README.md: runner + job queue on the bus,
first proof on host-a). The two
halves meet at the bus and neither blocks the other.

**What this is not.** Not a rewrite: cockpitd (2,890 lines), the bus format,
the gated write queue, the footer taxonomy, and the web UI survive; every
workstream modifies or deletes named parts of them. Not katra write-coupling
(GROUND-UP M5, gated behind the hygiene pass). Not the SDK-headless conductor
(§8.2 — the conductor stays a tmux session; WS4's investigation feeds that
question, nothing here builds it). Not sessions-as-requesters, containerized
orchard, or the Windows runner (OPEN-QUESTIONS 4–9, gated behind the proof).

**Operating constraint.** The fleet is live throughout. Every task ends with the
system whole: daemon selftest green, real fleet served, no flag day. Where a
change is risky it ships dark beside the old path and cuts over behind a gate.

**Ground truth** (verified against the tree): cockpitd already carries
`/api/transcript` + a transcript chat panel, `/api/work` + a katra work-axis
panel, and `--rig`; a `Doorbell` class rings through the gated queue but at
event-time, carrying names; `cockpit-ring` (with `--no-daemon`),
`cockpit-home`/`focus`/`mirror`, and `cockpit-send`'s direct-tmux fallback
still exist. "Exists" is not "proven": the transcript path's `/clear`,
sidechain, paging, and fallback behavior has never had a real acceptance run
— WS2 supplies the full battery rather than assuming it.

---

## 1. Decisions made

**D** = decided here (one-line rationale each). **C** = genuinely the operator's, §1.1.

1. **D — Drain nudge condition and mechanism.** The `Doorbell` class is
   **deleted** — no event-watching abstraction survives to regress into
   per-event pushes. Unread detection is daemon state read from two files it
   already owns: *unconsumed = bus size − the conductor's own
   `~/.cockpit/events.cursor`*. The drain loop enqueues the fixed line
   `cockpit-event: drain` (collapse key `drain`) iff *unconsumed > 0 ∧
   conductor footer = `prompt-idle` ∧ ≥ 60s since last nudge*. Rationale: the
   ring only ever meant "cursor is behind"; the cursor file measures exactly
   that.
2. **D — `cockpit-ring` is deleted entire**, including `--no-daemon`; the
   sweep's ring path with it. Rationale: one implementation per dangerous fact
   — the direct path is the last guard-copy outside the daemon.
3. **D — Conversation surface = the conductor's transcript, event turns
   suppressed.** User-role turns matching `^cockpit-event: ` (and the legacy
   ring patterns, for history) render as a collapsed telemetry marker, never
   chat. Rationale: gap 1 is a rendering separation; the transcript is already
   the source.
4. **D — Asks are a protocol, not a convention (gap 1's strongest form).**
   One mint path: the conductor creates every actionable ask through a
   single daemon op (`cockpit-ask`: atomic ledger append + bus event) that
   returns a machine-recognizable id; the reply surfacing the ask to the operator
   is composed only after the mint returns and references it as
   `[ask:<id>]`. Direct ledger edits for new asks cease; dismissal is a bus
   event carrying the id. A **turn auditor** in the daemon checks every
   conductor turn: ask-shaped text (the manual's notification-worthy
   patterns) with no `[ask:` reference posts an `ask-audit-fail` bus event.
   Ordering is safe by construction — a reply can only carry an id a
   successful mint returned, so a crash between mint and reply loses the
   chat mention, never the ask (WS2 tests that window). Rationale:
   actionable fragments get lost in chat (the operator's words); ids alone assert
   the invariant, the single path + auditor enforce it.
5. **D — Priority (gap 2): one ordered file, `~/.cockpit/priority`,
   operator-edited operator configuration.** One session name per line, order =
   priority, absent = unranked-bottom. **Read-only to all software and to the
   conductor** — the conductor *proposes* changes in chat; only the operator edits.
   Parsing: one atomic read; first occurrence wins; duplicate or
   no-live-session names surface as a warning row, never silently dropped.
   Rationale: priority is a relation between projects and belongs to the
   operator; proposal-only keeps every write of the file a human act.
6. **D — The glance view is client-side composition over existing endpoints**
   — no new store, no aggregate endpoint. Per-field source/fallback chain:
   *doing* = footer class, enriched by katra `doing` → brief `last:` →
   labeled absence; *next* = plan `on_deck` head → katra `todo` head → brief
   `next:` → "no queue"; *needs-me* = open ledger asks; *order* = priority
   file. Rationale: read over existing files, briefs included; every
   fallback labeled, never faked.
7. **D — Primitives surfacing starts with an investigation; absence is a
   finding.** Deliverable one is `conductor/PRIMITIVES.md`: primitive →
   on-disk trace → how to read it → or evidenced "no trace" (what was
   searched, where), the last feeding GROUND-UP §8.2. Only traced primitives
   get UI. Rationale: never render what cannot be measured.
8. **D — Native shell = minimal WKWebView app, not Tauri.** One macOS window
   on the daemon origin, dock badge from SSE, global hotkey, native file-drop
   to the existing upload path; ~200 lines Swift, capped. The phone keeps
   `cockpit.example.com` unchanged. Rationale: one platform, zero new
   toolchain.
9. **D — Shell gate:** if the operator lives in the shell for a week,
   `cockpit-home`/`focus`/`mirror` retire; if not, GROUND-UP §4's question is
   asked verbatim and SwiftUI-against-the-same-daemon is the fallback.
   Rationale: 80% confidence priced as a cheap probe.
10. **D — OQ1, job flow: conductor assigns; runners pull; delivery
    at-least-once, execution at-most-one attempt (`restart: never`).** The
    conductor appends a job event (stable `job_id`, `assignee`) to **its
    own bus**, served read-only over the transport (D-19); **runners tail
    the conductor's bus** with a persisted cursor and act only on jobs
    addressed to them. The runner's inbound surface is exactly
    authenticated read-only bus-fetch + health: **no inbound route can
    cause execution or mutation** — it fetches instructions, nothing can
    inject into it. At-most-one attempt: before starting, the runner
    atomically creates `jobs/<job_id>.claim` (`O_EXCL`) recording the
    child pid + process start-time, then appends `job-claimed`. The child
    belongs to the claim, not the daemon: on daemon restart,
    reconciliation reads each claim and checks the recorded pid +
    start-time — a still-running child is **adopted** (its completion
    emitted once, normally); a dead one becomes `job-failed` citing the
    evidence. Cursor replay or a duplicate daemon finds the claim and
    never starts a second attempt; a crash after claim, before start, is
    zero executions plus an honest `job-failed` — that *is* the promise:
    at most one attempt, never silent duplication. Durable attempt ids
    are reserved for future `restart:` policies. Cost: the conductor's
    daemon must be up to deliver — it already must be to dispatch
    anything. Rationale: pull preserves "no off-box execution or mutation
    route" in its strongest form; the claim file is the smallest
    at-most-once mechanism that survives replay.
11. **D — OQ2, credential/repo lifecycle (mechanics decided; provisioning is
    C-5).** Per-repo read-only deploy key at a fixed runner path;
    `~/.cockpit/runner.env` mode 0600, runner-user-owned; a job's env gets
    **only** the values its spec names in `needs:`, never the whole file;
    each job runs in a fresh worktree under a runner-owned directory, both
    torn down after the result event. Values never transit the bus; a runner
    missing a named cred refuses with a bus event. The
    **act of provisioning and its security choices are the operator's (C-5)** — the
    plan specifies the container, he fills and approves it. Rationale: the bus
    is forever-replayed history, and key custody is never the plan's to
    decide.
12. **D — OQ3, read federation with defined replication semantics.** Each
    machine keeps its own `events.jsonl`; daemons serve their bus read-only
    over the transport (D-19). The conductor-side daemon tails remote buses
    with a
    **persisted per-origin byte cursor**; canonical event identity =
    `(origin, origin_offset)`, stamped on every mirrored event; the mirror
    **never re-mirrors an event that already carries an `origin` field**
    (loop prevention by construction); per-origin ordering = source file
    order; duplicates deduped on identity. Cost: only federated readers see
    remote events — fine while the conductor is the only requester (OQ5 stays
    gated). Rationale: no shared-write file, no broker; the bus keeps
    local-append + cursor-read on both ends.
13. **D — First proof job = orchard dual cross-check on host-a**,
    headless `claude -p` in a worktree, restart policy `never`, result = a
    report artifact + bus event. Rationale: long, machine-agnostic, laptop-lid
    hostage today; report-producing, so nothing merges.
    > **SUPERSEDED 2026-08-17 — and the first proof RAN.** Two rulings changed the
    > shape of this: (a) transport is **LAN-primary** (CONTRACT §16.1), not a tailnet
    > or SSH tunnel; (b) the first remote host is a **Proxmox VM on the LAN**
    > (`host-e`, `192.0.2.20`), not host-a (deferred). The proof itself ran the
    > same *mechanism* T6.4 specifies — post → claim → worktree at the exact ref →
    > execute → result → federation back to the conductor's bus — with a trivial job
    > rather than the orchard cross-check, and it is **green up to the one reserved
    > human gate** (`claude /login` on the runner). Current record: ROADMAP "First
    > proof", `docs/QUICKSTART.md`, CONTRACT §16.1. The T6.* templates below stand as
    > the acceptance shape; only the target machine and carrier changed.
14. **D — Worktree rule as standing fabric law (pre-answering OQ8): jobs work
    in worktrees; only the interactive session merges.** Enforced by the
    runner creating the worktree itself. Rationale: mirrors the proven
    fable-fitter flow; blocks the two-pipeline disease at spec level.
15. **D — Katra: read-side only, wired into the conductor loop as claims;
    write-side stays gated** behind the hygiene pass. Rationale: GROUND-UP
    §6.3 — katra's ambient-draft defects are live; read-side extracts the
    value without lashing the cockpit to the gate.
16. **D — Deletions carried in full from GROUND-UP §5.3–§5.5 (WS8):**
    `cockpit-send`'s direct-tmux write fallback removed (writes refuse when
    the daemon is down; reads keep fallbacks); pane capture shrinks to a
    stall-detection + live-tail ring buffer; the ANSI-to-conversation
    pipeline and `CHROME` regex family retire once the WS2 battery passes;
    `web/next/`+`web/legacy/` deleted from the tree; the fused legacy
    server's org surfaces + `REDESIGN-BRIEF.md` + `relay/` parked intact
    **and unlaunchable** (out of the serving path, no executable entrypoint —
    starting it must refuse). Rationale: shelved must not mean one accidental
    start from live write buttons; that accident is in the ledger.
17. **D — `/api/type` stays loopback-only by default** until C-4. Rationale:
    safe default; flipping it is one line after the operator's call.
18. **D — Fabric acceptance templates, one per surface.** *Job template*
    (every job execution — T6.2, T6.4): bind, under one `job_id`, the spec
    (repo + ref), the claim record (child pid + start-time),
    **independently observed process identity** (a `ps`/procfs read by the
    test harness while the job runs — never the runner's own log), the
    checked-out commit (== spec ref), the worktree path (contains
    `job_id`), the artifact hash (== on-disk sha), and the result event;
    force a runner-daemon restart mid-run and observe the D-10
    reconciliation outcome. *Identity template* (transport — T6.1): four
    cases — refusal before admission, success after the operator's admit, wrong
    identity refused, refusal after removal — plus route enumeration with
    every write/execute method proven refused. *Replication template*
    (federation — T6.3): daemon restart + link outage, then per-identity
    event counts of exactly one. Rationale: a `job-done` event plus a
    plausible file proves nothing; the chains and negative cases do.
19. **D — Cross-machine transport is an interface, not a VPN pick** (per
    The operator, C-2: "join/announce and create a secure bus", transport
    generalized). Operations: *peer identity* (per-machine keypair);
    *announce* (a machine asks to join); *admit* (the operator's per-machine gate,
    C-6); *publish* (append to the member's **own local** bus segment —
    never a remote write, preserving D-10's pull model); *fetch-by-cursor*
    (authenticated read of a member's bus). First implementation — pinned
    self-signed certs, one file per machine, **no CA, no issuance
    protocol**: each machine generates its keypair locally
    (`~/.cockpit/peer/`, key mode 0600, **the private key never leaves the
    machine**); *announce* is an **out-of-band bundle** — cert fingerprint
    + machine name + label claims — that the operator carries and verifies
    himself, which is how a not-yet-member announces under a members-only
    network (no network step exists before admission); *admit* is the operator
    appending the fingerprint to `~/.cockpit/admitted-peers` on the
    conductor machine and installing the conductor's fingerprint in the
    runner's own file in the same sitting (mutual pinning — each side
    verifies the other against its file, so a wrong-identity cert fails in
    either direction); *removal* is deleting the line — the next
    connection refuses. Human-editable files, like `priority`. A WireGuard
    underlay stays compatible, not required; DHT discovery is out of
    phase-1 scope but announce is a pluggable discovery step, so the
    interface does not preclude it. **Supersedes the tailnet assumption**
    (README "Security boundary"): the boundary is members-only, nothing
    public, admit = the operator.
20. **D — Runner inventory and label placement (C-3 answered + semantics).**
    Machines: this Mac (`os=darwin`), host-a (`os=linux`), the Windows
    desktop (`os=windows`, jobs-only shape, no tmux — OQ9 stays open,
    scoped to willow's validation needs), the operator's Proxmox box
    *optionally* as the `docker=true` VM substrate later (the orchard
    pipeline). The **authoritative inventory** is `~/.cockpit/runners` on
    the conductor machine, beside `admitted-peers`, keyed by peer
    fingerprint → name + labels — operator-verified claims from the announce
    bundle; a runner's self-report never overrides it. Placement:
    a job's selectors must **all** match the target's inventory labels;
    the conductor validates that its chosen `assignee` also satisfies
    them, refusing the spec at placement otherwise; **no eligible runner
    → the job is recorded `unassigned` on the bus** (never silently
    dropped, never executed) and renders as a labeled row in the glance
    view when such events exist (exercised by T6.2's negative case).
    Phase 1 ships with host-a alone.
21. **D — The stalled-conductor ceiling, stated plainly.** A conductor gone
    `stalled`/`dead` is the judgment layer down, unable to report on itself.
    The Watch/sweep posts the measurement to the bus, and the **sweep sends
    The operator a desktop notification naming the measured state** — the one
    narrow, code-scoped exception to "only the conductor notifies", because
    the alternative is silence. Recovery is the operator's hand: automation never
    types into a wedged conductor. Nothing here pretends otherwise.

### 1.1 the operator's questions — status (three answered 2026-08-17)

- **C-1 — the shell dialog: OBE** (session restart mooted it). The WKWebView
  decision + one-week gate (D-8/D-9) carries the question; nothing depends on
  the dialog being answered.
- **C-2 — cross-machine transport: answered as a requirement**
  ("join/announce and create a secure bus", transport generalized) → D-19.
  The residual per-machine act is C-6.
- **C-3 — machine inventory: answered** → D-20.
- **C-4 — `/api/type` LAN scoping: answered "Idk".** The loopback-only
  default (D-17) stands — the conductor's default pending his objection, not
  his choice; forecloses phone-answering of dialogs until he objects.
- **C-5 — credential and repo-key provisioning (open)** (D-11): The operator places
  the deploy keys and `runner.env` and approves what each runner holds. Gates
  T6.4; the trivial T6.2 scratch-dir job needs no C-5.
- **C-6 — GRANTED FOR HOSTXAAAA 2026-08-17**, the operator verbatim: *"yes admit
  host-a"* — as the first remote runner, **conditional on its preflight being
  green**. The gate below still stands for every other machine.
- **C-6 — per-machine admission (standing gate, never delegated):** admitting
  a peer to the bus admits a keyboard-adjacent surface; every admit is
  The operator's own act — verify the out-of-band bundle, append the fingerprint
  (bootstrap in D-19). Gates T6.1's first cross-machine fetch.

---

## 2. Workstreams

**Cockpit track:** WS0 → WS1 → WS2 → {WS3, WS4, WS7} → WS5 → WS8.
**Fabric track:** WS6 — fully independent of WS1: federation mirrors events
into the local bus, where *whatever wake mechanism is current* (pre- or
post-WS1) counts them; no fabric task depends on the nudge. Gated on C-6 per
admitted machine (T6.4 also on C-5). Acceptance runs against the **real fleet
and real files**; the rig is a development instrument, never the acceptance
environment.

### WS0 — verification substrate (small, first)
- **Deliverable:** `--rig` gains scenes for the rare states (dead with real
  captured error text, stalled, never-started, dialog, token-nudge) from
  real-pane captures per the verify-classifiers rule; selftest asserts
  transcript paging against a fixture captured from a real current-format
  transcript. (Nudge-condition asserts land in T1.1 with the code they test —
  WS0 asserts nothing not yet implemented.)
- **Replaces:** ad-hoc harness habits; nothing deleted.
- **Acceptance:** `cockpitd --selftest` exit 0 on the real machine; each rig
  fixture carries a provenance comment (date + session captured from).

### WS1 — doorbell deletion → drain nudge (GROUND-UP §5.1 / M2)
- **Deliverable:** `Doorbell` class deleted; the drain loop gains the D-1
  cursor-vs-size check and enqueues the contentless line; selftest asserts
  the condition (failing when it is deliberately broken); `cockpit-ring` and
  the sweep's ring path deleted; conductor manual updated.
- **Replaces/deletes:** the event-time content-carrying ring, the `Doorbell`
  abstraction, `bin/cockpit-ring`.
- **Acceptance (real fleet):** (a) a **real hook-produced event** — a live
  session finishing a real turn — lands while the conductor is mid-turn:
  `/api/queue` shows no nudge until the footer reads `prompt-idle`, then
  exactly one entry byte-equal to `cockpit-event: drain`, verified from
  `events.jsonl` timestamps, `events.cursor`, and the conductor transcript;
  (b) a 20-event burst yields exactly one nudge line in the transcript;
  (c) `grep -rE 'cockpit-ring|class Doorbell'` returns only history/docs;
  (d) **induced stall, end-to-end (D-21):** `SIGSTOP` the conductor's claude
  process mid-turn → the Watch posts `conductor stalled` to the bus, **no**
  nudge is queued, the sweep's desktop notification fires naming the stall
  (observed notification, not a log claim); `SIGCONT` restores and the next
  idle drains normally.
- **Reversible:** one commit; the bus is untouched.

### WS2 — conversation surface: transcript proof + chat/bus separation (gap 1)
- **Deliverable:** the full transcript battery GROUND-UP M1 required (existing
  code, never yet proven); the D-3 event-turn suppression; the D-4 ask
  protocol (mint op, `[ask:<id>]` references, turn auditor,
  dismissal-as-bus-event); `paintChatFromPane` retained as the labeled
  degraded path.
- **Replaces/deletes:** event lines rendering as conversation; manual
  prose-surgery ledger editing.
- **Acceptance (real fleet, in four parts):**
  *Transcript battery:* (1) `/clear` a real session — `@cc_session_id`
  restamps and `/api/transcript` resolves to the **new** JSONL immediately
  (resolved path observed to change); (2) a real session that ran a
  background subagent — the subagent's conversation absent from the main
  chat AND resolvable from its sidecar (`<uuid>/subagents/agent-*.jsonl` +
  `.meta.json` `toolUseId`), identifiable for WS4 [AMENDED by conductor
  post-WS0: measured format reality is 0 `isSidechain:true` records across
  718 main transcripts — subagent turns live in sidecar files, so the old
  wording was satisfiable by a no-op filter. `read_transcript`'s filter
  stays as drift defence; WS0's `main-transcript-has-no-sidechain-records`
  alarm fires if the format moves back]; (3) page a real long transcript back to its first
  turn by byte offset; (4) an unstamped window renders the pane fallback,
  labeled degraded. (Unknown-record defensive rendering is asserted in
  selftest against a mutated copy of a real record — stated plainly as the
  one simulation, since no future format exists to capture; the live
  guarantee is the fallback.)
  *Separation:* during a real chat exchange, 5 real bus events arrive — the
  chat DOM gains zero `cockpit-event:` turns, the operator's question and the reply
  stay adjacent, the bus panel gains 5 rows.
  *Ask protocol (D-4):* a **real conductor-generated ask** (an actual
  blocked-on-human from a live session) is minted — the ledger entry and
  bus event exist **before** the reply referencing `[ask:<id>]` appears in
  the transcript (timestamps compared across `ledger.md`, `events.jsonl`,
  and the transcript); a seeded ask-shaped reply with no id draws
  `ask-audit-fail` on the bus; **crash window:** kill the conductor between
  mint and reply — after restart the ask is present in the ledger and asks
  surface with no referencing reply (the safe direction; the ask is never
  lost), and it closes only via its matching dismissal event; asks and
  dismissals survive daemon restart.

### WS3 — at-a-glance status + priority (gap 2)
- **Deliverable:** glance/home view per D-6's chain (footer, katra, plan,
  **briefs**, ledger, priority); priority file served read-only per D-5 with
  warning rows. (Fabric `unassigned` jobs render here too, per D-20 — built
  and exercised in T6.2, not here; nothing is stubbed in WS3.)
- **Replaces/deletes:** nothing — composition over existing files; the rail
  remains the compact form.
- **Acceptance (real fleet):** with ≥6 live sessions, **every displayed field
  of every row** verified against its authoritative file (`cockpit-status`,
  plan yml, katra tree, brief, `ledger.md`) — no sampling; the set includes a
  katra-less, a plan-less, and a brief-only/stale session, each rendering its
  labeled fallback, not a default; reordering `~/.cockpit/priority` reorders
  within one poll, no restart; a duplicate and a stale name produce warning
  rows.

### WS4 — primitives surfacing (gap 3)
- **Deliverable 1:** `conductor/PRIMITIVES.md` per D-7 — for background
  subagents/tasks, in-session task lists, loops, teams: the trace, how to
  read it, or the evidenced absence. **Deliverable 2:**
  `/api/primitives/<session>` reading only traced primitives; per-session
  badge → expandable detail; the honest stub stays for anything traceless.
- **Replaces/deletes:** the `renderLoops` "not built" stub, only for
  primitives with a real data source.
- **Acceptance (real fleet, per primitive):** for **each** traced primitive:
  a real instance runs ≥5 min; the badge appears on the **owning** session
  (identity proven from the trace — the subagent sidecar's `.meta.json`
  `toolUseId` linked to the owning session's transcript, not mere worktree
  existence [AMENDED by conductor post-WS0: sidecar+toolUseId is the real
  and stronger linkage; in-file sidechain flags do not exist in the current
  format]); a second live session shows **no** badge for it
  (negative attribution); the running→finished transition is observed in the
  UI against the on-disk change. For each traceless primitive: PRIMITIVES.md
  names what was searched and where, and the UI shows the labeled absence.
  WS4 does not close while any of the four named primitives lacks either a
  passing trace test or an evidenced absence.

### WS5 — native shell (GROUND-UP §4 / M3)
- **Deliverable:** WKWebView app per D-8; `cockpit.example.com` and
  `prefix+g` keep working; C-4 decision captured here.
- **Replaces/deletes:** on gate pass (D-9), `cockpit-home`/`cockpit-focus`/
  `cockpit-mirror` and their `@cc_role`/focus-file machinery.
- **Acceptance (real machine):** Finder file-drop over a real session lands
  via the existing upload path and appears in the pane; dock badge equals
  open-ask count, changing within 5s of a real dismissal; `kill -9` the shell
  — fleet, daemon, phone URL unaffected; hotkey summons from another app.
- **Gate:** one week of the operator living in it, by his say-so.

### WS6 — fabric phase 1 (parallel track; per-machine admits C-6; T6.4 also C-5)
- **T6.1 transport + runner skeleton:** the D-19 interface, bootstrap
  included (local keygen, out-of-band bundle, mutual pinning; the operator admits
  host-a — C-6); a runner daemon there (bus append/serve + health
  identity, no tmux surface); the runner's inbound surface is exactly
  authenticated read-only bus-fetch + health — **no inbound route can cause
  execution or mutation** (asserted in selftest and against the live
  process).
- **T6.2 job flow + placement:** job event schema (`job_id`, prompt, repo
  ref, selectors, requester, restart policy, `needs:` names, `assignee`);
  the D-20 inventory, all-selector matching, assignee validation, and
  `unassigned` recording with its glance row; runner tails the conductor
  bus (persisted cursor), claim record with pid + start-time, worktree,
  headless `claude -p`, lifecycle events, D-10 crash reconciliation. First
  exercised against a **disposable git repository created for the test**
  (local, no creds — no C-5 needed).
- **T6.3 read federation:** per D-12 — persisted per-origin cursors,
  `(origin, origin_offset)` identity, no re-mirroring of origin-stamped
  events.
- **T6.4 first proof (D-13):** the orchard dual cross-check, lid closed
  mid-run.
- **Replaces/deletes:** the cross-check's laptop-hostage runs.
- **Acceptance (D-18 templates, each instantiated in full):**
  *T6.1 (identity template):* fetch refused **before** admission; succeeds
  after the operator's admit; a cert whose fingerprint is not pinned, presented as
  either side, is refused (wrong identity, both directions); after deleting
  the `admitted-peers` line the next connection refuses. Route enumeration:
  the runner's live surface lists exactly bus-fetch + health; every route
  is probed with every write/execute method and each is refused — observed
  against the live daemon, not a unit stub.
  *T6.2 (job template, disposable git repo):* the full chain under one
  `job_id`: spec names the test repo and a specific commit; the claim
  record carries the child pid + start-time; the harness observes the
  running process **independently via `ps`** (argv `claude -p`, cwd inside
  the job worktree) while it runs — never from the runner's log; the
  checked-out commit equals the spec ref; the worktree path contains the
  `job_id`; the artifact hash in `job-done` equals the on-disk sha. **Kill
  the runner daemon mid-execution and restart:** reconciliation either
  adopts the still-running child (exactly one result event) or records
  `job-failed` citing the dead pid — whichever occurred, observed;
  replaying the cursor from zero starts no second attempt. **Placement
  negative case:** a job whose selector host-a does not satisfy
  (`os=windows`) is recorded `unassigned` on the bus — no claim record, no
  process, nothing in runner logs — and its labeled row appears in the
  glance view.
  *T6.3 (replication template):* restart the conductor-side daemon
  mid-stream **and** cut the transport link mid-run; afterward every runner
  event appears in the laptop bus exactly once (per-identity count), no
  loops, no loss.
  *T6.4 (job template again, full chain):* every T6.2 chain element
  re-verified on the real cross-check — claim pid + start-time,
  harness-observed process, commit == spec ref, worktree, artifact hash —
  plus: the artifact contains the cross-check's actual verdict against the
  named commit; a mid-run runner-daemon restart is survived by **adoption**
  (the child completes; exactly one `job-done`); the laptop lid was closed
  during the run (run spans a sleep-log gap); **canary test:** a secret
  planted in `runner.env` but not in `needs:` appears nowhere — scan both
  machines' full bus histories, runner logs, the artifact, and captured job
  output for the value **and its base64**.

### WS7 — katra read-side into the conductor loop
- **Deliverable:** verify existing `/api/work` + work-axis panel against
  three real repos (tasked, dev-log-only, katra-less); conductor loop step 3
  gains "read reconcile state before classifying — as a claim; verification
  stays" (manual + practice); no cockpit-side katra writes anywhere.
- **Replaces/deletes:** nothing; supplements `last_msg`-prose guessing.
- **Acceptance (real sessions):** a real session ending with a reconcile —
  the conductor's classification in its transcript cites the claim; a
  katra-less session shows the labeled absence, not zeros.

### WS8 — deletions and parking (D-16, GROUND-UP §5.3–§5.5 in full)
- **Deliverable:** write-fallback removal; pane capture reduced to the
  stall/live-tail ring buffer; ANSI-conversation pipeline + `CHROME` regex
  family deleted (post-WS2); `web/next/`+`web/legacy/` removed from tree;
  org surfaces parked unlaunchable.
- **Acceptance:** daemon stopped → `cockpit-send` exits non-zero, no tmux
  write (live pane content hash unchanged); reads still answer; the pane log
  directory holds only ring-buffer-sized files after a day of real fleet use;
  `grep -n CHROME` over the UI returns nothing; starting the parked server
  refuses (observed exit + message) and a port/route scan shows no parked
  surface served; parked files intact.

---

## 3. Build-phase org chart

**Roles.** One **Fable manager**: sequencing, review, verification. **Opus
builders**: one task each, in the repo the task names; they never touch live
sessions' files or git state, and fleet-affecting restarts go through the
manager. The conductor stays above both: operator-communication, plan changes,
commits. Each task leaves the system working; the manager **personally
re-runs** the named verification, never trusting the builder's claim.

| id | task | manager verifies |
|---|---|---|
| T0.1 | rig rare-state scenes from real captures | fixture provenance; selftest green |
| T0.2 | selftest: transcript paging (real-capture fixture) | assert fails when paging deliberately broken |
| T1.1 | Doorbell class deleted; cursor-vs-size nudge + its selftest asserts | WS1 (a)+(b); asserts fail on broken condition |
| T1.2 | delete cockpit-ring + sweep ring; manual update; stall path | WS1 (c)+(d) incl. induced stall; manual diff read in full |
| T2.1 | transcript battery (WS2 parts 1–4) | each of the four, live |
| T2.2 | chat event-turn suppression | WS2 separation test live |
| T2.3 | ask protocol: mint op + auditor + dismissals | WS2 ask-protocol tests incl. crash window |
| T3.1 | priority file parsing + read-only serving (D-5) | reorder + warning-row tests |
| T3.2 | glance view with full fallback chain (D-6) | WS3 every-field check, all rows |
| T4.1 | PRIMITIVES.md investigation | every claim reproduced: named file/dir exists and parses |
| T4.2 | /api/primitives + badges | WS4 per-primitive battery |
| T5.1 | WKWebView shell: window + origin + hotkey | summon + kill-survival |
| T5.2 | badge via SSE + native file-drop | WS5 drop + badge tests |
| T6.1 | D-19 transport + bootstrap + runner skeleton | identity template (4 cases) + route enumeration, live |
| T6.2 | job flow + D-20 placement + reconciliation | job template on disposable repo + negative placement |
| T6.3 | read federation per D-12 | restart + outage replay, exactly-once count |
| T6.4 | first proof run | full job template + adoption restart + lid + canary |
| T7.1 | reconcile-claims in classify loop + manual | WS7 real-session citation |
| T8.1 | WS8 deletions + parking | WS8 acceptance in full |

Order: T0.* → T1.* → T2.* → {T3.*, T4.*, T7.1} → T5.* → T8.1; T6.* parallel
once the operator admits host-a (C-6; T6.4 after C-5). One writer in `bin/cockpitd` at a time —
the manager serializes.

**Escalation rule.** The manager decides alone only when *all* hold:
reversible in one commit; covered by a written acceptance test above; no
C-question touched; no write surface widened (new POST route, new path to
the queue, new off-loopback exposure) beyond the task's text. **Always
escalate to the conductor, regardless:** bus or ledger schema changes;
cursor semantics; authentication; writes to any authoritative store;
deletions or migrations; deviations from a task's spec; **any change to an
acceptance test** — the manager may never weaken a check it is also the
verifier of (the check-against-a-stand-in disease with an org chart). Also
mandatory: a C-question blocks; a test can only pass against a stand-in;
two tasks conflict on the bus/queue/gate interface; a builder proposes
touching a live session's files or git state. Only the conductor brings
anything to the operator.

---

## 4. Risks with teeth

1. **Drain-nudge starvation, honestly stated.** The nudge fires only at
   conductor `prompt-idle`; a conductor wedged `working`/`stalled` never
   drains, and no automated recovery is permitted — typing into a wedged
   conductor is forbidden, and a heartbeat through the same idle gate cannot
   reach it. *Planned:* D-21 — Watch posts the measurement, the sweep
   notifies the operator, recovery is his hand; WS1 (d) proves the path on an
   induced stall. The ceiling — a wedged judge means silence until the operator
   acts — is stated, not mitigated away.
2. **Transcript format coupling.** Gap 1 rides an undocumented,
   version-stamped JSONL; a Claude Code update reshapes it and chat degrades
   mid-fleet. *Planned:* unknown records render raw, never dropped; the pane
   fallback stays, labeled; WS2's battery and the WS0 fixture use real
   current-format files, so a break fails loudly.
3. **A builder regression in the write path.** T1.*, T2.3, T8.1 touch the
   queue/gate neighborhood; the failure is the original disease — automation
   typing into a dialog or over the operator. *Planned:* one-writer serialization on
   cockpitd; gate selftest (dialog-refusal included) re-run by the manager
   per merge; the always-escalate list makes every write-surface or schema
   change a conductor call; WS8 removes the second write implementation.
4. **Secrets escaping via the fabric.** One token in append-only, federated,
   forever-replayed JSONL — or an artifact or job log — is unrevokable.
   *Planned:* D-11 lifecycle (0600 env, `needs:`-only exposure, teardown);
   C-5 keeps provisioning in the operator's hands; T6.4's canary scan of both
   buses, logs, artifact, and process output (value and base64) is a
   measurement, not a policy.
5. **The orchard two-pipeline disease (OQ8) arriving early.** A host-a
   job and the laptop session writing the same git/build state → divergent
   artifacts, a day of wrong explanations. *Planned:* D-14 is spec-level law
   enforced by the runner creating the worktree; T6.4 verifies the
   checked-out commit against the spec ref; the first proof is deliberately
   report-only, so the law exists before any job that could break it.

---

## 5. Consistency with GROUND-UP

Implements M0–M4 and M6 (as WS0–WS5, WS7, WS8 — §5.3's pane-log shrinkage
and §5.5's parking included in full) and adds the fabric track GROUND-UP
predates. Supersedes two details: §5.1's "heartbeat cadence as backstop"
becomes D-21's measured-stall notification (a heartbeat through the idle
gate cannot reach a wedged conductor; one around it would be a second
writer — Codex finding 6), and the plan of record's tailnet assumption becomes
D-19's transport interface (the operator's join/announce requirement). M5 and M7
stay unscheduled, exactly as GROUND-UP gates them. The doorbell deletion
exceeds §5.1: the class itself goes (D-1). The shell resolves §4's choice
to WKWebView (D-8); §8.6 is
D-17 + C-4.
