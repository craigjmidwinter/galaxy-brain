# Architecture, in diagrams

The visual companion to `docs/CONCEPTS.md`. Concepts explains the model in prose; this file
draws the six mechanisms that are easiest to get wrong from prose alone, and each diagram is
drawn from the code that implements it rather than from the plan that asked for it.

Authority order, unchanged: `docs/CONTRACT.md` is the interface, `galaxybrain/*.py` is the
truth, and where a diagram here disagrees with the code **the diagram is wrong**. D-numbers
cite `notes/PLAN.md`; measured facts cite `notes/PROPOSALS-OQ1-3.md` §0, which are readings taken
2026-08-17 unless a later date is given, and not inferences.

Mermaid, because GitHub renders it inline, review can diff it, and nobody has to regenerate a
PNG. No image files and no external tooling.

## How to read these

Every box is a file, a process, a route, or a state that exists by that name in the code. There
is no box labelled with a category. Three labels are used throughout and they are not
decoration:

| label | meaning |
|---|---|
| **built** | code exists, tests cover it, it is wired to something that runs it. |
| **built, not wired** | the module and its tests exist; **no daemon or CLI calls it yet.** Named rather than drawn as working. |
| **designed** | written down in CONTRACT, no implementation. Drawn only in a block that says so. |

Where a diagram would be prettier if it lied, it keeps the truth and the note under it says
what the pretty version would have claimed.

---

## 1. Topology — who calls whom, and why the direction is not a preference

**The question it answers:** if the conductor decides where a job runs, why does no arrow point
from the conductor into a runner?

Because a puller does not need to be reachable and a pusher does. Sessions and jobs are
findable by the runner tailing its conductor's bus, so the direction was chosen for the
NAT-ed, sleeping laptop regardless of what transport carried it — and CONTRACT §16.1 (settled
2026-08-17) then chose the trusted LAN as that carrier. The runner initiates every connection,
and the conductor's only job is to have appended a line to a file that the runner will come and
read.

```mermaid
flowchart LR
    subgraph lan["the trusted LAN — the only addresses a gbd may bind (CONTRACT §16.1)"]
      direction TB
      ranges["is_allowed_bind permits loopback, plus any CIDR the operator declares in trusted-networks (here 192.168.0.0/16). Everything else is refused, including link-local and any globally-routable address."]

      subgraph mac["conductor machine — a laptop that roams and sleeps, NAT-ed"]
        direction TB
        cli["gb post / gb cancel — a LOCAL CLI call, not an HTTP route"]
        cbus[("conductor bus — events.jsonl, append-only JSONL")]
        capi["gbd + api.py — GET-only, serves /api/bus by byte offset"]
        cli -->|"dispatch.place appends job-queued"| cbus
        cbus -->|"bus.read_from"| capi
      end

      subgraph vm["runner machine — a LAN host, for example 192.0.2.20/24"]
        direction TB
        bind{"transport.resolve_bind — is_allowed_bind?"}
        rd["gbd — tail loop every POLL_S 2s, plus GET-only api.py on port 8787"]
        child["the agent (claude -p by default) or a command job's argv, its own session, cwd is jobs/JOBID worktree"]
        rbus[("the runner's bus — its own events.jsonl, the only file it appends to")]
        bind -->|"loopback or a trusted-networks address: listen"| rd
        rd -->|"spawn_to_file, stdout+stderr to jobs/JOBID.log"| child
        rd -->|"job-claimed, job-running, job-done"| rbus
      end

      win["Windows runner, LAN — jobs, and sessions through psmux. Scheduled Task supervision (install-windows-stack.ps1; install-service.ps1 for gbd alone). Experimental: the repository's docs/WINDOWS.md."]
    end

    pub["public internet / any globally-routable address"]

    rd ==>|"THE ONLY DISPATCH PATH. Runner initiates: GET /api/bus?from=OFFSET, Authorization Bearer"| capi
    capi -.->|"200 text/plain JSONL + X-Fabric-Bus-Offset — a response, never an instruction"| rd
    bind -.->|"0.0.0.0, ::, and any globally-routable address all raise BindRefused. No flag overrides it."| pub
    capi -.->|"federation mirrors a runner's bus back the same way — measured working, 2026-08-17 first proof"| rbus
    ranges -.->|"the guard's entire allowlist, in code, with no override"| bind
```

**Source:** `transport.py` (`is_allowed_bind`, `resolve_bind`, `read_trusted_networks`,
`BindRefused`, `DEFAULT_PORT = 8787`), `api.py` (`ROUTES`, `serve`), `runner.py` (`tick`,
`fetch`), `federation.py` (`mirror_once`) — D-10, D-19; CONTRACT §5.1, §10.1, §16.1; PROPOSALS
§0, §1.1.

Four properties the code enforces, and one that is an operator's declaration, not code's:

- **The bind guard is a refusal, not a default.** `resolve_bind` refuses `0.0.0.0`, `::`, and
  any globally-routable address unconditionally — that refusal cannot be lifted by any config
  file. What *is* configurable is which private-range CIDR counts as trusted: a bare install
  binds loopback only, and a LAN address becomes bindable only once the operator writes it into
  `trusted-networks`.
- **`Unreachable` moves nothing.** In `runner.tick` the `transport.Unreachable` branch returns
  before the cursor is touched — no job fails, no claim is released. The lid closing is not a
  verdict about a job.
- **The double arrow is the runner's whole inbound surface.** (It is not the whole security story:
  what the runner pulls is the open known issue in [SECURITY.md](../../SECURITY.md).) Every route in `api.ROUTES` is `GET`, and
  the 405 for anything else is answered by `__getattr__` *before* routing and *before* auth, so
  there is no code path from a `POST` to a state read.
- **The conductor's bus is served by the same `gbd` and the same `api.py`** the runner runs.
  There is no separate conductor daemon. `bus.bus_path()` resolves to the cockpit's
  `~/.cockpit/events.jsonl` on a machine that has a cockpit and to `state_home()/events.jsonl` on
  one that does not, which is why a bare runner needs no cockpit.
- **Roaming is the operator's WireGuard, not this code's concern.** CONTRACT §16.1: reaching the
  LAN from outside it is the operator's own existing WireGuard into it, dialed the way they already
  reach anything else there — `gbd` only ever needs to already be on the LAN when it starts.
  An earlier design routed this same problem through a tailnet (`is_allowed_bind` once
  hardcoded the two Tailscale ranges); that ruling is superseded (CONTRACT §16.1-OLD) and the
  code no longer has a `TAILNET_V4`/`TAILNET_V6` constant or a `NoTailnet` exception — both
  labels in an earlier version of this diagram, now gone from the source.

---

## 2. Job lifecycle — nine states, five of them terminal

**The question it answers:** which of the nine `JOB_STATES` can follow which, who emits each, and
where does the "at most one attempt" promise actually live?

### 2a. The states

```mermaid
stateDiagram-v2
    state "job-queued — conductor appended the bound spec to its own bus" as queued
    state "job-unassigned — TERMINAL. Recorded, never executed" as unassigned
    state "job-refused — TERMINAL. Runner, before any worktree exists" as refused
    state "job-claimed — the claim was won, the child is spawned, its pid sidecar is written" as claimed
    state "job-running — worktree is at the spec ref and the child is executing" as running
    state "job-cancel-requested — conductor intent on the conductor's bus. The child is STILL RUNNING here" as cancelreq
    state "job-done — TERMINAL. exit 0 and the artifact is on disk" as done
    state "job-failed — TERMINAL" as failed
    state "job-cancelled — TERMINAL" as cancelled

    [*] --> queued : dispatch.place bound an assignee and the append succeeded
    [*] --> unassigned : no eligible runner, an assignee not admitted or ineligible, missing needs name, or agent auth unmeasured or expiring inside timeout_s
    unassigned --> [*]

    queued --> refused : a needs name is not held, a requires probe exited non-zero, or the spec does not parse
    refused --> [*]
    queued --> queued : claim already exists — start nothing and emit nothing
    queued --> claimed : O_EXCL create of jobs/JOBID.claim won, worktree checked out, sha verified, child spawned
    queued --> failed : the claim WAS won but the attempt died before job-claimed — worktree failure, checkout mismatch, prompt unavailable, or spawn failure
    claimed --> running : the very next statement in start. There is no gap between these two events

    running --> done : exit 0 and the artifact hashes off disk
    running --> failed : non-zero exit, timeout, exit 0 with the artifact missing, or the pid is gone at reconciliation
    done --> [*]
    failed --> [*]

    queued --> cancelreq : gb cancel, before the runner's next tail
    running --> cancelreq : gb cancel, while the child runs
    cancelreq --> cancelled : cancel seen before the child started — finish_unstarted, no worktree ever created
    cancelreq --> cancelled : the runner killed a child it had spawned and read its real exit code
    cancelreq --> failed : the runner killed an ADOPTED child — see the note below
    cancelled --> [*]
```

**Source:** `events.py` (`JOB_STATES`, `TERMINAL_JOB_STATES`, `CANCEL_STATES`), `runner.py`
(`handle_queued`, `start`, `refuse`, `fail`, `succeed`, `finish_unstarted`, `poll_children`,
`_finish_reaped`, `_finish_unreaped`), `dispatch.py` (`place`, `cancel`) — D-10, D-20; CONTRACT
§4.3, §16.1; EVENTS.md §4.

The truths this shape is drawn to keep:

- **`job-cancel-requested` is not a runner state.** It is a line on the conductor's bus. The job
  goes on running while it sits there, which is why the box says so and why §4 exists.
- **A cancelled adopted child reports `job-failed`, not `job-cancelled`.** `_finish_unreaped`
  calls `fail(reason="cancelled")` because a child reparented to init has no readable exit code,
  and the module will not claim an outcome it could not observe. The prettier diagram would have
  drawn one arrow from `cancelreq` to `cancelled`; that arrow would be a lie about the one case
  where the daemon restarted mid-job.
- **`job-claimed` may be the last event you ever see.** If the daemon dies before reconciliation
  runs, nothing else is emitted until it restarts. Do not build a timeout for it.
- **`job-unassigned` and `job-refused` arrive with no preceding `job-claimed`.** Two different
  machines emit them — the conductor and the runner respectively — and CONTRACT §16.15 fixes
  that a conductor-side refusal of an already-chosen machine is `job-unassigned` carrying the
  assignee, never `job-refused`.
- **So can `job-failed`, and that edge is drawn from `queued` on purpose.** `runner.start` emits
  `job-claimed` only after the spawn succeeds, so a worktree failure, a checkout mismatch, an
  unreadable `prompt_file` or a failed spawn produce a lone `job-failed` — **while a claim file
  for that job_id does exist on disk.** A consumer must not require `job-claimed` before a
  result. `EVENTS.md` §4 currently warns about this for `job-unassigned` and `job-refused` only.
- **Exactly one terminal event per `job_id`, across restarts — not across concurrent daemons.**
  A refusal creates no claim file (only a `.done` record), so two `gbd` processes on one box
  would both refuse and both emit. That case is open by design: the claim arbitrates a runner
  against its own restarts, never against a second daemon (CONTRACT §16.23).

### 2b. The order of operations for one dispatch, and what each step costs

The order is not stylistic. Everything free happens before anything expensive, and the claim
happens before the only irreversible act.

```mermaid
flowchart TD
    ev["a job-queued line arrives in a tail batch"] --> mine{"for_me? assignee.fingerprint == this runner's"}
    mine -->|"no"| skip["ignore. Not ours, not an event, cursor advances"]
    mine -->|"yes"| safe{"claim.claim_path — is the job_id safe as a filename?"}
    safe -->|"no"| unsafe["log and drop. A job_id off the bus is untrusted input"]
    safe -->|"yes"| dedup{"has_done or has_claim already?"}
    dedup -->|"yes"| noop["START NOTHING, EMIT NOTHING. This is cursor replay, a duplicate dispatch, or a second daemon"]
    dedup -->|"no"| body{"a command job whose argv was elided? fetch its body: GET /api/job-bodies/DIGEST on the conductor, hash checked"}
    body -->|"fetch or check fails"| ref0["job-refused, naming why. No worktree, no claim"]
    body -->|"no body needed, or it checked"| parse{"spec.parse — 40-hex ref, exactly one prompt or an argv, requester is conductor or a session subject"}
    parse -->|"problems"| ref1["job-refused, every problem listed. No worktree, no claim"]
    parse -->|"ok"| needs{"needs: creds.env_for — does runner.env hold every NAME?"}
    needs -->|"missing"| ref2["job-refused naming the credential NAME. Never a value, not even truncated"]
    needs -->|"held"| probes{"requires: each probe via /bin/sh -c, per-probe timeout, must exit 0"}
    probes -->|"a probe failed"| ref3["job-refused naming the exact probe"]
    probes -->|"all exit 0"| cancelseen{"is this job_id in self.cancelled — has a cancel for it been seen at any point since this daemon started?"}
    cancelseen -->|"yes"| unstarted["job-cancelled via finish_unstarted. No worktree is ever created"]
    cancelseen -->|"no"| cl{"claim.claim — O_CREAT O_EXCL O_WRONLY on jobs/JOBID.claim"}
    cl -->|"False, it existed"| noop
    cl -->|"True, we won it"| wt["worktree.create at the spec ref, then verify the checked-out sha equals it"]
    wt --> spec["write jobs/JOBID.spec, 0600, temp+fsync+rename"]
    spec --> spawn["proc.spawn_to_file — log opened O_APPEND 0600 BEFORE the fork, stdin /dev/null, start_new_session"]
    spawn --> sidecar["claim.record_child — O_EXCL sidecar carrying pid and pid_start"]
    sidecar --> emit["emit job-claimed, then job-running"]
```

**Source:** `runner.py` (`handle_queued`, `env_for_job`, `start`), `claim.py` (`claim`,
`record_child`), `proc.py` (`spawn_to_file`), `creds.py` (`env_for`), `labels.py` (`run_probes`)
— D-10, D-14, D-18; CONTRACT §4.3, §4.4, §6, §16.1.

Costs, stated:

- **The two refusals come first because they are free.** A missing credential name or a missing
  binary costs one file read and one `sh -c`. Discovered after the claim they would cost a
  checkout and, measured on the first proof's shape, eight minutes.
- **The claim cannot carry the pid, so there are two files.** A pre-spawn claim is the only kind
  that makes `O_EXCL` mean anything, and a pid does not exist before the spawn. `jobs/JOBID.claim`
  is the exclusion token; `jobs/JOBID.child` is the identity record. A crash in the window between
  them leaves a claim with no verifiable identity, and reconciliation reports that as **failed,
  citing "no pid_start, can never be verified"** — correct, because an unidentifiable child must
  be neither adopted nor retried.
- **The log file is opened before the fork, and that is what makes adoption possible.** After a
  daemon restart the surviving child belongs to init and is no longer waitable. Its output had to
  never be in a pipe this daemon held. The cost is named rather than hidden: that file is the one
  surface where a leaked credential value can linger, it must persist for adoption to work, and
  `GET /api/jobs/JOBID/log` serves it — so **the boundary on it is the bearer token and the
  trusted LAN, not its 0600 mode** (CONTRACT §16.20).

### 2c. Reconciliation, on daemon restart

```mermaid
flowchart TD
    start["gbd starts. claim.reconcile is called first, unconditionally"] --> walk["for each jobs/JOBID.claim with no matching .done"]
    walk --> src{"pid_start in the claim?"}
    src -->|"yes"| chk
    src -->|"no"| side{"pid_start in the .child sidecar?"}
    side -->|"yes, pid_source is child"| chk
    side -->|"no"| unver["FAILED — claim recorded no pid_start, so it can never be verified"]
    chk{"proc.alive — pid EXISTS and its start-time EQUALS the recorded one"}
    chk -->|"both match"| adopt["ADOPTED. Re-register, emit NOTHING yet, poll the pid and read the child's own log. Exactly one result when it ends, with exit_code null"]
    chk -->|"pid exists, different start-time"| reuse["FAILED — that pid belongs to a different process now. Pid reuse and a crash want different human responses"]
    chk -->|"pid gone"| gone["FAILED — pid is gone, citing the recorded pid and pid_start plus the start-time observed now"]
    adopt --> pure["claim.reconcile WRITES NOTHING and imports no bus. runner.py turns each outcome into a done record and one event"]
    unver --> pure
    reuse --> pure
    gone --> pure
```

**Source:** `claim.py` (`reconcile`, `_observed_start`), `proc.py` (`alive`, `pid_start`,
`spawned_popen`), `runner.py` (`reconcile`, `_finish_unreaped`) — D-10; CONTRACT §4.3, §16.1,
§16.2.

**An adopted job's result carries `exit_code: null`, and null must never be read as 0.** Its
outcome is decided by the artifact — present means done, absent means failed, and the reason says
which. That is the only honest verdict available for a process nobody could wait for.

---

## 3. Pull dispatch — the invariant is the absence of an arrow

**The question it answers:** what exactly happens between `gb post` and a running child, and
where is the "nothing can be pushed to a runner" claim visible?

Look at the arrows pointing at the runner. There is exactly one, it is dashed, and it is the
**response to a request the runner made itself**. Nothing in this diagram can start work on the
runner; the conductor appends a line to its own file and waits to be read.

```mermaid
sequenceDiagram
    autonumber
    actor the operator
    participant CLI as gb post — CLI on the conductor machine
    participant D as dispatch.py — place
    participant CBUS as conductor bus — events.jsonl
    participant CAPI as conductor gbd — api.py, GET-only
    participant R as runner gbd — the tail loop
    participant CUR as peers/conductor.cursor on the runner
    participant FS as jobs/ on the runner
    participant RBUS as runner bus — its own events.jsonl

    The operator->>CLI: gb post --repo --ref 40hex --select os=linux --needs --requires
    CLI->>D: place(request) — no assignee yet
    Note over D: inventory from state_home()/runners, operator-verified. A runner's self-report never overrides it (D-20)
    D->>D: choose, bind assignee, spec.parse the bound spec, validate_assignee, needs gate, auth-expiry gate
    D->>CBUS: append job-queued, one O_APPEND write, payload is the spec verbatim
    D-->>CLI: outcome queued, spec_sha256, bus path
    Note over CBUS,R: NO ARROW LEAVES THE CONDUCTOR HERE. The job now exists only as bytes in a file.

    loop every POLL_S = 2.0s, forever
        R->>CUR: bus.read_cursor — a byte offset persisted on the runner
        CUR-->>R: offset
        R->>CAPI: GET /api/bus?from=offset, Authorization Bearer
        CAPI->>CBUS: bus.read_from(offset)
        CBUS-->>CAPI: bytes, new_offset
        CAPI-->>R: 200 JSONL + X-Fabric-Bus-Offset naming the true first byte
        Note over R: THE ONLY INBOUND ARROW IS THIS RESPONSE. Every route on a runner is GET and every other method is 405 before routing and before auth (CONTRACT 10.1, D-10)
        R->>R: batch start = new_offset minus len(bytes). Per line, act only on job-queued for_me or job-cancel-requested
        R->>FS: O_EXCL claim, worktree at the spec ref, spawn_to_file, O_EXCL child sidecar
        R->>RBUS: job-claimed, then job-running
        R->>CUR: bus.write_cursor, ONLY past events whose claim attempt was DECIDED
    end
```

**Source:** `dispatch.py` (`place`, `queued_event`), `bus.py` (`append`, `read_from`,
`read_cursor`, `write_cursor`), `runner.py` (`tick`, `handle_batch`, `handle_event`,
`handle_queued`), `api.py` (`_route_bus`, `ALLOWED_METHODS`), `transport.py` (`fetch_since`) —
D-10; CONTRACT §10.1, §16.3; PROPOSALS §1.2, §1.3.

- **Read first, act, ack last.** `handle_batch` advances the cursor only past lines it decided. An
  exception on one line **breaks the loop and leaves the cursor behind that line**, so the next
  tick replays it — and replay is a no-op because `claim()` returns `False`. Skipping the line
  instead would lose a dispatch silently, which is the one outcome nobody can debug later.
- **The batch's start offset is derived from the bytes received, not from what was asked.**
  `bus.read_from` resets to 0 past EOF, so trusting `from=` would misnumber a replay. The same
  reasoning forces `X-Fabric-Bus-Offset` on the wire (§16.3).
- **Delivery is at-least-once, execution is at-most-one-attempt.** A crash after the claim and
  before the spawn is zero executions plus an honest `job-failed`. Replaying the cursor from zero
  starts nothing.
- **Cost of the pull: dispatch is not instant.** A job waits up to `POLL_S` — 2 seconds — before
  a runner notices it, forever, on every job. That is the price of the missing arrow and it is
  the cheapest thing in the system.
- **What is not drawn because it does not exist:** CONTRACT §10.2's `POST /api/jobs` on the
  conductor. There is **no `do_POST` anywhere in galaxy-brain**; `gb post` calls `dispatch.place`
  in-process and appends to the local bus. The loopback HTTP surface is designed, not built.

---

## 4. Cancellation — why it is two-phase, and what it costs

**The question it answers:** if the conductor can decide to cancel, why can it only report
"requested"?

Because there is no cancel route on a runner, deliberately. A push would save a couple of
seconds and would spend "no inbound route can cause execution or mutation" — the invariant the
whole GET-only surface exists to hold. So a cancel travels exactly the way a dispatch does: as a
line on the conductor's bus that the runner finds on its next tail.

```mermaid
sequenceDiagram
    autonumber
    actor the operator
    participant CLI as gb cancel JOBID
    participant D as dispatch.cancel
    participant CBUS as conductor bus, reachable only as GET /api/bus
    participant R as runner gbd
    participant K as the child process group
    participant RBUS as runner bus

    The operator->>CLI: gb cancel 20260817-142530-9f3ab1
    CLI->>D: cancel the job id — refuses anything that is not one
    D->>CBUS: append job-cancel-requested, payload reason and requested_by conductor
    D-->>CLI: outcome REQUESTED, never cancelled
    Note over D,CLI: The conductor cannot observe a process on another machine. Claiming cancelled would be a verdict the bus is not allowed to carry.

    Note over R: up to POLL_S = 2.0s of not knowing yet. The child is still working.
    R->>CBUS: GET /api/bus?from=offset — the next ordinary tail
    CBUS-->>R: the job-cancel-requested line
    R->>R: handle_cancel — add job_id to self.cancelled, then cancel_running if this runner holds it
    R->>K: os.killpg(getpgid(pid), SIGTERM) — the GROUP, because the agent spawned its own tools
    Note over R,K: waits up to KILL_GRACE_S = 5s, polling the Popen so a corpse is not SIGKILLed pointlessly
    R->>K: os.killpg(..., SIGKILL) if it is still there
    Note over R: the terminal event is emitted by poll_children at the TOP OF THE NEXT TICK
    R->>RBUS: job-cancelled with the real exit code — or job-failed if the child was ADOPTED and has no readable code
```

**Source:** `dispatch.py` (`cancel`), `runner.py` (`handle_cancel`, `cancel_running`, `_kill`,
`poll_children`, `_finish_reaped`, `_finish_unreaped`, `KILL_GRACE_S`, `POLL_S`), `events.py`
(`CANCEL_STATES`) — D-10; CONTRACT §10.1, §10.2; EVENTS.md §4.

- **Worst-case latency, from the code:** up to `POLL_S` (2s) before the runner sees the intent, up
  to `KILL_GRACE_S` (5s) between SIGTERM and SIGKILL, plus up to another `POLL_S` before
  `poll_children` reaps and emits — so roughly **nine seconds** in the worst case, and the
  `_kill` grace period blocks that runner's tail loop while it waits.
- **A cancel for a job this runner has not been dispatched yet is remembered, not answered.**
  `handle_cancel` records the id and returns; `handle_queued` checks the set, so a cancel that
  arrives in the same batch as its dispatch still takes effect and no worktree is created.
- **A cancel for a job on a different runner is remembered by every runner that reads the line**,
  and never emitted by any of them — the terminal event belongs to the machine that held the job.

### 4.1 The native-Windows divergence — built (taskkill, not yet a Job Object)

The POSIX diagram above has no valid Windows translation, so win32 has its own branch:
`proc.spawn_to_file` creates the child with `CREATE_NEW_PROCESS_GROUP`, and `runner._kill` calls
`kill_windows` there, which sends `CTRL_BREAK_EVENT` and then `taskkill /T /F` (POSIX keeps
SIGTERM/SIGKILL to the process group). This heading said **DESIGNED, NOT BUILT** until those
branches landed. WSL still does not count as coverage — it has `/proc`, real signals and process
groups, which are exactly the things win32 lacks. The diagram below is the shape the code follows;
its Job Object stage is the one part not built (`proc.py` explains why: it needs `ctypes` against
kernel32).

```mermaid
flowchart TD
    req["job-cancel-requested seen on the runner's next tail — same pull path, unchanged"] --> flag{"was the child spawned with subprocess.CREATE_NEW_PROCESS_GROUP?"}
    flag -->|"no"| dead["there is no graceful stage at all. The flag must be set in spawn_to_file's Windows branch, not chosen at cancel time"]
    flag -->|"yes"| graceful["STAGE 1 graceful — os.kill(pid, signal.CTRL_BREAK_EVENT). The nearest thing win32 has to SIGTERM, and it reaches the group"]
    graceful --> wait{"did the tree exit inside the grace period?"}
    wait -->|"yes"| ev1["job-cancelled, payload records stage 1 and the real exit code"]
    wait -->|"no"| force["STAGE 2 forceful — TerminateJobObject on a Job Object the child was created in, else taskkill /T /F /PID"]
    force --> ev2["job-cancelled, payload records stage 2. A CTRL_BREAK exit and a TerminateProcess exit are DIFFERENT FACTS and the bus carries facts"]
```

Three things that diagram is drawn to prevent someone assuming:

- **`Popen.terminate()` and `Popen.kill()` both map to `TerminateProcess`** — immediate,
  unblockable, no chance to flush, and it kills **one process**. `claude` spawns children, so a
  naive port leaves orphaned grandchildren holding the worktree.
- **A Job Object is more correct than `taskkill /T`.** Membership is inherited and cannot be
  escaped; `taskkill /T` walks a *snapshot* of the tree and can miss a process spawned during the
  walk.
- **The test must assert the tree died, by independent observation, not the parent** — the same
  standard D-18 sets for job execution.

**Source:** CONTRACT §17.1, §17.2 (design); `proc.py` and `runner.py` (the code). Two more places
the POSIX assumption used to be load-bearing on that box, both since given a win32 branch:
`labels.probe_argv` runs `requires:` probes under `cmd /c` there (before, every job carrying
`requires:` was refused on Windows for want of `/bin/sh`), and `proc.pid_start` asks PowerShell for
the process creation time there, so the claim identity is reuse-proof on win32 too.

---

## 5. Federation — per-origin byte cursors, and the one path that stops itself

**The question it answers:** how does the conductor come to see a runner's events without anybody
writing to anybody else's file, and what happens when the numbers stop making sense?

Every machine appends only to its own bus. The conductor becomes able to see host-a's events by
fetching them and appending a **stamped verbatim copy** to its own bus. Identity is the pair
`(origin, origin_offset)`; local offset is not identity, because the same event lands at a
different byte position here than it had there.

### 5a. One line's journey through the mirror

```mermaid
flowchart TD
    fetch["transport.fetch_bytes_since — returns BusBytes: raw bytes, served_offset, STATED, next_offset"] --> stated{"did the peer send X-Fabric-Bus-Offset?"}
    stated -->|"no"| refuse["raise PeerNotReplicable. NOTHING mirrored, cursor UNTOUCHED, no bus event. Not sticky — the next pass mirrors as soon as the peer sends the header"]
    stated -->|"yes"| shrink{"is served_offset BELOW our cursor, or is served plus the batch length BELOW the origin_size we recorded?"}
    shrink -->|"yes"| reset["federation-reset on the bus FIRST, then the cursor is marked stopped, then raise FederationReset. NO automatic recovery, ever"]
    shrink -->|"no"| lines["_iter_origin_lines over RAW BYTES, offsets counted from served_offset. The half-written trailing fragment is dropped and picked up whole next pass"]
    lines --> blank{"blank line?"}
    blank -->|"yes"| next["skip. A blank line is not a corrupt line"]
    blank -->|"no"| parseable{"bus.parse gives a dict?"}
    parseable -->|"no"| unpars["skipped_unparseable — the ONLY one of the three skip counters worth investigating"]
    parseable -->|"yes"| stamped{"does it already carry origin or origin_offset?"}
    stamped -->|"yes"| skipm["skipped_mirrored. Loop prevention lives in mirrored_line, which REFUSES to stamp a stamped line. Feed this module its own output and it produces nothing"]
    stamped -->|"no"| dup{"origin_offset STRICTLY GREATER than last_mirrored_offset?"}
    dup -->|"no"| skipd["skipped_duplicate. Dedup is ONE INTEGER COMPARE — no in-memory set to bound, no tail-scan on startup"]
    dup -->|"yes"| app{"bus.append the verbatim line plus exactly two keys"}
    app -->|"False, full disk"| stop["stop the batch AT this line and record a cursor that RESUMES HERE. Advancing past an event we failed to write is the one thing worse"]
    app -->|"True"| ok["mirrored += 1, last_mirrored_offset = this origin_offset"]
    ok --> cur["AFTER the appends: one atomic temp+rename cursor carrying offset, last_mirrored_offset and origin_size TOGETHER"]
```

### 5b. The same mechanism with real numbers

The first five lines are `EVENTS.md` §4's examples — 780, 389, 376, 522 and 527 bytes including
newlines, measured from that page on 2026-12-01 — so the sixth, the `job-done`, starts at byte
2594. Its own length (300) and
everything after pass 1 are chosen here to make the arithmetic followable; the offsets are what
the code computes from them.

```mermaid
sequenceDiagram
    autonumber
    participant F as federation.mirror_once on the conductor
    participant CUR as federation/host-a.cursor
    participant P as host-a /api/bus
    participant L as the conductor's own bus

    rect rgb(240,240,240)
    Note over F,L: PASS 1 — first contact. last_mirrored_offset defaults to -1, because offset 0 is a REAL line
    F->>CUR: read_state
    CUR-->>F: offset 0, last_mirrored_offset -1, origin_size 0
    F->>P: GET /api/bus?from=0
    P-->>F: 2894 bytes, X-Fabric-Bus-Offset 0, stated true
    F->>L: append 6 stamped lines at origin_offset 0, 780, 1169, 1545, 2067, 2594
    F->>CUR: ONE record — offset 2894, last_mirrored_offset 2594, origin_size 2894
    end

    rect rgb(240,240,240)
    Note over F,L: PASS 2 — one new 410-byte line at the origin. Ack last, always.
    F->>P: GET /api/bus?from=2894
    P-->>F: 410 bytes, X-Fabric-Bus-Offset 2894, stated true
    F->>L: append 1 stamped line at origin_offset 2894
    F->>CUR: offset 3304, last_mirrored_offset 2894, origin_size 3304
    Note over F,CUR: A crash between the appends and this write re-fetches and re-mirrors that ONE BATCH. Exactly-once holds at batch boundaries, at-least-once WITHIN a batch (CONTRACT 16.11)
    end

    rect rgb(240,240,240)
    Note over F,L: PASS 3a — the peer's daemon is old and sends no header
    F->>P: GET /api/bus?from=3304
    P-->>F: 512 bytes, NO X-Fabric-Bus-Offset, stated false
    F->>F: raise PeerNotReplicable. Cursor still 3304, nothing appended, nothing on the bus, peer stays in the rotation
    end

    rect rgb(240,240,240)
    Note over F,L: PASS 3b — the origin's bus was cut to 900 bytes in place (the same file, so the same generation). read_from(3304) is past EOF, so it reset to 0
    F->>P: GET /api/bus?from=3304
    P-->>F: 900 bytes, X-Fabric-Bus-Offset 0, stated true
    F->>F: served 0 is BELOW our cursor 3304 — SHRINK
    F->>L: append federation-reset — reason origin bus shrank, cursor_offset 3304, origin_size_at_cursor 3304, observed_size 900
    F->>CUR: mirroring stopped, reason recorded. Sticky across restarts because it lives in the cursor, not in RAM
    F->>F: raise FederationReset. Mirroring of this origin will NOT resume by itself
    end
```

**Source:** `federation.py` (`mirror_once`, `mirrored_line`, `is_mirrored`, `read_state`,
`_reset`, `_iter_origin_lines`, `mirror_loop`), `bus.py` (`read_from`, `read_cursor`,
`write_cursor`), `transport.py` (`fetch_bytes_since`, `OFFSET_HEADER`), `api.py`
(`X-Fabric-Bus-Offset`) — D-12; CONTRACT §16.3, §16.9, §16.10, §16.11, §16.12; PROPOSALS §3.2.

Why the shrink path stops instead of recovering: after a rotation, `(origin, origin_offset)`
**collides with lines already mirrored under different content**. Re-mirroring from 0 would
duplicate events under identities that already mean something else; skipping ahead would drop
events. Neither is a machine's call, so a human reads the event and decides. Phase 1 additionally
forbids rotation outright, and nothing in code prevents one. What code does is DETECT a
replaced file: every bus carries a **generation** (`events.jsonl.generation`, CONTRACT §16.3a),
the peer states it, and a mirror that sees it change stops with `federation-reset`, reason
*"origin bus was replaced (generation changed)"*, before the size comparison above is even
reached — the case §16.12 once called undetectable (a replacement at or above the cursor
offset). Sealing and archiving a bus on purpose is TASKS.md task 15.

Three more properties the diagram is drawn to keep honest:

- **Every offset is a count of bytes actually received.** The bytes variant of the fetch exists
  because `errors="replace"` inflates one bad byte into a three-byte U+FFFD, and a cursor built
  from a re-encoded length drifts past EOF — which trips `read_from`'s reset and replays the whole
  bus forever.
- **A mirror carries every parseable un-mirrored line, fabric vocabulary or not.** Filtering is
  the consumer's policy (§16.10). And `Unreachable` produces no cursor write, no bus event, and no
  state change of any kind — an absence is not a fault, and a laptop lid must never put a
  fault-shaped line on the bus. Retry backs off doubling to `BACKOFF_MAX_S = 300s`.
- **Built and wired.** `mirror_loop` runs as a `gbd` thread on the conductor (the machine with
  no `conductor.json`), mirroring each peer in `runners` that has an address; `gbd --no-mirror`
  turns it off. This bullet said "built, not wired" until it was.

---

## 6. Attach — read-only, offset-resumable, and no route that accepts input

**The question it answers:** how can the cockpit attach to and detach from a session on another
machine while "no runner exposes keystroke entry off-box" stays literally true?

By splitting attach in two. The cockpit gets a **read-only byte stream**; a human gets **their own
ssh**. Those are two different channels and only one of them is an API route.

```mermaid
flowchart TB
    subgraph runner["on the runner"]
      direction TB
      pane["tmux pane running the session's argv — an ARGV LIST, never a string, so tmux cannot hand it to /bin/sh"]
      pipe["tmux pipe-pane, OUTPUT DIRECTION ONLY. pipe-pane -I is never used and the tests grep this file for forbidden verbs"]
      ring[("sessions/NAME.stream — bounded ring buffer, 0600. RING_BYTES 256 KiB high water, trim_stream drops to 192 KiB")]
      base[("sessions/NAME.offset — the logical offset of the buffer's first SURVIVING byte, so offsets stay honest across a trim")]
      pane -->|"the pipe command appends the pane's output to the buffer file"| pipe
      pipe --> ring
      ring -.->|"trim records what it dropped"| base
    end

    subgraph read["the three readers, and what each one costs"]
      direction TB
      api["GET /api/sessions/NAME/stream?from=N — api.py _route_session_stream. THE SINGLE EMITTER of session-attached and session-detached"]
      mcp["MCP fabric_session_output — one-shot read. Emits NOTHING: a read-only server must not append, so an MCP watcher is INVISIBLE in the cockpit's attach view"]
      ssh["ssh -t RUNNER tmux attach -t NAME — A SEPARATE CHANNEL, NOT AN API ROUTE. The operator's own ssh credentials, their terminal. attach_hint RETURNS THIS STRING and never executes it"]
    end

    ring -->|"sessions.read_stream(name, offset) — byte offsets, half-written trailing line left for the next call, new_offset is AUTHORITATIVE"| api
    ring --> mcp
    ssh ==>|"the ONLY path a keystroke can reach the pane — a human's own ssh session on the box, never the daemon"| pane

    api -->|"open = attach"| att["session-attached — observer, mode read-only, offset. Means SOMEBODY STARTED READING and nothing more"]
    api -->|"close = detach, emitted in a finally"| det["session-detached — observer, duration_s, offset"]

    gap{"is the caller's offset older than the buffer's base, or ahead of its end?"}
    api --> gap
    gap -->|"yes"| notice["in-band line: [fabric] stream gap: N bytes dropped before offset X; resuming at X. Plus X-Fabric-Stream-Base and -End headers so a client can compare NUMBERS instead of parsing a sentence"]
    gap -->|"no"| bytesout["raw pane bytes from the requested offset"]

    guard["ANY method other than GET on ANY route: 405 with Allow GET, decided by __getattr__ BEFORE routing and BEFORE auth. There is no POST, PUT, PATCH or DELETE in a runner's routing table, and NO ROUTE TAKES AN INPUT PARAMETER"]
    guard --- api
```

**Source:** `sessions.py` (`create`, `read_stream`, `stream_bounds`, `attach_hint`,
`RING_BYTES`, `RING_KEEP_BYTES`, `GAP_NOTICE_PREFIX`, `_pipe_pane_on`), `api.py`
(`_route_session_stream`, `_client_gone`, `_session_event`, `_stream_offsets`, `ROUTES`),
`bin/gb` (`cmd_attach`) — D-10, D-17; CONTRACT §7, §11, §16.16, §16.17, §16.19, §16.25.

- **One emitter, settled harder than the ruling asked.** `sessions.open_stream` and
  `StreamReader` were **deleted**, not merely left unused, so the second emitter of
  `session-attached` is absent by construction. `sessions.py` emits neither event and a test
  asserts it.
- **Detach is honest because attach is resumable.** A cockpit that reconnects with `?from=N` does
  not lose the buffer, so closing the stream costs nothing and nobody is tempted to hold it open
  forever.
- **An idle session must still notice a departed client**, and this route cannot write a
  keepalive: its body is raw pane bytes with no framing, so there is no byte that a reader would
  not mistake for session output. `_client_gone` peeks the socket for EOF instead. Measured
  before it existed: a chatty session reported `session-detached` about 2s after its client left;
  an **idle one reported nothing at all** and leaked the handler thread.
- **The buffer is a live tail, not history.** 256 KiB is a few thousand lines. History lives on
  the bus and in a job's log. And **a session's stream misses its own first line or two** —
  tmux starts the pane's command as the session is created and `pipe-pane` attaches one command
  later. The only closure is to start an idle shell and *type* the command in, which is the exact
  keystroke path §7 forbids. So the rule is stated instead: **if something needs the first byte,
  it is a job, not a session** (a job's log is opened before the fork and has no gap).
- **What the buffer contains, honestly:** whatever the agent printed, and an agent handed a
  credential can print it. 0600 inside `state_home()/sessions/` (0700), and nothing ever copies
  buffer content into a bus event.
- **Wired as of 2026-08-17** (CONTRACT §16.28; this bullet used to say "built, not wired").
  `runner.handle_session_request` pulls `session-requested` off the conductor's bus, validates the
  spec, gates on `needs:`, runs `requires:` and calls `sessions.create`, which emits
  `session-started` itself. Nothing is pushed — the runner still only reads a byte offset. A
  request nothing can take is `session-unassigned` (conductor); a request the runner will not
  start is `session-refused` (runner), **not** a `session-ended`, because a session that never
  started did not end. `gb sessions` and `gb attach` still only read and print, which is
  all they ever claimed to do.

---

## 7. What these diagrams deliberately do not show

Anything absent from the drawings is absent from the code. Named here so nobody reads a gap as an
oversight and helpfully fills it.

| not drawn | status | why |
|---|---|---|
| **`POST /api/jobs` and `POST /api/jobs/JOBID/cancel` on the conductor** (CONTRACT §10.2) | designed, **not built** | There is no `do_POST` in galaxy-brain. `gb post` and `gb cancel` call `dispatch.py` in-process and append to the local bus. Drawing a loopback HTTP box would imply an endpoint a cockpit could call today. |
| **Sessions as requesters** | cooperative bound + audit (OQ4) | `spec.parse` now accepts `conductor` OR a session subject (FORMAT only); authorization is the per-project **admission envelope** at post time (`galaxybrain/envelope.py`). A manager session submits by naming an operator-authored **operation** (`gb submit`); the operator's envelope binds repo/ref/command/needs/targets and a budget, and every decision is on the bus. **On a single-UID host this bounds a COOPERATIVE manager and audits it — it is not a boundary against a hostile one** (a same-UID process can bypass it); real enforcement needs privilege separation. See `notes/PROPOSALS-ADMISSION-ENVELOPE.md`. |
| **mTLS, certificates, or wire-level fingerprint pinning** | **not built** (CONTRACT §16.1) | Wire authentication is a bearer alone: a per-node credential, or the shared token while the legacy switch is on. The fingerprint is real Ed25519 and `admitted-peers` is a real gate, but nothing verifies an identity *on the socket*. D-19's "mutual pinning" is unbuilt, so no diagram shows a handshake. The trusted-LAN scoping in `trusted-networks` is what actually keeps strangers off the socket; another device already on that LAN could reach a runner with a stolen token. mTLS remains a later, optional, in-band layer (§16.1 point 5) if that is ever not enough. |
| **A relay verb** | the named seam | A mirror is verbatim and origin-stamped. A relay — a new local event that *cites* an original's identity — is what a third-machine requester will need, and it collides head-on with the never-re-mirror rule. There is no `relay()` and no parameter that would become one. |
| **Write federation** | not built | Every machine appends only to its own bus. No diagram has an arrow into somebody else's `events.jsonl`. |
| **A reconciliation loop, `restart: always`, eviction, rescheduling** | not built | Placement happens once, at dispatch, and is final. A reconciler that can restart work can also start it twice, and at-most-one-attempt is the property the claim exists to protect. |
| **Resource limits, quotas, namespaces, RBAC** | none exist | A job is a native OS process in a worktree with a filtered environment. There are no cgroups and no limits at all. Drawing a boundary around the child would overstate its isolation. |
| **Any UI** | not this layer | The cockpit is brainstem's (`brainstem/` in this repository, behind the boundary in `docs/BOUNDARIES.md`); galaxy-brain's own interfaces are the CLI and the `fab` TUI. `docs/EVENTS.md` and `docs/API.md` are the interface the cockpit consumes. |
| **A pool of fungible runners, or k8s under anything** | analogy only | Runners are not fungible and there is no pool. k8s semantics are in; k8s implementation is out, because there is no macOS container runtime and Premiere needs the native OS. |
| **An input path into a session** | forbidden | No route accepts input, no function takes one, not even unused or disabled. If the operator ever wants keystroke entry off-box it gets its own decision and its own gate, never a parameter that was already sitting there. |
| **A tailnet, anywhere in the stack** | **superseded**, historical only (CONTRACT §16.1-OLD) | An earlier design (§1 above once drew this) required Tailscale between the roaming Mac and a fixed public host, and hardcoded its two CIDR ranges into the bind guard. The operator rejected it (*"I just really wanted to avoid tailscale as part of the stack"*) on the way to the settled LAN-primary ruling. The code has no `TAILNET_V4`/`TAILNET_V6` constant and no `NoTailnet` exception any more; `resolve_bind()` raises `BindRefused`, not `NoTailnet`. |
| **The Windows runner beyond jobs-only + Scheduled Task supervision** | **built since**, experimental | Sessions run through psmux, `install-windows-stack.ps1` supervises gbd and stemd from one Scheduled Task, and cancellation, `requires:` probes and claim identity have win32 branches (§4.1). This row said "partially built ... jobs-only, no sessions" until then. Feature by feature: the repository's `docs/WINDOWS.md`. WSL is still not Windows coverage. |
| **MCP write tools** — `fabric_post_job`, `fabric_cancel_job` | deliberately unregistered | An agent posting a job through MCP *is* a session posting a job, which is exactly what OQ4 gates. Shipping the write tool would deliver sessions-as-requesters through the back door, unauthorized and unmetered, while the plan still says it is gated. (These are the literal, unrenamed MCP tool identifiers — `docs/MCP.md`.) |
| ~~A process that mirrors, and a process that creates a session from a pulled spec~~ | **now built AND wired** (2026-08-17) | `federation.mirror_loop` and `sessions.create` now run: the mirror as a `gbd` thread on the conductor, session creation in the runner's tail loop. This row is kept rather than deleted because it is the clearest example of what this table is for — both were real, tested code that ran nowhere, and 833 passing tests never noticed. |

For the non-visual half: `docs/CONCEPTS.md` for the model and the k8s analogy's limits,
`docs/CONTRACT.md` for the interface, `docs/EVENTS.md` for the bus vocabulary, `docs/API.md` for
the routes as the code actually answers them.
