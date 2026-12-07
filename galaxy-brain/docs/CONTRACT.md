# Build contract — Galaxy Brain, phase 1

> **RULED 2026-08-17 — conductor-ruled per the operator's stated preferences**, under his explicit
> delegation (*"I can't reasonably review all of what you've generated… need high level
> questions/concerns brought to me"*). **Option (c) is accepted**: de-vendor the bind guard, specify the network as the R1–R4 contract, and layer mTLS before any deployment beyond the operator's own tailnet. A recorded, reversible default: say the word and it
> is reversed. See `ROADMAP.md`.

**Authoritative for every builder.** Written by the conductor 2026-08-17 after the operator's go
("Yes dispatch opus teams to build the fabric"). Nobody invents an interface that appears
here. If a signature here is wrong, say so and stop — do not silently improve it, because
another agent is coding against it right now.

Design sources: `docs/PLAN-OF-RECORD.md` (the plan of record — this was `README.md`
until the docs lap made the README a landing page; content unchanged), `notes/PLAN.md` v4 (D-numbers), `notes/PROPOSALS-OQ1-3.md`
(concrete mechanics + measured ground truth). Read those three before writing code.

---

## 0. Hard rules

1. **Python 3.8 compatible, standard library only.** No pip dependencies, ever. The oldest
   runner measured runs 3.8.10, and a development machine's newer Python does *not* prove 3.8. Banned
   because they are 3.9+: `list[str]`/`dict[str,int]` at runtime, `X | Y` type unions,
   `dict1 | dict2`, `str.removeprefix`/`removesuffix`, `zoneinfo`, `graphlib`, `math.lcm`.
   Put `from __future__ import annotations` at the top of every module so annotations stay
   lazy. `tests/test_py38_compat.py` greps for these; it is not optional.
2. **Never write to real state during tests.** Every test sets **`GB_STATE` AND `FABRIC_STATE`**
   (and `GB_BUS` **and** `FABRIC_BUS` where relevant) to a `tempfile.mkdtemp()`. A test that
   appends to `~/.cockpit/events.jsonl` or `~/.fabric/` has corrupted the operator's live cockpit.
   There is no second warning on this one.

   **Both spellings, and this clause is why.** Until 2026-08-25 it named only `FABRIC_*`.
   `GB_*` wins wherever both are read, so a developer with the current names exported ran the
   suite against their real state — and twenty-one test files did exactly what this rule said
   and had the hole anyway. They were not sloppy; they were **compliant with a rule that named
   the losing spelling**. Measured before the fix: `tests.test_placement` with `GB_STATE`/
   `GB_BUS` exported wrote `events.jsonl` and its lock into the directory they named. Pinned
   now by a guard in `tests/test_doc_links.py`, and the same applies to any **child process** a
   test spawns — one configured with `FABRIC_*` inherits the parent's `GB_*` and reads the
   parent's state, which is the same trap across a fork.
3. **Do not touch any other repository.** Every other repo in the fleet — `brainstem`, the
   interface repo, the `cc-cockpit` signpost — is read-only reference. Do not edit, do not
   `git -C` into it, do not install into it. The cockpit's UI half is explicitly *not* ours
   to build. (`cc-cockpit` was split three ways on 2026-08-18 and its own README is now a
   signpost; the orchestration half was extracted as `sett` and has since been renamed
   **`brainstem`** — `notes/PLAN-RENAME-GALAXY-BRAIN.md` §3 is the record. The rule was always "no
   other repo", so the renames change the names, not the rule.)

   *Since (2026-09-27):* galaxy-brain, brainstem and minds-eye are one repository, three
   layers. The rule now reads **stay in your layer**: a cross-layer import or command
   invocation must be in `tools/boundaries.json`, quoting the boundary map `docs/BOUNDARIES.md`,
   and `tools/boundaries.py` fails the build otherwise (the repository's root `AGENTS.md`).
4. **Do not connect to a fleet machine.** Build and test offline on this machine. Deployment is a
   later, human-gated step.
5. **Never put a secret value on the bus, in a log, in an artifact, or in an error string.**
   `needs:` carries *names*. The bus is replayed forever in front of anyone.
6. **No public exposure — enforced in code, not documented as a wish.** See §5.1.
7. **No keystroke entry off-box.** See §7.
8. Match the house style of `brainstem/bin/stemd`: dense docstrings that say *why*, defensive
   readers, no cleverness. Comments explain decisions, not syntax. (This pointed at
   `cc-cockpit/conductor/bin/cockpitd` until the 2026-08-18 split, and briefly at
   `sett/bin/cockpitd` after it. Both were wrong in the same way and it is worth naming, since
   this rule keeps rotting: the `cc-cockpit` path still exists but is a **frozen copy**, and
   `bin/cockpitd` in the live repo is a back-compat **symlink to `stemd`**. A pointer that
   resolves is not the same as a pointer that tracks. Name the real file in the live repo.)

---

## 1. Layout — who owns which file

One owner per file. Do not create files outside your list; if you need something from
another module, import it and trust this contract.

```
galaxybrain/__init__.py      DONE   state_home(), dir helpers — written by the conductor
galaxybrain/ids.py           DONE   job ids, hashes, spec_sha256 — "
galaxybrain/bus.py           DONE   append, read_from, cursors, bus path — "
galaxybrain/events.py        DONE   constructors + STATES + validate — "
galaxybrain/spec.py          W1-B   JobSpec parse/validate/serialize
galaxybrain/labels.py        W1-B   inventory, selector match, requires probes
galaxybrain/placement.py     W1-B   choose+validate assignee, unassigned
galaxybrain/proc.py          W1-C   pid_start (linux+darwin), spawn-to-file, alive()
galaxybrain/claim.py         W1-C   O_EXCL claim, done record, reconciliation
galaxybrain/worktree.py      W1-C   git worktree create/verify/teardown
galaxybrain/transport.py     W1-D   peers, admitted-peers, token, fetch-by-cursor, bind guard
galaxybrain/creds.py         W1-E   runner.env, needs-only env, agent-auth expiry
galaxybrain/jobbodies.py     2026-11-27  job-body store, assignee check, prune (§4.1a)
docs/CONCEPTS.md             W1-F
docs/EVENTS.md               W1-F
tests/test_py38_compat.py    W1-F
```

Wave 2 (not yet dispatched, listed so wave 1 designs for it): `runner.py`, `api.py`,
`federation.py`, `sessions.py`, `dispatch.py`, `bin/gbd`, `bin/gb`, `bin/gb-mcp`,
`install/`, `docs/API.md`, `docs/INSTALL.md`, `docs/ATTACH.md`, `docs/MCP.md`.

Tests live in `tests/test_<module>.py`, one file per module you own. Plain `unittest`, run by
`python3 -m unittest discover -s tests -t .` from the repo root.

---

## 2. State directories

Resolution order, implemented once in `galaxybrain/__init__.py` and imported everywhere:

```python
def state_home():   # $GB_STATE, else $FABRIC_STATE, else ~/.fabric
def bus_path():     # in bus.py: $GB_BUS, else $FABRIC_BUS
                    #   else $CC_COCKPIT_STATE/events.jsonl if that dir exists
                    #   else ~/.cockpit/events.jsonl if that dir exists
                    #   else state_home()/events.jsonl
```

Why the cockpit's bus wins when present: README says the job queue rides **the existing
bus**, and the cockpit then renders job events with zero new plumbing. A runner machine has
no `~/.cockpit`, so it falls through to its own file — which is exactly what read federation
(D-12) expects.

Layout under `state_home()`:

```
peer/                 this machine's identity: key (0600), pub, fingerprint
admitted-peers        one "<fingerprint> <name>" per line — operator-edited (C-6)
peer-tokens           0600, one inbound per-node credential HASH per peer (auto-join R1, §16.1)
peer-tokens.revoked   0600, tombstones: revoked or replaced hashes, refused as reuse
peer-creds/<fp>       0600, the secret THIS machine presents to that peer (born here)
legacy-token-ok       present = the shared `token` is still honoured (migration switch)
loopback-trusted      present = loopback is the conductor on every route (opt-in, ABSENT by default; §10.1)
token.retired         0600, sha256 of the shared token, written at switch-off: still refused BY NAME
legacy-switch.init    0600, one-shot marker: the switch was auto-created at most once, on upgrade
legacy-switch.lock    held across every read-check-write of the legacy switch (H1)
auth-stats.json       per-peer last per-node success and legacy hits, for the switch-off
runners               inventory: "<fingerprint> <name> <k=v,k=v>" — operator-verified (D-20)
runner.env            0600, KEY=value, third-party tokens (C-5)
trusted-networks      the operator's LAN CIDRs, one per line: what gbd may bind and peers may be (§16.1)
conductor.json        0600, a runner's record of its conductor (`gb conductor set`)
token                 0600, the legacy shared token (honoured only under legacy-token-ok)
events.jsonl.generation  the bus file's identity, minted with it (§16.3a), beside the bus
job-bodies/           0700, large command argvs that ride off the bus (§4.1a)
jobs/<job_id>.claim   O_EXCL claim record
jobs/<job_id>.child   O_EXCL sidecar: the spawned child's pid and pid_start
jobs/<job_id>.spec    the bound spec the runner ran, 0600
jobs/<job_id>.done    terminal record, written before the result event
jobs/<job_id>.log     the child's stdout+stderr (see §4.3)
jobs/<job_id>/        the worktree
federation/<peer>.cursor
peers/<peer>.cursor   the runner's cursor into the conductor's bus
```

---

## 3. The bus and the event schema — `bus.py`, `events.py` (W1-A)

### 3.1 Line format

One JSON object per line, UTF-8, appended with a single `O_APPEND` write. **Base keys are
exactly the cockpit's**, so no existing reader can tell a fabric event from a hook's except
by `source`:

```
ts int epoch seconds | session | window | state | msg | cwd | ntype | source | mid | last_msg
```

All base keys always present; unused ones are `""` (`ts` is an int). Fabric adds at most one
payload key per line — `job`, `sess`, `fab` or `env` — plus `origin`/`origin_offset` when mirrored.

### 3.2 `session` naming

```
job/<job_id>                  a job
fsession/<runner>/<name>      an attachable fabric session
runner/<name>                 the runner itself
envelope/<runner>/<name>      an admission-envelope decision about that session
```

Never a bare tmux name: the cockpit derives fleet rows from `C.survey()` over tmux, not from
the bus, and this keeps it that way. Verified against `cockpitd` before writing this.

### 3.3 States

```python
JOB_STATES = ("job-queued", "job-unassigned", "job-refused", "job-claimed",
              "job-running", "job-done", "job-failed",
              "job-cancel-requested", "job-cancelled")
SESSION_STATES = ("session-requested", "session-unassigned", "session-refused",
                  "session-started", "session-ended",
                  "session-attached", "session-detached")
FABRIC_STATES = ("runner-online", "runner-offline", "runner-health", "peer-admitted",
                 "federation-reset", "runner-address-changed",
                 "peer-revoked", "peer-token-created", "peer-token-accepted",
                 "legacy-auth", "legacy-auth-refused", "legacy-switch", "auth-refused",
                 "address-report-refused", "legacy-switch-failed",
                 "loopback-trusted", "loopback-trust-ignored")
ENVELOPE_STATES = ("envelope-admitted", "envelope-refused")
```

Thirty-five states in total (`events.ALL_STATES`, re-checked 2026-12-01). `galaxybrain/events.py`
is authoritative — this block once listed five fabric states and twenty-one in all, and was
stale for a while; `docs/EVENTS.md` §4–§7a documents every state.

### 3.4 Signatures

```python
# bus.py
def bus_path() -> str
def append(ev: dict) -> bool          # False on OSError; a full disk skips, never crashes
def read_from(offset: int) -> tuple    # (text, new_offset); half-written trailing line left
                                       # for next call; offset > size resets to 0
def size() -> int
def read_cursor(path: str) -> tuple    # (offset, extra_dict) — CORRECTED from `-> int`;
                                       # federation needs the origin's size in the SAME
                                       # atomic record as the offset
def write_cursor(path: str, offset: int, extra: dict = None) -> None
                                       # temp+rename. `extra` is merged into a JSON record;
                                       # federation stores origin_size/last_mirrored_offset
def parse(line: str)                   # dict or None. Bad lines are never a crash.

# events.py
def base(session: str, state: str, msg: str = "", source: str = "",
         cwd: str = "", **kw) -> dict
def job_event(state: str, job_id: str, payload: dict, msg: str,
              source: str, cwd: str = "") -> dict
def session_event(state: str, runner: str, name: str, payload: dict,
                  msg: str, source: str) -> dict
def fabric_event(state: str, runner: str, payload: dict, msg: str,
                 source: str) -> dict
def validate(ev: dict) -> list         # [] if well-formed, else human-readable problems
```

`read_cursor`/`write_cursor` take an explicit path because there are three unrelated cursor
files and **the fabric never touches `~/.cockpit/events.cursor`** — that is the conductor's
own file and `cockpitd` deliberately never writes it either.

---

## 4. Jobs

### 4.1 The spec — `spec.py` (W1-B)

```python
SPEC_VERSION = 1
class JobSpec:  # plain object, from_dict/to_dict, no dataclass (3.8 has it, but keep it dumb)
    job_id: str; requester: str; assignee: dict   # {"name","fingerprint"}
    repo: str; ref: str                            # ref MUST be 40-hex
    prompt: str; prompt_file: str; command: list   # exactly one non-empty (command = argv job)
    agent: str                                     # "" -> claude; which agent runs a prompt job
    selectors: dict; requires: list; needs: list
    artifact: str; timeout_s: int; restart: str    # restart == "never" in phase 1
def parse(obj: dict) -> JobSpec        # raises SpecError with every problem, not the first
def validate(spec) -> list
class SpecError(Exception)
```

**`ref` must be a full 40-hex commit sha, not a branch** — otherwise D-18's "checked-out
commit == spec ref" is a tautology that passes while proving nothing. `needs` entries must
match `^[A-Z][A-Z0-9_]*$` (names only, never values). `artifact` must be a relative path
with no `..` and no leading `/`. `timeout_s` in 1..86400.

**Authorization — AMENDED by the narrow OQ4 answer. `spec.parse` is a FORMAT gate, not the
authorization gate.** This clause said `requester` must be `"conductor"` and anything else is
refused at parse. That stopped being true when the admission envelope landed, and the clause
outlived it — recorded here rather than quietly rewritten, because a contract that describes a
wall the code no longer has is worse than one that admits the wall moved.

What is true now (`spec.is_valid_requester`, `galaxybrain/envelope.py`):

* `requester` is `"conductor"` **or** a session subject matching
  `^fsession/<runner>/<name>$`. Anything else is still refused at parse.
* That check is **format only**. Whether a session subject may post — and bounded to which
  operator-authored operations and what budget — is the envelope's job, enforced at post time
  in `gb submit` (`submit.submit` → `envelope.resolve`/`check`/`expand`). Two gates, on
  purpose: a malformed requester and an unauthorised one fail in different places for
  different reasons.
* A session never supplies a repo, ref, command, credential, probe or target. It NAMES an
  operation the operator wrote. The operator writes the menu; the session picks off it.
* **On a single-UID deployment the envelope is a cooperative bound plus an audit trail, not a
  security boundary** — see §4.1a and the trust-model note at the top of `envelope.py`. The
  wall being wider does not widen what a same-UID process could already do; it makes an honest
  session's posts expressible and attributable.

### 4.1a `command_ref` — a large argv rides OFF the bus (ADDED 2026-11-27, protocol addition)

DESIGN-job-queued-argv-cap-2026-11-27, with the security review's conditions (R1–R4, N1–N5) and
the correctness review's conditions (C1–C6). **A federation protocol addition: a new bus-only spec
form, a new route (§10.1) and a new `runner-health` field. It lands unversioned, in
`[Unreleased]` (no tag exists yet); `SPEC_VERSION` stays 1 because no existing line changes
meaning.**

* **Canonical encoding (C1).** `B = json.dumps(command, ensure_ascii=True,
  separators=(",", ":")).encode()` — `spec.command_body`. B is ASCII. The body file holds
  exactly B; `bytes = len(B)`, `sha256 = sha256(B)`, `head = B[:512]`. The threshold is
  measured on `len(B)`.
* **When.** A COMMAND spec whose B is **over 4096 bytes**, bound for an assignee whose LAST
  `runner-health` line carries `job_bodies: 1` (decided per job, for the one bound assignee —
  only that fingerprint can claim it). An absent field means no support: that runner keeps
  getting the full argv.
* **The bus line.** `job-queued`'s payload has `command` replaced by `command_ref`:
  `{"sha256": <64 lowercase hex>, "bytes": <1..1048576>, "head": <≤512 bytes>}`. Exactly one of
  `prompt` / `prompt_file` / `command` / `command_ref`. **BUS-ONLY:** `spec.parse` and
  `spec.validate` refuse `command_ref` as an unknown key; only `spec.split_queued`, which reads
  a job-queued payload, admits it. `gb post` and every client still submit a plain `command`.
  `command_ref` is not in `SPEC_KEYS` and never in `to_dict()`.
* **`head` stays on the bus forever (N3)**, as every argv before it did. The elision is about
  SIZE, not confidentiality: argv was never a place for a secret, and the §0 rule that secrets
  travel as `needs:` names stands unchanged.
* **The store (R4).** `<GB_STATE>/job-bodies/<sha256>.json`, written by dispatch BEFORE the line,
  with a `<sha256>.<job_id>.ref` beside it (job id, assignee fingerprint, the bus offset the
  line starts at). Directory 0700, refused if a symlink, foreign-owned or group/other
  accessible; files O_CREAT|O_EXCL|O_NOFOLLOW at 0600, fsynced, renamed, directory fsynced; an
  existing `<sha>.json` is verified by content, never trusted by name. A failed body or ref
  write appends nothing (`not-recorded`).
* **The one cap (R2).** 1 MiB (`spec.JOB_BODY_MAX_BYTES`). `dispatch` refuses a COMMAND whose B
  is over it at the door (`DispatchRefused`, nothing appended, nothing written, whatever the
  target's version). Readers stop at cap+1 bytes.
* **The runner (C3, C6, R3).** In `handle_queued`, AFTER the assignee match and the replay
  check, BEFORE the needs/requires refusals, the claim and the spec hash: read
  `<GB_STATE>/job-bodies/<sha>.json`; if absent and this machine has a `conductor.json`, fetch
  `GET /api/job-bodies/<sha>`. Verify the byte count and the sha over the bytes AS READ (before
  parsing), the head as a prefix, and the argv shape, on the local read and the fetch alike;
  then rebuild the FULL spec and continue exactly as before.
* **Hash equality (C4).** The claim's `spec_sha256`, `job-claimed.spec_sha256`,
  `jobs/<id>.spec`, `/api/jobs/<id>` and dispatch's result `spec_sha256` are all the hash of
  the FULL spec. Every consumer, named: `dispatch.place` (result), `runner.handle_queued`
  (claim record), `runner.start` (`job-claimed`, spec sidecar), `api.job_summary`/`job_payload`
  (read those records), `bin/gb` (prints them), and `submit.submit`'s `auth_sha256`, which is
  computed from the operator's operation before dispatch and never from the bus. Nothing
  hashes or compares the bus form; `envelope.usage_for` reads only `job_id` and `requester`.
* **Refusals.** Terminal `job-refused`, never a retry, never a partial argv, with
  `command_ref: {sha256, bytes}` (no head, no body bytes — N1) and one `reason`:
  `body-missing`, `body-fetch-failed` (any transport failure, including `Unreachable` — the
  runner has just read the line, and a job it cannot assemble is not one it can start),
  `body-sha-mismatch`, `body-bytes-mismatch`, `body-head-mismatch`, `body-not-argv`,
  `body-over-cap`. A malformed ref is `invalid spec`. A runner older than this change refuses
  the line as `invalid spec` with `unknown key: command_ref` — the version mismatch reads as
  one, and fails safe (N5).
* **Retention (C2, N4).** A body is pruned only when EVERY job that referenced it (one ref per
  job) has a terminal event at least 7 days old, or — for a body no job-queued line names (the
  crash orphan) — once it is 7 days old. Never under a live job. The conductor's runner daemon
  prunes hourly, with the same store checks.

### 4.2 Placement — `labels.py`, `placement.py` (W1-B)

```python
# labels.py
def read_inventory(path: str = None) -> dict     # fingerprint -> {"name","labels":{}}
def parse_labels(text: str) -> dict
def matches(selectors: dict, labels: dict, name: str = None) -> bool
        # ALL selectors must match; `name` lets `node=<name>` match the admitted name
def run_probes(requires: list, timeout_s: int = 10) -> tuple
        # (ok: bool, failed: str or None) — each probe run via /bin/sh -c, must exit 0

# placement.py
def choose(spec_selectors: dict, inventory: dict) -> list   # eligible [(fp, entry)]
def validate_assignee(spec, inventory) -> list              # problems; assignee must
                                                            # itself satisfy every selector
def unassigned_event(spec, reason: str) -> dict
```

No eligible runner is **recorded `job-unassigned` on the bus, never silently dropped and
never executed** (D-20). `requires` probes run **on the runner, before the claim** — a
failing probe is `job-refused` naming the probe that failed, not a crash eight minutes in
(PROPOSALS §2.4).

### 4.3 At-most-one attempt — `proc.py`, `claim.py` (W1-C)

```python
# proc.py
def pid_start(pid: int) -> str    # linux: field 22 of /proc/<pid>/stat
                                  # darwin: `ps -o lstart= -p <pid>`
                                  # "" if the pid is gone. Platform dispatch must be
                                  # injectable so both branches are unit-testable here.
def alive(pid: int, want_start: str) -> bool      # pid AND start-time must match
def spawn_to_file(argv: list, cwd: str, env: dict, log_path: str) -> tuple
                                  # (pid, pid_start). stdout+stderr -> log_path, 0600,
                                  # opened O_APPEND. start_new_session=True.

# claim.py
def claim(job_id: str, record: dict) -> bool   # O_CREAT|O_EXCL|O_WRONLY; False if it exists
def read_claim(job_id: str) -> dict
def write_done(job_id: str, record: dict) -> None   # BEFORE the result event
def reconcile() -> list      # for each .claim with no .done: adopt or fail. Returns
                             # [{"job_id","outcome":"adopted"|"failed","evidence":...}]
```

`pid_start` is what makes a claim reuse-proof; a bare pid is not. Claim record:
`job_id, pid, pid_start, started_at, worktree, assignee, spec_sha256`.

**The child's output must go to a file from the first instant** (`spawn_to_file`, never a
pipe the daemon holds). After a daemon restart the surviving child is reparented to init and
is no longer waitable, so "adopt the still-running child" is only implementable if its
output was never in our pipe. This is the one place PLAN D-10 asserts an outcome without
requiring the thing that makes it possible — it is required here.

Reconciliation: alive+matching → **adopt** (poll, read its own log, emit exactly one result);
dead → `job-failed` citing the recorded pid and pid_start as evidence. Cursor replay or a
second daemon finds the claim and starts nothing.

### 4.4 Worktrees — `worktree.py` (W1-C)

```python
def create(repo: str, ref: str, path: str) -> str   # returns the checked-out sha
def verify(path: str, want_sha: str) -> bool
def teardown(repo: str, path: str) -> None         # worktree remove --force, then rmtree
```

Standing fabric law (D-14): **jobs work in worktrees; only the interactive session merges.**
The runner creates the worktree itself; a spec cannot opt out. The path contains the
`job_id` so an outside `ps` can bind a process to a job (D-18).

---

## 5. Transport — `transport.py` (W1-D)

The operator first accepted the tailnet recommendation (PROPOSALS §1.1 option A); §16.1
(2026-08-17) superseded it with LAN-primary transport. D-19's *interface* stands; the trusted
LAN the operator declares is its implementation.

### 5.1 The bind guard — this is the "no public exposure" invariant in code

```python
def read_trusted_networks(path=None) -> list   # the CIDRs in state_home()/trusted-networks
def is_allowed_bind(addr: str) -> bool    # loopback, or inside a declared trusted network
def resolve_bind(explicit: str = None) -> str
class BindRefused(Exception)
```

`resolve_bind` returns loopback by default, or an explicit address the guard allows. It
**raises `BindRefused` for `0.0.0.0`, `::`, and any globally-routable address** — no flag
overrides it, and `trusted-networks` cannot widen it to one. A runner may have a public
address; a daemon that bound it would put a job-execution surface on the open internet.
(This block named two Tailscale constants, `TAILNET_V4`/`TAILNET_V6`, until 2026-12-01; the
code has had neither since §16.1.) Use `ipaddress` from the stdlib; do not
hand-roll CIDR math.

### 5.2 Identity, admission, fetch

```python
def ensure_identity() -> dict            # state_home()/peer/: key 0600, pub, fingerprint.
                                         # The private key never leaves the machine.
def fingerprint(pub_bytes: bytes) -> str # "SHA256:<base64>", ssh-style
def read_admitted(path=None) -> dict     # fingerprint -> name; operator-edited, human-readable
def is_admitted(fp: str) -> bool
def admit(fp: str, name: str) -> None    # CLI-only helper; emits peer-admitted. The operator's act
def remove(fp: str) -> None              # deleting the line refuses the next connection

def fetch_since(peer: dict, offset: int, timeout_s: int = 30) -> tuple
        # (text, new_offset) — authenticated read-only fetch of a peer's bus by byte offset.
        # HTTP GET <peer>/api/bus?from=<offset>, Authorization: Bearer <token>.
class Unauthorized(Exception)
class Unreachable(Exception)
```

`fetch_since` mirrors `bus.read_from`'s semantics exactly — byte offsets, no second notion
of position. `/api/bus` is a plain authenticated GET rather than SSE because a mirror polls
and must handle long absences; the SSE route stays for live UI (wave 2).

**Token:** `state_home()/token`, 0600, 32 random bytes hex. Compared constant-time
(`hmac.compare_digest`). Over the tailnet this is defence in depth, and PROPOSALS §3.1 says
plainly what it is not: a symmetric secret, not mutual authentication.

**Per-node credentials (auto-join R1, 2026-10-29) replace it.** The bearer a peer presents is
its own secret for this machine (`peer-creds/<fp>` on its side); this machine stores only
`sha256:` of it in `peer-tokens`, and authorizes a request only when that hash matches AND the
line's fingerprint is in `admitted-peers` — both read per request, so `gb revoke` bites on the
next one. Each credential carries a role (`conductor`: every route; `runner`: `/api/health`,
`/api/bus` and `/api/job-bodies/<digest>`, `api.RUNNER_PATHS`). A caller on the same machine presents one too: loopback confers no identity
(§10.1), apart from the anonymous `/api/health` probe and the off-by-default `loopback-trusted`
opt-in. The shared `token` above is honoured only while `legacy-token-ok` exists, only on
the nine routes on the legacy list (the eight that predate per-node credentials, and `/api/sessions/<name>/screen`; `api.LEGACY_PATHS`), and is deleted everywhere when the migration finishes. The residual is
unchanged in kind: a per-node bearer still crosses the LAN in cleartext, but one sniff now
yields one directional, revocable credential instead of the fleet's.

**`Unreachable` is never a job failure.** The laptop sleeps and roams by design; the first
proof requires the lid closed mid-run. A runner that cannot reach the conductor keeps
working and queues its results locally.

---

## 6. Credentials — `creds.py` (W1-E)

```python
def read_runner_env(path=None) -> dict         # KEY=value, no shell eval. Refuse if the
                                               # file's mode is not 0600.
def env_for(needs: list, base_env: dict = None) -> dict
        # ONLY the names in `needs`. Missing name -> MissingCredential(name).
class MissingCredential(Exception)
def agent_auth_expiry(path=None, now=None, keychain=None) -> dict
        # TIMESTAMPS AND STATE ONLY -- never a token, not even truncated, not even a length.
        # SEVEN keys, widened by §16.13 (this block said four, and was stale):
        #   present, expires_at, refresh_expires_at, subscription,
        #   state   -- verified-ok | verified-expired | unverifiable | absent | malformed
        #   source  -- credentials-file | macos-keychain | none
        #   path    -- which file was consulted (the judge is pure and must name a file on a
        #              machine it cannot read)
def agent_auth_ok_for(timeout_s: int, now: int = None) -> tuple   # (ok, reason)
def auth_ok_from_health(info: dict, timeout_s: int, now: int = None) -> tuple
        # THE single rule (§16.14), and PURE: no filesystem, no subprocess. Takes a health
        # payload or its agent_auth section. Every other call site delegates here.
PLACEMENT_PERMITTED_STATES = ("verified-ok", "unverifiable")
```

**A consumer must render `state`, never `present` alone.** On darwin `present` is False for a
fully logged-in machine — the OAuth record lives in the Keychain — so a UI keyed on `present`
reports the operator's own working conductor as unauthenticated. `malformed` is deliberately not folded
into `unverifiable`: the latter *permits* placement, so folding would silently convert a refusal
into a pass.

`agent_auth_expiry` is the highest-value thing in this module, and the reason it exists is worth
stating accurately, because the first version of this paragraph got it wrong. It said
host-a's refresh token "expired 2026-08-09, and nothing in the plan knew" — treating that as
a dead machine. The timestamp was real; the conclusion was not. The operator reported login working and
a re-probe found two live `claude` processes there, with the credentials file rewritten to hold
**both tokens empty** while the CLI kept running.

So the justification is the opposite of the original one, and stronger: **the credentials file is
not an oracle for whether a machine can run `claude`.** It lies in two measured ways — absent
(darwin/Keychain) and present-but-emptied (host-a) — and both must read `unverifiable`, which
permits. Only real token material beside a past expiry is `verified-expired`
(`creds._has_token_material`). The runner reports these timestamps on `/api/health`; the
conductor **refuses to place a job on a runner whose auth verifiably expires inside the job's
`timeout_s`** — turning a 3am auth failure into a placement refusal that names its reason, while
never refusing a machine that merely cannot prove itself.

A `needs:` name the runner does not hold is `job-refused` **before a worktree exists**, so a
missing credential costs nothing. The job's log file is the one surface where a value could
linger (§4.3 requires it to persist); it is 0600. **It is NOT pruned** (corrected 2026-09-27): nothing in `galaxybrain/` deletes a job
log and there is no delete API (`API.md`), so a log persists until someone deletes it by
hand. This said "with a fixed retention" / "retention-pruned"; no code ever did. The
host-b key exposure of 2026-09-16 is the case where that difference matters.

---

## 7. Attach/detach — the constraint and the resolution (design, built in wave 2)

The operator's new requirement: the cockpit must attach to and detach from sessions running in the
fabric. The standing constraint: **no runner exposes keystroke entry off-box.** Both hold, by
splitting attach in two:

- **Cockpit attach = read-only.** A detachable stream of a fabric session's output
  (tmux `pipe-pane` into a ring buffer, served as SSE/chunked). Attach and detach are
  observer lifecycle only; `session-attached`/`session-detached` are bus events. No route
  accepts input. This is what the cockpit's visualization consumes.
- **Human attach = the operator's own credentialed hands**, `ssh -t <runner> tmux attach`. Not an
  exposed API route, not the fabric typing into anything — the same distinction the cockpit
  already draws between reading a pane and `/api/type`.

Writing into a fabric session over the network stays **unbuilt and undesigned** until the operator
asks for it, and it would need its own gate (D-17's shape). Wave 2 builds only the read-only
half. Do not add an input parameter "for later".

*Since (noted 2026-11-30):* still true of this layer: no runner route accepts input, and the later
`GET /api/sessions/<name>/screen` is read-only. Brainstem's remote typing was then designed and built
on its own side, through each machine's stemd and its own gate, off by default
(`brainstem/docs/REMOTE-SEND.md` in the repository).

---

## 8. What phase 1 does not build

Named so nobody helpfully adds them: sessions-as-requesters (OQ4 unanswered — §4.1 is a
wall); containerized orchard (OQ6/7); the Windows runner beyond a jobs-only shape (OQ9);
live migration of anything (ephemerality means restartable from spec); a mesh of
agent-to-agent channels (rejected until a problem demands it); write federation; any UI.

*Since (noted 2026-11-30):* two of these moved. Sessions-as-requesters landed as the narrow OQ4
amendment (§4.1: `fsession/<runner>/<name>`, bounded by the admission envelope at `gb submit`), and
Windows runs sessions through psmux (§17). The list is otherwise phase 1's, kept as written.

## 10. Wave 2 — the HTTP surface (`api.py`, `runner.py`)

The operator's requirement 2: the cockpit gets visualization **and control** of the fabric. The APIs
and events live here; the UI half belongs to the cockpit stack, in its own repo, and is not
ours to build. (Which repo that is has changed once already — the 2026-08-18 three-way split
— so the binding half of this sentence is "not ours", not the name. *Since 2026-09-27* the
cockpit is brainstem's, in this repository under `brainstem/`: still not this layer's.)

### 10.1 The runner is GET-only — the invariant, restated as a test

A runner's entire inbound surface is **read-only**. Jobs arrive because the runner *pulls*
the conductor's bus; nothing is ever pushed to it. So:

> Every route on a runner is `GET`. Any other method on any route returns **405**. There is
> no `POST`, `PUT`, `PATCH`, or `DELETE` anywhere in a runner's routing table.

D-18's route-enumeration acceptance case is then mechanical: enumerate the table, assert the
method set is `{GET}`, and probe every route with every other method against the *live*
process. This is the strongest form of D-10's "no inbound route can cause execution or
mutation", and it is why cancellation flows by pull (see `events.CANCEL_STATES`).

```
GET /api/health                      identity, labels, version, bind addr, uptime,
                                     agent_auth timestamps (§6), job counts. Must answer
                                     even when the bus is unreadable — it is what a
                                     preflight and a stalled-runner check both call.
GET /api/bus?from=<offset>           read-only bus fetch by byte offset; server side of
                                     transport.fetch_since. text/plain JSONL + next offset.
GET /events?from=<offset>            SSE live tail for UI. `id:` is the byte offset, so a
                                     reconnect with Last-Event-ID resumes exactly — same
                                     rule cockpitd already uses.
GET /api/jobs                        list, newest first, from claim/done records
GET /api/jobs/<job_id>               one job: spec, claim record, result, log size
GET /api/jobs/<job_id>/log?from=<n>  the child's log by byte offset (§4.3 keeps it a file)
GET /api/sessions                    fabric sessions on this runner
GET /api/sessions/<name>/stream?from=<n>   read-only output stream (§11)
GET /api/job-bodies/<sha256>         CONDUCTOR ONLY (added 2026-11-27, §4.1a): one job body,
                                     served ONLY to the assignee of a live job whose
                                     job-queued line carries that sha; every other caller —
                                     another peer, the assignee of a finished or absent job,
                                     a non-conductor machine — gets the same 404. A sha that
                                     is not 64 lowercase hex is 404 before any file is
                                     touched. Per-node credentials only (a `runner` role may
                                     call it), never the legacy shared token. Cap 1 MiB.
GET /api/sessions/<name>/screen      SENSITIVE (added 2026-11-28, rubric H2): the session's
                                     rendered VISIBLE screen (capture-pane -p -e -N, never
                                     -S/-E), SGR colour only, JSON, at most 256 KiB. One
                                     request, one capture: not attach, no observer event, no
                                     input. Pane from gbd's own record. 1 s per caller per
                                     session, 10/s and 2 in flight per daemon, else 429 +
                                     retry_after; 404 / 409 no-pane / 503. Conductor role only
                                     (runner 403); the legacy shared token too,
                                     like /stream, until #4b retires it.
```

Auth: every route requires a bearer (§5: a per-node credential, or the shared token while
`legacy-token-ok` exists, on the nine routes on the legacy list (the eight that predate per-node credentials, and `/api/sessions/<name>/screen`; `api.LEGACY_PATHS`) only). **A loopback socket peer confers no
identity** (amended 2026-11-27, security review P1 / Q3; this section used to say "unless the peer is
loopback"). Behind any local proxy, tunnel or `ssh -L` — and under §16.1-SSH's own rendezvous
topology — remote traffic arrives from `127.0.0.1`, so a bare loopback caller is anonymous,
exactly like an unauthenticated LAN peer: `401` on every route, an unknown path included. One
exception: `GET /api/health` from a loopback socket peer needs no bearer (`api.ANONYMOUS_PATHS`),
so local liveness probes keep working; an unauthenticated LAN peer still gets `401` there.
The anonymous answer is `ok`, `version`, `methods` and `routes` only, with no fingerprint header.

The old rule survives only as an explicit per-node opt-in, **off by default**: while
`state_home()/loopback-trusted` exists (a regular file by `lstat`, owned by gbd's uid, not group
or world writable; read per request, so deleting it bites on the next one), a loopback socket peer is the conductor on every route, bearer or no bearer,
exactly as before. The peer address is always the socket peer, never a header (cockpitd's
rule, for cockpitd's reason). Bind address comes from `transport.resolve_bind`, so a runner
physically cannot serve a public interface.

### 10.2 The conductor side is where control lives, on loopback only

Posting and cancelling are **local acts on the conductor machine**, never network-exposed —
the same shape as D-17's loopback-only `/api/type`. The cockpit UI runs on that machine, so
loopback is sufficient for it, and nothing else can reach it.

```
POST /api/jobs                 body = a job spec (spec.parse validates). Appends job-queued
                               to the conductor's own bus. 400 with every problem listed.
POST /api/jobs/<id>/cancel     appends job-cancel-requested. Returns 202, not 200: the
                               runner acts on its next tail, and claiming otherwise would
                               be a verdict the bus is not allowed to carry.
```

`spec.parse` refuses any `requester` that is neither `"conductor"` nor a well-formed session
subject (§4.1), so this surface cannot grow a NEW requester shape by accident. It is no longer
true — as this line said until 2026-08-25 — that the parse gate alone keeps
sessions-as-requesters off it: since the narrow OQ4 answer, what keeps an unauthorised session
out is the **envelope** at post time, not the format check. A route that accepted a spec
without going through `gb submit` would bypass authorization while still passing parse, which
is the specific mistake this paragraph now exists to prevent rather than to invite.

## 11. Wave 2 — sessions, attach and detach (`sessions.py`)

The operator's requirement 1, resolved against the standing constraint by CONTRACT §7's split. Build
**only** the read-only half.

```python
def create(runner: str, name: str, spec: dict) -> dict    # tmux session, from a pulled spec
def list_sessions() -> list
def stream_path(name: str) -> str        # the ring-buffer file tmux pipe-pane writes
def read_stream(name: str, offset: int) -> tuple          # (text, new_offset) — byte offsets
def end(name: str, reason: str) -> dict
def attach_hint(runner: str, name: str) -> str
        # returns the literal `ssh -t <runner> tmux attach -t <name>` for a HUMAN to run.
        # Returns a string. Does not execute it. Does not accept input. See below.
```

- **Cockpit attach = opening `GET /api/sessions/<name>/stream`.** Detach = closing it. Both
  emit observer-lifecycle bus events (`session-attached`/`session-detached`). Attach is
  *resumable by offset*, so a cockpit that reconnects does not lose the buffer — which is
  what makes detach cheap and therefore honest.
- **Human interactive attach is `ssh -t <runner> tmux attach`** — the operator's own credentialed
  hands, over their own ssh, not an exposed route and not the fabric typing into anything. The
  CLI prints that command and never runs it (`gb attach`); the daemon never does.
- **No route accepts input. Do not add an input parameter "for later."** Writing into a fabric
  session over the network would be keystroke entry off-box, which the security boundary
  forbids; if the operator ever wants it, it gets its own gate and its own decision, not a parameter
  that was already there.
- tmux sessions survive detach — that is the whole reason sessions are tmux and not pipes.

## 12. Wave 2 — MCP (`bin/gb-mcp`)

The operator's requirement 5: expose the fabric over MCP so agents and tools can drive it. stdio
transport, JSON-RPC, stdlib only.

**Read tools ship. Write tools do not.**

```
fabric_health, fabric_preflight, fabric_list_runners, fabric_list_jobs,
fabric_get_job, fabric_job_log, fabric_list_sessions, fabric_session_output
```

`fabric_post_job` and `fabric_cancel_job` are **deliberately not registered in phase 1.** An
agent posting a job through MCP *is* a session posting a job, which is exactly what
OPEN-QUESTIONS #4 gates — "which sessions may post jobs, with what selectors, at what
spend?" Shipping the write tool would deliver sessions-as-requesters through the back door,
unauthorized and unmetered, while the plan still says it is gated. Register them only after
OQ4 has a real answer, and say so in `docs/MCP.md` rather than leaving a mystery.

## 13. Wave 2 — packaging (`install/`)

The operator's requirement 3: "something I can install on all the targets easily." One honest path
per target, and honest includes *refusing* rather than half-working.

```
install/install.sh        darwin + linux. Copies the package to
                          ~/.local/lib/galaxybrain, symlinks bin/ into ~/.local/bin,
                          installs launchd plist (darwin) or systemd --user unit (linux),
                          then runs `gb preflight` and prints its findings.
install/install.ps1       windows. Sessions run through psmux when it is installed (jobs-only
                          without it); experimental, feature by feature in the repository's
                          docs/WINDOWS.md. (This line said JOBS ONLY, no sessions, until psmux.)
install/fabricd.service   systemd --user
install/org.galaxybrain.fabricd.plist   launchd
```

`gb preflight` is the deliverable that makes the install honest. It checks and prints,
each as a separate PASS/FAIL/NOTE line naming the human action when it fails (sixteen checks,
seventeen on Windows; `galaxybrain/preflight.py`, re-checked 2026-12-01): `python` ≥ 3.8; `git`;
`transport` (loopback-only, or a LAN peer by its declared `trusted-networks`); `bind` (the
resolved address passing `transport.is_allowed_bind`); `claude` present; `agent-auth` (§6 —
reported as a state, not a guess; see §16.13); `admitted-peers`; `runners`; `conductor`;
`token` at 0600; `runner.env` at exactly 0600 when present; `loopback-trust`; `tmux` (sessions)
or its absence (jobs-only, labelled); `bus-capacity`; `bus-split`; `service-unit`; and
`firewall` on Windows. It exits 1 while any check FAILs.

Preflight is also the answer to "what is the only missing piece for the first proof": it
names them rather than a human guessing. (This section listed a `tailscale` check until
2026-12-01; that check went with §16.1's LAN-primary ruling.)

## 14. Documentation standard

The operator's requirement 4: "k8s level documentation and apis." That means, concretely:

- `docs/CONCEPTS.md` — the mental model, no code required to follow it, including where the
  k8s analogy **breaks**.
- `docs/API.md` — every route: method, path, params, response schema, status codes, error
  bodies. Written so the cockpit's UI can be built in another repo without asking us
  anything.
- `docs/EVENTS.md` — every state, every payload, worked real examples.
- `docs/INSTALL.md` — per target, with preflight output and troubleshooting.
- `docs/ATTACH.md` — the two kinds of attach and why they differ.
- `docs/MCP.md` — tools, schemas, and why the write tools are absent.
- `docs/README.md` — index.

Every doc states what is **not** built. A doc that describes phase 2 in the present tense is
how someone reaches for a feature that does not exist.

## 16. Amendments — conductor rulings on wave-1 findings (2026-08-17)

Builders found six places where this contract was wrong or underspecified. Rulings, so wave 2
builds against one story. Where a ruling contradicts PLAN or PROPOSALS, the divergence is
named rather than left for someone to trip over.

1. **The claim/spawn ordering hole — sidecar BLESSED.** The claim must be created *before*
   the spawn (claim-after-spawn means an attempt was already made when the race is lost, and
   `O_EXCL` becomes decoration), but a pre-spawn claim cannot carry a pid that does not exist
   yet, and a claim is never rewritten. These are **two different facts and now two files,
   each written once, atomically**: `jobs/<job_id>.claim` is the *exclusion token* (pre-spawn,
   immutable, `O_EXCL`); `jobs/<job_id>.child` is the *identity record* (post-spawn, `O_EXCL`,
   pid + pid_start). `reconcile()` reads the claim, falls back to the sidecar, and reports
   `pid_source`. A crash in the window yields `failed` citing "no pid_start, can never be
   verified" — correct, because an unidentifiable child must be neither adopted nor retried.
2. **`reconcile()` is pure.** It decides and returns; it writes no done record and appends no
   bus event, and `claim.py` does not import `bus`. §4.3's prose folded decision and emission
   together; **emission belongs to the wave-2 runner.** Wave 2 must not expect otherwise.
3. **`/api/bus` MUST send `X-Fabric-Bus-Offset`** naming the true start of the returned bytes.
   `bus.read_from` resets to 0 past EOF, so a client computing `offset + len(text)` after a
   far-end shrink advances its cursor by the length of a *replay*. The client trusts the
   header when present. Detecting the shrink and stopping the mirror remains federation's job.

   3a. **`/api/bus` SHOULD send `X-Fabric-Bus-Generation`** — an identity for the bus *file*
   the bytes came from. **SHOULD, not MUST, and it fails OPEN:** an absent or unrecognised
   value means "no generation information", and federation falls back to the size comparison
   it has always used. Making it a MUST would stop every mirror in a mixed fleet the moment
   one side upgraded, which is a worse failure than the one it prevents.

   It exists because the size signals — a stated offset below our cursor, and
   `observed < prior_size` — are both size arguments, and a bus **deleted, recreated and
   regrown past its old size between two polls** trips neither. The mirror then resumes from
   its cursor, so the replacement's first bytes are never requested at all, and whatever sits
   past that offset is mirrored under `(origin, origin_offset)` identities that already mean
   different content: silent partial loss plus identity collision, which is worse than a clean
   failure because the mirror still looks healthy. A changed generation is a **stop**, with
   the same no-automatic-recovery rule as a shrink and for the same reason. A *truncate in
   place* keeps its generation deliberately — the same file, and the size check already sees
   it. The server **reads** the generation and never mints one (a `GET` must not create
   state, §16.27; a route that minted would hand every reader a fresh identity for an
   unchanged file, which is the false-rotation alarm this is meant to prevent).
   3b. **Bus capacity is a published policy with an action, and rotation is not the action.**
   The bus is append-only and nothing in this project truncates, rotates or compacts it — a
   rule, not a missing feature, because every consumer's position is a byte offset into the
   file and rewriting it in place would silently redefine every cursor in the fleet. Growth is
   therefore permanent and must be *managed by a human*, so the thresholds name the act:

   * **warn at 1 GiB**, **hard at 4 GiB** (`bus.BUS_WARN_BYTES` / `bus.BUS_HARD_BYTES`,
     surfaced by `gb preflight` as `bus-capacity`). Anchored to a measured ~1.19 MB/day for a
     single operator: warn is ~2.4 years out so the normal curve never reaches it, and hard is
     the FAT32 per-file limit and the point where ordinary tools' 32-bit offset assumptions
     stop holding — reaching it means growth is *not* the measured shape.
   * The hard line is a preflight **FAIL**, which here means "a human must act", exactly as it
     does for admitting a peer or writing the inventory. It does **not** stop the daemon; no
     threshold in this project refuses to run because a log got large.
   * **The action is the sealed archive** (`docs/TASKS.md` §15), and §16.3a's generation is
     what makes it safe: replacing the file changes the generation, so every mirror stops with
     a named event instead of quietly mirroring new content under offsets that already mean
     something else. Before generations, this procedure lost events in silence.
   * **Local filesystem only.** The bus lock is `flock`/`msvcrt`, neither reliable over NFS or
     SMB, so a bus on a network share has no working mutual exclusion at any size and these
     numbers do not apply to it.
   * **Single-operator scope.** The rate is one person's fleet. These thresholds make no claim
     about a multi-tenant deployment, which this project does not support.

4. **`DEFAULT_PORT = 8787`**, defined once in `transport.py`. Nothing in PLAN or PROPOSALS ever
   set a port. **Peer record keys are fixed** as `{"name", "host", "port", "token",
   "fingerprint"}`, with an optional `"url"` overriding host/port.
5. **The canonical hash input for a spec is `JobSpec.to_dict()`** — which includes `version`.
   Never hash a hand-built dict: it will differ, and the claim record carries that hash.
6. **A pre-placement job request is a different shape from a spec.** `assignee` is required to
   `parse`, so "post it and let placement choose" cannot be expressed as a valid spec — which
   left D-20's no-eligible-runner case needing a spec that `validate` would reject. Ruling:
   `dispatch.py` (wave 2) accepts a **request** (no assignee), runs placement, and either
   emits `job-unassigned` from the request or binds the chosen assignee into a full **spec**,
   validates it, and emits `job-queued`. Only assignee-bound specs ever reach a runner.
7. **`prompt_file` is worktree-relative** with `artifact`'s containment rules, and the reason
   is security, not tidiness: an absolute prompt_file would let a spec read
   `~/.claude/.credentials.json` into an agent prompt — a credential-exfiltration path through
   a convenience field. `run_probes` timeouts are **per probe**, not a shared budget.
8. **`state_home()` supersedes every `~/.cockpit/` path** for fabric-owned state. PLAN D-11
   (`~/.cockpit/runner.env`), D-20 (`~/.cockpit/runners`), and PROPOSALS §1.3
   (`~/.cockpit/jobs/`) all predate the fact that **a runner has no cockpit at all**. The bus
   is the one file that still resolves into `~/.cockpit` where one exists (§2). Add
   `state_home()/token` to §2's layout, and note `$GB_AGENT_CREDENTIALS` (legacy `$FABRIC_AGENT_CREDENTIALS`) as the
   credentials-path override wave 2 may use.

9. **`fetch_since` starves the shrink check — fix it by addition, not mutation.** Shrink
   detection has exactly one signal (§16.3: the server stating an offset below ours), but
   `fetch_since` returns only `(text, new_offset)`, so federation must *infer* the served
   offset and **cannot distinguish "the server stated my offset" from "the server sent no
   header at all."** Against a non-compliant `/api/bus`, a far-end truncation is therefore
   undetectable and the mirror would stamp replayed content with fresh offsets — precisely the
   silent loss §16.3 exists to prevent. Compounding it, `fetch_since` decodes with
   `errors="replace"` while `origin_offset` is a **byte** offset, so one corrupt byte at the
   origin shifts every later offset in that batch.
   **Ruling:** add `fetch_bytes_since(peer, offset, timeout_s)` returning an object carrying
   `data` (bytes, undecoded), `served_offset`, `stated` (bool), and `next_offset`. Leave
   `fetch_since` untouched — W2-A is mid-flight against it, and a signature change would break
   a builder in progress. Federation then uses the bytes variant and **fails closed: it
   refuses to mirror a peer whose `/api/bus` does not state its offset.** A peer that will not
   say where its bytes start cannot be replicated safely, and declining is the honest outcome.
10. **A mirror carries every parseable un-mirrored line, fabric-vocabulary or not.** A mirror
    is verbatim; filtering is the consumer's policy. `events.is_fabric_event` is a convenience
    for a UI, not an instruction to the mirror. Confirmed as W2-B built it.
11. **Exactly-once is exactly-once at batch boundaries, at-least-once within a batch.** A
    crash after an append but before the cursor write re-mirrors that batch. PROPOSALS §3.2
    chose that deliberately ("a crash re-mirrors rather than loses"); closing it would require
    the bus append and the cursor to be one atomic record, which two files cannot be. D-18's
    "exactly one per identity" holds across restarts, which is what it was written to test.
    Say it this way in docs — the imprecise version invites someone to trust it further than
    it goes.
12. **Rotation is forbidden in phase 1 and nothing in code enforces it.** A rotation leaving
    the origin at or above the cursor offset is undetectable by any wire signal. Ops docs must
    say so; the bus is append-only forever and measures 2.19 MB after months of heavy use.

13. **Agent auth on darwin lives in the Keychain, so §6's reader is blind there.** Measured
    2026-08-17 on this Mac: `~/.claude/.credentials.json` **does not exist**, while the Keychain
    item `Claude Code-credentials` does. `creds.agent_auth_expiry()` therefore reports
    `present: False` for a fully logged-in machine, and §13's "claude present and its auth
    expiry" is unsatisfiable on darwin. Reading the expiry out of the Keychain would need
    `security -w`, i.e. pulling the token into the process — exactly what §6 exists to avoid.
    **Ruling: three states, not two.** `verified-ok` / `verified-expired` (the linux file, which
    is where a genuinely expired record is caught — but see the correction below) / **`unverifiable`** (darwin:
    presence provable without touching the secret, expiry not provable at all). Placement
    refuses on `verified-expired` and on *absent*, but **permits `unverifiable` with the
    reason recorded on the bus** — refusing it would block every placement on the conductor's
    own machine, and a check that tells the operator to log in while he is logged in is a check that
    gets ignored. Presence on darwin is `security find-generic-password -s
    "Claude Code-credentials"` **without `-w`** — exit status only, no secret read.
14. **Add a pure `creds.auth_ok_from_health(info, timeout_s, now=None)`.** `agent_auth_ok_for`
    can only ever describe the machine it runs on, yet §6 requires the *conductor* to refuse
    placement on a *runner* whose auth expires inside the timeout. One pure function over a
    health payload lets preflight, dispatch, and the health path share one rule instead of
    three. Until it exists, dispatch's injected-check bridge stands, and it fails
    conservatively — it can refuse a placement that would have worked, but cannot approve auth
    nobody verified. That asymmetry is correct.
15. **A conductor-side refusal of an already-chosen machine is `job-unassigned`**, with the
    assignee in the payload — not `job-refused`, which EVENTS.md types as runner-emitted.
    `job-unassigned` already means "recorded, never executed", which is exactly what happened.
    `unassigned_event`'s payload becomes the **union** of what the code and EVENTS.md each
    describe (`reason, selectors, requester, repo, ref, assignee, eligible, considered`).
16. **Session specs are their own schema** (`kind, command (argv list only), cwd, labels,
    needs`) — `JobSpec` cannot serve, since it requires `requester == "conductor"`. Two rulings
    inside it, both blessed as built: `command` must be an **argv list, never a string**,
    because a pulled spec is remote text and tmux would hand a string to `/bin/sh`; and **`env`
    is refused outright**, so a credential value cannot ride a spec on the bus (§0.5) — `needs`
    carries names the session module never resolves.
17. **One emitter for attach/detach.** *(Settled harder than this ruling asked: `open_stream`
    and `StreamReader` were later **deleted** — nothing used them, so the second emitter is now
    absent by construction rather than merely unused. `sessions.py` emits neither event and a
    test asserts it.)* `sessions.open_stream`/`StreamReader` and `api.py`'s
    stream handler can both emit `session-attached`/`session-detached`. Harmless today because
    they are not wired together, but it double-counts the moment they are. **`api.py` is the
    emitter** — it owns the observer's real lifecycle, since it is the thing an observer
    actually opens and closes. `sessions`' reader stays silent.
18. **tmux targets must be exact-match `-t =<name>`, and a session name is not an identity.**
    Measured: `has-session -t chess` prefix-matches `orchard` — a live session of the operator's with
    real work in it. Exact-match is what stands between a typo and destroyed work. Additionally
    `end()` requires the live session's `#{session_created}` to equal the value recorded at
    create, refusing to kill on mismatch or missing evidence — the same argument as
    `proc.alive()`'s `(pid, pid_start)`, and for the same reason.
19. **`pipe-pane` misses a session's first line or two, and this cannot be fixed without an
    input path.** tmux starts the pane's command as the session is created; `pipe-pane` attaches
    one command later. The only closure is to start an idle shell and *type* the command in —
    the exact keystroke path §7 forbids. So: **"needs the first byte" means it is a job, not a
    session** (`spawn_to_file` opens the log pre-fork, so a job's log has no gap). Documented in
    `create()` rather than papered over.

20. **The job-log route stays, and it widens the credential boundary — say so, don't hide it.**
    §10.1 mandates `GET /api/jobs/<job_id>/log`, while EVENTS.md §5.2/§9 said the log is not
    fetchable over any route, and leaned on that to bound the one surface where a `needs:` value
    could linger (§4.3 requires the log to persist so adoption is possible). Both cannot be
    true. **Ruling: keep the route.** the operator asked for cockpit visualization of the fabric, and a
    cockpit that cannot show why a job failed is not visualization. The honest consequence,
    which EVENTS.md and API.md must both state: **the boundary on that file is the bearer token
    and the tailnet, not its 0600 mode.** Anyone who can read the bus can read the logs.
    *Explicitly rejected:* redacting known `needs:` values from the served log — it would
    require holding the values to compare against, and partial redaction buys false confidence,
    which is worse than a stated exposure. The real controls stay what they were: agents should
    not print secrets, and T6.4's canary scan **measures** whether one did (and must include the
    log route's output, not just the file).
21. **`jobs/<job_id>.spec` is blessed into §2's layout** (0600, atomic, written by the claim's
    winner). §10.1 requires a spec on the job detail route and §2 gave it nowhere to live — the
    only other copy is `job-queued` on the *conductor's* bus, which is read by cursor and never
    retained. An adopted child's result also needs it to find its artifact.
22. **The conductor's peer record is `state_home()/conductor.json`** (`$GB_CONDUCTOR`, legacy `$FABRIC_CONDUCTOR`
    overrides), keys per §16.4. §16.4 fixed the keys and forgot to say where the file lives.
    **`install/` and `dispatch` must agree on who writes it** — today nobody does, which is a
    wave-2b gap, not a defect.
23. **"Exactly one terminal event per job_id" holds across restarts, not across concurrent
    daemons — for refusals specifically.** A refusal creates no claim, so two daemons on one
    machine would both refuse and both emit. The restart case is closed by writing a `.done`
    record with `outcome: refused` before the event and checking it on replay. The concurrent
    case stays open **by design**: §16.1 frames the claim as arbitration between a runner and
    its own restarts, never between daemons, and one runner per machine is the substrate model
    (README). Two `gbd` processes on one box is an operator error, and the honest fix if it
    ever matters is a daemon-level lock, not an exclusion token per refusal.
24. **Response body schemas and the *eleven* `X-Fabric-*` headers are defined by the code, not by
    this contract.** (The count said eight, then ten; the code sends eleven — `X-Fabric-Stream-Base`/`-End`
    were added for the session stream, and `X-Fabric-Bus-Generation` for §16.3a. The code is right; this line was stale, which is the
    argument for generating the reference rather than hand-maintaining it.) `docs/API.md` must be **generated from `api.health_payload`/`jobs_payload`/
    `job_payload` and the route methods** — a second hand-written guess would drift from the
    thing the cockpit actually receives, in a different repo, where nobody can ask.

25. **MCP reads are invisible to the bus — confirmed, with its cost named.** A read-only server
    must not append to the bus, and a one-shot `fabric_session_output` has no observer
    lifecycle to report, so it emits no `session-attached`/`session-detached`. §16.17's single
    emitter (`api.py`) is unaffected. **The cost:** an agent watching a session over MCP is
    invisible in the cockpit's attach view, so "who is watching this" is answerable for HTTP
    observers and not for MCP ones. Documented in `docs/MCP.md` as a limitation rather than
    closed, because closing it would mean giving a read-only surface a write.
26. **`bin/gb-mcp` calling `api._no_sessions` / `api._stream_offsets` is accepted, and those
    two should be promoted to public names in a cleanup pass.** Borrowing the real offset logic
    beats duplicating it — `api.py`'s own docstring forbids recomputing a served offset from a
    body — but a private crossing a module boundary is a name that lies. Deferred deliberately:
    renaming while a doc generator is reading the file invites exactly the drift §16.24 exists
    to prevent.

27. **DEFECT, ~~open~~ FIXED 2026-08-17 and WIDER THAN FIRST RECORDED: reads create state directories.** Found 2026-08-17 when
    `~/.fabric` appeared in the operator's real home during the docs lap — two empty directories, no
    token, no keys, no bus, no credentials, but it should not have existed at all.
    Reproduced deliberately: `FABRIC_STATE=<fresh> fabric jobs` (pre-rename names, as captured;
    today `GB_STATE=<fresh> gb jobs`) — a pure read — creates the
    state root and `jobs/`. Cause: `jobs_dir()`, `sessions_dir()` and their siblings call
    `ensure_dir()` unconditionally, so *every* caller creates, including readers.

    Why it matters beyond tidiness: a read that mutates the filesystem cannot be trusted on a
    machine you are diagnosing, it makes "is this machine provisioned?" unanswerable (the
    directory's existence stops being evidence), and `preflight` deliberately promises not to
    mutate — a promise the helpers quietly undermine.

    **Measured scope, one call at a time into an empty dir (error-catalogue audit):** every
    path helper under `state_home()` is `ensure_dir()` wrapped around a `join`, so *computing*
    a path writes. `transport.fingerprint_path()` creates `peer/`; `api.job_counts`,
    `jobs_payload`, `job_payload` and every `claim.*_path()` create `jobs/`;
    `sessions.list_sessions()` creates `sessions/`; `federation.read_state()` creates
    `federation/`; `runner.cursor_path()` creates `peers/`. **So `GET /api/health`,
    `/api/jobs`, `/api/jobs/<id>`, `/api/jobs/<id>/log`, `/api/sessions` and the stream route
    all write to disk** — which undercuts the read-only thesis `API.md` is built on, in a
    surface whose entire claim is inertness. Exonerated by measurement: `preflight.run()`
    creates nothing, so its "nothing here mutates state" docstring holds literally.

    **Fix — DONE, as specified.** The path accessors stop creating: `jobs_dir()`,
    `peer_dir()`, `federation_dir()`, `peers_dir()` and `sessions.sessions_dir()` are pure
    `join`s, and a separately named `ensure_jobs_dir()` / `ensure_peer_dir()` /
    `ensure_federation_dir()` / `ensure_peers_dir()` / `ensure_sessions_dir()` creates. The
    plain name computes, the `ensure_` name creates, everywhere — one convention, no
    exceptions. Creation is now explicit at the genuine write sites: `claim.claim()`,
    `claim.record_child()` and `claim.write_done()` call `ensure_jobs_dir()` themselves (after
    computing the path, so an unsafe job_id is still refused without creating anything), and
    `transport.ensure_identity()` calls `ensure_peer_dir()`. The remaining write sites needed
    no change because they already made their own parent directory: `bus.append`,
    `bus.write_cursor` (which is why the two cursor families needed nothing threaded through
    their callers), `proc.spawn_to_file` (the job log), `runner.write_json_private` (the spec
    sidecar), `transport._write_private` (the keypair, the fingerprint, the token) and
    `sessions._reset_stream`/`_write_record` (what `sessions.create()` writes through).

    **Pinned by `tests/test_inert_reads.py`**, which points `GB_STATE` and `FABRIC_STATE` at a path inside a
    `mkdtemp()` that does not exist, performs a read, and asserts it *still* does not exist —
    absent, not empty, because an empty directory is the defect and not the fix. It covers the
    path helpers, the claim/session/federation/transport read helpers, every `api` payload
    builder, all seven GET routes driven over a real socket, the read-only `fabric`
    subcommands as subprocesses (the way the defect was originally reproduced), and
    `preflight.run()` — whose exoneration is now measured rather than trusted, since the
    module that made the promise was never the module that could break it. The other half of
    the file asserts the write sites *do* create, because "nothing creates anything" is
    trivially satisfiable and would fail as an ENOENT from `O_EXCL` on a fresh machine's first
    claim.

    **Left alone deliberately:** `sessions._Lock` opens its lock file `O_CREAT` even for a
    shared (reader's) lock, and `ensure_dir`s the parent first. It is unreachable on a fresh
    state home — both call sites run only after a session record has been read, and a record
    implies the directory — so it cannot resurrect the defect, and removing `O_CREAT` from the
    read path would mean a reader could not lock against a trim until some writer had made the
    file. Named here so the next audit does not have to rediscover that it was considered.

28. **FIXED 2026-08-17 — two subsystems were built, tested, and wired to nothing.** Found 2026-08-17 while drawing the architecture diagrams — the diagram forced the
    question "who calls this?" that the unit tests never had to ask. Confirmed by grep over
    `galaxybrain/` and `bin/`.

    **The defect as it stood, kept for the record — every present tense below is historical:**

    * **Read federation.** `mirror_once`/`mirror_loop` have no caller outside
      `tests/test_federation*.py`. **No conductor mirrors any runner's bus**, so a remote job's
      events never reach the conductor. D-12 is implemented and inert, and T6.3/T6.4 cannot pass
      as written until it runs.
    * **Fabric session creation.** `sessions.create()` has no caller; `runner.py` never imports
      `sessions`. The read half is wired end to end (`/api/sessions`, the stream route, the ring
      buffer, `api.py` as the single observer emitter), so attach works *if* a session exists —
      and none can. `session-started` never fires in production. This blocks the operator's attach/detach
      requirement, which was the whole point of §7 and §11.

    **RESOLVED.** Federation runs as a thread in `gbd`, gated on the conductor
    convention and excluding self by fingerprint; `gbd` announces the plan either way,
    because "mirroring nothing" being silent is how this survived an entire wave. Session
    creation runs in the runner's tail loop off `session-requested`. Two follow-on rulings
    came out of it: §16.31 (the inventory has no address column) and the session vocabulary
    gaining `session-unassigned` / `session-refused` rather than overloading
    `session-requested` and `session-ended`. The original design is kept below for the record.

    **Wiring design, decided here so the builder invents nothing:**

    * The mirror belongs in `gbd`, gated on the convention preflight already uses: a machine
      with **no `conductor.json` IS the conductor**, and only a conductor mirrors. It mirrors every
      peer in the `runners` inventory except itself. A runner mirrors nothing — it already tails
      the conductor by cursor for dispatch, and mirroring back would duplicate the same lines
      under a second identity.
    * Sessions arrive by pull like jobs, which means the vocabulary is **incomplete**: there is no
      state a conductor can append to *request* one. Add `session-requested` to
      `events.SESSION_STATES` and have the runner act on it exactly as it acts on `job-queued` —
      validate, check `needs:`, run `requires:`, then `sessions.create()`. Without that state the
      pull model cannot express a session at all, which is why nothing was ever wired.

    Not attempted during the docs lap: two builders were still reading these modules, and the
    session change touches the event vocabulary that the reference docs were being written
    against.

29. **A `repo` URL may not embed credentials — enforced, 2026-08-17.** `repo` is copied
    verbatim into the `job-queued` payload, so an https URL with a userinfo authority put a
    live secret on an append-only, federated, forever-replayed bus with no revocation story,
    and could reappear inside git's stderr in `job-failed.detail`. This was the governing
    invariant (PROPOSALS §2.3) failing in the one field nobody had classified as a credential.
    `spec.validate` now refuses it; the refusal never echoes the URL, because a check that
    quotes the secret is the leak. **scp-style `git@host:org/repo` stays allowed** — it is the
    correct way to name an ssh remote, and refusing it would push authors toward the
    https-with-token form the rule exists to stop.
30. **A `requires:` probe is published verbatim on the bus. Intended; the constraint is on the
    author.** The audit found the asymmetry: `needs:` values are protected by an explicit
    no-echo rule, while a failing probe's full text lands in `job-refused.probe` — and
    `env | grep TOKEN` is a legal probe. **Ruling: keep publishing it.** A refusal that will not
    say which probe failed is not actionable, and truncating or hashing it buys false confidence
    of exactly the kind §16.20 already rejected for job logs. So the rule goes where authors
    read it: **never put a secret in a `requires:` probe — it is a command, it is published, and
    the bus is replayed forever.**

31. **The `runners` inventory has no address column, and federation reads the peer's address
    from its labels — RULED, with the footgun closed.** D-20's format is
    `<fingerprint> <name> <k=v,k=v>`: capabilities only. §16.28 said the mirror "mirrors every
    peer in the `runners` inventory" without saying how the conductor learns to *reach* one —
    my omission. B2-A read the address out of `host=` / `addr=` / `address=` / `url=` (+ optional
    `port=`, default 8787) on the same line rather than inventing a second inventory that could
    disagree with the first, and flagged it for a ruling.

    **Accepted — one inventory beats two that can drift.** But it conflates connectivity with
    capability, and `docs/CONCEPTS.md` says a label describes a machine *"coarsely and stably"*,
    which an address is not: it changes with DHCP, with roaming, with a tailnet coming up.
    Measured before the fix: `matches({"host": "198.51.100.30"}, ...)` returned **True**, so a
    spec could pin a job to an address somebody typed once.

    **Closed in `labels.matches`, which fails safe:** `labels.CONNECTION_KEYS` are treated as
    **absent on the label side**, so a `host=` selector matches nothing and the job is recorded
    `job-unassigned` with a reason — never silently pinned. Federation still reads them normally.
    Done there rather than as a `spec.validate` refusal because it needed no schema change while a
    builder was concurrently editing the dispatch path, and D-20 already guarantees an unplaceable
    job is recorded rather than dropped. If an address column is ever added to `runners`, this is
    one function and one constant to retire.

### 16.1 Transport and identity — SETTLED 2026-08-17: LAN-primary, WireGuard for roaming (the operator's infra)

**This is the final transport ruling.** It supersedes the SSH-carrier ruling (kept below as
§16.1-SSH) and the tailnet option (§16.1-OLD). The operator ruled it after three review rounds converged
on a public-host mTLS rendezvous that the round itself judged *worse* than a loopback posture — at
which point the operator collapsed the problem instead of accepting the residual:

> Their laptop already has a WireGuard client into their LAN; the desktop is already on the LAN; and
> "for the sake of simplicity, I'm even willing to not connect host-a as a first host and
> instead spin up a new host on my proxmox for this — that would be on my local network and always
> online."

**The five parts of the ruling:**

1. **The fabric's network IS the trusted LAN.** The R1–R4 trusted-LAN case is now the **primary**
   deployment, not a fallback. Every `gbd` binds its LAN address (declared in the operator's
   `trusted-networks` file); the bus is plain HTTP gated by the shared bearer token; peers reach
   each other **directly** over the LAN. No tunnels, no rendezvous, no new public port anywhere.
2. **Roaming access is the operator's EXISTING self-hosted WireGuard into the LAN — his infra, not the
   fabric's.** The fabric neither installs, configures, nor manages WireGuard. Docs say exactly one
   thing about remote access: *"reach the LAN however you already do."* This satisfies **R-a** (no
   standing VPN membership the *fabric* imposes on the laptop — the operator's WireGuard is his own choice,
   dialed when he roams, and the fabric never requires it up) and **R-b** (WireGuard is open, not a
   proprietary coordination service; the fabric's own transport is stdlib HTTP + a shared token).
3. **The first remote host is a new always-on VM on the operator's own hypervisor, on the LAN**
   (an example address: `192.0.2.20`), replacing host-a in first-proof sequencing. It is also the natural future
   home for the always-on **director** (cold-start note, PROPOSALS-COLD-START).
4. **Host-a is DEFERRED.** It joins later as a **WireGuard client into the LAN** if wanted;
   removed from first-proof. Its C-6 admission grant carries over to whenever it joins.
5. **mTLS stays the later in-band layer** (the standing layered ruling), added on top of the LAN
   transport when confidentiality-in-depth is wanted — never a public listener.

**Windows:** the tailscale-uninstall still stands (`install/windows-tailscale-remove.ps1`); the
desktop is a stationary LAN peer that needs no overlay.

**Confirmation — the FIRST PROOF ran GREEN on this transport, 2026-08-17.** A laptop (the
conductor) and the always-on VM (the runner) on one flat private LAN (for example
`192.168.0.0/16`), that CIDR in `trusted-networks` on both, one **shared bearer token**.
A job posted on the laptop was tailed, **claimed and executed on the VM**, **wrote its artifact**
(`output.txt`=`OK`), reported `job-queued → job-claimed → job-running → job-done` **federated back
onto the laptop's bus**, and the artifact's bytes were **verified on the laptop** (sha256 match). The
auth boundary held: unauthenticated cross-machine GETs returned **401** both directions. The first
attempt *failed by design* and surfaced two real bugs, both since fixed: (a) `gb post` judged the
conductor's agent auth instead of the target runner's — placement now fetches the runner's
`/api/health` (`transport.fetch_health`) and refuses an unauthenticated runner with the reason named,
fail-closed (§6/§16.14); (b) headless `claude -p` could not write its artifact under the default
permission prompt — the runner now runs `--permission-mode acceptEdits` (`runner.AGENT_PERMISSION_MODE`).

**Operational note for preflight/docs:** the hypervisor's Ubuntu cloud image emitted **no
IPv4 DHCP packets at all** on first boot; a **static address** in the VM's cloud-init network
config (for example `192.0.2.20/24 gw 192.0.2.1`) fixed it. A first-boot runner unreachable over IPv4 with no DHCP lease is a
static-addressing case, not a fabric fault — preflight should say so rather than blame the bind.

The bind guard already implements this exactly (`transport.is_allowed_bind`: loopback always, plus
any CIDR the operator declares in `trusted-networks`; public/unspecified refused unconditionally,
never overridable). No code change was needed for the ruling — only this record and the roadmap.

**Amended 2026-10-29 (auto-join R1, the correctness review of DESIGN-2026-10-29-fleet-auto-join).** The
"one shared bearer token" of part 1 is replaced by per-node credentials, one per directed pair,
hash-only at the receiver and ANDed with `admitted-peers` (§5, "Per-node credentials"). The shared
token survives only behind the per-node `legacy-token-ok` switch during the migration, and is
deleted on every machine when the last switch is off. Plain HTTP on the trusted LAN is unchanged;
mTLS remains the later in-band layer of part 5.

---

### 16.1-SSH Transport and identity — SUPERSEDED 2026-08-17 by §16.1 (SSH carrier + signed bus records)

**Superseded** by the LAN-primary ruling above — the operator rejected the SSH-tunnel carrier
(*"SSH does not seem like a better option"*) along the way to collapsing the problem onto the LAN.
Kept for the record; the R-a/R-b requirements it states still bind (they are cited by §16.1).

The operator, verbatim: *"I just really wanted to avoid tailscale as part of the stack, to be honest."*
And the underlying reasons, verbatim, because they are **requirements, not preferences**:
*"Mostly, I just don't want my laptop to always be connected to tail scale, and I don't wanna be
dependent on a proprietary piece for this."*

#### Two standing transport requirements (cite these; a future mesh must overcome them ON THE RECORD)

- **R-a — no standing VPN membership on the laptop.** The laptop makes **transient, outbound,
  laptop-initiated** connections only. It is never a persistent member of an always-on overlay
  network. The reason is the operator's, stated: he does not want the laptop *always connected* to
  anything.
- **R-b — no proprietary components in the transport stack.** OpenSSH is the whole dependency —
  ubiquitous, open, already installed. No vendor coordination service, no proprietary client,
  nothing that can change terms, price, or availability under the fabric.

These are **durable constraints on the transport, not one-time rationale.** Any later proposal —
a mesh, a hosted relay, a "just add Tailscale/Headscale for convenience" argument — must be
weighed against R-a and R-b explicitly and shown to satisfy them or to earn an exception the operator
rules on. They do not expire because something became convenient. The SSH-carrier design satisfies
both by construction: OpenSSH is the only dependency (R-b), and every tunnel is a transient
outbound dial the laptop initiates and drops (R-a) — a sleeping laptop simply has no tunnel, which
is the point, not a failure.

**Tailscale is out entirely** — laptop, host-a, Windows. SSH is the v1 carrier. The R1–R4
contract and layered-mTLS ruling stand as the general model; the phase-1 implementation is SSH
reverse tunnels, and it is simpler and safer, **but only with the identity correction below** — a
Codex round (2026-08-17, verify-not-assume per the operator) found the first draft's identity model was a
real hole, and this is the corrected version.

**The fact it rests on:** host-a is the fleet's single publicly reachable host; its `sshd` is
already exposed and is our access path. Narrowly true and stated narrowly: **no *new publicly
listening port* is introduced.** But enabling TCP forwarding and adding long-lived keyed sessions
**is** a new capability and therefore new attack surface — so it is done with dedicated accounts,
restricted keys, and verified `sshd` config (below), not waved through as "pre-existing exposure".

#### Carrier

- **Every `gbd` binds `127.0.0.1` explicitly** (literal, not `localhost` — IPv4/IPv6 ambiguity
  otherwise). Loopback-only is the strongest bind default and it **removes** the tailnet CIDRs from
  `is_allowed_bind`; the `trusted-networks` file stays as the option-c escape hatch, unused in v1.
- **Private hosts dial OUTBOUND to host-a** (measured: that direction works; the reverse is
  NAT-blocked). Two forwards on one connection, every listener and destination a **literal
  `127.0.0.1`**:
  ```
  -R 127.0.0.1:P1:127.0.0.1:D    # host-a runner pulls the director bus from host-a-loopback P1
  -L 127.0.0.1:P2:127.0.0.1:R    # director mirrors the runner bus from laptop-loopback P2
  ```
  `-N -T`, `ExitOnForwardFailure=yes`, and after establishment **assert no listener is on
  `0.0.0.0`/`::`**. The GET-only pull routes (§10.1) are unchanged; only the carrier differs.

#### Identity — SSH does NOT carry it through a tunnel, so the bus must (the corrected core)

The first draft claimed SSH keys map 1:1 onto `admitted-peers`. **False, and dangerously so:**
OpenSSH does not pass the authenticated key fingerprint through a forwarded TCP connection — both
`gbd` processes see a connection *from loopback* with no peer identity. Worse, **while the
laptop sleeps and the reverse listener is gone, any process on host-a can bind `127.0.0.1:P1`
and serve a forged director bus**; the runner would pull forged jobs, and SSH authentication would
never see it because the impostor is outside the tunnel.

So identity is **end-to-end at the application layer, not inferred from the tunnel or from
`127.0.0.1`** (enforced in `api.py` since 2026-11-27: a loopback socket peer confers no
identity, §10.1)**:**

- **Bus records are signed by a per-node key**, and the **signing-key fingerprint is the
  `admitted-peers` identity.** A runner validates the director's signature, the stream identity,
  and the byte-offset sequence **before any job becomes executable.** A forged loopback bus fails
  signature verification and executes nothing.
- SSH keys are the *carrier's* auth (a dedicated user key per node, host-key pinned); the *fabric's*
  auth is the record signature. Two layers, neither standing in for the other. This is what D-19's
  mutual pinning actually needed, now built rather than deferred.
- **Signatures are authenticity and integrity, NOT confidentiality — and at the host-a rendezvous
  that matters.** Traffic is decrypted at host-a *between* the two SSH forwards, so any local
  process on host-a that connects to a loopback rendezvous port can **read** signed bus records
  (it cannot forge them — that is the signature's job). The bus carries no secret values by
  construction (`needs:` is names, §0.5), so this is **an accepted v1 disclosure to a process that
  already has local access to host-a**, stated in the threat model rather than hidden. It is
  precisely what mTLS-later adds over the signature layer: end-to-end confidentiality through the
  rendezvous. So **mTLS-later is not optional decoration — it closes this specific
  loopback-disclosure gap.** The signature layer makes *execution* safe from a forged bus without it
  — authorization, replay/byte-offset validation, and admission still hold, as elsewhere in §16 —
  but it does not make the channel *private* through host-a.

#### The invariant, stated at the width it actually holds

Not "no inbound route can cause execution" flat — a reverse tunnel *does* let an authenticated
director publish work a runner pulls, and a compromised director causes execution by design. The
enforceable sentence: **"No inbound HTTP request directly invokes runner execution or mutation;
execution occurs only after the runner validates and consumes an *admitted, signature-verified* bus
record."** The signature is what makes that sentence true rather than aspirational.

#### Multi-host topology — host-a is an explicit rendezvous (was missing)

Two forwards connect only the laptop director and the host-a runner. A **third** host (Windows)
needs four legs, because host-a is a TCP rendezvous, not magic:
```
laptop  -R P_D:127.0.0.1:D     # director bus onto host-a loopback
windows -L W_D:127.0.0.1:P_D   # windows runner pulls the director bus
windows -R P_W:127.0.0.1:R_W   # windows runner bus onto host-a loopback
laptop  -L L_W:127.0.0.1:P_W   # director mirrors the windows runner bus
```
Ports come from a **persistent allocation table keyed by (node, direction)**, a reserved range,
collision-checked before start, **fail-closed** if the expected port cannot be acquired — never
silently rebound. *(The LAN-direct alternative — Windows dials the laptop over the LAN — is a
different topology that needs the laptop to run an SSH server and contradicts "dial outbound to
host-a"; not the v1 path.)*

#### Restricted carrier keys — an unrestricted key is far too much authority

A key that can open a shell or arbitrary forwards on host-a is excessive. Per node: a
**dedicated tunnel account and key**. The `authorized_keys` options are
**`restrict,port-forwarding` plus explicit `permitopen`/`permitlisten`** — `restrict` alone
*disables* forwarding, so `port-forwarding` must be re-added and then narrowed to exactly the
required endpoints. `restrict` also does not by itself stop shell/command execution, so the tunnel
account has **no usable login shell** (`/usr/sbin/nologin`) and/or a `command=` that refuses a
session channel — **verified on the box that `ssh -N` still succeeds while an interactive `ssh` is
refused**. `no-pty`/`no-agent-forwarding`/`no-X11-forwarding` are implied by `restrict` and asserted
anyway. Host key provisioned **out
of band** into a dedicated `known_hosts`, `StrictHostKeyChecking=yes` (never TOFU/`accept-new`),
provisioned for the actual service/task identity on Windows, not just the interactive user.
Effective `AllowTcpForwarding`/`PermitOpen`/`PermitListen`/`GatewayPorts` are **verified on the box**
against the installed OpenSSH, not assumed from defaults.

#### Supervision, per platform, exactly

- **POSIX:** native OpenSSH under launchd/systemd with `ServerAliveInterval`/`ServerAliveCountMax`,
  `BatchMode=yes`, `ExitOnForwardFailure=yes`, restart-with-backoff, single-instance. `autossh` is
  **not assumed installed**; launchd/systemd restart replaces it.
- **Windows:** no autossh; a service or a **"whether user is logged on or not" scheduled task under
  a dedicated identity** with startup + resume triggers and restart-on-failure — *not* a
  user-session task (which dies at logout; the §17.0 session-0 console concern is irrelevant to a
  non-interactive `ssh -N`, so a headless service is fine here).

#### Sleep/resume, spelled out (this is the first proof's crux)

Lid closes → director and mirror suspend → **the running job on host-a continues** (its
lifecycle is independent of the SSH channel) → the runner's pulls become `transport.Unreachable`
(**no job failure recorded**, by design) → cancellation written during sleep is *delayed*, not
lost → runner events queue on host-a's own bus. On reopen, a **stale P1/P2 listener may still be
held** until keepalive failure, so the supervisor must handle "address already in use" with backoff,
and persisted byte offsets **replay every queued event** after reconnection. `ExitOnForwardFailure`
catches establishment failure; it does not heal a stalled forward, so finite HTTP connect/read
timeouts are required on both fetch paths.

#### Costs, and the end state

The roaming-laptop tunnel is fragile — fully resolved when the **director moves to host-a** (the
always-on host): its *local* runner then needs no tunnel, but **every private runner still needs its
own `-L` (pull work) and `-R` (be mirrored)**, on distinct native and forwarded ports — documented
as a separate topology, not "no tunnel at all". D-18's wrong-identity case becomes **three** cases,
all satisfiable: wrong server host-key refused, wrong client user-key refused, and a **revoked key
whose active session is also terminated** (deleting an `authorized_keys` line does not drop a live
tunnel). Layered mTLS stays later hardening on top of the signature layer — not a prerequisite for
*safe execution* (the signature gives that), but the thing that closes the rendezvous
loopback-disclosure gap named above.

### 16.1-OLD Transport and identity — the tailnet option (SUPERSEDED 2026-08-17)

The operator, 2026-08-17: *"is tailnet really a dependency we want for a potential open source
project?"* Treated as design input, not the ruling. It reframes the question correctly, and it
exposes something the first version of this section missed.

**The conflation, named.** "Tailnet" was doing two unrelated jobs in one word:

| | what it provides | can the project supply it itself? |
|---|---|---|
| **Reachability** | a stable address between machines that are NAT'd, roaming, or asleep | **No.** NAT traversal is the network's job. |
| **Authentication** | proof that a peer is who it claims to be, and confidentiality in transit | **Yes** — this is ordinary mTLS. |

Because Tailscale happens to do both, they looked like one decision. They are not, and
separating them is the whole answer to the operator's question.

**The dependency is already in the code, not just the docs.** `transport.py` hardcodes
`TAILNET_V4 = "100.64.0.0/10"` and `TAILNET_V6 = "fd7a:115c:a1e0::/48"` — the second is
**Tailscale's own ULA prefix** — inside `is_allowed_bind`, the function that enforces "no public
exposure". Consequences, measured by reading the guard:

- **Plain WireGuard cannot be deployed at all.** A typical `wg0` on `10.x` or a self-chosen ULA
  is refused by the guard, not by policy but by a literal vendor constant.
- **Headscale works only by accident** — it defaults to the same RFC 6598 CGNAT range.
- A trusted LAN (RFC1918) is likewise refused.

So the honest answer to "is this a dependency?" is **yes, a hard one, in the security-critical
path.** That is a poor fit for anything anyone else runs, and it should be fixed under every
option below.

**MEASURED 2026-08-17, and it splits the fleet in two.** the operator served this Mac's `install/` on
LAN port 8479 and the Windows desktop fetched from it — so **Windows → Mac works today, with no
tailnet.** The earlier finding that "D-10's pull model has no route" was measured against
*host-a*, a remote public host with no shared network; it does not generalise:

| peer class | reverse route (peer → conductor) | needs a tailnet for pull? |
|---|---|---|
| **LAN peers** — the Windows desktop, a stationary LAN host (for example `198.51.100.30`) | **works today** (proven, port 8479) | **no** |
| **Remote peers** — host-a at `203.0.113.10` | **no route** (measured unreachable) | **yes**, or a reverse tunnel |

Two consequences. First, **a first proof could run on the Windows desktop without any tailnet at
all** — which makes the transport ruling less of a blocker than it appeared. Second, the caveat:
the Mac **roams**, so "works on the LAN" means "works while the conductor is on that LAN". A LAN
peer loses its conductor the moment the laptop leaves the house, which is the same availability
argument that put the conductor on an always-on host (`docs/INSTALL.md` §11).

**TOPOLOGY CORRECTED 2026-08-17 by the operator**, verbatim: *"i don't know why tailscale is needed on
this windows machine? we're on the same network and it doesn't move? if anything i only need to be
on my laptop and host-a."* They are right, and it narrows the tailnet to **exactly one pair**:

| pair | shared private network? | needs the tailnet? |
|---|---|---|
| Mac ↔ Windows desktop | **yes** — same flat /16 LAN, the desktop is stationary | **no.** This is the trusted-LAN case R1–R4 already admits |
| Mac ↔ host-a | **no** — remote public host, Mac behind NAT | **yes.** The one NAT-crossing hop |

**And this makes the de-vendor a BLOCKER, not a nicety.** Measured: `is_allowed_bind` returns
**False** for `198.51.100.30`. So with the guard as written, **a Windows runner cannot bind its
own LAN address and cannot exist.** The `trusted-networks` file is what makes a stationary LAN peer
possible at all — it moved from "portability improvement" to "the thing standing between us and a
second runner".

Two further corrections while checking: **neither machine is on a tailnet** — `tailscale` is absent
on the Mac as well as host-a, so "the laptop presumably already being on it" was wrong. And
**preflight must become topology-aware** as part of the de-vendor: its `tailscale` check is a
blanket `FAIL` today, which is the wrong answer for a machine that legitimately never needs one.

#### Option (a) — specify the network, do not ship one (the k8s/CNI shape)

The project states a **transport contract** the deployment must satisfy, and ships docs for
several conforming networks rather than depending on one:

- **R1 Reachability** — peers reach each other at a stable address.
- **R2 Private** — no unsolicited inbound from the public internet.
- **R3 Mutual authentication** — each peer is cryptographically identified to the other.
- **R4 Confidentiality and integrity** in transit.

| network | R1 | R2 | R3 | R4 | cost |
|---|---|---|---|---|---|
| Tailscale | yes | yes | yes | yes | third-party coordination service in the trust path; admission lives in a web console |
| Headscale | yes | yes | yes | yes | you now operate a control server: host it, back it up, keep it reachable, upgrade it — the ops burden Tailscale was absorbing |
| plain WireGuard | partial | yes | yes | yes | no NAT traversal or roaming — needs a static endpoint or a relay; key distribution is manual and per-pair |
| trusted LAN | yes | partial | **no** | **no** | the weakest by a distance: anyone on the LAN with the bearer token is in, and traffic is cleartext (since 2026-10-29: one node's per-node credential, not the fleet's — §5 "Per-node credentials") |

**The code change this forces, and it is needed under every option:** replace the two hardcoded
constants with an operator-declared allowlist — `state_home()/trusted-networks`, one CIDR per
line, human-editable exactly like `admitted-peers`. **Default when the file is absent: loopback
only** (fail closed, so a private network is an intentional act). The absolute rule is unchanged
and still not overridable: **never `0.0.0.0`, never `::`, never a globally-routable address** —
the guard filters the operator's own list, so a mistake in that file cannot expose the daemon.

*What the acceptance tests become:* the bind guard becomes table-driven over declared CIDRs plus
the absolute refusals — stronger and more honest than today. But D-18's identity template loses
its wire-identity cases: it can only test *token* refusal, refusal before admission, and refusal
after removal. R3 becomes **an assumption the project asserts and cannot verify**, which must be
said in the docs in those words.

#### Option (b) — carry our own identity (in-band mTLS), treat the network as untrusted

Each machine generates a self-signed cert; `admitted-peers` holds fingerprints; both sides set
`verify_mode=CERT_REQUIRED` and pin the peer's cert. This satisfies D-19 *literally* and makes
the identity template satisfiable as written.

*Costs, honestly:*

- **It does not solve reachability.** mTLS over *what path*? A NAT'd runner and a roaming
  conductor still need a route. So (b) alone either needs a private network anyway — or a
  publicly-exposed port, which is **forbidden and stays forbidden** (see the guardrail below).
- **Certificate lifecycle** is a second silent-expiry failure mode on machines that already have
  one (§6's agent auth). Long-lived self-signed certs mostly defuse it; revocation is clean
  (delete the line, the next connection refuses).
- **`openssl` becomes a prerequisite** — the stdlib can *use* certs but cannot generate them.
  Present on macOS and Linux; **often absent on Windows**, which is now a required native target
  (§17). Hand-rolling DER/ASN.1 in-project to avoid it would be exactly the kind of cleverness
  §0.8 forbids, in the worst possible file.

#### Option (c) — layer them: (b) inside (a). **Recommended.**

Specify the network (a) *and* refuse to trust it (b). This is what good infrastructure projects
do, and it resolves the two residual risks already recorded here: a shared or compromised
tailnet no longer grants access, and the trusted-LAN deployment — which fails R3 and R4 outright
— gets its authentication and confidentiality from mTLS instead.

**Recommended sequencing, so nothing blocks on it:**

1. **Now, under any choice:** de-vendor the bind guard (the `trusted-networks` file above) and
   rewrite the transport docs as the R1–R4 contract with a page per conforming network. This
   removes the dependency question entirely and is mostly deletion.
2. **Before any deployment that is not the operator's own tailnet:** add mTLS as an *upgrade* to any
   conforming network, and with it the acceptance test that finally satisfies D-19.

#### The guardrail, stated so no option erodes it

mTLS authenticates a channel; it does not make a port safe to expose. **The bind guard's refusal
of globally-routable addresses stays absolute under all three options** — a public port is
scannable, floodable, and one TLS bug from compromise, and "we have mutual auth now" is exactly
the argument that would quietly reintroduce public exposure. Likewise none of these options adds
an inbound route that can cause execution: the runner stays GET-only and cancellation keeps
flowing by pull (§10.1, §16). No option here touches keystroke entry, which remains
`ssh -t <runner> tmux attach` under the operator's own hands and nothing else (§7).

**The operator's call.** (a) alone answers the OSS question and unblocks everything; (c) is what makes
the security claim true rather than assumed. My recommendation is (c) with step 1 done now,
because step 1 is required under every option and is the part that is currently a portability
bug rather than a design choice.


## 17. The native-Windows runner (OQ9) — required target, not a footnote

The operator, 2026-08-17: *"i do want to make sure we're testing this on windows not just via wsl."*

**WSL IS NOT WINDOWS COVERAGE.** WSL is a Linux kernel: it has `/proc`, real POSIX signals,
process groups, and `/bin/sh`. Every one of those is a thing native win32 does not have, and
they are exactly the things this fabric depends on. A green suite under WSL proves the Linux
port works twice and says nothing about the target. Treat WSL-only validation as a **gap**, and
label it that way in any report — passing there is not passing.

On 2026-08-17, read-only: the Windows runner (on the flat /16 LAN, on-link from the
laptop) had 3389 and 445 open, **22 closed, WinRM closed** — so `install/windows-bootstrap.ps1`
existed to be pasted into the RDP session (it was later removed from the release tree, commit
f430a1b), because nothing may type into an RDP window and there
is no SSH yet to copy a file with.

### 17.0 Findings from the offline build (2026-08-17), two of which change a decision

Building §17's win32 branches surfaced things the design did not have:

- **A daemon installed as a Windows *service* silently downgrades every cancel to a tree-kill.**
  A service runs in session 0 with **no console**, and `GenerateConsoleCtrlEvent` (the
  `CTRL_BREAK` delivery) only reaches within the caller's console. So the graceful stage below
  becomes unreachable and every cancel/timeout on that box is `TerminateProcess` with no flush
  and a truncated log. **Consequence: prefer a Scheduled Task in the user session over a
  session-0 service for a Windows runner.** The service path in `install/install.ps1` is a
  design note, not code, for this reason — the answer is readable straight off
  `job-cancelled.kill_stage` once the box is reachable.
- **`start_new_session=True` is silently ignored on win32** (CPython names it
  `unused_start_new_session`), so the pre-existing code would not have *failed* on Windows — it
  would have "worked" while giving the child no process group, leaving `CTRL_BREAK` nothing to
  reach. §17.2 called this a crash; it is worse, because it is silent. The fix is
  `proc.group_spawn_kwargs`, which sets `CREATE_NEW_PROCESS_GROUP` on win32 and nothing on POSIX.
- **`argv[0] = "claude"` will not resolve on win32:** `CreateProcess` does not apply `PATHEXT`,
  so a Windows runner must name `claude.cmd` exactly or wrap the command through the shell.
  Recorded in `spawn_to_file`'s docstring; the real fix waits on knowing how `claude` is
  installed there.
- **`pid_start`'s "opaque, nothing parses it" rule narrowed on win32.** CIM, WMI and a dropped
  `ToUniversalTime()` spell one instant three ways, so `proc.py` must canonicalise them or
  equality reads the difference as a pid reuse. Callers still get an equality-only opaque value.

### 17.1 Cancellation has no POSIX answer here, so it needs its own

The carried-over assumption breaks in a specific way: **Windows has no `SIGTERM`, and
`Popen.terminate()` and `Popen.kill()` both map to `TerminateProcess`.** That is not a polite
request — it is immediate, unblockable, and gives the child no chance to flush. Worse for us, it
kills **one process**, and `claude` spawns children, so the POSIX habit of signalling a process
*group* has no direct equivalent. A naive port leaves orphaned grandchildren holding a worktree.

The native answer is two-stage, and both stages need building and testing:

1. **Graceful:** spawn with `subprocess.CREATE_NEW_PROCESS_GROUP`, then
   `os.kill(pid, signal.CTRL_BREAK_EVENT)`. This is the nearest thing to `SIGTERM` on win32 and
   it reaches the group. It only works if the child was created with that flag — so the flag is
   part of `spawn_to_file`'s Windows branch, not an afterthought at cancel time.
2. **Forceful, after a grace period:** kill the **tree**, via a Job Object
   (`TerminateJobObject`) or `taskkill /T /F /PID <pid>`. A Job Object is the more correct
   mechanism because membership is inherited and cannot be escaped; `taskkill /T` walks a
   snapshot of the tree and can miss a process spawned during the walk.

**The test must assert the tree died, not the parent.** Spawn a child that itself spawns a
grandchild holding the worktree open, cancel, then assert *by independent observation* that no
descendant survives — the same standard D-18 sets for job execution (`ps`-equivalent, never the
runner's own log). `job-cancelled`'s payload must record **which stage ended it** and the real
exit code, because a CTRL_BREAK exit and a TerminateProcess exit are different facts and the bus
carries facts.

### 17.2 Three more places the POSIX assumption is load-bearing

Named now so they are not discovered one at a time on the box:

- **`proc.pid_start` has no Windows branch.** There is no `/proc/<pid>/stat` and no
  `ps -o lstart=`. The win32 source is `Get-CimInstance Win32_Process -Filter "ProcessId=N"` →
  `CreationDate` (or `(Get-Process -Id N).StartTime`). Without it there is no reuse-proof claim
  identity on Windows, which is the whole basis of at-most-one-attempt (§4.3).
- **`labels.run_probes` pins `/bin/sh -c`, which does not exist.** Today `Popen` raises `OSError`
  there and every probe "honestly fails" — meaning **every job carrying `requires:` is refused on
  a Windows runner.** That is safe but useless; the Windows branch needs `cmd /c` (or
  `powershell -NoProfile -Command`), chosen explicitly and documented, not silently.
- **`spawn_to_file` uses `start_new_session=True`**, which is POSIX-only. Its Windows counterpart
  is `CREATE_NEW_PROCESS_GROUP` (plus a Job Object if we go that route), and the log-file-from-
  the-first-instant rule (§4.3) still applies — adoption depends on it on every platform.

*Since (noted 2026-11-30): Windows sessions run through psmux, a tmux-compatible multiplexer, and a runner
with neither tmux nor psmux is the jobs-only shape; the sentence below is this section's original scope.*
Sessions stay out of scope on Windows: no tmux, so `os=windows` is **jobs-only** (§13), and
`willow-toolbox` is the concrete `os=windows` requester case in the plan — the same box also
needs Premiere, which is why the bootstrap block reports whether it is installed.

## 15. Definition of done, per builder

1. Every signature in your section exists with that exact name and arity.
2. `python3 -m unittest discover -s tests -t .` passes from the repo root.
3. Your tests cover the negative cases named in your section, not just the happy path.
4. No test writes outside a `mkdtemp()`.
5. Module docstrings say *why* the design is what it is, citing D-numbers where they apply.
6. Report: what you built, what you tested, what you could not verify locally and why.
