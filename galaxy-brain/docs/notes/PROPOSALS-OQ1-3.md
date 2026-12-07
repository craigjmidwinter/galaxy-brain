# Proposals — OPEN-QUESTIONS 1–3

Design only. Nothing built, nothing installed, no other project's repo touched.
Written 2026-08-17 against the plan of record (`docs/PLAN-OF-RECORD.md`, formerly README.md) and PLAN.md v4, which already
carries decisions on all three (D-10 claim protocol, D-11 credentials, D-12 federation,
plus D-19 transport and D-20 inventory). These proposals **concretize those decisions to
the file-and-wire level** so a builder invents nothing — except in three places where
measurement contradicts the plan, each flagged for the operator.

Everything below is shaped by one target: **a runner on host-a, orchard's dual
cross-check as the first posted job, laptop lid closed mid-run.**

---

## 0. Ground truth as read (2026-08-17, read-only probes)

The plan was written from inference. These were readings of the real machines; the addresses
and machine specifics below are now shown as examples. Four of them change answers.

| Fact | Reading (machine details are examples) | Consequence |
|---|---|---|
| **host-a is a public internet host** | a public address (for example `203.0.113.10`), Ubuntu 20.04; a public `sshd` with several keys in `authorized_keys`; also runs unrelated workloads | Not a hardened single-purpose runner. Raises the price of putting publish tokens on it. |
| **host-a cannot reach the laptop** | the laptop is on a private address (for example `192.0.2.10`) behind NAT; a TCP probe from host-a to the daemon's address → unreachable | **D-10's pull model has no route.** §1.1. |
| **No tailnet exists** | `tailscale` absent on both machines | the plan of record's "tailnet only" is aspiration, not state. §3.1. |
| **`claude` is installed on host-a and working — but its credentials file does not say so** | `~/.local/bin/claude` runs; live `claude` processes on the box; the `claudeAiOauth` record had been rewritten that day with **both tokens empty**, `expiresAt: 0`, and a `refreshTokenExpiresAt` already in the past | **The file is not an oracle for "can this machine run claude".** An earlier reading of this table drew the opposite conclusion from the timestamp alone and was wrong — §2.1. |
| Toolchain gaps | `node` not on PATH (claude runs anyway — bundled), `python3` = 3.8.10, **no `stockfish`**, `git`/`docker`/`tmux`/`jq` present, Ubuntu 20.04 is past standard support | Labels can't express these. §2.4. |
| Bus reality | `~/.cockpit/events.jsonl` 2.19 MB, flat one-object-per-line, keys `ts session window state msg cwd ntype source mid last_msg`; `events.cursor` = 8-byte offset, **daemon never writes it**; `/events` SSE already does fetch-by-cursor with `Last-Event-ID` = byte offset; fleet rows come from `C.survey()` over tmux, **not** from the bus | Job events can ride the existing bus without manufacturing phantom fleet rows. §1.2. |

Side finding, not ours to fix: the cockpit's phone hostname resolved to a private address
that was not this laptop's. The phone URL currently points at nothing. Reported, untouched.

---

## 1. OQ1 — the runner claim protocol

**The question as asked:** how does a runner claim a job without a central scheduler?
**The answer already decided (D-10):** there is no race to arbitrate — the conductor
assigns, the runner pulls, execution is at-most-one attempt via an `O_EXCL` claim file.
That decision survives contact. What does not survive is its *direction*.

### 1.1 The direction problem, and the three honest options

D-10 says runners tail the conductor's bus. Measured: **host-a has no route to the
laptop.** The laptop is behind NAT on a roaming address; host-a is a fixed public host.
The connection that works today runs laptop → host-a, which is the opposite of the one
D-10 needs. This is topology, not configuration.

- **(A) Tailnet, then pull exactly as D-10 says.** Both machines join; host-a reaches the
  laptop on a stable address that survives roaming and sleep.
  *Costs:* a new dependency on both machines and a third-party coordination service inside
  the trust path of a system whose stated boundary is "no public exposure"; device
  admission lives in a web console, so the cockpit-side `admitted-peers` file becomes the
  second gate rather than the only one.
- **(B) Push the spec, pull the results.** The conductor `ssh`es to host-a under a
  restricted key (`command="cockpit-job-accept",restrict`) and writes the spec into the
  runner's inbox; results come home by the conductor fetching host-a's bus — the
  direction that already works. Zero new dependencies, works from any network the laptop
  is on.
  *Costs:* **an inbound route now causes execution**, which is the one thing D-10 phrased
  absolutely. Mitigated but not erased: the route is one forced command, reachable only by
  one admitted key, and the runner validates the spec before acting. In a system whose
  entire history is about automation not typing into things, spending an absolute is
  expensive even when the arithmetic looks fine.
- **(C) Reverse tunnel, pull preserved verbatim.** The laptop opens `ssh -R` to host-a
  (`GatewayPorts no`, so the forwarded port is loopback-only there); the runner pulls from
  `localhost:<port>` and its inbound surface stays read-only. Nothing new is exposed, no
  route from host-a to the laptop is required, and D-10 holds to the letter.
  *Costs:* a supervised long-lived process (launchd + retry) whose failure mode looks
  exactly like "jobs never start"; discovery only happens during laptop-awake windows.

**Recommendation: (A), and say plainly that this reinstates the tailnet.** PLAN D-19 records
that the transport interface "supersedes the tailnet assumption" in the plan of record's security
boundary. The measurement reverses that: (B) costs an invariant the operator has paid for
repeatedly, (C) costs reliability on the one machine that roams and sleeps constantly, and
(A) is the only option that leaves both the invariant and the boundary intact. D-19's
*interface* is untouched and still right — identity, announce, admit, publish,
fetch-by-cursor all map onto a tailnet unchanged. What changes is which implementation
phase 1 picks. **This is the operator's call; it edits a decided item.**

If (A) is refused, take **(C)** rather than (B): a supervision problem is visible and
cheap, a spent invariant is neither.

*Note on the lid:* the proof requires the lid closed mid-run, and none of this is
threatened by that. Dispatch happens while the conductor is awake by definition; after the
spec is in hand the runner needs nothing from the laptop. Results queue on host-a's own
bus and federate when the laptop returns. Whichever option is chosen, **the runner must
never treat conductor-unreachability as a job failure** — that is the failure mode that
would make the proof lie.

### 1.2 Job events on the existing bus — concrete field mapping

No new file, no schema break. Verified safe: readers use `.get()` on a plain dict
(`_cockpit.parse_event`), and fleet rows come from the tmux survey, not the bus — so a
job's events add rows to the event panel and cannot manufacture a phantom session.

```
session : "job/<job_id>"          never a tmux name
window  : ""                      jobs have no composer
state   : job-queued | job-unassigned | job-refused | job-claimed
        | job-running | job-done | job-failed
source  : "conductor" | "runner/host-a"
cwd     : the worktree path on the runner ("" before one exists)
msg     : one human line — this is what renders
job     : { … } the nested spec or result (new key, additive)
```

`job_id` = `<yyyymmdd>-<hhmmss>-<6 hex>`. Sortable, greppable, filename-safe, collision-free
from a single assigning conductor, and **embedded in the worktree path** so D-18's
acceptance chain is checkable by an outside `ps`.

**The spec, carried on `job-queued`:**

```
job_id, requester ("conductor"), assignee {fingerprint, name},
repo, ref, prompt | prompt_file, selectors {}, requires [], needs [],
artifact (relative path the job must produce), timeout_s, restart ("never")
```

**`ref` must be a full commit sha, never a branch.** Otherwise T6.2's
"checked-out commit == spec ref" is a tautology that passes while proving nothing.

### 1.3 The claim record

`~/.cockpit/jobs/<job_id>.claim`, created `O_CREAT|O_EXCL|O_WRONLY`, one JSON line:

```
job_id, pid, pid_start, started_at, worktree, assignee, spec_sha256
```

`pid_start` is what makes the claim reuse-proof: on Linux, field 22 of
`/proc/<pid>/stat`; on darwin (this Mac as a runner later), `ps -o lstart=`. **Name the
difference now** or the runner gets written Linux-only by accident and the Mac case is
discovered during the second proof.

Terminal state is a second file, `<job_id>.done`, written **before** the result event, so
the bus is never the only record of an outcome. Reconciliation walks claims without dones.

**Adoption has a consequence D-10 asserts but does not spell out.** After a daemon restart
the surviving child is reparented to init and is no longer waitable. Therefore the job's
stdout must go **to a file under the job directory from the first instant**, never into a
pipe the daemon holds — otherwise "adopt the still-running child" is unimplementable and
the acceptance test can only be satisfied by the failure branch. Adoption then means: poll
the pid+pid_start, read the child's own output file, emit the result once.

**Cursor discipline:** the runner's cursor advances only after each line's claim attempt
has been *decided* (claim created, or claim observed to exist). A crash replays the batch;
replay finds the claim and starts nothing. Read first, act, ack last — the same rule
`cockpit-events` already enforces.

### 1.4 Simplest honest option, and what it costs

**Simplest honest option: the conductor assigns; there is no claim race to solve.**
The `O_EXCL` claim file is not arbitration between runners — it is arbitration between a
runner and its own restarts.

*Costs:* the conductor's daemon must be up to place a job, so the fabric has one point of
dispatch. That cost is already paid — nothing dispatches without the conductor today. And
placement is final: a job assigned to a machine that then dies waits for a human, because
`restart: never` means what it says.

**Rejected: compare-and-swap by append** (runners race to append `job-claimed`, lowest
offset wins). *Costs:* every runner must see every other runner's appends, which means
shared-write or write-federation — exactly what OQ3's answer refuses; plus a settle window
that delays every job's start by a timeout, on every dispatch, forever, to solve a
contention problem that does not exist with one runner and will not exist with three.

---

## 2. OQ2 — repo access and credentials on host-a

**The question as asked** assumes the hard part is Cartesia/YouTube tokens. The measurement
says otherwise: the first proof needs neither. It does need Claude's own auth, which the
question does not mention at all.

### 2.1 Credential zero is Claude's own auth — and the file is not a reliable oracle for it

> **CORRECTED 2026-08-17, later the same day.** The first version of this section said
> host-a's refresh token "expired 2026-08-09" and concluded that the machine **"cannot run
> `claude -p` at all"** and that this was the first proof's blocker. **The timestamp was real;
> the conclusion was wrong.** the operator reported login working, and a read-only re-probe found two
> live `claude` processes on that box. What I had done was read one JSON field and infer a
> capability I never tested — the inference was mine, not the measurement's.

host-a has `~/.claude/.credentials.json` holding a Max-tier `claudeAiOauth` record. Both
readings, hours apart:

| | first probe | re-probe |
|---|---|---|
| file mtime | 2026-07-28 16:36 | **2026-08-17 16:30Z** (rewritten, 509 → 281 bytes) |
| `accessToken` / `refreshToken` | present | **both empty strings** |
| `expiresAt` | 2026-07-29 | **0** |
| `refreshTokenExpiresAt` | 2026-08-09 | 2026-08-09 (unchanged, genuinely past) |
| `claude` running there | not checked | **two live processes** |

So the honest finding is stronger and more useful than the wrong one: **the credentials file is
not a reliable oracle for whether a machine can run `claude`.** It can be actively rewritten
into a record holding *no token at all* while the CLI keeps working — the live credential is
evidently held elsewhere (in-process, after a refresh) and the on-disk timestamps describe a
token that is no longer in the file.

That makes **two** distinct ways the file lies, not one: absent entirely (darwin, where the
record is in the Keychain) and present-but-emptied (host-a, as measured). Both must read as
`unverifiable` — presence provable, expiry not — and `unverifiable` must **permit** placement
with the reason recorded. Calling the emptied record "expired" refused work on a machine that
was demonstrably running Claude, which is exactly the false refusal this design rejects
elsewhere. `creds._has_token_material` is where that distinction now lives; a past expiry only
means `verified-expired` when real token material sits beside it.

*Also observed, and the operator's to judge, not ours to fix:* two concurrent `claude` processes on one
machine are a plausible way an emptied credentials record gets written — a race on a shared
file. Reported as an observation about their box, nothing more.

**Simplest honest option: the fabric never distributes agent auth.** the operator runs `claude`
interactively on each runner once; the runner inherits the runner-user's own credentials
file; it is never read by the runner daemon, never named in `needs:`, never in a job's env,
never on the bus. The CLI reads its own file and nothing else touches it.

*Costs:* it expires, silently, and the failure surfaces as a job dying minutes in with an
auth error after a dispatch and a worktree have already been spent. And it is per-machine
manual — every new runner is a login the operator performs by hand.

**The one addition worth making to the plan:** the runner's health response reports
`agent_auth_expires_at`, read from the local credentials file — **the timestamp only, never
the token** — and the conductor **refuses to place a job on a runner whose auth expires
inside the job's `timeout_s`.** That converts an unrevokable 3am mystery into a placement
refusal that names its reason. It is a measurement, not a policy, which is the standard the
rest of the plan holds itself to.

*Also worth stating out loud:* one Max subscription driving headless jobs on several
machines concurrently is a rate-limit and terms question, not just a plumbing one. Phase 1
has one runner and one job, so it does not arise; it arises the moment a second runner is
admitted.

### 2.2 Repo access

**Target state:** a per-repo read-only deploy key at `~/.cockpit/keys/<repo>.key` (0600,
runner-user-owned), used via a `GIT_SSH_COMMAND` scoped to the one job that named it.

**Simplest honest option for phase 1:** the runner clones over the ssh access the runner
user already has. *Costs:* that key is broader than a deploy key — it is a general-purpose
key on a public host with eight authorized keys, and using it for repo access widens what a
job can reach beyond what the job spec declares. That widening should be **recorded, dated,
and scheduled for replacement**, not left to be rediscovered later as if it had been the
design.

### 2.3 Third-party tokens, and the invariant that governs them

`~/.cockpit/runner.env`, mode 0600, `KEY=value` one per line, no shell evaluation. A job's
child process receives **only** the names its spec lists in `needs:` — the rest are not in
its environment at all. A `needs:` name the runner does not hold is a `job-refused` bus
event **before a worktree is created**, so a missing credential costs nothing.

The invariant, stated once so every later decision can be checked against it:

> **The bus can be replayed forever, in front of anyone. Nothing that would matter if it
> were is ever written to it.** `needs:` puts *names* on the bus; values never appear.

Teardown: the worktree is removed after the result event; the child's environment dies with
the child. **The job's stdout log is the honest exception** — §1.3 requires it to persist so
adoption is possible, which makes it the one surface where a leaked value could linger. It
lives 0600 under the job directory with a fixed retention. T6.4's canary scan (a secret
planted in `runner.env` but absent from `needs:`, searched for as both raw value and base64
across both buses, logs, artifact, and captured output) is what tests this rather than
asserting it — and that scan must include the stdout log explicitly.

**A cost specific to this runner:** host-a is publicly addressable and runs unrelated
media workloads. Publish credentials (YouTube, Cartesia) do not belong there in phase 1,
and do not need to be: **the first proof is report-only and needs class 1 alone.**

### 2.4 The gap the label vocabulary cannot express

D-20's labels are coarse and should stay coarse: `os=`, `docker=`, `gpu=`, `premiere=`.
None of them can say "has stockfish" — and host-a has no stockfish, python 3.8.10, and
no `node` on PATH. A job placed on selectors alone will satisfy every selector and then
fail eight minutes in on a missing binary.

**Simplest honest option: the job spec gains `requires:` — a list of probe commands the
runner runs before claiming, each of which must exit 0** (`command -v stockfish`,
`python3 -c 'import chess'`). A failing probe is `job-refused` naming the probe that failed.
*Costs:* one more field, and a spec author who forgets it gets the eight-minute failure
anyway. What it buys is that the label file never degrades into a package manifest that
must be re-verified by hand on every machine forever.

### 2.5 What actually gates the first proof

PLAN §1.1 lists C-5 (credential provisioning) as gating T6.4. The measurement says that is
wrong in a useful direction. **T6.4 needs only: The operator re-authenticates `claude` on
host-a, and the cross-check's toolchain preconditions are met.** Full credential
provisioning gates the *later* orchard render and publish jobs. The ask is smaller than
the plan thinks, and it is a different ask.

---

## 3. OQ3 — what the bus is across machines

**Decided (D-12): read federation.** Each machine appends only to its own `events.jsonl`;
the conductor's daemon mirrors remote buses into the local one. It survives the job queue's
needs and should be kept. The concretization below is mostly a discovery: **most of it
already exists.**

### 3.1 Fetch-by-cursor is already built

`cockpitd` serves `/events` as SSE where `Last-Event-ID` **is** the byte offset into
`events.jsonl`, backed by `read_from(offset)`, with the same truncation and
half-written-line rules the CLIs use. That is D-19's `fetch-by-cursor`, in production,
already guarded by the bearer token.

**Simplest honest option: a runner daemon that serves exactly `/events` and `/api/health`
and nothing else, reusing that code and that guard.** No new wire format, no second notion
of position, and D-18's route-enumeration test has a very short list to enumerate.

*Costs:* the LAN token is a **symmetric shared secret**. It authenticates the caller to the
runner and nothing authenticates the runner to the caller, and without TLS it is replayable
by anyone on the path. Over a tailnet (§1.1 option A) the path is the tailnet and this is
acceptable defence-in-depth; over the public internet it is not, and that is the strongest
technical argument for (A) independent of direction.

### 3.2 Mirror semantics

A mirrored line is the source line's JSON with two keys added:

```
origin        : peer name
origin_offset : byte offset of that line's first byte in the source file
```

Identity = `(origin, origin_offset)`. Loop prevention is by construction:
**if a line already carries `origin`, it is never mirrored again.**

Per-origin cursor at `~/.cockpit/federation/<peer>.cursor`, written temp-and-rename
**after** the mirrored lines are flushed — so a crash re-mirrors rather than loses.

**Dedup should be a comparison, not a set.** The cursor record carries
`last_mirrored_offset` and the mirror refuses any line whose `origin_offset` is not strictly
greater. Monotone offsets make exactly-once a single integer compare with no in-memory set
to bound and no tail-scan on start.

**One sharp edge, from reading the real code:** `read_from()` silently resets to 0 when the
file shrinks below the cursor. That is correct for a local UI reader and **wrong for a
mirror** — after a rotation, every replayed line would present an already-seen
`origin_offset` and the monotone rule would reject all of it, losing every post-rotation
event in silence. So: the cursor record also carries the origin's size at cursor time; an
observed shrink emits a `federation-reset` bus event for the operator and **stops** mirroring that
origin rather than guessing. Phase 1 additionally forbids rotation outright — the bus is
append-only forever and is 2.19 MB after months of heavy use.

### 3.3 What read federation costs, and where it breaks

*Costs:* only the federated reader sees remote events. A requester on machine A cannot see
machine B's results unless A federates B. This is fine while the conductor is the only
requester — and it is precisely why OQ4/OQ5 stay gated.

**The seam, named now and not solved now.** When sessions become requesters, the choice is
every-machine-federates-every-machine (n² cursors) or the conductor **relays** results into
its own bus toward the requester. The second is cheaper and is already implied by "results
addressed to the requester" — but it collides with §3.2's never-re-mirror rule. The
resolution will be to distinguish two verbs: a **mirror** is verbatim and origin-stamped; a
**relay** is a new local event that *cites* the original identity. Whoever un-gates OQ5
should read this paragraph first.

---

## 4. What these three proposals ask the operator for

Three, and one is new:

1. **The transport call (§1.1).** Tailnet — reinstating what README said and PLAN D-19 set
   aside — or the reverse tunnel, or the pushed spec. This decides OQ1's direction and
   OQ3's security footing at once, so it is one decision, not three.
2. **C-6, unchanged:** admit host-a. Whatever §1.1 resolves to, admission stays their own
   act against a file they can read.
3. ~~**New, smaller than C-5:** re-authenticate `claude` on host-a.~~ **WITHDRAWN** — this
   ask was based on the wrong inference corrected in §2.1. The operator reports login working and two
   `claude` processes are live on that box, so there is nothing for him to do here. What survives
   is the part that was actually load-bearing: full credential provisioning (C-5) does **not**
   gate the first proof (§2.5), because the cross-check is report-only. So this list is **two**
   items, not three.

Nothing above is built. Nothing above touches a live session, another project's repo, or
the fleet. The three plan amendments these proposals imply — reinstating the tailnet
(D-19), `requires:` probes and auth-expiry-aware placement (D-11/D-20), and the stdout-file
requirement that makes adoption implementable (D-10) — are stated as proposals for their go,
not folded into the plan.
