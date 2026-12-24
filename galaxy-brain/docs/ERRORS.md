# Error reference — every state Galaxy Brain refuses in

Complete enough to diagnose a failure without reading the code, and to write a consumer that
renders one without guessing. Every failure a human or a program can actually meet is here:
each exception class in `galaxybrain/`, every HTTP status the runner returns, every JSON-RPC
code the MCP server returns, every terminal job outcome and the reasons it can carry, every
preflight `FAIL`/`NOTE`, and the installer's refusals.

**Grouped by where you meet it, not by Python type.** A person hits a situation — "my job
never ran", "the mirror is silent" — not a class name. §12 is the index from exception class
back to the section that explains it, for when you already have a traceback.

Authority: the code as written. Where a message is quoted it is **the exact text the code
emits**, captured by running it (§0), because an error catalogue whose strings are
paraphrased cannot be grepped.

---

## 0. How the quoted output was produced

Every message, event and frame quoted below is a **real capture**, taken on 2026-08-17 — before
the 2026-08-21 CLI rename, so `FABRIC_STATE`, `FABRIC_BUS` and `FABRIC_AGENT_CREDENTIALS` (today
`GB_STATE`, `GB_BUS`, `GB_AGENT_CREDENTIALS`) are the names actually set, and the messages
quote the binary as `fabric`/`fabricd` (today `gb`/`gbd` — **read them that way**; the old
names are not on your PATH) — by
running the real code with those pointed at a `mktemp -d` sandbox. `~/.cockpit` was never
touched, no daemon was started, no socket was bound and no remote host was contacted:

- the job outcomes in §2 come from a real `runner.Runner` driven with an **injected `fetch`**
  that returns a hand-built batch, against a real one-commit git repo in the sandbox — the
  same shape `tests/test_runner.py` uses;
- the MCP frames in §7 come from piping newline-delimited JSON-RPC into a real
  `bin/gb-mcp` subprocess;
- the transport refusals in §3 come from calling `resolve_bind`, `peer_url`,
  `_http_error` and `normalize_conductor` directly, with `transport.local_addresses`
  replaced so the machine's real address list does not decide the answer;
- the HTTP bodies in §6 are the literal objects the handler sends; the ones already captured
  over a socket live in `docs/API.md` §2–§10 and are not re-captured here.

Absolute sandbox paths are elided to `<state>`. Everything else is verbatim, including
punctuation and the em-dashes.

**One disclosure, because a doc that hides its method is a doc you cannot check.** The first
run of the MCP capture leaked outside its sandbox: the environment was set as a prefix to
`printf` on the left of a pipe, so it did **not** reach `gb-mcp` on the right, and that
process ran against the default `~/.fabric` — creating an empty `jobs/` and `sessions/` there
via the side effect catalogued in §10. Nothing was written into them and no other real state
was read or touched. Every frame in §7 was then **re-captured** with `env FABRIC_STATE=… …
gb-mcp` (today `env GB_STATE=… … gb-mcp`) and is identical modulo the path; the elided
`<state>` is the sandbox, not a real home. It is the exact hazard §10 described, which is why
§10 is in this file — and it is the capture that turned the hazard into a fixed defect rather
than a noted one.

### Reading the tables

| column | meaning |
|---|---|
| **means** | what Galaxy Brain is telling you. |
| **cause** | what actually produced it — not the category, the thing that happened. |
| **do** | the human action. A refusal that does not name one is a bug; report it. |
| **retry** | **yes** = the identical call can succeed later with nothing changed. **no** = a decision or a fault; retrying repeats it. **after a fix** = retry once the named action is done. |

Two entries are counter-intuitive **by design** and are the ones to read twice:
`Unreachable` (§3.4) is never a job failure, and `PeerNotReplicable` (§4.2) is a refusal to
guess rather than a fault.

---

## 1. Dispatching — refusals you meet before a job exists

The conductor's side. Four outcomes, and only the first raises:
`DispatchRefused` (§1.1) is raised and records nothing; `job-unassigned` (§1.2) is a
recorded terminal fact; `not-recorded` (§1.3) is a job that was never dispatched; `queued` is
success.

### 1.1 `DispatchRefused` / `SpecError` — a request that could never be a spec

Raised by `dispatch.place()` / `dispatch.post()` before anything is recorded, and by
`spec.parse()` for a spec off the bus. **Nothing is emitted** — a request that never became a
job has no absence to explain. Both carry `.problems`, a list, and report **every** problem at
once: the author is usually one round-trip away, and one-error-at-a-time turns a five-field
mistake into five round-trips.

| | |
|---|---|
| **means** | the document is not a valid job spec. |
| **cause** | a field is missing, malformed, or the wrong type; an unknown key (a typo); a `requester` other than `"conductor"`. |
| **do** | fix every line it printed. `gb post` renders them as bullets and exits **1**. |
| **retry** | **no** — deterministic. After a fix, yes. |

Real capture, one spec with fifteen problems (`spec.parse`, then `str(exc)`):

```
unknown key: timeout (typos are refused, not ignored: the spec is hashed into the claim record)
version must be 1, got 2
job_id must be <yyyymmdd>-<hhmmss>-<6 hex>, got nope
requester must be 'conductor'; sessions-as-requesters does not ship in phase 1 (OQ4 unanswered), got session
assignee.name must contain no whitespace (the inventory file is whitespace-delimited), got a b
assignee.fingerprint must be a non-empty string, got None
repo must be a non-empty string, got
ref must be a full 40-hex commit sha, not a branch or tag, got main (a branch makes D-18's 'checked-out commit == spec ref' a tautology)
exactly one of prompt / prompt_file must be set; neither is
selector gpu must be a string (quote it; booleans and numbers are refused so matching stays exact), got True
requires[0] must be a non-empty shell command, got
needs[0] must match ^[A-Z][A-Z0-9_]*$ — a credential NAME, never a value. The offending text is not echoed here on purpose: this error can reach the bus.
artifact must not contain a '..' component: ../out
timeout_s must be in 1..86400, got 0
restart must be one of ['never'] in phase 1 (D-10: at-most-one attempt), got always
```

Note the `needs[0]` line: **it names the index and refuses to echo the text.** A validation
problem can itself be put in a bus `msg`, and echoing a value where a name belongs would turn
the check into the leak. Every other problem quotes the offending value, truncated to 80
characters and newline-stripped.

The other refusals in this family:

| message | cause | retry |
|---|---|---|
| `spec must be a JSON object, got list` | `spec.parse()` given something that is not a dict or `JobSpec`. Nothing field-by-field can be said about a list, so it is one honest problem instead of thirteen manufactured ones. | no |
| `not a job request: dict (build one with dispatch.Request)` | `dispatch.place()` given a raw dict. | no |
| `not a job id: 'not-an-id' — expected <yyyymmdd>-<hhmmss>-<6 hex> as printed by `gb post`` | `dispatch.cancel()` with a malformed id. Refused rather than appended: an event naming a nonexistent job is a row no human can resolve. | no |

`gb post` adds two of its own, both exit **1**:

```
fabric post: --select expects k=v, got 'os'
fabric post: --select os given twice with different values ('linux', 'darwin')
fabric post: --ref must be a full 40-hex commit sha, not a branch or tag (got 'main').
  Resolve it first:  git -C <repo> rev-parse main
```

### 1.2 `job-unassigned` — placement refused, and it is on the bus

**Terminal.** D-20: no eligible runner means the job is *recorded*, never silently dropped
and never executed. A job that exists in the operator's head and nowhere else has no answer to "did
it run?" an hour later. `gb post` prints the row on **stdout** and exits **1** — an
unassigned job is a recorded fact *and* a non-zero exit, because nothing is going to run.

Payload: `job_id`, `reason`, `selectors`, `requester`, `repo`, `ref`, `eligible`,
`considered`, and `assignee` **only when a machine was named** — which is how a reader tells
"nobody matches" from "the one we picked cannot take it". See `docs/EVENTS.md` §4.

Six reasons, all real captures of `result["reason"]`:

| reason | means / cause | do | retry |
|---|---|---|---|
| `the authoritative inventory is empty (<state>/runners): no machine has been verified and recorded, so nothing can be placed (D-20)` | the inventory file is missing or has no usable lines. This is the first-install state. | add one `<fingerprint> <name> <k=v,k=v>` line per verified machine. | after a fix |
| `no runner satisfies os=windows` | every selector is matched exactly and **all** must match; no inventory entry does. The rendered selector list is the one from the request. | fix the selector, or label a machine that really has the capability. Selectors are coarse on purpose — "has stockfish" belongs in `requires:`, not in a label. | after a fix |
| `inventory entry cannot be bound into a spec: assignee.name must contain no whitespace …` | the chosen inventory line produced a spec that `spec.parse` refuses — a name with a space, an empty field. A fact about the `runners` file, not about the request. | fix that line in `runners`. | after a fix |
| `assignee <name> does not satisfy selector k=v: its label says k=other` (or `: it claims no k label`), and `assignee name mismatch: spec says 'x', inventory says 'y' for fingerprint SHA256:…`, and `assignee SHA256:… is not in the authoritative inventory (D-20: …)` | `placement.validate_assignee` re-checked the chosen machine against the same inventory. The fingerprint is the identity; a name disagreement means one of the two documents is lying about which machine this is. | reconcile the spec with `runners`. | after a fix |
| `runner-a does not hold credential SAMPLE_API_KEY named in needs: (provision it in that runner's runner.env, mode 0600 — names only, never values)` | an **injected** `needs_check` said no. The default never refuses here — see §5.5. Result also carries `missing_credential`. | provision the name in that runner's `runner.env`. | after a fix |
| `agent auth refuses placement on runner-a: <one of §5.6's reasons>` | the auth gate. Result also carries `auth` (the full reason) and `auth_source` (`local-credentials-file`, `target-health`, or `injected`). | §5.6. | after a fix |

`considered` is every machine name in the inventory; `eligible` is how many satisfied the
selectors. Together they make an unassigned row actionable: *which machines did you have, and
how many could have taken it.*

### 1.3 `not-recorded` — the bus append failed

Its own outcome, not a variant of the others, and it applies to `place()`, `cancel()` and the
`job-unassigned` path alike. `bus.append` returns `False` on a full disk and never raises.

| | |
|---|---|
| **means** | the event is not on the bus, therefore **the job was not dispatched**. The runner pulls the bus and nothing else. |
| **cause** | the bus file could not be appended to — a full disk, a permission change, a read-only mount. |
| **do** | free space, then re-post. Calling this "queued" would be the one lie this module could tell that nobody would catch. |
| **retry** | after a fix |

On the refusal path the reason is suffixed rather than replaced, so both facts survive:
`… — AND the bus append failed (<state>/events.jsonl): the refusal is not recorded`.
`gb cancel` returns exit **1** with `not-recorded` on stdout and nothing on stderr.

`place()` also returns `not-recorded` — with nothing appended — when a COMMAND argv that is
being moved off the bus (CONTRACT §4.1a) cannot be stored: the job-body store is untrusted (a
symlink, a foreign owner, a loose mode) or the body or its ref could not be written. The reason
says which. An argv over 1 MiB never gets this far: it is a `DispatchRefused` at the door.

### 1.4 `"requested"`, never `"cancelled"`

`dispatch.cancel()` appends `job-cancel-requested` and returns `outcome: "requested"`. It is
not an error and it is not a verdict. Cancellation flows **by pull**: the runner sees the
intent while tailing, kills the child, and reports `job-cancelled` itself. There is
deliberately no inbound cancel route (§6). The result's own `note` says so:

```
requested, not cancelled: the runner emits job-cancelled after it acts (cancellation flows by pull — D-10)
```

A cancel for a job the runner has not yet claimed is **remembered, not answered**: it takes
effect when the dispatch arrives, as `job-cancelled` with reason
`cancelled before it started`, and no worktree is ever created.

---

## 2. Running a job — the two terminal failure states

Both are written to `jobs/<job_id>.done` **before** the bus event (CONTRACT §4.3), so a crash
between the two loses an event, never the fact. `docs/EVENTS.md` §4 promises **exactly one
terminal event per `job_id`**, and `job-refused` / `job-unassigned` arrive with no preceding
`job-claimed` — do not require the sequence.

### 2.1 `job-refused` — refused before a worktree and before a claim exist

The cheap refusals, taken first on purpose: a `needs:` name the runner does not hold and a
failing `requires:` probe are both free, so a missing credential or a missing binary costs
nothing rather than eight minutes and a checkout. **No claim file is created** — that is an
acceptance case, not an implementation detail.

Payload and done record: `reason`, `assignee`, `job_id`, plus exactly one detail key.

| `reason` | detail key | means / cause | do | retry |
|---|---|---|---|---|
| `missing credential` | `credential` — the **name** | the spec's `needs:` listed a name absent from this runner's `runner.env`. | provision it there at mode 0600. Names only, never values. | after a fix |
| `credentials unavailable` | `detail` | `runner.env` exists and could not be read — the wrong mode (§5.3) or an unreadable-but-present file. | the `detail` is the `CredentialError` text and names the fix. | after a fix |
| `probe failed` | `probe` — the exact command | a `requires:` entry did not exit 0 within 10 s (per probe), or `/bin/sh` is absent, or the entry was not a runnable string. A timeout counts as a failure: a probe that cannot answer in ten seconds has not established anything. | install what the probe looks for, or drop the probe. | after a fix |
| `invalid spec` | `problems` — the full list | the dispatch on the bus did not pass `spec.parse` at the runner. §1.1's problem text, verbatim. | fix the poster. | no |
| `body-missing` | `command_ref` `{sha256, bytes}` | a `command_ref` job (CONTRACT §4.1a) whose argv body is neither in this machine's store nor served to it by the conductor (404 — which is also the answer when this runner is not the assignee of a live job carrying it). | re-post the job; check the conductor's `job-bodies/` was not pruned or hand-cleaned. | no |
| `body-fetch-failed` | `command_ref`, `detail` | the conductor could not be asked: unreachable, refused our credential, an untrusted local store, or a protocol mismatch. Terminal — a job this runner cannot fully assemble is not one it starts. | fix the cause in `detail`, then re-post. | no |
| `body-sha-mismatch`, `body-bytes-mismatch`, `body-head-mismatch`, `body-not-argv` | `command_ref`, `detail` | the body that arrived is not the one the line names. Never run, never partially run. | treat as tampering or a dispatch bug; re-post. | no |
| `body-over-cap` | `command_ref`, `detail` | the body was over 1 MiB (read stops at cap+1). | the argv cannot be this large; pass a path. | no |

Real capture — the credential refusal. Note `cwd` is `""` because no worktree was created,
and the credential appears **by name**:

```json
{"ts": 1786986926, "session": "job/20260817-171526-9dc56e", "window": "", "state": "job-refused", "msg": "refused by sandbox: missing credential: NOPE_MISSING_KEY", "cwd": "", "ntype": "", "source": "runner/sandbox", "mid": "", "last_msg": "", "job": {"reason": "missing credential", "assignee": {"name": "sandbox", "fingerprint": "SHA256:LLx556gCnnc03A8XPoDR5SXSVriyrAzfCtCCX18RLi8"}, "credential": "NOPE_MISSING_KEY", "job_id": "20260817-171526-9dc56e"}}
```

and the probe refusal, which names the exact command that failed:

```json
{"ts": 1786986926, "session": "job/20260817-171526-aa21c5", "window": "", "state": "job-refused", "msg": "refused by sandbox: probe failed: command -v definitely-not-here", "cwd": "", "ntype": "", "source": "runner/sandbox", "mid": "", "last_msg": "", "job": {"reason": "probe failed", "assignee": {"name": "sandbox", "fingerprint": "SHA256:LLx556gCnnc03A8XPoDR5SXSVriyrAzfCtCCX18RLi8"}, "probe": "command -v definitely-not-here", "job_id": "20260817-171526-aa21c5"}}
```

> **A `requires:` entry is echoed onto the bus verbatim; a `needs:` entry never is.** The
> probe's own text is the only thing `labels.run_probes` may reveal — all three of a probe's
> streams go to `/dev/null`, so nothing it *printed* is captured — but the command itself
> lands in `job.probe` on an append-only, forever-replayed file. Do not put a secret in a
> `requires:` line. Nothing in `spec.py` enforces this, and it is asymmetric with `needs:` on
> purpose only in the sense that nobody has ruled on it: reported, not fixed.

A refused job **still appears in `/api/jobs`** with `state: "refused"`, `assignee: {}`,
`pid: null`, `spec: {}`, `claim: {}`, `child: {}`, `log_bytes: null` and `log_state: "absent"`. It has no claim at all,
which is why the jobs scan reads `.done` as well as `.claim`.

### 2.2 `job-failed` — a claimed job that did not get where it was going

The claim is already held, so every failure below is the failure *of a claimed job* and must
be reported as one — a claim with no done record would be re-decided by the next
reconciliation, which is how one job acquires two outcomes.

Payload and done record: `outcome`, `reason`, `detail`, `exit_code`, `duration_s`,
`artifact`, `artifact_sha256`, `artifact_bytes`, `log`, `worktree`, `assignee`, `job_id`,
`ended_at`, and `evidence` on a reconciliation failure.

| `reason` | `exit_code` | means / cause | do | retry |
|---|---|---|---|---|
| `nonzero exit` | the real code | the child exited non-zero. `detail` is `exit 3`. | read the log: `GET /api/jobs/<id>/log`, `gb logs <id>`, or `fabric_job_log`. | depends on the job |
| `artifact missing` | `0` | the child exited **0** and the spec's `artifact` is not on disk. "It printed something plausible" is exactly the evidence D-18's templates exist to refuse. `detail` is `exit 0 but out.txt is not on disk`. | make the job write its declared artifact, or fix the declared path. | no |
| `timeout` | the **negative signal number**, e.g. `-15` | wall time exceeded the spec's `timeout_s`. The child's whole process group got SIGTERM, then SIGKILL after 5 s so it can flush its log. `detail` is `exceeded timeout_s=1 after 3s`. | raise `timeout_s`, or find out why it hung. There is deliberately no usable default timeout — an unbounded job is the eight-minute-hang with no ceiling. | depends |
| `worktree failed` | `null` | `git worktree add` failed, or the path already exists non-empty, or the repo is not a directory. `detail` carries git's own stderr. §8.1. | §8.1. | after a fix |
| `checkout mismatch` | `null` | the worktree's `rev-parse HEAD` is not the spec's `ref`. `detail` is `worktree is at <sha>, spec ref is <sha>`. This is D-18's assertion measuring the filesystem, and it is why `ref` must be a 40-hex sha rather than a branch. The worktree is torn down. | investigate: a mismatch here means git did not do what it was told. | no |
| `prompt unavailable` | `null` | `prompt_file` could not be read, or **`prompt_file escapes the worktree: <path>`** — the containment check after symlinks are followed. That check is the reason `prompt_file` cannot be turned into a credential-exfiltration path pointing at `~/.claude/.credentials.json`. | keep `prompt_file` inside the repo and make sure the commit contains it. | no |
| `spawn failed` | `null` | `proc.spawn_to_file` raised — the binary is not there, `argv` was empty, the log file could not be opened. | check the agent binary is on the daemon's PATH. A launchd/systemd unit does not inherit a login shell's PATH. | after a fix |
| `process gone at reconciliation` | `null` | at daemon start, a claim had no done record and its `(pid, pid_start)` no longer matches. See §2.4. Also when a replayed `job-queued` finds this runner's own held claim with nothing running for it: it is decided in place, the same way. | read `evidence`. | no |
| `child record unprotected` | the child's code, or `null` | the child was spawned, then its `.child` identity record could not be made owner-only (the Windows ACL step). The job fails closed: the child's whole tree is killed (`evidence.kill_stage`) before the failure is recorded. `detail` carries the ACL helper's reason (timeout, `rc=N: ...`, first stderr line). | fix the ACL helper's failure on that machine (see `detail` and the daemon's error log). | after a fix |
| `child record failed` | the child's code, or `null` | the child was spawned, then its `.child` identity record could not be written for another reason (`detail`, e.g. a full disk). Fails closed the same way: without that record the child could not be identified after a daemon restart. | free the disk / fix the state directory. | after a fix |
| `cancelled` | `null` | an adopted (unreapable) child was killed on request and could not be waited for. `detail` is `child was killed on request`. | none; expected. | n/a |

Real capture — the timeout, showing that a timed-out child **is** reaped and reports the
signal rather than `null`:

```json
{"ts": 1786986960, "session": "job/20260817-171557-3986a4", "window": "", "state": "job-failed", "msg": "failed on sandbox: timeout (exceeded timeout_s=1 after 3s)", "cwd": "<state>/jobs/20260817-171557-3986a4", "ntype": "", "source": "runner/sandbox", "mid": "", "last_msg": "", "job": {"outcome": "failed", "reason": "timeout", "detail": "exceeded timeout_s=1 after 3s", "exit_code": -15, "duration_s": 3, "artifact": "out.txt", "artifact_sha256": "", "artifact_bytes": 0, "log": "<state>/jobs/20260817-171557-3986a4.log", "worktree": "<state>/jobs/20260817-171557-3986a4", "assignee": {"name": "sandbox", "fingerprint": "SHA256:TN+c8BiJCkueJVruh+4iR7AKLW9HCi//D+RdEPP6BUU"}, "job_id": "20260817-171557-3986a4"}}
```

### 2.3 `job-cancelled`

Terminal, and it has two shapes because two different things can be cancelled.

| when | payload | `exit_code` |
|---|---|---|
| **before it started** — the intent arrived before or with the dispatch | `reason: "cancelled before it started"`, `assignee`, `job_id` | `null` |
| **while running** — the child was killed and reaped | `outcome: "cancelled"`, `reason: "cancel requested by the conductor"`, `exit_code`, `duration_s`, `worktree`, `log`, `job_id` | the signal's code |

An adopted child that was killed cannot be waited for, so it reports `job-failed` with reason
`cancelled` instead (§2.2) — the honest verdict, since nobody can say what it exited with.

### 2.4 Reconciliation, and what `exit_code: null` means

A child this daemon spawned is polled through its `Popen` and its exit code is real. A child
**adopted** after a daemon restart was reparented to init and is no longer waitable, so
liveness is `proc.alive(pid, pid_start)` and the exit code is `null`.

> **Do not treat `null` as 0.** It means nobody ever reaped the process.

For an adopted child the **artifact decides**: present means done, absent means failed, and
the reason says which so nobody has to infer it from a null. `evidence` carries what makes
the two distinguishable:

| `evidence.reason` | means |
|---|---|
| `pid and start-time still match the claim` | **adopted.** Not a failure. The daemon re-registers the child and emits nothing yet — exactly one result when it ends. |
| `pid <n> is gone` | the process is not there. |
| `pid <n> exists but started at a different time: it is a different process (pid reuse)` | that pid belongs to something else now. A crash and a pid reuse want different human responses, which is the whole reason `pid_start` is recorded. |
| `claim recorded no pid_start, so it can never be verified` | the daemon died in the window between `claim()` and `record_child()`. A child nobody can identify must never be adopted and must never be retried, so this is reported as failed. |

`evidence` also carries `pid`, `pid_start`, `pid_source` (`"claim"` or `"child"` — which of
the two files answered), `observed_pid_start`, `started_at`, `worktree`, `assignee`,
`spec_sha256`, `claim` and `log`.

### 2.5 Things that look like errors and are not

| observation | what it actually is |
|---|---|
| `claim.claim()` returned `False` | **the at-most-one mechanism working.** A replayed cursor, a duplicated dispatch and a second daemon all land here and start nothing. It is not an error and must not be logged as one. |
| `ALARM: a child record already exists for <job_id>` on the daemon's stderr | `record_child` lost an `O_EXCL`, which would mean a **second attempt** for one job. Worth an alarm, never a merge. Report it. |
| `job-claimed` is the last event you ever see | the daemon died before reconciliation ran. Do not invent a timeout for it; it resolves when the runner restarts. |
| a long gap after `job-running` | the laptop sleeps by design. §3.4. |
| the `worktree` path names a directory that does not exist | the worktree is torn down after the result event. The path is evidence, not a handle. |
| `refusing to append a malformed event: …` on stderr | `events.validate` refused a line before it reached the append-only bus. Writing a line no consumer can parse is worse than writing none. Report it — it is a bug in the emitter. |
| `undecided event at offset <n> (<Type>): <repr>` on stderr | the runner stopped mid-batch and did **not** advance past that line. The next tick replays it; the claim makes the replay harmless. Skipping it instead would lose a dispatch silently. |
| `could not persist the cursor at <n>: <err>` | the next tick replays the batch, which is a no-op by construction. Taking the daemon down over it would turn a full disk into a stopped daemon. |

---

## 3. Transport — the boundary, and the two-way split

### 3.1 `BindRefused` — the boundary refusing, with no override

Raised by `transport.resolve_bind()`, which `api.serve()` and `gbd` go through.
**There is no flag, no environment variable and no `force` argument.** `gbd` renders the message and
exits **2**; there is no flag to try next.

`is_allowed_bind` admits **loopback**, and an address inside a CIDR the operator declared in
`<state>/trusted-networks`; nothing else. `0.0.0.0`, `::` and every globally routable address are refused
even when listed. With no address given, `resolve_bind()` returns `127.0.0.1` and refuses nothing (§3.2).

Real captures from main, 2026-12-01, with no `trusted-networks` declared (documentation addresses
`203.0.113.7` and `192.0.2.10`; `<state>` is the state directory):

```
refusing to bind 0.0.0.0: the unspecified address binds EVERY interface, including <a host's public address>. That would put a job-execution surface on the open internet. No flag overrides this (CONTRACT §5.1).

refusing to bind 203.0.113.7: it is neither loopback nor inside a network declared in <state>/trusted-networks. Loopback is the single-machine default under LAN-primary (CONTRACT §16.1); a stationary LAN peer is enabled by adding its CIDR to that file (CONTRACT §16, option c) — never by a flag.

not an IP address: 'not-an-ip'. Pass a literal loopback address (or one inside a CIDR declared in <state>/trusted-networks); hostnames are not resolved here on purpose (CONTRACT §5.1).
```

(The first message, as shipped, names a particular host and its public address where this page writes
`<a host's public address>`; this page does not repeat them.)

| | |
|---|---|
| **means** | the address you asked for would expose Galaxy Brain or leak the bearer token. |
| **cause** | `0.0.0.0`, `::`, a globally routable address, an address outside every declared CIDR, or a hostname (never resolved here — resolving is how `0.0.0.0` sneaks back in wearing a hostname). `localhost` is accepted and rewritten to `127.0.0.1`. |
| **do** | bind loopback (the default), or add the LAN's CIDR to `trusted-networks` and bind this machine's address in it. |
| **retry** | **no** — deterministic and unoverridable. |

The same guard also refuses a *peer* before a token is sent (`peer_url`):

```
refusing to send the bearer token to 203.0.113.7 (203.0.113.7): it is not loopback and not inside a declared trusted network (<state>/trusted-networks). The token is a symmetric shared secret sent in cleartext; a routable peer address means handing it to the path (PROPOSALS §3.1).

peer 'x' has no url/host — nothing to fetch from

peer url must be http(s): 'ftp://192.0.2.10'
```

### 3.2 No address given: loopback, and no refusal

`resolve_bind()` with no explicit address returns **`127.0.0.1`**: the single-machine default under the
LAN-primary transport (CONTRACT §16.1). It never discovers or guesses a routable address. A stationary LAN peer
names its own address explicitly, after the operator has added its CIDR to `trusted-networks` (§3.1).

This section used to document `NoTailnet`, a subclass of `BindRefused` raised when no tailnet address was
found. The tailnet design was superseded (CONTRACT §16.1-OLD) and the exception no longer exists.

### 3.3 `Unauthorized` — a decision by the far end, retried a bounded number of times

| | |
|---|---|
| **means** | the far end rejected our credentials, or we have none to present. |
| **cause** | HTTP **401** or **403** from `/api/bus`: this machine's fingerprint is not in the peer's `admitted-peers`, or the token does not match. Or, locally, there is no token at all. |
| **do** | admit the fingerprint on the far end (`gb admit`, the operator's own act), or align the token (`gb token` on each machine; `gb token --rotate --confirm` if you are re-keying). The operator must see this — it is one of the two things §4.2 keeps separate. |
| **retry** | **bounded** — the mirror retries with backoff up to `federation.REFUSED_RETRY_LIMIT` (4) consecutive refusals, then latches and asks for a human. It used to latch on the first one, which on 2026-09-26 turned a token rotation into a false alarm: the 401 was logged in the same second the token file was rewritten, and the same URL returned 200 on the next probe. Until it latches, `fabricd` says `mirror refused once` and names no action; after it latches, `MIRROR UNAUTHORIZED`. |

```
http://192.0.2.10:8787/api/bus?from=0 refused our credentials (HTTP 401). Either this machine's fingerprint is not in the peer's admitted-peers file, or the token does not match — or a token is being rotated right now on one of the two machines, which looks identical for a few seconds.

no bearer token on this machine (<state>/token) and none in the peer record: refusing to fetch unauthenticated
```

A runner that meets this while tailing records `unauthorized: <text>` in
`self.last_fetch_error`, logs it to stderr, and **fails no job**. It surfaces on
`runner-health` as `fab.conductor`.

### 3.4 `Unreachable` — **never a job failure**

> The laptop sleeps and roams by design, and the first proof (T6.4) *requires the lid closed
> mid-run*. A runner that cannot reach its conductor has learned **nothing about its job**: it
> keeps working and queues results on its own bus, where federation collects them when the
> laptop returns.

This is why `Unreachable` and `Unauthorized` are separate types: a caller physically cannot
conflate them with `except TransportError`. An absence is not a verdict.

| | |
|---|---|
| **means** | we could not reach the far end. Nothing has been learned about anything else. |
| **cause** | a closed lid, a roamed network, a down LAN link, an unresolvable peer name, a connection that died mid-body, or HTTP **408 / 429 / 5xx** — a proxy's 502 and a sleeping laptop are indistinguishable from here, and the correct behaviour for both is the same. |
| **do** | usually nothing. If it persists, check the network and the conductor record. |
| **retry** | **yes** — and Galaxy Brain already does, with a delay that doubles to a 300 s cap. |

```
cannot reach http://192.0.2.10:8787/api/bus?from=0: [Errno 61] Connection refused (not a job failure)

http://192.0.2.10:8787/api/bus?from=0 is not answering usefully (HTTP 502): treated as an absence, not a job failure

lost the connection to http://192.0.2.10:8787/api/bus?from=0: timed out (not a job failure)

cannot resolve peer host 'runner-a': [Errno 8] nodename nor servname provided

no conductor peer record at <state>/conductor.json: this runner has nothing to tail (not a job failure)
```

What Galaxy Brain does with it, in every place it can appear — and note that **none of them
writes anything**:

- `runner.tick()`: records `unreachable: <text>`, returns. **No job is failed, no claim is
  released, no cursor moves.** The lid is closed; the work continues.
- `federation.mirror_once()`: returns a `MirrorResult` with `unreachable=True`. No bus event,
  no cursor write, no state change at all. Emitting anything fault-shaped for a laptop lid
  would train the operator to ignore the one event in that module that matters.
- `federation.mirror_loop()`: increments `summary["unreachable"]` and backs off.

The last message above is worth a second look: **a runner with no `conductor.json` reports
`Unreachable` forever.** The effect is right — it is an absence and no job may fail for it —
but the cause is configuration, not the network, and nothing on the bus says so. The only
surface that names it is preflight's `conductor` line (§9.1). Reported, not changed.

### 3.5 Bare `TransportError` — a protocol mismatch

Any other HTTP status is neither a decision nor an absence and **must not be laundered into
either bucket**: it is a real bug in a version pairing.

```
http://192.0.2.10:8787/api/bus?from=0 returned HTTP 404
http://192.0.2.10:8787/api/bus?from=0 returned HTTP 400
```

| | |
|---|---|
| **cause** | a 404 on `/api/bus` (the far end is not a Galaxy Brain runner, or is one that predates the route), a 400, a 3xx. |
| **do** | check versions on both ends. |
| **retry** | **no** |

### 3.6 `ConductorRefused` — a conductor record that would not work, refused before it is written

Raised by `transport.normalize_conductor()` / `write_conductor()`, i.e. by
`gb conductor set`, which prints the problems as bullets and exits **1** having written
nothing. Carries every problem at once, like `SpecError`.

**It never carries the token, not even to say it was malformed.** The problem lines name the
*key*; `token` is the one key whose value is never echoed anywhere in the package.

```
unknown key 'hostname': a conductor record carries name, host, port, token, fingerprint (and optionally url)
name must be a short machine name matching ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ (it names the conductor in every event and in `gb peers`)
host 203.0.113.7 is not loopback and not inside a declared trusted network (<state>/trusted-networks): the bearer token is a symmetric secret sent in cleartext, so pointing a runner at that address would hand it to the path (PROPOSALS §3.1)
port 99999 is not in 1..65535
token must not contain whitespace (it is sent verbatim in an Authorization header)
fingerprint must look like 'SHA256:<base64>' as printed by `gb identity` on the conductor (or be omitted)
```

Also: `host is required (or url): a record with no address is a runner that pulls from
nowhere`, `url must be http:// or https://, got …`, `url has no host: …`,
`token must be a non-empty string when present at all`, `port must be an integer 1..65535
(default 8787)`, and for a non-dict `not a conductor record: list (expected an object with
keys name, host, port, token, fingerprint)`.

An unknown key is **refused rather than ignored**: a record is five keys long and typed by
hand once per machine, and a silently-dropped `hostname:` is a runner that pulls nothing and
a support call that starts with "but I configured it". A **hostname is not resolved** here —
that would be a network act, and a name that resolves differently tomorrow would have been
checked against the wrong thing anyway. `peer_url` applies the boundary to every resolved
address at fetch time, which is where the name finally means something.

| | |
|---|---|
| **retry** | **no**. After a fix, yes — and `gb conductor set` validates before it writes, so never hand-edit a record a daemon reads. |

### 3.7 Admission refusals

`transport.admit()` raises `ValueError`, rendered by `gb admit` as `gb admit: <text>`
with exit **1**:

```
not a fingerprint: 'abc' — expected 'SHA256:<base64>' as printed by ensure_identity() or `ssh-keygen -lf`
not a peer name: 'a b' — expected a short [A-Za-z0-9._-] machine name, because this name appears in bus `session` fields and in file paths
```

And the consent gate itself, which is not an error but a refusal you will meet (C-6 is
the operator's own act, never a daemon's — admitting a peer to the bus admits a keyboard-adjacent
surface):

```
gb admit: refusing to admit without confirmation in a non-interactive shell. Re-run with --yes if you have already verified the fingerprint.
gb admit: aborted, nothing written
```

The second covers both an answer other than `yes` and EOF/Ctrl-C at the prompt. Nothing is
written in either case. `gb revoke <peer>` (and its old name `gb remove`) exits **1** with
`gb revoke: <peer> is not in admitted-peers, peer-tokens or runners; nothing changed` when nothing
names it, and with `... names N fingerprints ...; revoke by fingerprint` when a name is ambiguous.

`gb peer-token accept` refuses, writing nothing, when the name or hash does not validate
(`not a peer name`, `not a credential hash: expected 'sha256:' + 64 lowercase hex`) or the name is
not admitted (`<name> is not in <admitted-peers>: admit it first`). A fetch with no usable
credential raises `Unauthorized: no credential for this peer: ...` naming `gb peer-token create`.
A malformed `peer-tokens` line is skipped and counted (`gb peer-token list`), and can only refuse.

A malformed line in `admitted-peers` is **skipped, not fatal**: one typo must not de-admit
the rest of the fleet, and the consequence of skipping is a refused connection the operator can see.
A missing file reads as "admitted nobody", which admits nobody.

---

## 4. Federation — the mirror's two named refusals

### 4.1 `Unreachable` is not an error here either

No cursor movement, no bus event, no state change. Poll, back off, carry on. See §3.4.

### 4.2 `PeerNotReplicable` — a refusal to guess, not a fault

> **This is not "the far end refused our token".** It is *us* declining to replicate *them*,
> and the two need opposite actions from a human: a token or admission fix there, a daemon
> upgrade here. `mirror_loop` counts them in **separate** keys —
> `summary["refused"]` and `summary["not_replicable"]` — because a counter that summed them
> would send the operator to check a token that is fine.

`X-Fabric-Bus-Offset` is a MUST on `/api/bus` (CONTRACT §16.3) because it is the **only**
signal by which a far-end shrink is visible from here: a server stating an offset *below* the
one we asked for has reset past EOF, i.e. its file shrank. A peer that will not say where its
bytes start cannot be mirrored safely, so the batch is dropped whole and **nothing on disk
changes**.

```
refusing to mirror runner-a: its /api/bus did not state X-Fabric-Bus-Offset, so this batch's true starting offset is unknown and a far-end truncation would be undetectable. A replay would be mirrored under fresh origin_offset values — the silent loss the header exists to prevent (CONTRACT §16.3/§16.9). Nothing was mirrored, the cursor is untouched at 0, and this peer will mirror normally as soon as its /api/bus sends the header.
```

| | |
|---|---|
| **means** | this peer's `/api/bus` did not state where its bytes start, so we will not mirror it. |
| **cause** | the header is absent, or present but not a non-negative integer — a peer whose statement cannot be read has not made one. In practice: a daemon predating §16.3, or a proxy stripping the header. |
| **do** | upgrade that daemon, or stop stripping the header. **Do not go looking at tokens.** |
| **retry** | **yes, and it is not sticky.** Nothing was written — not even a size — and the peer stays in the rotation, so the moment it serves the header the next pass mirrors normally. It is backed off like `Unauthorized` because no amount of retrying makes a non-compliant server compliant. |

It is **raised, not returned as a count of zero**, on purpose: "0 mirrored" against a quiet
runner and "I refuse to replicate this peer" look identical in a counter, and a polling loop
that forgot to check a field would poll a non-compliant peer forever while reporting nothing.
Carries `.peer`, `.cursor_offset`, `.reason`. The full text lands in
`summary["errors"]` as well as the peer's name in `summary["not_replicable"]`.

### 4.3 `FederationReset` — the origin's bus shrank, so this origin's mirror **stopped**

`bus.read_from()` silently resets to 0 when the file has shrunk below the cursor. That is
correct for a local UI reader recovering from a rotated file and catastrophic for a mirror: a
rotated source re-presents byte offsets that were already mirrored under **different
content**, the monotone dedup rule would then refuse *every* post-rotation line, and the whole
of the origin's future would vanish in silence.

```
federation from runner-a STOPPED: origin bus shrank 500 -> 0. Mirroring of runner-a has stopped and will not resume by itself: after a rotation (origin, origin_offset) collides with lines already mirrored, so re-mirroring from 0 would duplicate events under identities that already mean something else. A human decides (PROPOSALS §3.2).
```

The `federation-reset` event goes on the bus **before** the cursor is marked stopped, so a
crash between the two re-detects and records again — a duplicate a human can read beats a
stopped mirror with nothing explaining why. Real capture:

```json
{"ts": 1786986880, "session": "runner/runner-a", "window": "", "state": "federation-reset", "msg": "federation from runner-a STOPPED: origin bus shrank 500 -> 0", "cwd": "", "ntype": "", "source": "conductor", "mid": "", "last_msg": "", "fab": {"reason": "origin bus shrank", "cursor_offset": 500, "origin_size_at_cursor": 500, "observed_size": 0, "mirroring": "stopped", "runner": "runner-a"}}
```

| | |
|---|---|
| **means** | that origin's mirror is stopped and waiting for a human. |
| **cause** | the origin's bus is smaller than it was, or it served an offset below our cursor. Phase 1 forbids rotation outright, and **nothing in code enforces that** — a rotation that left the origin at or above the cursor is undetectable by any wire signal. |
| **do** | decide, by hand. Re-mirroring from 0 would duplicate events under identities that already mean something else; skipping ahead would drop events. Neither is a machine's call. |
| **retry** | **no.** `mirroring: "stopped"` lives in the cursor file, so it is **sticky across restarts**: the next pass fetches nothing, emits nothing, and writes nothing. A daemon that quietly resumed would be the silent data loss the whole design avoids. |

Carries `.peer`, `.cursor_offset`, `.origin_size_at_cursor`, `.observed_size`. Other peers are
unaffected — `mirror_loop` polls each independently and one stopped origin must not stop the
others.

### 4.4 Mirror-construction refusals (`ValueError`)

These are bugs if you see them, and each is a guarantee holding.

```
refusing to mirror an already-mirrored line (origin='x' origin_offset=3): a line that carries `origin` is never mirrored again — loop prevention is by construction (PROPOSALS §3.2).
not a JSON object, refusing to mirror: 'not json'
origin_offset must be an int byte offset, got 'x'
origin_offset must not be negative, got -1
not an origin name: '../evil'
not a peer name: '../evil' — expected a short [A-Za-z0-9._-] machine name. It becomes both a cursor filename and a bus `session` value, so it is checked before either.
```

Loop prevention lives in `mirrored_line()` itself, not in a filter in the caller: the only
function that can build a mirrored line **cannot build one from a mirrored line**. Feed the
module its own output and it produces nothing.

### 4.5 Non-fatal counts in a `MirrorResult`

Separated by reason rather than summed into "skipped", because the three mean completely
different things:

| field | meaning | worth looking into? |
|---|---|---|
| `skipped_mirrored` | loop prevention working — a line already carrying `origin`. | no |
| `skipped_duplicate` | exactly-once working — `origin_offset <= last_mirrored_offset`. | no |
| `skipped_unparseable` | a corrupt line **at the origin**. | **yes** — this is the only one of the three that anybody should investigate. |
| `append_failed` | a full disk. The batch stopped **at** that line and the cursor resumes there, so it is mirrored next pass rather than skipped. Advancing past an event we failed to write is the one thing worse. | yes |

---

## 5. Credentials — the one module where a mistake is unrevokable

> The bus can be replayed forever, in front of anyone. Nothing that would matter if it were is
> ever written to it.

Every error in this section is written as if it were already on the bus, because eventually
one will be. **No exception here carries a credential value** — not truncated, not hashed, not
a length, because a length is information about a secret.

### 5.1 `MissingCredential` — a `needs:` name the runner does not hold

```
missing credential 'SAMPLE_API_KEY': no such name in runner.env (names only; provision it there, mode 0600)
```

| | |
|---|---|
| **means** | the spec named a credential this runner does not have. |
| **cause** | the name is absent from `<state>/runner.env` (and from the caller's base env). |
| **do** | add `NAME=value` to that file at mode 0600, on that machine. Galaxy Brain never distributes credentials. |
| **retry** | after a fix |

Carries `.name` — **the name only**. This is the exception whose string becomes a
`job-refused` `msg`, and it is refused **before a worktree exists**, so a missing credential
costs nothing (§2.1).

### 5.2 `CredentialError` — the base, and two direct raises

```
invalid credential name 'bad-name': needs entries must match ^[A-Z][A-Z0-9_]*$
cannot read <state>/runner.env: errno 13
```

The first echoes the name because a name is public by definition — it is shape, not content.
The second is deliberately **not** swallowed: an unreadable-but-present credential file means
every `needs:` will refuse, and the operator deserves the errno rather than a mystery. It
reports the errno and not the OS message. Both reach a job as `job-refused` with reason
`credentials unavailable`.

### 5.3 `InsecureCredentialFile` — refused, not warned

```
refusing to read <state>/runner.env: mode is 0644, must be 0600 (fix with: chmod 600 <state>/runner.env)
```

| | |
|---|---|
| **means** | `runner.env` exists at a mode other than 0600, so **it was not read at all**. |
| **cause** | the mode is wrong. Exactly 0600 is required, not "no wider than": one expected value is what a human can verify by eye. |
| **do** | `chmod 600 <path>`. Until then every `needs:` refuses, by design. |
| **retry** | after a fix |

Why this stops rather than logs: the measured runner is a publicly-addressable host
running unrelated workloads, with 8 keys in `authorized_keys`. A
world-readable credential file there is a finding to stop on — continuing past it is how a
token ends up in an append-only, federated, forever-replayed file with no revocation story.

It names **the path and the octal mode and nothing else** — not one byte of content, not a
key count, not a line count. The point of refusing is that we do not want the file's contents
in this process, so the error cannot describe them. Preflight catches the same condition with
`os.stat` and never opens the file (§9.1).

A **missing** `runner.env` is not an error: it reads as `{}`, which is the normal phase-1
case, and a name that is genuinely wanted becomes a precise `MissingCredential` rather than a
vague "no env file" that names nothing. A line that is not `KEY=value` is **skipped
silently** — the only way to report it usefully would be to quote it, and the thing being
quoted is a credential file.

### 5.4 `agent_auth` — five states, and why it is not a boolean

The Claude CLI's own OAuth record. Galaxy Brain **never distributes it**: it is not in
`needs:`, not in a job env, not on the bus. Galaxy Brain's only interest is *when it expires*.

| `state` | `source` | means | placement |
|---|---|---|---|
| `verified-ok` | `credentials-file` | an expiry was read and it is in the future. | permitted, subject to the job's own horizon |
| `verified-expired` | `credentials-file` | an expiry was read, it has passed, **and real token material sits beside it**. | **REFUSED** |
| `unverifiable` | `macos-keychain` or `credentials-file` | presence is provable, the expiry is **not provable at all**. | **PERMITTED, reason recorded** |
| `absent` | `none` | nothing was found anywhere that could be checked. | **REFUSED** |
| `malformed` | `credentials-file` | the record was read and carries no usable expiry. | **REFUSED** |

> **A consumer must render `state`, never `present` alone.** On darwin the CLI keeps its OAuth
> record in the **Keychain**, so `~/.claude/.credentials.json` does not exist and
> `present: false` is what a file-only reader reports **for a fully logged-in machine**. A UI
> that showed a boolean would report the operator's own laptop as unauthenticated, and a placement
> gate built on it would refuse every job on the conductor's own box.

Two subtleties that are the reason the state exists at all:

- **`unverifiable` on darwin permits placement.** Reading the expiry out of the Keychain needs
  `security -w`, i.e. pulling the token into the process — exactly what this module exists to
  avoid. So presence is probed with `security find-generic-password -s "Claude Code-credentials"`
  and *the exit status is the whole answer*: no `-w`, no output captured, no secret in this
  process. Refusing it would block every placement on the conductor's own machine, and a check
  that tells the operator to log in while they are logged in is a check that gets ignored.
- **An emptied record is `unverifiable`, not `verified-expired`.** Measured on runner-a
  2026-08-17: the file held `accessToken: ""`, `refreshToken: ""`, `expiresAt: 0` with a
  `refreshTokenExpiresAt` eight days past — while two `claude` processes were running on that
  box and login worked. A past timestamp beside an empty token says nothing about whether the
  CLI can authenticate; it describes a token that is no longer in the file. Calling that
  `verified-expired` refused placement on a machine that demonstrably worked.
- **`malformed` stays a refusal** and is deliberately not folded into `unverifiable`: a garbled
  credential record is a fault with a fix, whereas the Keychain is a supported configuration.
  Folding them would silently convert an existing refusal into a permit.

### 5.5 The `needs:` gate the conductor deliberately does not enforce

The default `needs_check` returns "not verified" rather than refusing, and says so in the
dispatch result's `note`:

```
needs SAMPLE_API_KEY not verified here: the runner refuses a name it does not hold before a worktree exists (CONTRACT §6)
```

The conductor genuinely cannot know which credential names a remote runner holds:
`/api/health` does not report them and **must not** — a list of the names a machine holds is a
map of what is worth stealing from it. The runner refuses a missing name before a worktree
exists, so the check already happens where the evidence is and costs nothing when it fails.
Defaulting to "refuse what we cannot verify" would block every job on an unknowable.

### 5.6 The auth-expiry gate — every refusal reason it can produce

`creds.auth_ok_from_health(info, timeout_s)` is **the** rule, and it is **pure**: no
filesystem, no subprocess, no environment. Preflight, dispatch and placement share one
verdict instead of three that drift. Real captures, `now=1786983000`, `timeout_s=3600`,
target named `runner-a`:

| state | verdict | reason |
|---|---|---|
| `absent` | refused | `no Claude agent credentials at /home/you/.claude/.credentials.json on runner-a: run `claude` interactively on this runner once to log in (Galaxy Brain never distributes agent auth)` |
| `malformed` | refused | `Claude agent credentials at … on runner-a carry no expiry timestamps, so auth cannot be verified: re-run `claude` interactively on this runner to refresh them` |
| `verified-expired` | refused | `Claude agent refresh token expired 2026-08-15 on runner-a: this runner cannot run `claude` at all until the operator logs in again interactively (`claude` on that box)` |
| `verified-expired`, access only | refused | `Claude agent access token expired <date> on runner-a and no refresh expiry is recorded: log in again interactively on this runner` |
| `verified-expired`, timestamps disagree | refused | `agent auth reports state verified-expired on runner-a but carries no expiry that has passed: refusing rather than guessing which half is wrong` |
| `verified-ok`, refresh inside the timeout | refused | `Claude agent refresh token expires 2026-08-17 on runner-a, inside this job's timeout_s=3600 (job would outlive its auth): log in again before placing it` |
| `verified-ok`, no refresh recorded, access inside the timeout | refused | `Claude agent access token expires <date> on runner-a, inside this job's timeout_s=3600, and no refresh expiry is recorded to prove the CLI can renew it` |
| `verified-ok`, no timestamps at all | refused | `agent auth reports verified-ok on runner-a with no expiry timestamps at all: refusing an unverifiable claim of health` (only reachable from a hand-built or hostile payload) |
| an unrecognised state | refused | `agent auth reports unknown state 'future-state' on runner-a: this conductor knows verified-ok/verified-expired/unverifiable/absent/malformed, so it refuses rather than guessing` |
| no payload for the target | refused | `no /api/health payload for runner-a, so its agent auth is unverified: refusing rather than approving auth nobody measured (CONTRACT §16.14)` |
| `unverifiable` | **permitted** | `agent auth is present but its expiry is UNVERIFIABLE on runner-a (source: macos-keychain): presence is provable without reading the secret and the expiry is not, so placement proceeds with this recorded rather than refusing a machine that is logged in (CONTRACT §16.13)` |
| `verified-ok`, access expired, refresh healthy | **permitted** | `access token expired but the CLI refreshes itself; refresh token good until 2026-08-19` |
| `verified-ok`, access inside the timeout, refresh healthy | **permitted** | `access token expires <date> inside the job's timeout but the CLI refreshes itself; refresh token good until <date>` |

The asymmetry is deliberate and is CONTRACT §16.14's: **this gate may refuse a placement that
would have worked, but it may never approve auth nobody verified.** The reason is kept in the
dispatch result on the **success** path too — §16.13 permits an `unverifiable` target "with the
reason recorded", and a reason reported only when the answer was no is not recorded, it is
discarded.

One thing to know about the **default** gate. With neither `health=` nor `auth_check=`,
`place()` measures the **conductor's own** machine and says so:

```
no Claude agent credentials at <conductor's own path>: run `claude` interactively on this runner once to log in (the fabric never distributes agent auth) [measured on this machine, not on runner-a: pass that runner's /api/health payload as place(health=...) to judge the target itself]
```

The leading sentence says "this runner" while naming a path on the *conductor*; the bracketed
clause is what makes it honest, and `auth_source: "local-credentials-file"` in the result is
the machine-readable version. Correct for a local runner, evidence about the wrong box
otherwise. Pass `health=` to judge the machine the job will actually run on.

### 5.7 What never appears in an error here

- No exception in `creds.py` carries a value, a truncation, a hash, or a length.
- `spec.validate` does not echo a bad `needs` entry (§1.1).
- `ConductorRefused` does not echo the token, not even to say what shape it had (§3.6).
- `conductor_summary` reduces the token to `has_token` **inside its own frame**, which is why
  preflight is allowed to read that file at all; `tests/test_preflight.py` plants a sentinel
  token in it and sweeps every rendered line and the whole JSON result.
- `labels.run_probes` sends all three of a probe's streams to `/dev/null` and returns only
  *which* command failed, never what it said. `env | grep TOKEN` is a legal probe.
- `api.py` answers a handler exception with **500 and the exception type only** — a message
  could quote a path, an env value, or a line of a credential file.
- `gb logs` reports `cannot read <path> (errno 13)` — the errno, not the OS message.

The honest exceptions, which are surfaces and not errors: `jobs/<job_id>.log` and a session's
ring buffer hold whatever the child printed, and both are served to any holder of the bearer
token. `docs/API.md` §8 and `docs/EVENTS.md` §9 state that boundary in full.

---

## 6. HTTP — the runner's inbound surface

Every status the runner returns, with its exact body. `docs/API.md` is the full reference and
carries the socket-level captures; this is the error-shaped subset.

| code | body | means / cause | do | retry |
|---|---|---|---|---|
| `400` | `{"error": "not a job id", "job_id": ".."}` | `<job_id>` is not a safe job id. **Refused, never sanitized** — a "cleaned" id names a file nobody can find again. | use an id from `/api/jobs`. | no |
| `401` | `{"error": "a bearer token is required", "hint": "Authorization: Bearer <this node's per-node credential for this peer, or the shared token while the legacy switch is on>. A loopback socket peer confers no identity, and the peer address is taken from the socket, never from a header."}` | any caller with no token **or the wrong token** — since 2026-11-27 a bare loopback caller too, on every route but `/api/health` (loopback confers no identity; API.md §3). The body is byte-identical for every case and never echoes what was presented. `X-Forwarded-For` grants nothing. `WWW-Authenticate: Bearer`. | present a credential: this node's per-node secret for the callee (`peer-creds/<fp>`), or the shared token while `legacy-token-ok` exists. A single-user machine that wants the old loopback rule creates `loopback-trusted` in the state home (off by default). A runner with no token file refuses every caller. | no |
| `404` | `{"error": "no such route", "path": "/api/nope", "routes": ["/api/health", "/api/bus", "/events", "/api/jobs", "/api/jobs/<job_id>", "/api/jobs/<job_id>/log", "/api/sessions", "/api/sessions/<name>/stream"]}` | unknown path. **Answered after auth since 2026-08-25**: an unauthenticated non-loopback caller gets `401` instead, and only an authorized caller sees this. It previously came before the guard, justified as leaking "only the route table — which `/api/health` publishes anyway"; `/api/health` in fact needs a token from such a caller, so that justification was wrong even though the disclosure was trivial. | use a listed path. | no |
| `404` | `{"error": "no such job", "job_id": "…"}` | no claim, child, done or spec record for that id on this machine. | check the id and the machine. | no |
| `404` | `{"error": "no log for this job", "job_id": "…"}` | the log file does not exist. A job refused before its worktree existed never spawned anything and never wrote one. | nothing; expected for a refusal. | no |
| `404` | `{"error": "no such session", "name": "…"}` | covers **every** refusal from the sessions module — unknown name, unusable name, missing record — deliberately, so this route cannot be used to probe what exists on the box beyond what `/api/sessions` already gives. | use a name from `/api/sessions`. | no |
| `405` | `{"error": "method not allowed", "method": "POST", "path": "/api/jobs", "allow": ["GET"], "known_route": true, "why": "a runner's entire inbound surface is read-only: …"}` | **any method other than GET, on any path, known or not.** `Allow: GET`. Decided **before routing and before authentication** — a POST is refused before the server has any opinion about whether the caller holds a token, and no handler runs. `HEAD` and `OPTIONS` are refused with everything else. | there is no mutating route and none is coming. Cancellation flows by pull; posting is a local act on the conductor. | no |
| `500` | `{"error": "internal error", "type": "OSError", "route": "/api/jobs/<job_id>"}` | a handler raised. **The type only, never a message** — an exception string can quote a path or a line of a credentials file, and this response goes to whoever holds the token. The daemon's own stderr keeps the detail. | read the daemon's stderr; report it. | no |
| `409` | `{"error": "the session has no live pane", "code": "no-pane", "name": "…", "detail": "…"}` | `/api/sessions/<name>/screen` only: tmux lists no pane for the session, or the pane under that name is not the one gbd created (a recycled name). | check `gb sessions`; the session may have ended. | after it is recreated |
| `429` | `{"error": "too many screen reads", "code": "rate-limited", "scope": "client", "retry_after": 0.62, "name": "…"}` | `/api/sessions/<name>/screen` only: one read per caller per session per second, 10/s and 2 in flight per daemon (`scope` says which). `Retry-After` header too. | wait `retry_after` seconds. | yes, after `retry_after` |
| `503` | `{"error": "sessions are not available on this runner", "detail": "galaxybrain.sessions is not installed (a jobs-only runner has no tmux surface — D-20/OQ9)", "sessions": [], "count": 0}` | the two session routes on a runner without `galaxybrain.sessions`. **A real deployment, not a bug.** Note it still carries `sessions: []` and `count: 0` so a client rendering a list needs no special case. | nothing. A Windows runner has no tmux surface at all. | no |
| `503` | `{"error": "the terminal backend is unavailable", "code": "backend-unavailable", "name": "…", "type": "TmuxMissing"}` | `/api/sessions/<name>/screen` only: tmux is missing or wedged, the capture came back empty, or the session is not a tmux/psmux one. The exception type only, never its message. | check tmux on the runner. | yes |

No route returns `201`, `202`, `204`, `301`, `302`, `403`, `409`, `422` or `429`, there is no
redirect anywhere, and no `Retry-After`.

Two non-status failure shapes worth knowing:

- **The server refuses to start** if `api.route_table_problems()` is non-empty, raising
  `ValueError("routing table violates CONTRACT §10.1:\n  …")`. A table that has grown a
  mutating method is not a runner, and starting anyway would serve one while every doc said
  otherwise. Problems include `route <p> declares methods ['POST']; a runner serves exactly
  ['GET']`, `duplicate route path: <p>`, `route <p> has no note; /api/health publishes it`,
  `CONTRACT §10.1 route missing from the table: <p>`, and `route <p> is not in CONTRACT
  §10.1; add it there first`.
- **An offset past EOF resets to 0 and replays**, and the response then *states* offset 0.
  That is the one available signal that you asked for something the far end no longer has. For
  a UI it is a recoverable replay; for a mirror it is the shrink signal (§4.3). A non-integer,
  negative or absent `from` is 0 — not an error.

---

## 7. MCP — two error channels, and the split is the point

`bin/gb-mcp`, stdio, JSON-RPC 2.0. **A protocol fault is a JSON-RPC error the client
handles; "no such job" is a result the model reads and acts on.** Turning the second into the
first would hide the finding from the only participant who can do anything about it.

### 7.1 JSON-RPC errors — the client's problem

| code | captured `message` | `data` | retry |
|---|---|---|---|
| `-32700` | `invalid JSON: Expecting value: line 1 column 1 (char 0)` | — | no |
| `-32600` | `jsonrpc must be "2.0"` | — | no |
| `-32600` | `batched requests are not supported (removed from MCP in 2025-06-18); send one message per line` | — | no |
| `-32600` | `a JSON-RPC message must be an object` / `method must be a non-empty string` | — | no |
| `-32601` | `unknown method: resources/list` | `{"supported": ["initialize", "ping", "tools/list", "tools/call"]}` | no |
| `-32602` | `unknown tool: fabric_post_job` | `{"available": [all eight names], "note": "this server registers read tools only (CONTRACT §12); see docs/MCP.md for the two write tools that are not built and what gates them"}` | no |
| `-32602` | `fabric_get_job: missing required argument 'job_id'` | `{"tool": …, "inputSchema": {…}}` | no |
| `-32602` | `fabric_job_log: argument 'from' must be integer, got boolean` | `{"tool", "inputSchema"}` | no |
| `-32602` | `fabric_list_jobs: unknown argument 'runner' for fabric_list_jobs (accepts limit). This surface is read-only; there is no argument that makes it write.` | `{"tool", "inputSchema"}` | no |
| `-32602` | `fabric_list_jobs: argument 'limit' must be >= 1, got 0` | `{"tool", "inputSchema"}` | no |
| `-32602` | `params must be an object with a tool name` / `params.name must be a tool name string` / `arguments must be an object, got str` | — | no |
| `-32603` | `fabric_health failed with OSError` — **the exception's type only.** Handler messages are authored in this repository and safe to relay; an arbitrary exception's text is not something this file can promise about. | `{"tool": …}` | no |
| `-32603` | `internal error: <Type>` from the outer guard | — | no |

An unrecognised argument is refused rather than ignored (`additionalProperties: false` on
every schema): a silently-dropped argument is an instruction that silently did not happen, and
the caller most likely to send one is a model reaching for a parameter this surface does not
have. `bool` is refused where an integer is required even though it subclasses `int` —
`{"from": true}` is a mistake, and reading it as offset 1 would serve the wrong bytes.

**A notification (no `id`) is never answered, even when malformed.** JSON-RPC forbids a
response to one, and a client that got an error frame back for its own
`notifications/initialized` would be right to consider the session broken. **One bad line does
not end the session**: the error is reported and the next line is read.

### 7.2 Tool errors — the model's problem

`isError: true`, a sentence in `content[0].text`, and `structuredContent` carrying
`{"error": <the same sentence>}` **merged with the tool's own identifying keys**. Real
captures:

| tool | text and extra `structuredContent` keys |
|---|---|
| `fabric_get_job` | `no such job on this machine: 20260817-000000-abcdef (no claim, child, done or spec record under <state>/jobs)` — plus `job_id` |
| `fabric_get_job` | `not a job id: unsafe job_id: '..'` — plus `job_id` |
| `fabric_job_log` | `no log for this job: 20260817-000000-abcdef (a job refused before its worktree existed never wrote one — CONTRACT §6)` — plus `job_id`, `path` |
| `fabric_job_log` | `not a job id: unsafe job_id: '..'` — plus `job_id` |
| `fabric_session_output` | `cannot read session output: no such gb session: 'nosuch' (nothing in <state>/sessions). Fabric sessions are the ones this runner created; it does not read tmux sessions it did not start.` — plus `name` |
| `fabric_list_sessions`, `fabric_session_output` | `sessions are not available on this runner` — plus the whole 503 body (`detail`, `sessions`, `count`), from the same function the HTTP route uses, so the two cannot drift into describing a jobs-only runner differently |

`fabric_health`, `fabric_preflight`, `fabric_list_runners` and `fabric_list_jobs` have **no
error path at all**: health wraps every section, preflight turns a raising check into a `fail`
line, and a missing inventory is `{}`. An empty inventory is an answer, not an error.

### 7.3 The two write tools are absent, and `-32602` is what you get

`fabric_post_job` and `fabric_cancel_job` are not registered, not commented out, and their
names are not spelled anywhere in `bin/gb-mcp` — an absence a person can undo by deleting
a `#` is not a gate. Calling either returns the `unknown tool` frame above, whose `note`
points at `docs/MCP.md` §8 for the decision and its gate (OPEN-QUESTIONS #4 and #5). Posting
and cancelling are local acts on the conductor machine: `gb post`, `gb cancel`.

---

## 8. Worktrees and sessions

### 8.1 `WorktreeError`

Loud on create, because a job whose worktree half-exists must not run — it would run against
whatever happens to be on disk, which is the two-pipeline disease D-14 exists to prevent.
**Silent and idempotent on teardown**: teardown runs on the failure path, from reconciliation,
and from a human at 3am, and raising there would mask the original failure with a cleanup
error. Reaches a job as `job-failed` with reason `worktree failed` (§2.2).

| message | cause | do | retry |
|---|---|---|---|
| `no ref given: D-18 requires a specific commit` | empty `ref`. | give a 40-hex sha. | no |
| `worktree path already exists and is not empty: <path>` | a previous attempt left it there. At-most-one attempt means a populated job worktree is **evidence of something wrong, not a resource to recycle**. | look at what is in it, then remove it. | after a fix |
| `repo is not a directory: <path>` | the spec's `repo` does not exist on this runner. | clone it, or fix `repo`. | after a fix |
| `cannot create <parent>: <err>` | the parent of the worktree path could not be made. | check permissions and disk. | after a fix |
| `git worktree add failed for <repo> at <ref>: <git's stderr>` | git refused — an unknown sha, a locked index, a shallow clone that lacks the commit. `git worktree prune` is run first, so a stale administrative record is not the cause. | read git's own words in `detail`. | depends |
| `worktree at <path> has no readable HEAD` | the add reported success and `rev-parse HEAD` found nothing. | investigate the repo. | no |

Git runs with `GIT_TERMINAL_PROMPT=0` and `LC_ALL=C`: a daemon-spawned git that decides to ask
for credentials on a terminal it does not have waits forever, and **a job stuck with no output
is worse than a job that fails**.

> **`detail` on a `worktree failed` event carries git's stderr verbatim, and `job-queued`
> carries `spec.repo` verbatim.** `spec.validate` requires `repo` to be a non-empty one-line
> string with no NUL and checks nothing else, so
> `https://user:token@github.com/...` is a valid `repo` — and it would land on the
> append-only, forever-replayed bus in the queued spec, and possibly again in a git error
> string. Reported, not fixed: use ssh and `GIT_SSH_COMMAND`, which is the shape Galaxy Brain
> intends (keys are never read into python, only referenced by path).

### 8.2 `SessionError` and `TmuxMissing`

`TmuxMissing` is a `SessionError`. Every function degrades with a stated behaviour and a
message naming tmux, never a traceback: `create()` refuses with an install line,
`list_sessions()` is `[]`, and reads still answer from whatever is on disk. **tmux absent is a
shape, not a fault** — the Windows runner is jobs-only (D-20/OQ9).

```
cannot create session 's1': tmux is not installed or not on this daemon's PATH. GB_TMUX is set to '/nonexistent/tmux', which is not an executable. Install tmux (on Linux: `apt install tmux`, `dnf install tmux`, `pacman -S tmux` or `apk add tmux`; on macOS: `brew install tmux`) or set GB_TMUX to its full path (FABRIC_TMUX is still read as a fallback). A runner without tmux can still run jobs; it cannot host gb sessions (OQ9: the Windows runner is a jobs-only shape).
```

**Re-captured 2026-08-25.** This message named `FABRIC_TMUX` in both places while
`tmux_path()` resolved `GB_TMUX` first — so a user who set `GB_TMUX` to a bad path was
told to fix a *different* variable, one that loses to the one they had already set.
The remedy it named could not work. The clause now names whichever variable is actually
in effect.

The `<VAR> is set to …` clause appears only when that variable is set: a typo there must
degrade **identically** to no tmux at all, not into an exec failure that looks like something
else.

| message | means / cause | do | retry |
|---|---|---|---|
| `not a usable session name: 'has space'. Use letters, digits, '-' and '_' only (a session name becomes a filename, a tmux target and part of an ssh command line, and tmux itself forbids '.' and ':')` | the name is checked before it is used as any of those three. | rename. | no |
| `not a usable runner name: 'a b'. Letters, digits, '.', '-' and '_' only — it is used as an ssh destination` | same, for the runner half. | rename. | no |
| `no such gb session: 'nosuch' (nothing in <state>/sessions). Fabric sessions are the ones this runner created; it does not read tmux sessions it did not start.` | `read_stream` on a name with no record. | use a name from `/api/sessions`. | no |
| `refusing to touch tmux session 'x': it exists on this machine but the fabric did not create it. The fabric never adopts, modifies or kills a session it did not start — that session may be somebody's running work. Pick another name.` | `create()` found a live tmux session of that name with no Galaxy Brain record. | pick another name. | no |
| `gb session 'x' is already running; end() it before creating a new one (create is not a restart)` | a live gb session of that name. | `end()` it first. | after a fix |
| `refusing to kill tmux session 'x': Galaxy Brain has no record of creating it. It may be somebody's running work. Kill it by hand if that is what you want.` | `end()` on a live tmux session with no Galaxy Brain record. | kill it by hand if you mean it. | no |
| `refusing to kill tmux session 'x': it was created at '17869…' but Galaxy Brain's record says '17868…', so this is not the session Galaxy Brain started. Nothing was killed.` | the live session's `#{session_created}` does not match the recorded value — **a tmux name is not an identity any more than a bare pid is**, and a name can be recycled by an entirely different session. A record with no recorded stamp cannot be verified at all and also refuses. | investigate; refusing to kill is the conservative failure, and a human with ssh can always finish by hand. | no |
| `tmux refused to create session 'x': <tmux's stderr>` | tmux said no. | read tmux's words. | depends |
| `tmux created session 'x' and it was gone immediately after; the command probably exited at once — check <stream>. If the session does in fact exist, Galaxy Brain has no record of it and end() will refuse to kill it; remove it by hand over ssh.` | the pane's command exited instantly. No record was written. | read the buffer file it names. | after a fix |
| `tmux would not kill session 'x': <stderr>` | `kill-session` failed and the session is still there. | kill it by hand. | depends |
| `tmux did not answer within 10s (`<args>`); the tmux server may be wedged — check it by hand over ssh` | a wedged tmux server. Waiting longer only makes the caller look hung too. | check tmux by hand. | maybe |
| `could not execute '<path>': <err>. Set GB_TMUX to tmux's full path (FABRIC_TMUX is still read as a fallback).` (a `TmuxMissing`) | the binary could not be exec'd. | fix `GB_TMUX` (or the legacy `FABRIC_TMUX`) or the PATH. | after a fix |
| `offset must be an integer byte offset, got 'x'` | a non-integer offset. Negative offsets are clamped to 0, not refused. | pass an integer. | no |
| `GB_TMUX_SOCKET/FABRIC_TMUX_SOCKET is not a plain label: 'a;b'` | the socket label becomes a tmux `-L` argument. | use `[A-Za-z0-9._-]`. | after a fix |
| `keep (N) must be smaller than the high-water mark (M)` | a bad `trim_stream` call. Programmer error. | fix the call. | no |
| `could not trim <path>: <err>` | the ring-buffer rewrite failed. | check disk and permissions. | after a fix |
| `session spec is not usable: <problems joined by "; ">` | see below. | fix the spec. | no |

`create()`'s spec problems, real capture of `_spec_problems`:

```
kind must be one of ['pinned', 'job'], got 'weird'
command must be a non-empty list of argv strings, not 'str'. A pulled spec is remote text: accepting one shell string would let it inject a command line through tmux's /bin/sh
cwd does not exist on this runner: /nope/nope
every element of needs must be a non-empty name
a session spec may not carry env values. Credential VALUES never travel in a spec: a spec arrives over the bus, and the bus is replayed forever in front of anyone (CONTRACT §0 rule 5). Name what is needed in `needs` and let the runner resolve it from runner.env (creds.py, §6)
```

Plus `spec must be a dict`, `cwd must be a string when given, not <type>`, `labels must be a
dict of k=v strings`, `needs must be a list of credential NAMES`, and `every element of
command must be a non-empty string`.

Two things that are **not** errors:

- **`live: null`** on a session row means "could not ask", not "no". A runner that has lost
  tmux is not evidence that its sessions died.
- **`[fabric] stream gap: N bytes dropped before offset X; resuming at N`** in a stream body
  is a bounded live tail behaving normally, not a fault. The buffer is 256 KiB high-water,
  trimmed to 192 KiB; a reader whose offset no longer exists is told **by exact byte count**
  what it missed and resumes at the oldest surviving byte. The other spelling —
  `buffer holds 0..48, past requested offset 999999; resuming at 0` — is a session recreated
  under the same name, whose fresh buffer must not be replayed silently at the old offsets.
  `next_offset` excludes the notice and is **authoritative**; do not compute
  `offset + len(text)`.

`gb attach` refuses a name before it prints a line you will paste into a shell:

```
gb attach: runner 'a;b' is not a safe name. This prints a command you will paste into a shell, so anything that could smuggle a second command is refused rather than quoted.
```

`gb sessions` on a checkout without the module exits **1** with
`gb sessions: not built in this checkout (galaxybrain/sessions.py is wave 2). …`

---

## 9. Install and preflight

### 9.1 `gb preflight` — sixteen checks, and a failure names the human action

One line per check. **`FAIL` names the action on the same line**, because these get grepped and
pasted and an action on a second line gets separated from its finding. `NOTE` is the honest
third case and **does not make the run fail**: a check that cries wolf about a supported
configuration is a check people learn to ignore.

`gb preflight` exits **1** if any check is `FAIL`, **0** otherwise. `preflight.run()`
**never raises** — a check that raises becomes a `FAIL` line naming the exception, because ten
findings plus one crash tells a human more than a traceback.

The checks, in order (`galaxybrain/preflight.py` `CHECKS`): `python`, `git`, `transport`, `bind`, `claude`,
`agent-auth`, `admitted-peers`, `runners`, `conductor`, `token`, `runner.env`, `loopback-trust`, `tmux`,
`bus-capacity`, `bus-split`, `service-unit`. On Windows the tmux check is named `psmux` and a seventeenth,
`firewall`, follows it. There is no `tailscale` check: the transport is the trusted LAN (CONTRACT §16.1).

Real capture, Linux, a fresh scratch state directory (`GB_STATE` set to it), 2026-12-01, unmodified except
the state path and home directory written as `<state>` and `~`:

```
gb preflight — 2026-12-01 06:06:31Z (state <state>)
PASS python           3.12.3 at /usr/bin/python3 (>= 3.8)
PASS git              /usr/bin/git
NOTE transport        loopback-only (no trusted-networks declared) (not a failure: one machine running local jobs needs no declared network. To let other machines on your LAN reach this one, add the LAN's CIDR (for example 192.0.2.0/24) to the trusted-networks file in the state directory; see docs/INSTALL.md)
PASS bind             127.0.0.1 (loopback default; a LAN peer binds its declared trusted-networks address)
PASS claude           ~/.npm-global/bin/claude (not executed here)
FAIL agent-auth       no credentials file at ~/.claude/.credentials.json and no Keychain item (Claude Code-credentials) -> run `claude` once on this machine to log in. Galaxy Brain never copies an agent's login between machines
NOTE admitted-peers   none yet: <state>/admitted-peers (loopback-only, no other machine) (not a failure on one machine. When you add a second one, run `gb admit <fingerprint> <name>` after checking its announce bundle yourself)
NOTE runners          none yet: <state>/runners (loopback-only, one machine) (not a failure on one machine. When you add a second one, create it with one `<fingerprint> <name> <k=v,k=v>` line per verified machine)
NOTE conductor        absent: <state>/conductor.json (correct on the conductor's own machine: ... point it with `gb conductor set --name <conductor> --host <lan-addr> --fingerprint <conductor fp>`, then `gb peer-token create --for <conductor>` (a per-machine credential, over the LAN))
FAIL token            missing: <state>/token -> run `gb identity` on this machine to create it (32 random bytes, 0600); every authenticated route needs it, and a machine with no token refuses everyone
NOTE runner.env       absent: <state>/runner.env (normal until a job needs a third-party token; create it 0600 when a job needs a `needs:` name)
PASS loopback-trust   off (no <state>/loopback-trusted): loopback confers no identity
PASS tmux             /usr/bin/tmux — attachable sessions available
PASS bus-capacity     0 B (warn at 1.0 GiB, hard at 4.0 GiB)
PASS bus-split        one bus: <state>/bus.jsonl
NOTE service-unit     no unit installed at ~/.config/systemd/user/fabricd.service (nothing supervises the daemon; you start gbd by hand and it does not survive a reboot. install.sh writes one)

2 finding(s) to fix: agent-auth, token
  - agent-auth: run `claude` once on this machine to log in. Galaxy Brain never copies an agent's login between machines
  - token: run `gb identity` on this machine to create it (32 random bytes, 0600); every authenticated route needs it, and a machine with no token refuses everyone
```

(One `conductor` line is shortened with `...` here; the full text is in the table.) On a machine that has
just been installed, the checks that are expected to be unset (identity, the agent login) come back as
`NOTE`s that say `not set up yet, expected right after install; next: <step>`, and the result's `next`
list gives those steps in order, identity first.

Every `FAIL` and `NOTE` the checks can produce, in check order (the action column is abridged where long;
`galaxybrain/preflight.py` has every word):

| check | status | detail | action |
|---|---|---|---|
| `python` | FAIL | `<version> at <path>` below 3.8 | install python 3.8 or newer and re-run the installer with it (Galaxy Brain is stdlib-only, so there is no pip step) |
| `git` | FAIL | `not on PATH` | install git: every job runs in a git worktree, so a machine without git can run nothing |
| `transport` | **NOTE** | `loopback-only (no trusted-networks declared)` | not a failure on one machine; add the LAN's CIDR to `trusted-networks` to let other machines reach this one |
| `bind` | FAIL | `<first sentence of BindRefused>` | choose a loopback address, or add a CIDR to the trusted-networks file; no flag overrides this boundary |
| `bind` | FAIL | `resolve_bind returned <addr>, which is_allowed_bind rejects` | this is a bug in transport.py, not a configuration problem: report it — unreachable by construction, kept because "the guard and the resolver disagree" is worth a loud line |
| `claude` | FAIL | `found at <path> but NOT on this environment's PATH` | add `<dir>` to the PATH the daemon runs with (a launchd/systemd unit does not inherit a login shell's PATH) |
| `claude` | FAIL | `not on PATH and not in <candidates>` | install the Claude CLI on this machine: a runner without it can run jobs that need no agent and nothing else |
| `agent-auth` | **NOTE** | `logged in via the macOS Keychain (Claude Code-credentials), so <path> does not exist and the expiry cannot be read (state unverifiable, source macos-keychain)` | expiry unverifiable on darwin; placement is PERMITTED with this reason recorded (§16.13) |
| `agent-auth` | FAIL | `no credentials file at <path> and no Keychain item (Claude Code-credentials)` | run `claude` once on this machine to log in. Galaxy Brain never copies an agent's login between machines |
| `agent-auth` | FAIL | `<detail> — <§5.6's reason>` | run `claude` interactively on this machine to log in again; until then the conductor does not place jobs on this machine |
| `admitted-peers` | **NOTE** | `none yet: <path> (loopback-only, no other machine)` | not a failure on one machine; `gb admit <fingerprint> <name>` when you add a second |
| `admitted-peers` | FAIL | `missing: <path>` (a LAN node) | admit each machine this one should trust: `gb admit <fingerprint> <name>`, after checking its announce bundle yourself |
| `admitted-peers` | FAIL | `unreadable: <path> (<repr>)` | fix the file's permissions or ownership so this user can read it |
| `admitted-peers` | FAIL | `<path> has no admitted peers` | run `gb admit <fingerprint> <name>` once for each machine this one should trust |
| `runners` | **NOTE** | `none yet: <path> (loopback-only, one machine)` | not a failure on one machine; create it with one `<fingerprint> <name> <k=v,k=v>` line per verified machine when you add a second |
| `runners` | FAIL | `missing: <path>` (a LAN node) | create it with one line per machine you have verified; it is the authoritative inventory (D-20) |
| `runners` | FAIL | `unreadable: <path> (<repr>)` | fix the file's permissions or ownership so this user can read it |
| `runners` | FAIL | `<path> has no usable lines` | add one `<fingerprint> <name> <k=v,k=v>` line per machine; a line with fewer than two fields is skipped |
| `conductor` | **NOTE** | `absent: <path>` | correct on the conductor's own machine; on a runner, point it with `gb conductor set ...`, then `gb peer-token create --for <conductor>` |
| `conductor` | FAIL | `<path> has mode <mode>, must be 0600 (it holds the bearer token)` (on Windows: an ACL readable outside the user, SYSTEM and Administrators) | `chmod 600 <path>` (on Windows: restrict the ACL, or rewrite it with `gb conductor set ...`) |
| `conductor` | FAIL | `<path> is unusable: <§3.6's problems>` | rewrite it with `gb conductor set ...`, which validates before it writes — never hand-edit a record a daemon reads |
| `conductor` | FAIL | no per-node credential for the conductor | create this runner's credential with `gb peer-token create --for <conductor>` and have the conductor `gb peer-token accept` its hash |
| `conductor` | FAIL | the legacy switch is off but the record still carries a token | run `gb peer-token legacy off` again, which strips it, and never re-add one |
| `token` | FAIL | `missing: <path>` | run `gb identity` on this machine to create it (32 random bytes, 0600); a machine with no token refuses everyone |
| `token` | FAIL | `<path> has mode <mode>, must be 0600` (on Windows: an ACL readable outside the user, SYSTEM and Administrators) | `chmod 600 <path>` (on Windows: `gb identity` replaces it with a private token) |
| `token` | **NOTE** | the legacy-migration marker is corrupt, or a switch-on was interrupted, or the clock disagrees | as the line says: the next `gb` start rewrites the marker, or `gb peer-token legacy on`, or check the clock |
| `token` | FAIL | the legacy migration's 14-day deadline has passed | finish per-node credentials and `gb peer-token legacy off`, or revoke and rejoin the machines still on it |
| `runner.env` | **NOTE** | `absent: <path>` | normal until a job needs a third-party token; create it 0600 when a job needs a `needs:` name |
| `runner.env` | FAIL | `<path> has mode <mode>, must be 0600` (on Windows: its ACL) | `chmod 600 <path> — until then every needs: refuses, by design` |
| `loopback-trust` | **NOTE** | `<path> is ON: every loopback caller is the conductor on every route` | a warning, not a failure on a loopback-only node; never set it on a node that is forwarded, proxied or tunnelled |
| `loopback-trust` | **NOTE** | `<path> is present but IGNORED: <reason>` | the daemon refuses it (it must be a regular file you own, mode 0600 or 0644); delete it unless you meant to opt in |
| `loopback-trust` | FAIL | `<path> is ON and the installed unit binds <addr>` | delete it: on a node other machines can reach, a forwarded caller arrives as loopback and would be the conductor |
| `tmux` | **NOTE** | `not on PATH — jobs-only shape, no gb sessions` | supported, not a failure: this machine runs jobs only; install tmux if it should host attachable sessions |
| `firewall` (Windows) | FAIL | the stack's firewall rule is absent, unreadable or wrong | run (or rerun) `install/install-windows-stack.ps1` from an elevated PowerShell |
| `bus-capacity` | **NOTE** | past the warning size (1 GiB) | not a failure yet: plan the sealed archive before the hard line |
| `bus-capacity` | FAIL | past the hard size (4 GiB) | seal and archive the bus (`docs/TASKS.md`); nothing rotates it for you |
| `bus-split` | **NOTE** | two writers disagree on the state home right now | give every daemon one `CC_COCKPIT_STATE` / `GB_STATE` (or make `~/.cockpit` a link to `~/.fabric`) |
| `bus-split` | **NOTE** | a bus from before the bus moved is still on disk | nothing writes it now; archive it when convenient |
| `service-unit` | **NOTE** | `no unit installed at <path>` | nothing supervises the daemon; you start gbd by hand and it does not survive a reboot. install.sh writes one |
| `service-unit` | **NOTE** | a legacy unit from an earlier release is still installed, or (Windows) the native stack task is not registered | re-run install.sh as a default install, which removes it (Windows: `install/install-windows-stack.ps1`) |
| `service-unit` | **NOTE** | the unit's bind is not an address this machine currently has | the address was frozen into the unit at install time; re-run install.sh with the `--bind` you want |
| `service-unit` | FAIL | the unit names no program, cannot be read, or names a file that does not exist | reinstall with install.sh; do not hand-edit the unit |
| *any* | FAIL | `check raised <repr>` | this is a bug in preflight, not necessarily a problem with the machine: report it with this line |
| *any* | FAIL | `check returned <Type>, not a Check` | report this: preflight's own contract was broken |

**Nothing here reads a credential value.** The `token` and `runner.env` checks use `os.stat`
and never open the file; agent auth goes through `creds.agent_auth_expiry`, which returns
timestamps and a state; the conductor check is the one that reads a file holding a secret,
because a *shape* cannot be stat'ed, and it reads it through `transport.conductor_summary`,
which reduces the token to a boolean inside its own frame. **Nothing here mutates state**
either — it names `gb identity` and `gb admit` rather than performing them, because an
install step that happens inside a check makes the second run pass for the wrong reason.

### 9.2 `install/install.sh` — refusals

Exit **2** for usage, exit **1** for `die()` (every message prefixed `install.sh: `), **0**
otherwise. `warn()` prints `!! <text>` and **never aborts**. All of these abort with nothing
installed:

| exit | message | cause |
|---|---|---|
| 2 | `install.sh: --prefix needs a directory` / `--state needs a directory` / `--python needs a path` / `--bind needs an address` / `--port needs a number` / `--service-dir needs a directory` / `--only needs a binary list` | the flag was the last argument. |
| 2 | `install.sh: unknown option: <arg>` then the usage text on stderr | an unrecognised argument. |
| 1 | `install.sh: cannot resolve the source tree from <$0>` | the script could not locate its own checkout. |
| 1 | `install.sh: <src> does not look like a Galaxy Brain checkout (no galaxybrain/__init__.py)` | wrong directory. |
| 1 | `install.sh: unsupported platform: <uname>.` + `darwin and linux install with this script. Windows is jobs-only and UNPROVEN — see install/install.ps1 and docs/INSTALL.md. There is no fourth path.` | `uname -s` is neither `Darwin` nor `Linux`. Checked **before** `--uninstall`, so uninstall refuses too. |
| 1 | `install.sh: --python <path>: not executable` | the named interpreter is not on PATH. |
| 1 | `install.sh: no python3 on PATH.` + `Galaxy Brain is stdlib-only and needs python 3.8 or newer (CONTRACT §0.1).` + `Install your distribution's python3 yourself — this script does not run a package manager, and it will not ask you for sudo.` | neither `python3` nor `python`. |
| 1 | `install.sh: <path> did not run: it is on PATH but not a working interpreter` | the interpreter is broken. |
| 1 | `install.sh: python at <path> is <ver>; Galaxy Brain requires 3.8 or newer.` + `3.8 is the floor because it is what runner-a actually runs (3.8.10, measured) …` + `Fix: install a newer python3 and re-run with --python /path/to/python3.` | below the 3.8 floor. |
| 1 | `install.sh: missing <src>/bin/<name>.` + `This checkout is incomplete. bin/gbd and bin/gb are the daemon and the CLI; installing a package with no entry points would produce a symlink to nothing.` | `gbd` or `gb` absent. `gb-mcp` is optional and never required. |
| 1 | `install.sh: <libdir> is a symlink; refusing to write through it` | the install directory is a symlink. |
| 1 | `install.sh: --state (<state>) is inside --prefix's lib dir (<libdir>).` + `The install directory is wiped and replaced on every run. State must live elsewhere.` | state would be destroyed by the next install. |
| 1 | `install.sh: nothing to install: --only named no binary present in <src>/bin` | every name given to `--only` is absent from the checkout. |
| 1 | `install.sh: --only names an unknown binary: <name>` + `known: gbd gb fab gb-mcp` | a typo in `--only`. Refused rather than ignored: silently installing nothing is how you believe you deployed. |
| 1 | `install.sh: refusing to install: this would REGRESS binaries that are already deployed.` + the per-binary list + `Two sessions deploy to one prefix, so an install from a branch that does not contain what is already here DELETES that work from the PATH, silently. That has happened.` + four suggested actions (rebase/merge, `--only <your binaries>`, `git log HEAD..<installed-commit>`, `--force`) | **the deploy-stamp guard.** Each installed binary records the commit it came from; if this tree does not CONTAIN that commit, installing would undo work already on the machine. Not a hypothetical — it deleted `galaxybrain/tui/observe.py` from a live PATH once, which is why the guard exists. `--force` is the deliberate override. |

The **warn-only** paths worth knowing, because each is a refusal to touch something that is
not ours:

```
!! <dst> exists and is not a symlink — not overwriting it.
     Move it aside and re-run, or call <src> directly.
!! left in place (not a symlink we made): <link>
!! left in place (points outside <libdir>): <link> -> <target>
!! <bindir> is NOT on your PATH. `gb` and `gbd` will not be found by name.
!! could not chmod 700 <state> — check it by hand
!! <bindir>/gb could not import galaxybrain through the symlink.
```

The last one triggers a PYTHONPATH-wrapper fallback and says so:
`This is a fallback, not the design. Report it: the entry points should resolve their own
realpath so a plain symlink works.`

**The installer exits 0 even when preflight failed**, deliberately, and says which:

```
Install completed. Preflight exited <rc> — read its lines above; each
failing one names the human action. The install itself is fine.
```

There is **no root/non-root check anywhere** — nothing needs sudo and nothing reaches the
network — no `git`/`tmux`/`tailscale` check (all delegated to preflight), and no
"already installed" refusal: an existing install directory is staged-swapped, so re-running is
a designed no-op. Uninstall never touches the state directory:
`there is no flag that makes it. Remove <state> by hand if you mean it.`

One class of abort has **no Galaxy Brain-authored message**: `set -eu` means an unchecked `cp`, `mv`
or `mkdir` failure exits with that command's own status silently. Report it if you see it.

### 9.3 `install/install.ps1` — native Windows

`install.ps1` installs a native Windows runner with psmux interactive sessions (its first line of output says
so). `#Requires -Version 5.1` is refused by PowerShell itself before a line runs.
`$ErrorActionPreference = 'Stop'` plus `Set-StrictMode -Version Latest` means every `throw`
and every undefined-variable access terminates. There is **no elevation check** — symlinks are
avoided precisely to dodge the elevation requirement, so `.cmd` shims are used instead. Every string it
prints is pure ASCII (see its header).

| message | cause |
|---|---|
| `<src> does not look like a Galaxy Brain checkout (no galaxybrain\__init__.py)` | wrong directory. |
| `no python on PATH.` + `Galaxy Brain is stdlib-only and needs python 3.8 or newer (CONTRACT section 0.1).` + `Install python yourself. This script does not download anything.` + `Note: a Microsoft Store python stub named \`python.exe\` that opens the Store when run is a known Windows trap; if that happens, install a real python and pass -Python.` | none of `python`, `python3`, `py` resolves. |
| `python at <path> is <ver>; Galaxy Brain requires 3.8 or newer.` + `… On 3.7 the failure would be an ImportError inside a daemon rather than a line here. Install a newer python and pass -Python.` | below the floor. |
| `missing <src>\bin\<name> - this checkout is incomplete` | `gbd` or `gb` absent. **A plain hyphen, not an em dash.** |
| `psmux is required. Install it with: winget install --id marlocarlo.psmux --exact` | psmux is the session backend on Windows, and it is not installed. |
| `could not protect Windows state ACL: <path>` / `could not remove ACL inheritance: <path>` / `could not reset the ACL to drop an orphaned SID: <path>` / `an untrusted ACL entry remains: <path>` | the state directory could not be given its explicit current-user / SYSTEM / Administrators ACL. The install stops rather than leave state readable by others. |

Warn-only: `left in place (not generated by us): <shim>` (both on uninstall and on install —
a stranger's shim is never deleted or overwritten), `<bindir> is NOT on PATH. gbd and gb will not be found by
name.` … `This script does not edit your PATH for you.`, and `no <path> to run` when preflight is requested
and the CLI shim is absent.

**It installs no supervision**, and says so: `This script installs NO supervision; laying down code and
starting it remain explicit.` It names `install/install-windows-stack.ps1` as the way to supervise gbd and stemd
alongside persistent psmux sessions, or starting `gbd.cmd` by hand in a console (a console is what lets a
cancel reach the job gracefully, CONTRACT §17.1).

`install/windows-bootstrap.ps1`, which this section used to describe, was removed from the
release tree (commit f430a1b): it carried a fixed bootstrap key and had been superseded. The
Windows installers that ship are `install/install.ps1` and `install/install-windows-stack.ps1`;
the second one's exit behaviour is not described here yet.

### 9.4 CLI exit codes

`bin/gb`: **0** success, **1** a real failure, **2** argparse usage, **130**
`KeyboardInterrupt` (with `interrupted` on stderr), **0** on `BrokenPipeError` so
`gb logs | head` does not traceback. Every error line goes to stderr prefixed
`gb <subcommand>: `.

> **An unassigned job is exit 1.** It is a recorded fact *and* a non-zero exit, because
> nothing is going to run.

Exit **1** with no stderr text in four places, which is worth knowing if you are scripting:
`gb post --json` (`outcome != "queued"`), `gb job --json` (no records),
`gb conductor show --json` (absent or problematic), and `gb cancel` when the append
failed. Read the JSON, not the stream.

`gb preflight` exits 1 on any `FAIL` and 0 when only `NOTE`s remain. `gb jobs`,
`gb runners` and `gb peers` never fail — an empty inventory is a valid state and they
print the line that says how to populate it. `gb identity` has **no** failure path: it is
the one mutating command and always returns 0.

`bin/gbd`: **0** normal, **1** `--selftest` failures, **2** `BindRefused` — and 2 is also
argparse. There is no 3. `--once` **always returns 0**, even when
`report["fetch_error"]` is set: the transport error is a JSON field, never an exit code,
because an absence is not a verdict (§3.4).

`gbd --selftest`'s five check labels, each printed as `ok    <label>`, or `FAIL  <label>` with indented
problems:

```
routing table is exactly CONTRACT §10.1, every route GET-only
the table's method set is exactly {GET}
the bind guard refuses public and unspecified addresses
live process: every route x every non-GET method -> 405
the suite's fast route and auth assertions
```

then `FAILED: <n> check(s), <m> failure(s)` or `PASSED: <n> check(s), 0 failure(s)`. A missing `tests/` package is
explicitly not a failure: `(tests/ not importable; the built-in checks stand alone)`.

**`bin/gb` renders only what it catches.** `SpecError`, `DispatchRefused`,
`ConductorRefused`, `ValueError` and `OSError` are rendered per subcommand; any other
exception — an `OSError` out of `ensure_identity`, a bare `TransportError` — produces a
**Python traceback and exit 1**, unrendered. Reported, not fixed.

---

### 9.5 `.fabric.yml` — project-file parse errors (`YamlError`)

**`gb up` and `gb down` read `.fabric.yml` with a strict YAML SUBSET, not a YAML library.**
The repo is stdlib-only (CONTRACT §0.1), so there is no PyYAML; `galaxybrain/yamlsubset.py`
parses exactly the constructs a project file needs and **refuses everything else with a
line-numbered error rather than guessing**. That refusal is the point: a construct that parsed
"close enough" is how a config silently means something other than it says.

Every message below was produced by running the parser on the input in the third column
(2026-08-25). Line numbers are 1-based and count the raw file, comments and blanks included.

| message | cause | a fix |
|---|---|---|
| `line N: tab in indentation (use spaces)` | a tab in a line's leading whitespace. | indent with spaces. YAML forbids tabs too — this is not a local restriction. |
| `line N: block scalars (\| >) are not supported` | `key: \|` or `key: >` (including `\|-`, `>+`, `\|2`). | put the text on one line, or point at a file. A multi-line prompt belongs in `prompt_file`. |
| `line N: anchors/aliases/tags (& * !) are not supported` | `&anchor`, `*alias`, `!tag`. | write the value out. The subset has no reference mechanism on purpose — an alias makes a config say something a reader cannot see in place. |
| `line N: anchors/aliases/tags/explicit-keys are not supported` | an explicit key, `? key`. | use `key: value`. |
| `line N: multiple documents are not supported (a second \`---\`)` | a `---` after content has begun. | one document per file; split it. A leading `---` and a trailing `...` are fine. |
| `line N: expected \`key: value\`, got '<text>'` | a line that is neither `key: value` nor `- item`. | usually a missing colon. |
| `line N: unexpected indent` | a line indented deeper than anything can own — most often the body under a construct that was itself refused. | check the line ABOVE it first; the indent is usually a symptom. |
| `line N: unexpected indent in sequence` | a `- item` indented deeper than its sequence. | align the dashes. |
| `line N: a sequence item where a mapping key was expected` | a `- item` where the parent is a mapping. | you cannot mix `key:` and `- item` at one level. |
| `line N: unterminated quoted string` | a `'` or `"` with no partner on that line. | close it. The subset has no multi-line strings, so a quote never spans lines. |
| `line N: expected ':' in flow mapping` | `{a}` — a flow mapping entry with no value. | `{a: 1}`. |
| `line N: expected ',' or '}' in flow mapping` / `line N: expected ',' or ']' in flow sequence` | a missing separator inside `{...}` or `[...]`. | add the comma. |
| `line N: trailing characters after value: '<text>'` | content after a complete value, e.g. `a: [1] junk`. | remove it, or quote the whole value. |
| `line N: unexpected content '<text>'` | a line the parser reached with nothing left that could own it. | as with `unexpected indent`, read upward. |

**Two of these were unreachable until 2026-08-25 and one still points the wrong way.** The tab
check measured leading SPACES, so it could never see a tab; the block-scalar check tested
whether a LINE started with `|`, which is not where a block scalar appears (`key: |` is). Both
are fixed, and both had been failing SILENTLY rather than loudly — a tab-indented line was
absorbed into the key, and `prompt: |` reported `unexpected indent`, blaming the user for
indentation that was perfectly correct. If a message here points at a line that looks fine,
suspect the line above it.


## 10. A defect this audit found, now FIXED: read paths that created state

Kept in the error reference rather than deleted, because the symptom is one you may still meet
on a machine running an older build, and because the shape of the mistake is worth recognising:
a **read** that mutates state is a defect, not a convention.

**What it was.** Every path helper under `state_home()` created its directory as a side effect
of being called. `galaxybrain.jobs_dir()`, `peer_dir()`, `federation_dir()`, `peers_dir()` and
`sessions.sessions_dir()` were each `ensure_dir(...)` around a `join` and returned the path so
callers could inline them — so *computing* a path created a directory, and every read-only
caller that needed to name a file therefore wrote to disk.

**What it is now (CONTRACT §16.27).** The plain helper computes; a separately named
`ensure_jobs_dir()` / `ensure_peer_dir()` / `ensure_federation_dir()` / `ensure_peers_dir()` /
`sessions.ensure_sessions_dir()` creates. Creation happens only at the genuine write sites:
`claim.claim()`, `claim.record_child()`, `claim.write_done()`, `transport.ensure_identity()`,
`transport.ensure_token()`, `sessions.create()`, and the writers that already made their own
parent (`bus.append`, `bus.write_cursor`, `proc.spawn_to_file`, `runner.write_json_private`,
`transport._write_private`). Readers create nothing and tolerate the absence: `os.listdir` on a
directory that is not there raises `OSError`, which every scan already answers with "no
records" — the true answer. Pinned by `tests/test_inert_reads.py`, which points `GB_STATE`
at a path that does not exist, performs each read, and asserts the path **still** does not
exist; an empty directory fails the test as loudly as a full one.

The historical measurement, kept as the record of what was wrong — an empty `mktemp -d` state
directory, one call at a time, listing the directory after each. **Every line below now reads
`[]`:**

```
start                       []
after importing galaxybrain []
preflight.run()             []
transport.fingerprint_path() ['peer']
api.job_counts()            ['jobs', 'peer']
api.jobs_payload()          ['jobs', 'peer']
api.job_payload(id)         ['jobs', 'peer']
claim.log_path(id)          ['jobs', 'peer']
sessions.list_sessions()    ['jobs', 'peer', 'sessions']
sessions.stream_path(name)  ['jobs', 'peer', 'sessions']
federation.read_state(peer) ['federation', 'jobs', 'peer', 'sessions']
api.health_payload(ctx)     ['federation', 'jobs', 'peer', 'sessions']
runner.cursor_path()        ['federation', 'jobs', 'peer', 'peers', 'sessions']
```

What that meant for each surface. Every row is now `creates: nothing`; the "creates" column
records what it used to do, and is what to look for on an un-updated machine:

| surface | created (before the fix) | why |
|---|---|---|
| `GET /api/health` | `jobs/`, `sessions/` | `job_counts` lists `jobs_dir()`; `_sessions_health` calls `list_sessions()`. |
| `GET /api/jobs`, `GET /api/jobs/<id>`, `GET /api/jobs/<id>/log` | `jobs/` | every `claim.*_path()` and `api.spec_path()` go through `jobs_dir()`. |
| `GET /api/sessions`, `GET /api/sessions/<name>/stream` | `sessions/` | `sessions_dir()`. (`/screen`, added later, reads the record only and creates nothing.) |
| `gb jobs`, `gb job`, `gb logs` | `jobs/` | same helpers. |
| `gb sessions`, `gb attach` | `sessions/` | same. |
| every `gb-mcp` tool that names a job, a session or the fingerprint | `jobs/`, `sessions/`, `peer/` | was admitted in `bin/gb-mcp`'s docstring and `docs/MCP.md` §1 as the one write it could not avoid; that admission is now withdrawn, because it can. |
| a federation read (`read_state`, `is_stopped`) | `federation/` | `cursor_path()` → `federation_dir()`. |
| a runner reading its own cursor | `peers/` | `cursor_path()` → `peers_dir()`. |

Two things the defect never touched, and both matter:

- **`preflight.run()` created nothing**, then or now. Its "nothing here mutates state" claim
  held literally, because every file it looks at is reached through `state_home()` plus a
  `join` rather than through one of the helpers, and it uses `os.stat` rather than opening
  anything. It is now measured rather than trusted — the module that made the promise was not
  the module that could break it.
- **Nothing was ever written into those directories** — they were empty, 0700, and no file,
  bus line or record was produced. The state that mattered was untouched.

Why it was worth fixing anyway, since "only an empty directory" is how it survived a whole
wave: it made `~/.fabric` appear on a machine where somebody only ran a read command, which is
indistinguishable from a machine that has been installed and used. A read that mutates cannot
be trusted on a host you are diagnosing; the directory's existence stopped being evidence, so
"is this host provisioned yet?" became unanswerable; and `api.py`'s whole thesis is that a
runner's inbound surface is read-only — true of exposed state all along, and now true of the
filesystem too.

**If you see it in the wild:** an empty `~/.fabric` containing only some of `jobs/`, `peer/`,
`sessions/`, `federation/`, `peers/` and nothing else is the old build's residue. It is inert
and safe to delete; on a current build it cannot reappear from a read.

---

## 11. What is never an error

Collected because mistaking any of these for a failure is how a real one gets missed.

| observation | why it is not an error |
|---|---|
| `Unreachable` | an absence, never a verdict. §3.4. |
| `claim()` returned `False` | the at-most-one mechanism. §2.5. |
| a missing `runner-offline` event | a killed daemon never emits one. Do not treat its absence as an anomaly. |
| `live: null` on a session | "could not ask", not "no". |
| `exit_code: null` | nobody reaped the process. Not 0. §2.4. |
| `tmux` absent | the jobs-only shape (D-20/OQ9). A `NOTE`, not a `FAIL`. |
| `runner.env` absent | the normal phase-1 case. `{}`, not an error. |
| `conductor.json` absent | correct on the conductor's own machine, which pulls nobody. A `NOTE`. |
| an empty `runners` inventory | the state before the operator has verified anything. An answer. |
| `agent_auth.state: "unverifiable"` | a logged-in darwin machine. Placement proceeds with the reason recorded. §5.4. |
| `[fabric] stream gap:` in a stream body | a bounded live tail working. §8.2. |
| an offset past EOF replaying from 0 | recoverable for a UI reader; the shrink signal for a mirror. §4.3. |
| `503` from the session routes | a jobs-only runner. §6. |
| `job-claimed` as the last event | the daemon died before reconciliation. It resolves on restart. |
| a `worktree` path that does not exist | torn down after the result event. It is evidence, not a handle. |
| `skipped_mirrored` / `skipped_duplicate` | loop prevention and exactly-once working. §4.5. |

---

## 12. Index: exception class → section

Every exception class defined in `galaxybrain/`, and the two `ValueError` families that reach
a user.

| class | base | raised by | §|
|---|---|---|---|
| `spec.SpecError` | `Exception` | `spec.parse`, `spec.JobSpec.from_dict`, `spec._coerce` | 1.1 |
| `dispatch.DispatchError` | `Exception` | never directly — the family base | 1.1 |
| `dispatch.DispatchRefused` | `DispatchError` | `dispatch.place`, `dispatch.cancel` | 1.1 |
| `creds.CredentialError` | `Exception` | `creds.env_for` (bad name), `creds.read_runner_env` (unreadable) | 5.2 |
| `creds.MissingCredential` | `CredentialError` | `creds.env_for` | 5.1 |
| `creds.InsecureCredentialFile` | `CredentialError` | `creds.read_runner_env` | 5.3 |
| `transport.TransportError` | `Exception` | `transport._http_error` for any unmapped status | 3.5 |
| `transport.BindRefused` | `TransportError` | `transport.resolve_bind`, `transport.peer_url` | 3.1 |
| `transport.Unauthorized` | `TransportError` | `fetch_since`, `fetch_bytes_since` | 3.3 |
| `transport.Unreachable` | `TransportError` | `fetch_since`, `fetch_bytes_since`, `_resolve_peer_host`, `runner.fetch` | **3.4** |
| `transport.ConductorRefused` | `TransportError` | `normalize_conductor`, `write_conductor` | 3.6 |
| `federation.FederationError` | `Exception` | never directly — the family base | 4 |
| `federation.FederationReset` | `FederationError` | `federation.mirror_once` | 4.3 |
| `federation.PeerNotReplicable` | `FederationError` | `federation.mirror_once` | **4.2** |
| `sessions.SessionError` | `Exception` | most of `sessions.py` | 8.2 |
| `sessions.TmuxMissing` | `SessionError` | `sessions._require_tmux`, `sessions._tmux` | 8.2 |
| `worktree.WorktreeError` | `Exception` | `worktree.create` | 8.1 |
| `ValueError` | — | `claim._safe_job_id` (unsafe id), `transport.admit` (bad fingerprint/name), `federation.mirrored_line` / `peer_name`, `events.job_event` / `session_event` / `fabric_event` (unknown state), `api.serve` (bad route table), `proc.spawn_to_file` (empty argv), `runner.default_argv` (prompt_file escape) | 2.5, 3.7, 4.4, 6, 8.1 |
| `OSError` | — | `claim.claim` / `record_child` / `write_done` for anything that is not `EEXIST`. A full disk at claim time must never be mistaken for "already claimed", because that mistake is a job that is quietly never run and never recorded. | 2.5 |

`events.py`'s three `ValueError`s (`not a job state: …`, `not a session state: …`, `not a
fabric state: …`) are programmer errors, not user-facing states: the vocabulary is closed, and
a runner logs `refusing to append a malformed event: …` rather than writing a line no consumer
can parse.

---

## 13. Audit result — completeness of `API.md`, `EVENTS.md`, `MCP.md`

Method: read every payload builder in the code (`api.health_payload`, `api.job_counts`,
`api.job_summary`, `api.jobs_payload`, `api.job_payload`, `api.sessions_payload`,
`api._bus_health`, `api._sessions_health`, `api._no_sessions`, `sessions._enrich`,
`events.base` / `job_event` / `session_event` / `fabric_event`, every `bus.append` call site
in `runner.py`, `dispatch.py`, `placement.py`, `federation.py`, `transport.py` and
`sessions.py`, and each MCP handler in `bin/gb-mcp`), took its key set, and diffed it
against the field tables in the three documents. Gaps were then confirmed against a real
capture before being written down.

### Fields that were undocumented and are now documented

`docs/EVENTS.md`:

1. **`fab.agent_auth` on `runner-health` listed four keys; the code emits seven.** `state`,
   `source` and `path` were missing (CONTRACT §16.13, and the reason a consumer must render
   `state` rather than `present`). §7 now carries all seven and the rendering rule.
2. **`job-unassigned` carried three undocumented payload fields**: `requester`, `repo`, `ref`
   — always present, from `placement.unassigned_event` — plus the conditional `assignee`,
   which is the field that distinguishes "nobody matches" from "the one we picked cannot take
   it".
3. **`job-refused` was missing `assignee` (always present) and two of its four detail keys.**
   The detail key is `credential` for a missing name and `problems` for an invalid spec, and
   there is a fourth reason, `credentials unavailable`, carrying `detail`.
4. **`job-cancel-requested` and `job-cancelled` were absent from the job-state table
   entirely** — two of the nine `JOB_STATES` had no payload documented. Both are now in §4
   with their fields, and `job-cancelled`'s two shapes are distinguished.
5. **`session-started` was missing `needs`, `spec_sha256` and `stream`.**
6. **`session-attached` / `session-detached` were missing `offset`**, and the documented
   `stream` value did not match the code: `api.py` sends `"chunked"`.
7. **`runner-online` was missing `port`**; **`runner-health` was missing the conditional
   `conductor`** field, which is where a transport absence surfaces on the bus.
8. **`peer-admitted` documented an `admitted_by` field the code does not emit.** The payload
   is `fingerprint` plus the `setdefault`ed `runner`. Removed from the table, with the
   worked example annotated rather than rewritten.
9. **§5.2's result table was missing `detail`** (present on every `job-failed`) and its
   `reason` list named four of the nine values. All nine are now listed, and the note that a
   timed-out child reports a **negative signal number** rather than `null` is added.
10. **§3's cursor records**: the `extra` keys were shown by example only. The three families'
    keys are now named — `last_mirrored_offset`, `origin_size`, `mirroring`, `reason`,
    `observed_size` for a federation cursor, `dropped_total`, `trimmed_at`, `reset_at` for a
    session's base-offset cursor.

`docs/MCP.md`:

11. **§4.1's `agent_auth` bullet named three of the five states.** `absent` and `malformed`
    were missing, as was the rule that a consumer must render `state` and never `present`
    alone.
12. **§4.7's session row listed thirteen of twenty-two fields.** `subject`, `tmux`,
    `tmux_socket`, `command`, `cwd`, `labels`, `needs`, `ended_at` and `reason` were missing.
13. **§4.5's `claim` was missing `job_id` and `child` was missing `recorded_at`**; the
    `result` key set ended in an ellipsis and now points at the complete table.
14. **§3's error table did not name the `data` payload on an argument refusal** (`tool`,
    `inputSchema`) — the schema comes back with the refusal, which is the useful half.
15. **The `isError` result shape did not say that the tool's own identifying keys are merged
    into `structuredContent`** beside `error` (`job_id`, `path`, `name`, or the whole 503
    body).
16. **§4.8 did not mark `stream_base` / `stream_end` as conditional** — they are absent when
    the sessions module cannot report bounds.

`docs/API.md`:

17. **The `404` unknown-route body was described but never given.** Its three keys
    (`error`, `path`, `routes`) are now in that file's §10 status table, with the literal body,
    alongside the three other 404 bodies.
18. **§5's `agent_auth` row and §5.1 were already complete**, including `state`/`source`/`path`
    and the "render `state`, not `present`" rule — no change needed. `health_payload`,
    `jobs_payload`, `job_payload` and `sessions_payload` diffed clean, key for key, including
    the two conditional session keys and `job_counts`' six counters.

### What I could not reconcile

1. **Five worked examples in `EVENTS.md` predate the code they illustrate**, and I did not
   rewrite them because they are real captures of an earlier run: `runner-health`'s
   `agent_auth` shows four keys where the code now emits seven, `runner-online` omits `port`,
   `job-unassigned` omits `requester`/`repo`/`ref`, `session-started` omits
   `needs`/`spec_sha256`/`stream`, and `session-attached`/`session-detached` show
   `"stream": "sse"` where `api.py` sends `"chunked"` and adds `offset`. The field tables above
   them are now correct and each carries a one-line note saying what a current runner emits; the
   `runner-health` note carries a fresh sandbox capture of the seven-key object. A full
   re-capture is the right fix and it belongs to whoever owns that file's captures, not to this
   audit.
2. **`peer-admitted`'s `admitted_by`** was documented and is not emitted. I removed it from
   the field table, but the worked example still shows it. Either the field should be added to
   `transport.admit` — it is arguably the most interesting thing about a human act — or the
   example needs re-capturing. A decision, not a doc fix.
3. **`MCP.md` §8's "What to do instead, today"** offered `POST /api/jobs` and
   `POST /api/jobs/<id>/cancel` on the conductor as a present-tense alternative, while
   `API.md` §11 states plainly that neither route exists and there is no conductor-side HTTP
   server at all. I corrected the clause to name the CLI only; the underlying contract text
   (§10.2) still specifies routes nobody has built.
4. **`MCP.md`'s opening paragraph** still says `claude`'s auth on runner-a "expired
   2026-08-09" without the correction every other file carries — the timestamp was real but
   the conclusion was wrong; that machine was working, with an emptied credentials record
   (PROPOSALS §2.1, and `creds._has_token_material`). Left alone: it is prose in another
   builder's lane, and it is flagged here so it is not lost.
5. **`CONTRACT.md` §6 fixes a four-key `agent_auth`** and §16.13 then ruled the three extra
   keys into existence. `API.md` §12.2 already records that divergence; `EVENTS.md` §7 now
   documents seven keys against a contract that lists four. The code is what a consumer
   receives, but the contract is stale and only the conductor can amend it.
6. ~~**Every GET on a runner creates an empty directory under `$GB_STATE`**~~ (§10).
   **CLOSED.** The reader/writer split named here as "the real fix" was made under CONTRACT
   §16.27: the path helpers compute, `ensure_*` variants create, and the creation moved to the
   write sites. `tests/test_inert_reads.py` pins it against the payload builders, the live GET
   routes over a socket, the CLI reads as subprocesses, and `preflight.run()`.
7. **A `requires:` probe's text and a `repo` URL both ride the append-only bus verbatim**
   (§2.1, §8.1) while `needs:` values are protected by an explicit no-echo rule. That is a
   disclosure asymmetry nobody has ruled on. Reported, not fixed — closing it means either
   validating `repo` for embedded credentials or refusing to publish a failing probe's text,
   and both are decisions with costs.

---

## 14. See also

- `docs/API.md` — the HTTP surface, with the socket-level captures of every status here
- `docs/EVENTS.md` — the bus vocabulary, and the full payload of every event named here
- `docs/MCP.md` — the tool surface and its two error channels
- `docs/CONTRACT.md` — §5.1 the bind guard, §6 credentials, §10.1 the GET-only rule,
  §13 preflight, §16.3/§16.9 the offset header and fail-closed mirroring, §16.13 the three
  auth states, §16.14 the one pure auth rule, §16.20 the log-route ruling
- `docs/CONCEPTS.md` — the mental model, and where the k8s analogy breaks
- `docs/INSTALL.md` — the install path each §9 refusal interrupts
- `notes/OPEN-QUESTIONS.md` — #4 and #5, which gate the two absent MCP write tools
