# Roadmap — named passes

What has been done, what is proposed and awaiting the operator's ruling, and what is blocking. A "pass"
is a bounded piece of work with a name, so it can be referred to without describing it again.

**This is the layer's dated record of named passes, mostly 2026-08-17/18, not the live roadmap.**
The stack has one roadmap, `katra/` at the repository root (`../AGENTS.md`); current work is ranked
there. Rows below are left as dated, with a note where a later fact changed one.

Status vocabulary: **done** · **open defect** · **proposed** (design written, awaiting a ruling) ·
**blocked** (waiting on a decision or a human act).

---

## Done

| pass | what it produced |
|---|---|
| **Fabric phase 1 — build** | `agentfabric/` + `bin/` + `install/`, 833 tests. Job spec, placement, claim/adoption, GET-only runner surface with a bind guard, CLI, preflight, read-only MCP, three install targets |
| **Docs lap** | 13 documents, ~11k lines: concepts, architecture (10 mermaid diagrams), API, events, errors, CLI, tasks, quickstart, install, MCP, and a README landing page. Every capture a real run |
| **Windows target discovery** | `win-runner` found read-only from the live RDP socket; bootstrap and resumable fix blocks; native-win32 cancellation design (CONTRACT §17) |
| **Private repo + push** | `github.com/craigjmidwinter/galaxy-brain` (formerly `agent-fabric`), private. Secret audit across full history before pushing; mermaid render verified on GitHub, one diagram fixed |
| **FIRST PROOF — GREEN 2026-08-17** | A job posted on the laptop (conductor) was **claimed and executed on the proxmox VM** (runner `host-e`, on a private LAN address), **wrote its artifact** (`output.txt`=`OK`, 2 bytes), reported **`job-done`** federated back to the laptop's bus, and the file's bytes were **verified on the laptop** (sha256 match) — over the plain `192.168.0.0/16` LAN, shared token (per-node credentials replaced it 2026-10-29, CONTRACT §5), no tunnels/tailscale/mTLS. Auth boundary held (401 both directions). The first attempt *failed by design* and caught **two real bugs, both fixed**: (a) placement judged the conductor's auth instead of the runner's — now it fetches the target's `/api/health` and refuses an unauthenticated runner with the reason named (fail-closed); (b) headless `claude -p` couldn't write its artifact — the runner now passes `--permission-mode acceptEdits`. Installer's first real exercise on a fresh Ubuntu host: **no defects** |
| **WINDOWS PASS — GREEN 2026-08-18** | The Windows desktop (`win-runner`) is now a live admitted runner **`host-d`** (`os=windows`), on a different private `/24` from the conductor — LAN-primary held across subnets both directions (conductor→runner `/api/health`, runner→conductor `/api/bus`). **Native win32 exercise, real:** `pid_start` via `Win32_Process.CreationDate`, `spawn_to_file` (`CREATE_NEW_PROCESS_GROUP`), `run_probes` via `cmd /c` (no `/bin/sh`), and **two-stage cancellation with no-descendant-survives independently verified by `tasklist`** — CTRL_BREAK stage-1 (graceful, in a console) AND `taskkill /T` stage-2 (the service-context path) both leave zero survivors (17/17 checks + stage-2). **Real workload proof:** getvect's engine suite (`npm ci` + tsc build + `node --test`) posted on the laptop, claimed+run on `host-d`, **77/77 passing**, `test-report.txt` (15,198 B) produced and its `job-done` (with artifact sha256) **federated back to the conductor's bus**; artifact hash re-verified equal on the box. Supervised by `install/install-service.ps1` (Scheduled Task, interactive user → console → graceful cancel; RunLevel Limited; daemon logs to `fabricd.log`; LAN-only firewall rule). `tailscale` uninstalled per the transport ruling. **`install.ps1`'s first real Windows run found and fixed 5 defects** (all committed): non-ASCII source misparsed by PS 5.1 ANSI; a double-quoted `-c` version probe mangled by PS native-arg quoting; and three latent `os.fchmod`-absent-on-win32 crashes (`transport._write_private`, `runner.write_json_private`, `sessions`), plus the load-bearing one — `runner.env_for_job` used a POSIX-only whitelist that stripped Windows of `PATHEXT`/`SystemRoot`/`TEMP`/`APPDATA`, so every command job died in 2s; now platform-aware |

## Open defects (found by building, not yet fixed)

| id | defect | why it matters |
|---|---|---|
| **§17 — CLOSED 2026-08-18** | Native win32 is now exercised, deployed, and proven on `winbox` (see the WINDOWS PASS row). What remains open is **not** the fabric: (a) getvect's **full** `npm test` (electron/playwright/vite) is blocked by getvect's own Windows portability (a macOS `xattr` in its `postinstall`, playwright browser install) — the fabric path itself is proven by the engine suite; (b) a **true SCM service** (boot-start before logon) is deliberately not built — it needs an NSSM/pywin32 wrapper this installer won't download and would lose graceful cancel (session 0, no console); the Scheduled-Task supervisor is the chosen trade; (c) the `fab` TUI stays POSIX-only (curses), not applicable to Windows |

## Recently closed

| id | what | closed |
|---|---|---|
| **§16.27** | Reads created state directories — six GET routes and nine CLI verbs wrote to disk | 2026-08-17, pinned by `tests/test_inert_reads.py` at four layers |
| **§16.28** | Federation and session creation were wired to nothing — **this blocked the first proof** | 2026-08-17; produced §16.31 and the session-vocabulary symmetry as follow-on rulings |

## Accepted — conductor-ruled per the operator's stated preferences, 2026-08-17

The operator delegated explicitly: *"I can't reasonably review all of what you've generated… need high
level questions/concerns brought to me."* So every converged recommendation that aligns with his
stated preferences is accepted as a **recorded, reversible default**. Each remains a default, not
a fact: any of them can be reversed by saying so, and the reasoning is in the linked doc.

| pass | ruling | doc |
|---|---|---|
| **Transport and identity** | **SETTLED 2026-08-17 — LAN-primary (final).** The fabric's network IS the trusted LAN; every fabricd binds its declared `trusted-networks` LAN address; peers read each other directly, gated by a shared token (since 2026-10-29, each peer's own per-node credential; CONTRACT §5 "Per-node credentials"). Roaming is the operator's **own WireGuard** into the LAN (his infra — the fabric neither installs nor manages it). First remote host = a proxmox VM on the LAN; **host-a deferred** (joins later as a WireGuard client, C-6 carries over). mTLS stays the later in-band layer. Satisfies **R-a/R-b** by construction; supersedes the SSH-carrier and tailnet rulings. **Confirmed by the first proof** | `docs/CONTRACT.md` §16.1 |
| **Director layer (was 'conductor layer')** | Deterministic filter **first**, then a durable ask inbox; cheap-model router **only** on the residual. Escalation bias toward **escalate** — a missed ask is the disease, a false escalation costs one wakeup. **No mesh reversal needed**, since the converged design has no PM tier | `docs/notes/PROPOSALS-CONDUCTOR.md` |
| **Manager tier (was 'project conductors')** | **RULED IN 2026-08-17 — the recorded reversal.** Per-project *manager* agents; typed proposals under deterministic admission; director owns cross-project arbitration; asks by id | `docs/notes/ARCHITECTURE-RATIFIED.md`, `docs/notes/PROPOSALS-PROJECT-CONDUCTORS.md` §5 |
| **Project manifest** | **Not yet** — repo-native compose/devcontainer files | `docs/notes/PROPOSALS-PROJECT-MANIFEST.md` Part 1 |
| **Single-instance services** | **Stationary-host deployment; no fabric mobility** | `docs/notes/PROPOSALS-PROJECT-MANIFEST.md` Part 2 |
| **Onboarding** | **Proceed** — download-verify-execute, never a pipe | `docs/notes/PROPOSALS-ONBOARDING.md` |
| **Channel delivery adapter** | v1-eligible, unchanged: gateway on the always-on host, durable ingress ledger, fenced outbox | `docs/notes/PROPOSALS-PROJECT-CONDUCTORS.md` Part 3 |

| **UX: web control plane** | **NEW, design only 2026-08-17.** Codex-reviewed. The **k9s-style TUI split off** into its own pass below (the operator's ruling: the TUI belongs to the fabric, not the cockpit) | `docs/notes/PROPOSALS-UX.md` |
| **Fabric TUI (`fab`)** | **BUILT + judge-passed 2026-08-18.** A generic k9s-style client of the fabric's API (no director/manager/project knowledge), stdlib-only `curses`. Bus-fold list views (runners/jobs/sessions/peers, no network), a framed titled table, restrained palette, full-width selection, `:`/`/` nav+filter, freshness, `--once/--json`, and the `LOAD/DISK/REF/REQUESTER` operational columns. Rebuilt after the operator's *"looks unpolished vs k9s"* verdict via a delta audit + blind-judge loop (position-controlled) until it **wins the majority of side-by-side rounds against real k9s**. Captures use a **sandboxed fixture** (`tools/tui_demo_fixture.py`), never the live bus. PTY panes + pinned sessions are the next wave. **POSIX-only** (curses); not on Windows. Deployed via the installer to the laptop and host-e | `docs/notes/PROPOSALS-FABRIC-TUI.md` |
| **Sleep / failover semantics** | **NEW, design only 2026-08-17, Codex-reviewed.** Born from the operator's Mac napping mid-turn: *"if a node falls asleep, will work resume on another node?"* Today's answer is **no, by design** (single-conductor placement + at-most-once). Proposal: **lease-based claims with fencing** — reclaim places a new attempt, and a single linearizable authority commits at most one attempt's result (exact-attempt CAS), so a woken original is superseded, never double-committed. Driven by the existing `restart:` field (`never` \| `on-crash` \| `on-lease-expiry`) so the requester classifies safety; lease length is a per-runner-class knob (VM short, **laptop exempt** — a nap is not a death). Honest limit: fencing protects only fabric-committed effects, never external ones; authority failover is out of scope for v1 (one always-on director, reclaim pauses if it sleeps). Connects to cold-start | `docs/notes/PROPOSALS-SLEEP-FAILOVER.md` |

## Build order (sequenced, Opus teams)

1. **§16.28 — wire federation and session creation**, including the missing `session-requested`
   vocabulary. **This blocks the first proof**, so it goes first.
2. **§16.27 — reads must not write.** Cross-cutting, so it runs with exclusive access rather than
   beside the wiring work.
3. **Transport de-vendor** — the `trusted-networks` file replacing the hardcoded Tailscale ranges.
4. **Filter + ask-inbox instrumentation.**
5. **Onboarding one-liner.**

**§17 (native win32) resumes when the box is reachable over ssh.** (It did: §17 closed 2026-08-18, above.)

## Named passes, sequenced

| pass | when | status |
|---|---|---|
| **First proof** | **DONE (green) 2026-08-17** | Ran on the LAN-primary transport, green end to end: job posted on the laptop, claimed+executed on the proxmox VM (`host-e`), artifact written and its bytes verified back on the laptop. Captures in `docs/QUICKSTART`. Caught+fixed two bugs (placement judging the wrong machine's auth; headless `claude` couldn't write its artifact) |
| **COLD START** | **next — nothing blocks it on the operator** | *"restart my machine, connect to the fabric, continue the work."* Design in `docs/notes/PROPOSALS-COLD-START.md`. Acceptance is literal: reboot the Mac, run one command, the director comes back knowing what every project was doing. The always-on VM is now its natural home |
| **PILOT MIGRATION** (orchard → cockpit/fabric) | **NEW 2026-08-17 — step 1 DONE, rest sequenced** | The operator: *"move a project like orchard on to the cockpit/fabric to test."* An instrumented pilot **with rollback**, not a cutover; orchard picked because it runs with no human in the loop. Design in `docs/notes/PROPOSALS-PILOT-MIGRATION.md`. **Step 1 (fabric sessions, real): DONE** — session-requested→started→stream verified over the fabric on host-e; caught+fixed the empty-`cwd` refusal that blocked every default-dir session. **Prereq (1.5): the laptop must become a runner — DONE 2026-08-18.** The conductor is now also a runner: a machine with no `conductor.json` tails its OWN local bus and claims jobs assigned to its own fingerprint (`runner.fetch` no longer refuses "no conductor peer record"; it reads the local bus — the same event stream a remote runner tails over `/api/bus`). Proven: a `--select os=darwin` command job posted on the laptop was claimed and run by `laptop` (`pid` recorded, `Darwin`/`the operator` artifact, `job-done` in 2s) with no federation. The laptop is admitted + in the D-20 inventory (`os=darwin`). **Step 2** (manager as a session on the laptop runner) lands with cc-cockpit's manager tier + ask-inbox. **Step 3** (workloads as jobs) runs laptop-only first; host-e eligibility waits on the repo/assets question (the manifest pass). **Step 4** names what does NOT move: credentials (§6), the launchd timers, published-channel state |

## Post-v1 — deferred, blocking nothing

| pass | status | doc |
|---|---|---|
| **Session hops** | **Deferred by the operator 2026-08-17.** V1's answer is a documented workaround: site a conductor on an always-on host if you want Remote Control continuity (`docs/INSTALL.md` §11). The design — respawn as the universal contract, checkpoint-resume only for an eligible quiescent class, a hop as a fenced protocol rather than a copy — stays parked with its framing intact. The Remote Control lifecycle still needs measuring **before** anything is built, not before the roadmap moves | `docs/notes/PROPOSALS-PROJECT-CONDUCTORS.md` Part 2 |
| **Explainer video** (skein/cockpit) | **RECORDED 2026-08-18, not started — explicitly sequenced AFTER the system stabilizes.** the operator: an explainer for the fabric/cockpit system *"using the same mechanism we have in place for making shorts with orchard"*, illustrating how it all works together with examples. **Shape when its time comes:** reuse orchard's shorts pipeline verbatim (script → two-host TTS narration → assembly + captions + ducked music bed), swapping the *visuals* from chess boards to the system's own artifacts — real `capture-pane` `fab`/perch frames, the architecture mermaid diagrams, and actual first-proof/windows-pass **bus timelines**. The render **runs as a fabric job**, so the finished video literally contains its own production events (a job that produces a video *about* jobs). **Cross-project:** orchard owns the engine/pipeline, Galaxy Brain owns the content — coordinate scheduling with the orchard session when it comes up. Nothing depends on this and it depends on a stable system, so it sits last | — (this row is the record) |

One thing from that analysis carries into v1 regardless, because it is about where conductor state
lives rather than about hopping: **a project conductor's authority should not depend on a
host-local transcript.**

## The operator's own rulings (never conductor-ruled)

**C-6 — admitting the first remote runner. GRANTED 2026-08-17, TRANSFERRED to the proxmox VM.**
Verbatim: **"yes admit host-a"** — and then, when the operator deferred host-a for a proxmox VM,
his ruling carried the grant over: the VM is the first remote runner, admitted the same way.

**Applied 2026-08-17:** `host-e` (`SHA256:EXAMPLEexampleEXAMPLEexampleEXAMPLEexample0`) admitted
on the laptop after its `fabric identity` ran over ssh. Per the honest note below, the trust here
comes from the operator's pre-existing ssh access to the VM, not from an out-of-band bundle comparison —
the fingerprint was generated by the conductor on the VM, so comparing it to itself would prove
nothing. Host-a's own admission waits until it joins as a WireGuard client, if ever.

**One honest note about what the ceremony is now worth.** C-6 existed because admitting a
peer admits a keyboard-adjacent surface, and the ritual was the operator verifying an out-of-band
announce bundle by hand. In practice the fingerprint will be generated *by the conductor*
running `fabric identity` on host-a over ssh — so comparing it out of band would be
comparing a value against itself. **The trust here comes from the operator's pre-existing ssh access
to that machine, not from the admit ritual.** That is fine, and it should be said rather than
performed: the ceremony's value returns the moment a peer is admitted whose identity the
conductor did not generate.

## Blocked on the operator

- **Windows (SECOND runner, not a first-proof blocker)** — *(since resolved: the WINDOWS PASS row above, 2026-08-18)* (the old `install/windows-bootstrap*.ps1` scripts are removed from the release tree, OSS blocker 1) paste the current bootstrap into the RDP
  session. Blocked on sshd service registration only; the LAN route already works.
- **~~Green agent job on the VM~~ — done 2026-08-17** (the FIRST PROOF row above is that agent
  job). The step it waited on was the operator running `claude` (`/login`) on the VM once, over
  ssh: the fabric never distributes agent auth (§16), so that was the operator's act.
- **~~Deployment to host-a~~ — DEFERRED 2026-08-17** by the operator's transport ruling. The proxmox VM
  replaced host-a as the first remote host. Host-a joins later as a WireGuard client into the
  LAN if wanted; its C-6 grant carries over. No SSH-tunnel build is needed any more — the LAN is
  direct.

---

## The onboarding pass (added 2026-08-17 at the operator's request)

> "make sure our README has as simple instructions as possible, ideally a one-liner incantation
> we can run on any host no matter what, to start it up and/or join an existing fabric."

Design in `docs/notes/PROPOSALS-ONBOARDING.md`. Named here so it has a place in the sequence: it should run
**after** the transport ruling, because what a joining host does is determined by which network
contract is chosen, and building the one-liner first would mean building it twice.
