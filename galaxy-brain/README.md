<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="branding/derived/wordmark-dark.png">
    <img src="branding/derived/wordmark-light.png" alt="Galaxy Brain" width="360" height="72">
  </picture>
</p>

<p align="center"><b>Run headless agent and command jobs on whichever of your machines actually
fits the work — then get the plain truth about what ran.</b></p>

<p align="center">
A job names what it needs from a machine — <code>os=windows</code>, <code>docker=true</code>, a
probe that must exit 0 — and Galaxy Brain places it on a machine that has it, runs it in an
isolated git worktree, and reports back over an append-only event bus. One attempt per job.
No retries, no live migration, no reconciliation loop deciding things behind your back.
</p>

<p align="center">
<a href="https://github.com/craigjmidwinter/galaxy-brain/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/craigjmidwinter/galaxy-brain/actions/workflows/ci.yml/badge.svg?branch=main"></a>
<a href="https://github.com/craigjmidwinter/galaxy-brain/actions/workflows/ci.yml"><img alt="Python 3.8+" src="https://img.shields.io/badge/python-3.8%2B-blue"></a>
<a href="docs/INSTALL.md"><img alt="Platform: macOS | Linux | Windows (experimental)" src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows%20(experimental)-lightgrey"></a>
<a href="#status"><img alt="Status: pre-1.0" src="https://img.shields.io/badge/status-pre--1.0-orange"></a>
<a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue"></a>
</p>

> **Windows: experimental.** galaxy-brain's own suite has no tolerated failure on Windows CI; six brainstem suites
> still fail there, by name in [tools/windows-baseline.json](../tools/windows-baseline.json) (the baseline file at
> 2026-11-30; 17 of 45 when the ratchet was set, CI run 39997382739, 2026-10-23). The CI cell blocks only on new
> breakage; feature by feature: [docs/WINDOWS.md](../docs/WINDOWS.md); see also [INSTALL.md §6](docs/INSTALL.md) and
> katra `windows-portability-of-brainstem`.

---

## What this is safe for, and what it is not

Read this before you run it. It is two mechanical properties, not a maturity disclaimer, and
neither is fixed by the test count further down.

**SAFE: a single operator, on machines they own and trust.** That is the design point. Every
machine in the fleet belongs to you, every job you post is one you wrote or approved, and the
LAN between them is one you control.

**NOT SAFE: any machine you share with someone whose code you would not run as yourself.**
Not a multi-tenant orchestrator, not a CI runner for untrusted pull requests, not a shared
build box. Two reasons, both structural:

1. **Jobs run unsandboxed, as you.** A job gets an isolated git worktree — which is isolation
   of the *filesystem workspace*, not of the process. It runs with your uid, your PATH, your
   credentials on that machine. There is no container, no seccomp, no user separation. A job
   that can run `rm` can run it anywhere you can.

2. **The bus is not a trust boundary.** Authorization is checked when you post through the CLI,
   **not on the bus file**, which has no write authentication at all. Any process running as
   your uid can append a well-formed `job-queued` event straight to the JSONL and get it
   claimed and executed fleet-wide. This was demonstrated, not theorised: a reviewer forged one
   to prove it.

The practical rule: **do not run untrusted prompts, or untrusted code, on a machine that shares
this bus.** An agent job that is itself the untrusted thing is the case to think hardest about,
because it is the one this tool makes easy.

These are disclosed limitations of the current design, not bugs with open tickets. They are
listed again in [Security posture](#security-posture) with the enforcement roadmap, and they are the reason
[Status](#status) says pre-1.0. If your situation needs either property fixed, this is not the
tool for that situation yet.

---

**Galaxy Brain — named against its own better judgment.** "Galaxy brain" is internet shorthand
for a take so overconfident it left orbit. This tool's entire personality is the opposite: one
attempt per job, no retries, no live migration, and a Status section (below) that leads with
what is *not* built. The joke gets told once; the rest of this document just states numbers.

Every command output on this page was produced by actually running that command. The mix, since
it matters more than a single date: the installer transcript, `gb preflight`, `gb selftest` and
the suite counts were re-run **2026-08-25**; most of the rest on **2026-08-21**; and the
cross-machine blocks on **2026-08-17/08-18**, by an earlier session on real, separate machines
that later passes had no second machine to reproduce. Each block says which. Nothing here is
staged, and anything a pass could not verify is stated as an open question, not a quiet
success.

## Why this exists

Every job scheduler that matters was built for a fleet of identical, disposable Linux boxes.
That description fits none of the machines a solo developer actually owns. A MacBook has no
container runtime worth the name — Docker on a Mac is a Linux VM, so anything that needs the
real macOS (Premiere automation, a Keychain-backed credential) cannot run in it. A Windows box
needs the native OS for the same reason. And the machine that should run an overnight batch is
whichever one happens to still have its lid open, which is not a scheduling policy, it is luck.

Galaxy Brain borrows Kubernetes' *vocabulary* — labels, selectors, kill-and-respawn instead of
migrate — and rejects its *implementation*. There is no container runtime underneath, because
the whole point is running work on machines that cannot be pods. A **conductor** places each job
by matching its selectors against a hand-maintained inventory; a **runner** on the machine that
won the match claims it, runs it in a disposable git **worktree**, and appends the outcome to an
append-only **bus** — a job queue that is a text file, not a service. Placement happens once, at
dispatch. Nothing watches a job afterward and reschedules it: if a runner dies mid-job, the job
is not retried. When that runner's daemon starts again it reports the job `job-failed`, citing the
dead pid as evidence (or adopts the child if it outlived the daemon); until then the job simply
stays claimed. That is because ephemerality here means "the
spec is enough to start again," and restarting is a decision a person makes, not something a
control loop does behind your back.

## See it running

Real, dated, cross-machine — captured by an earlier session on 2026-08-17 across a laptop
(conductor) and a Proxmox VM (`host-e`, Ubuntu 24.04), which this solo pass has no second
machine to re-run. `docs/QUICKSTART.md` §6 has the full transcript; this is the load-bearing
middle of it, quoted verbatim:

```
$ fabric post --repo /home/you/proof-repo-1 \
    --ref 7c8f2ad33d185ba91fb71864462af5d1ea6a20ac \
    --prompt "Create a file named output.txt whose contents are exactly: OK" \
    --select os=linux --artifact output.txt --timeout 300
queued  20260817-233749-1dcb55 -> host-e

$ fabric job 20260817-233749-1dcb55          # run on host-e, the runner that claimed it
state       done
assignee    host-e
done        {"outcome": "done", "exit_code": 0, "duration_s": 10,
             "artifact": "output.txt", "artifact_bytes": 2,
             "artifact_sha256": "565339bc4d33d728..."}

$ scp host-e:.../output.txt .  &&  shasum -a256 output.txt   # verified on the laptop
565339bc4d33d728...  output.txt          # == the sha256 host-e reported over the bus
```

A job posted on the laptop was claimed and executed on the VM, wrote its artifact, reported
`job-done` back over the bus, and the file's bytes were independently verified where the job
was posted — over a plain LAN, one shared bearer token, no tunnels. (Command names in that
transcript are `fabric`/`fabricd`, the pre-rename binaries; today's equivalents are `gb`/`gbd`.
The one shared bearer token was that run's model; today each peer holds its own per-node
credential and the shared token is refused by default — Quickstart step 4.)

What *this* pass could re-run, solo, on one machine, today (2026-08-25):

```
$ python3 -m unittest discover -s tests -q
[... 1501 tests ...]
Ran 1501 tests in 47.290s

OK (skipped=1)
```

```
$ bin/gbd --selftest
ok    routing table is exactly CONTRACT §10.1, every route GET-only
ok    the table's method set is exactly {GET}
ok    the bind guard refuses public and unspecified addresses
ok    live process: every route x every non-GET method -> 405
ok    the suite's fast route and auth assertions
PASSED: 5 check(s), 0 failure(s)
```

```
$ bin/gb selftest
PASS dispatch.queued        20260825-052147-a1759b -> selftest
PASS spec.roundtrip         the queued payload re-parses as a spec
PASS placement.unassigned   no runner satisfies os=nonexistent-os
PASS cancel.requested       job-cancel-requested (never 'cancelled': it flows by pull)
PASS bus.isolated           job-queued,job-unassigned,job-cancel-requested in /var/.../fabric-selftest-o0h58nxw/events.jsonl

selftest passed (nothing was written outside the temporary directory)
```

Galaxy Brain itself has no GUI to screenshot — the cockpit's UI is Brainstem's, in
`../brainstem/web/ui/`, and it consumes this layer's bus and GET routes. Terminal captures are the honest
analogue of screenshots here.

## What it does

- **A job queue that is a text file.** The bus is `events.jsonl`, appended forever and read by
  byte offset over `GET /api/bus?from=<n>`. Not a broker, not a database, no rotation — the
  maintainer's own production bus measures 6.8 MB, four days after the first proof went green
  (measured 2026-08-21, `~/.cockpit/events.jsonl` — that path rather than `~/.fabric` is
  deliberate: the **default** state dir shares the cockpit's bus when the machine has a
  `~/.cockpit`, decided once per process (`bus.bus_path`), so job events land where the
  cockpit already reads them, while any **custom** `GB_STATE` keeps its bus to itself. This line
  called it a known bug until 2026-08-25; it was one, and it was fixed on 2026-08-21 — see
  [Status](#status)). Rotation is forbidden by design, not merely unimplemented.
- **Placement by capability label, once, at dispatch.** Runners advertise labels
  (`os=linux,docker=true`); a job carries selectors that must all match, plus an optional
  `--requires <cmd>` probe the runner itself runs before claiming. One machine wins the claim —
  the claim *is* the mutual exclusion. Nothing re-places a job afterward.
- **One runner per machine, hosting two things.** Headless agent/command jobs in throwaway
  worktrees, and long-lived tmux **fabric sessions** whose output is streamed read-only —
  attach is opening a byte-offset stream, detach is closing it. Both are proven, not just
  tested in isolation: session creation was end-to-end verified on `host-e`
  (`session-requested → session-started → stream`, CONTRACT §16.28).
- **Agent-agnostic by construction.** A prompt job names its `agent:` (`claude` by default,
  `codex`, or the next kind — one registry entry); placement refuses a runner where that agent
  is absent or unauthenticated, naming the reason. See
  [docs/CONCEPTS.md §12](docs/CONCEPTS.md).
- **LAN-primary, pull-only.** A `gbd` binds a LAN address it has declared in
  `trusted-networks`; peers read each other's bus directly over the LAN, gated by a per-node
  bearer credential (each peer's own; only its hash travels). No public port — see [Transport](#transport-your-lan-not-a-tailnet)
  below. Jobs arrive by the runner *pulling*, and every one of the runner's HTTP routes is
  GET-only: the process answers a non-GET verb with 405 on all ten of them (measured by
  `gbd --selftest` above), so no request *to* a runner starts work. That is not the same as
  safe. **Known issue, under repair ([SECURITY.md](../SECURITY.md)):** a machine sends its credential before checking who answered at a peer's address, so a server there can capture it. It cannot hand a runner work: a runner runs a job only when the conductor it pinned has signed it. Until the fix ships, keep to one machine, or carry federation over SSH tunnels (or WireGuard, or Tailscale), and do not treat the LAN as a security boundary.
- **A CLI that runs local acts only.** `gb post`/`gb submit`/`gb cancel` are never
  network-exposed — the only conductor-side control is a human typing `gb` on that machine
  (CONTRACT §10.2).
- **Installed with one script per target**, no sudo, no network reached, and it **refuses to
  start anything** — a runner that cannot bind a declared address stays down and visible
  instead of flapping.

## Who it's for

- **A solo or small fleet running Claude Code (or Codex) jobs across machines that don't share
  a runtime.** You want a long batch job to land on the Linux box that's on all night, not the
  laptop whose lid is about to close, and you don't want to hand-pick the target every time.
- **Someone testing cross-platform software that needs a native OS, not a container.** getvect's
  engine suite needs a real Windows process tree (`npm ci`, native `node --test`) — WSL and
  Docker Desktop both paper over exactly the differences that matter. Posted from a Mac laptop,
  claimed and run on a real Windows 10 desktop, `77/77` passing, `test-report.txt` (15,198 B)
  produced and its `job-done` (with an `artifact_sha256`) federated back to the conductor's bus
  (`ROADMAP.md`, "WINDOWS PASS — GREEN 2026-08-18"; procedure in
  [docs/TASKS.md §14](docs/TASKS.md)).
- **Someone who wants a durable, queryable record of what ran where**, without adopting a
  message broker, a database, or a hosted CI product for work that isn't CI. The record is a
  file you can `grep`, a ten-route read-only HTTP API (`docs/API.md`), and eight read-only
  MCP tools an agent can query directly — real output, this machine, 2026-08-21:

  ```
  $ gb-mcp --list-tools
  {
    "count": 8,
    "readOnly": true,
    "tools": ["fabric_health", "fabric_preflight", "fabric_list_runners", "fabric_list_jobs",
              "fabric_get_job", "fabric_job_log", "fabric_list_sessions", "fabric_session_output"]
  }
  ```

  (Trimmed to the shape that matters — the real payload includes a full description and JSON
  schema per tool. Names still carry the `fabric_` prefix, same docs-rename lag as everywhere
  else. Full reference: [docs/MCP.md](docs/MCP.md).)

## Alternatives

Read this before adopting. Several of these are the *better* choice for what they're built for.

| Tool | Use it instead when |
| --- | --- |
| **Kubernetes** | You need real bin-packing or autoscaling across many identical Linux nodes, or overlapping job density on one box. Galaxy Brain refuses that model on purpose — a Mac or Windows machine can never be a pod, and placement happens once, never a reconciliation loop. If your `docker=true` Linux slice ever needs real scheduling, k8s slots in *under* one runner and nothing above it changes. |
| **Plain `ssh` + `tmux`** | You have one or two machines, are willing to pick the target by hand every time, and don't need a job's declared *needs* matched automatically or a durable append-only record of what ran where. Less to learn, nothing to install, no bus to reason about. |
| **GitHub Actions self-hosted runners / Buildkite / a CI product** | Your work *is* CI — build and test on every push — and you want a hosted queue and UI on stateless, disposable machines. Galaxy Brain is for long-running or interactive agent work on **your own specific, heterogeneous, stateful** boxes (the Mac with Premiere, the Windows box with the native toolchain), not CI shards. |
| **A cron entry on each machine** | The work doesn't care which machine it lands on, and you don't need capability-based placement or a bus recording what happened across machines. |
| **A message broker (Redis/RabbitMQ/SQS) + your own workers** | You need pub/sub, fan-out, or delivery guarantees beyond "the runner tails a file it trusts." Galaxy Brain's bus is deliberately the simplest thing that could record a claim: one file, one writer per machine, no server. |

## Install

There is no `brew`/`pip`/`npm` package yet — pre-1.0, source-only, install by clone + shell
script. **No sudo, no network reached, and nothing is started.**

### macOS / Linux

```sh
git clone https://github.com/craigjmidwinter/galaxy-brain.git galaxy-brain && cd galaxy-brain/galaxy-brain
sh install/install.sh          # this layer only; ../install.sh installs the whole stack
```

Real output, re-captured 2026-08-25 in a scratch prefix/state dir so nothing touched a real
machine (`--no-service`/`--no-preflight` used only to keep this block short — a normal run
leaves those in; paths elided to `.../`):

```
== checking python
ok   /opt/homebrew/bin/python3 is 3.14.7 (floor is 3.8 — the oldest runner measured runs 3.8.10)

== checking the source tree
ok   /Users/you/workspace/galaxy-brain has galaxybrain/ and bin/{gbd,gb,fab}

== state directory
ok   .../install-state exists (mode forced to 0700; contents untouched)
!! state is .../install-state, not the default ~/.fabric.
     The service definition carries it; the CLI does not. Add to your shell profile:
       export GB_STATE=".../install-state"

== installing code to .../install-prefix/lib/galaxybrain
ok   installed .../install-prefix/lib/galaxybrain

== linking entry points into .../install-prefix/bin
ok   .../install-prefix/bin/gbd -> .../lib/galaxybrain/bin/gbd
ok   .../install-prefix/bin/gb -> .../lib/galaxybrain/bin/gb
ok   .../install-prefix/bin/fab -> .../lib/galaxybrain/bin/fab
ok   .../install-prefix/bin/gb-mcp -> .../lib/galaxybrain/bin/gb-mcp

== PATH
!! .../install-prefix/bin is NOT on your PATH. `gb` and `gbd` will not be found by name.
     Add to your shell profile:  export PATH=".../install-prefix/bin:$PATH"

== service definition
skipped (--no-service)

== gb preflight
skipped (--no-preflight). Run it before you start the daemon:  gb preflight

== installed
  code     .../install-prefix/lib/galaxybrain
  bin      .../install-prefix/bin/{gbd,gb,fab}
  state    .../install-state (0700, contents untouched)
  python   /opt/homebrew/bin/python3 (3.14.7)
  service  skipped (--no-service)
```

The script then prints a "not done for you, on purpose" footer — identity, transport,
admission, credentials, conductor, start — each naming the human act it will not perform for
you. Read it; it is the real checklist.

Requirements: **python3 ≥ 3.8** is the declared floor (`host-a` runs 3.8.10), and the suite is
now actually exercised under a real 3.8 interpreter in CI — green (see [Status](#status)); `git`;
`tmux` for interactive sessions on Unix or psmux on Windows. No pip install or Python
third-party package is required at runtime or in the tests.

### Windows

Windows is an experimental interactive runner (`docs/WINDOWS.md` says, feature by feature, what works and what evidence backs it). psmux supplies the same tmux-compatible,
persistent attachable sessions used by Mind's Eye on Unix. A limited interactive-user
Scheduled Task supervises `gbd` and Brainstem without WSL; psmux sessions persist
independently and the conductor may live on another fabric node. The native path was exercised
on a Windows machine: command and Codex jobs, guarded LAN health/UI, exact session identity,
process-tree cancellation, daemon replacement, supervisor adoption, and NTFS ACL hardening
(`docs/WINDOWS.md` says which of these has a receipt; supervisor adoption has no row there).

```powershell
git clone https://github.com/craigjmidwinter/galaxy-brain.git galaxy-brain
cd galaxy-brain\galaxy-brain
powershell -ExecutionPolicy Bypass -File install\install.ps1
powershell -ExecutionPolicy Bypass -File install\install-windows-stack.ps1
```

Run the stack installer elevated once if it must create its LAN-scoped firewall rule; the
runtime Scheduled Task itself remains limited. Claude requires one interactive login per
machine and the fabric never copies that credential.

Full walkthrough, defects found, and the Scheduled-Task supervision model:
[docs/INSTALL.md](docs/INSTALL.md).

### Uninstall

```sh
sh install/install.sh --uninstall            # macOS / Linux — code, symlinks, service unit
```

**Never removes state** — your identity keypair, bearer token, admitted peers and job history
are not the installer's property. Windows uninstall (Scheduled Task + files) is documented in
[docs/INSTALL.md](docs/INSTALL.md); it has been run once on `host-d`, not independently
re-verified by this pass.

### Upgrade

Not yet documented or tested end to end (flagged honestly in
`docs/notes/PLAN-STANDARDS-PASS.md`, Leg G). `git pull && sh install/install.sh` re-links the binaries in
place; state is untouched either way. Treat this as reviewable, not guaranteed, until it is
written down properly.

## Quickstart

Steps 1–3 below were re-captured 2026-12-01 on a Linux VM, in a scratch `HOME` and state
directory (`GB_STATE`/`GB_BUS`) so nothing touched a real machine's `~/.fabric`; paths are
elided to `<state>` and `<home>`. On a fresh clone this is
under five minutes and ends in a guaranteed local success (`gb selftest`, step 3) with no second
machine required. Joining an *existing* fleet — the LAN declaration, admitting a peer, starting
the daemon — is the next section after that, and needs a second machine to be meaningful; its
commands are quoted from the real cross-machine run in [See it running](#see-it-running) and
[docs/QUICKSTART.md](docs/QUICKSTART.md).

**1. Install, then create this machine's identity** (~10s):

```
$ gb identity
fingerprint  SHA256:iZhoHmqH5oKHqfMDztdVEvAv8vaMFon5TghvFX9eIqo
scheme       ssh-ed25519
public key   <state>/peer/pub
private key  <state>/peer/key (never leaves this machine)
token        <state>/token (protection 0600, value not printed)
state        <state>
Give the fingerprint and your label claims to the other machine's operator out-of-band; admission is a human act there (C-6).
```

An ed25519 keypair, a fingerprint (safe to share — it's a public-key hash, not a secret), and a
32-random-byte shared token (0600, never printed), which a peer accepts only while the legacy
switch is on; the per-node credentials of step 4 are what a default install uses. Run once per
machine.

**2. `gb preflight` — read what this machine is still missing** (~1s):

```
$ gb preflight
gb preflight — 2026-12-01 10:40:07Z (state <state>)
PASS python           3.12.3 at /usr/bin/python3 (>= 3.8)
PASS git              /usr/bin/git
NOTE transport        loopback-only (no trusted-networks declared) (not a failure: one machine running local jobs needs no declared network. To let other machines on your LAN reach this one, add the LAN's CIDR (for example 10.255.1.0/24) to the trusted-networks file in the state directory; see docs/INSTALL.md)
PASS bind             127.0.0.1 (loopback default; a LAN peer binds its declared trusted-networks address)
PASS claude           <home>/.npm-global/bin/claude (not executed here)
FAIL agent-auth       no credentials file at <home>/.claude/.credentials.json and no Keychain item (Claude Code-credentials) -> run `claude` once on this machine to log in. Galaxy Brain never copies an agent's login between machines
NOTE admitted-peers   none yet: <state>/admitted-peers (loopback-only, no other machine) (not a failure on one machine. When you add a second one, run `gb admit <fingerprint> <name>` after checking its announce bundle yourself)
NOTE runners          none yet: <state>/runners (loopback-only, one machine) (not a failure on one machine. When you add a second one, create it with one `<fingerprint> <name> <k=v,k=v>` line per verified machine)
NOTE conductor        absent: <state>/conductor.json (correct on the conductor's own machine [...] On a RUNNER this absence instead means it tails no conductor and will run nothing [...])
PASS token            <state>/token present, mode 0600 (value not read)
NOTE runner.env       absent: <state>/runner.env (normal until a job needs a third-party token; create it 0600 when a job needs a `needs:` name)
PASS loopback-trust   off (no <state>/loopback-trusted): loopback confers no identity
PASS tmux             /usr/bin/tmux — attachable sessions available
PASS bus-capacity     0 B (warn at 1.0 GiB, hard at 4.0 GiB)
PASS bus-split        one bus: <state>/events.jsonl
NOTE service-unit     no unit installed at <home>/.config/systemd/user/fabricd.service (nothing supervises the daemon; you start gbd by hand and it does not survive a reboot. install.sh writes one)

1 finding(s) to fix: agent-auth
  - agent-auth: run `claude` once on this machine to log in. Galaxy Brain never copies an agent's login between machines
```

`preflight` names the exact human action for every `FAIL`, and is safe to run before any
network exists at all — this machine, alone, reports `NOTE transport loopback-only`, not an
error. `PASS`/`NOTE`/`FAIL` are load-bearing distinctions: a `NOTE` is information whose
correctness depends on your role (`conductor` absent is *right* on a solo/conductor machine and
*wrong* on a runner waiting for one — the line says both). The one `FAIL` above is the scratch
`HOME`'s: it has no Claude login, so Claude jobs would not be placed here; on a machine where you
have run `claude` once, that line passes and a lone machine has nothing to fix. (In the
2026-08-25 capture `admitted-peers` and `runners` were `FAIL`s on one machine; they are `NOTE`s
now.)

**3. Guaranteed visible success, no second machine required** (~1s):

```
$ gb selftest
PASS dispatch.queued        20261201-104007-1f9762 -> selftest
PASS spec.roundtrip         the queued payload re-parses as a spec
PASS placement.unassigned   no runner satisfies os=nonexistent-os
PASS cancel.requested       job-cancel-requested (never 'cancelled': it flows by pull)
PASS token.rotate           ensure_token is idempotent, rotate_token is not; value absent from the summary; /tmp/fabric-selftest-.../
PASS identity.rotate        SHA256:SCToEyiha3OTy0bD0XIN40tITuObLSmNySko9pCrjsw -> SHA256:i+LAgw68MbEq+t0l9HcekVT1tS1HDun+Tl9JJ2FlT3Q, 2 file(s) moved aside, a live pair in place
PASS identity.rotate.warns  the rotation names the step that actually revokes access
PASS bus.isolated           job-queued,job-unassigned,job-cancel-requested in /tmp/fabric-selftest-.../events.jsonl

selftest passed (nothing was written outside the temporary directory)
run `gb preflight` for what this machine is still missing
```

This dispatches a real request → placement → spec → `job-queued` round trip, plus a negative
placement case, a cancel request, and a token and identity rotation, entirely inside a temp directory it deletes afterward —
your real bus is never touched, which is the whole point of a diagnostic.

**4. Join a second machine** (needs one). Admission is a human act on both machines: each
gives the other a per-node credential, and only its hash travels. These are the commands a default
install accepts (the older shared-token form, `gb conductor set --token-stdin`, is refused unless
you switch the legacy token back on); the exact flow was rehearsed on two state directories and is
scripted in `tools/timed_a3b.sh`. Full transcript of the first cross-machine
run: [docs/QUICKSTART.md](docs/QUICKSTART.md).

```sh
# both machines, after `gb identity` on each: your LAN CIDR makes it a LAN peer
echo 192.168.0.0/16 > ~/.fabric/trusted-networks

# on the conductor, after copying the runner's fingerprint out of band
gb admit SHA256:<runner-fingerprint> <runner-name> --yes
# bearer=lan-http lets the daemon send its bearer to this runner over plain HTTP, in CLEARTEXT:
# only on the trusted LAN you listed in trusted-networks. Without a bearer= label the runner is
# listed but never contacted.
echo "SHA256:<runner-fingerprint> <runner-name> os=linux,host=<runner-lan-ip>,bearer=lan-http" >> ~/.fabric/runners

# on the runner: admit the conductor, record it, and make the runner's credential for it
gb admit SHA256:<conductor-fingerprint> <conductor-name> --yes
# the same line for the conductor in THIS machine's runners file (host= must equal the --host
# below), so the runner can pull the conductor's bus; the same cleartext, trusted-LAN-only rule
echo "SHA256:<conductor-fingerprint> <conductor-name> os=linux,host=<conductor-lan-ip>,bearer=lan-http" >> ~/.fabric/runners
gb conductor set --name <conductor-name> --host <conductor-lan-ip> --port 8787 \
    --fingerprint SHA256:<conductor-fingerprint>
gb peer-token create --for <conductor-name>      # prints: gb peer-token accept <name> sha256:<hash> ...

# on the conductor: accept that hash, then make its credential for the runner
gb peer-token accept <runner-name> sha256:<hash from the runner> --role runner
gb peer-token create --for <runner-name>         # prints the hash for the runner to accept

# on the runner: accept the conductor's hash
gb peer-token accept <conductor-name> sha256:<hash from the conductor> --role conductor

# start each daemon on its own declared LAN address
gbd --bind <this-machine-lan-ip> --port 8787 --foreground
```

The name in each `accept` is the name the receiver admitted the sender under, which can differ from
the sender's own hostname that `create` prints.

**5. Post a job** — from the conductor, once a runner is up and admitted:

```sh
gb post --repo /path/to/a/local/git/repo --ref <full-40-hex-sha> \
    --select os=linux --artifact output.txt --timeout 300 \
    --prompt "Create a file named output.txt whose contents are exactly: OK"
```

`--repo` must already be a git directory **on the runner** — Galaxy Brain never clones a URL for
you (measured: a URL fails with `worktree failed: repo is not a directory`,
[docs/TASKS.md](docs/TASKS.md)). Watch the result with `gb job <id>`, or, for command jobs on a
remote runner, `docs/TASKS.md §14` has the full seed → post → collect recipe this pass used to
verify getvect's suite on `host-d`.

## Declare a project (GitOps style)

Commit a `.fabric.yml` next to your code and bring its sessions up with `gb up`; `gb down` ends them. Start from
[examples/fabric.yml](examples/fabric.yml), and rehearse with `gb up --dry-run`, which writes nothing.

- `gb up` twice leaves **one** live session: the runner refuses a name that is already live.
- A **job** in the file is posted again by every `gb up`, under a new job id, so `up` is not idempotent for jobs.
- `gb down` ends this machine's sessions labelled with the project and exits 0 when there are none.

[tools/j1_up_down.sh](../tools/j1_up_down.sh) runs the whole sequence in a scratch directory (its own state, a loopback
daemon, a private tmux server) and CI runs it on every push to `main`, on every pull request, and when `release.yml` calls it. Every key of the file, and `gb up`'s flags: [docs/CLI.md](docs/CLI.md#the-project-files-keys).

## Configuration & usage reference

There is no config file to write for the common path — identity, `trusted-networks`, `runners`
and `admitted-peers` (all shown above) *are* the configuration, and every one of them is a
plain text file `gb preflight` will tell you is missing. Full command reference (every
subcommand, every flag, exit codes, real captured output): **[docs/CLI.md](docs/CLI.md)**.

| Document | Read it when |
| --- | --- |
| [docs/QUICKSTART.md](docs/QUICKSTART.md) | You want the full, real, cross-machine transcript this README's Quickstart condenses. |
| [docs/CONCEPTS.md](docs/CONCEPTS.md) | You've never seen this system: job, runner, claim, worktree, federation, and exactly where the k8s analogy breaks. No code required. |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | You want the shape of the whole thing — modules, the dispatch path end to end, why each boundary is where it is. |
| [docs/INSTALL.md](docs/INSTALL.md) | You're deploying to a specific target: darwin, linux, or Windows. What the installer refuses to do, and why. |
| [docs/CLI.md](docs/CLI.md) | Every `gb`, `gbd` and `fab` subcommand, every flag, exit codes, real output. |
| [docs/EVENTS.md](docs/EVENTS.md) | You're writing a bus consumer: line format, every state, every payload, offsets, cursors, mirroring. This is what the cockpit UI consumes. |
| [docs/API.md](docs/API.md) | You're calling a runner over HTTP: ten routes, all GET, every parameter/header/status/error body. |
| [docs/ATTACH.md](docs/ATTACH.md) | You want to watch something run: the two kinds of attach, the ring buffer's real limits, why no route accepts input. |
| [docs/MCP.md](docs/MCP.md) | You want an agent to query the fabric as tools over stdio: eight read tools, no write tools. |
| [docs/ERRORS.md](docs/ERRORS.md) | Something failed and the message needs decoding. |
| [docs/CONTRACT.md](docs/CONTRACT.md) | You're changing the code. Every module signature, every invariant, §16's rulings. Authoritative over everything above. |
| [ROADMAP.md](ROADMAP.md) | What's done, proposed, or blocked, with dates. |

**Notes that bite people:**

- **Four docs quote pre-rename captures, and say so at the top of the file.** The rename landed
  in code on 2026-08-21 (`galaxybrain` package, `gb`/`gbd`/`gb-mcp` binaries, `GB_STATE`/`GB_BUS`
  env vars, with `FABRIC_STATE`/`FABRIC_BUS` still accepted as a fallback). The docs' prose is
  `gb`/`gbd` throughout; what still reads `fabric`/`fabricd` is **quoted output** in
  `docs/CLI.md`, `docs/INSTALL.md`, `docs/ERRORS.md` and `docs/QUICKSTART.md` — captures from
  2026-08-17, left unedited because rewriting measured output to match a later build is how a
  document starts lying about what it measured. Each of those four says so in its own preamble.
  Read `gb` for `fabric` inside a capture; typing the old name gets you a `command not found`.
- **`--repo` is always a runner-local path, never a URL.** The fabric has no clone step.
- **A job's ref must be a full 40-hex sha that already exists in the seeded repo** — a branch
  name is refused at parse (`spec.py`).
- **`gb job <id>` and `gb logs <id>` read *this machine's* records only.** For a job that ran on
  a remote runner, query that runner's own `GET /api/jobs/<id>` (bearer token) instead.
- **The bind guard has no override, anywhere, on purpose.** A machine whose only address is
  public (a cloud box) cannot be made to serve by any flag — that is the design, not a bug to
  route around.

## Transport: your LAN, not a tailnet

**Known issue, under repair ([SECURITY.md](../SECURITY.md)):** a machine sends its credential before checking who answered at a peer's address, so a server there can capture it. It cannot hand a runner work: a runner runs a job only when the conductor it pinned has signed it. Until the fix ships, keep to one machine, or carry federation over SSH tunnels (or WireGuard, or Tailscale), and do not treat the LAN as a security boundary.

Settled 2026-08-17 after three review rounds (`CONTRACT.md` §16.1). Two earlier designs were
superseded and are kept in the contract only for the record: an SSH-reverse-tunnel-to-a-
rendezvous-host model (§16.1-SSH) and a Tailscale/tailnet-only model (§16.1-OLD). **Neither is
current.** `docs/INSTALL.md` keeps both under "Historical", marked superseded.

What's actually true today: each `gbd` binds a LAN address it has declared in a
`trusted-networks` file; peers read each other's bus directly at that address, gated by a per-node
bearer credential (`gb peer-token create` on the sender, `accept` of its hash on the receiver; private to its
owner, never logged or printed by any route; the older shared token is refused unless switched back on). No TLS, no
mutual pinning — that cost is stated, not hidden, in `docs/API.md` §3. The bind guard refuses
public and link-unspecified addresses **in code, with no flag anywhere that overrides it**,
because the machine that needs the fabric most (an always-on box with a public IP) is exactly
the one machine that must never serve one on the open internet. Reaching the LAN from outside
it — roaming, a laptop away from home — is **your own WireGuard**, into the LAN you already
trust; Galaxy Brain neither installs nor manages it.

Both directions, with an example address: `/api/health` is the one anonymous route (a liveness
probe that lists the routes), and every other route refuses a caller with no bearer:

```
$ curl -s -o /dev/null -w 'HTTP %{http_code}\n' http://10.255.1.20:8787/api/health   # no bearer
HTTP 200
$ curl -s -o /dev/null -w 'HTTP %{http_code}\n' http://10.255.1.20:8787/api/jobs     # no bearer
HTTP 401
$ curl -s -o /dev/null -w 'HTTP %{http_code}\n' -H "Authorization: Bearer $CRED" \
    http://10.255.1.20:8787/api/jobs                                                  # per-node credential
HTTP 200
```

The two no-bearer answers were re-run 2026-12-01 against a scratch `gbd` on loopback, which a
loopback caller does not change (it confers no identity). On the 2026-08-17 run `/api/health`
itself still required the token.

## Security posture

**Read this first: the bus is not a trust boundary.** Authorization lives in one place —
`dispatch.place` checks that a job's `requester` is well formed — `"conductor"`, or a session
subject that the admission envelope authorised at post time — but that check runs when a job is
*posted through the CLI*, not on the bus file itself. The bus is an ordinary
append-only text file with no write authentication, and a job runs as a native OS process in a
git worktree with **no sandbox, no resource limits** (this is the deliberate phase-1 design, not
an oversight). So **any process that can write `~/.cockpit/events.jsonl` — including a `claude -p`
job already running on the conductor — can append a well-formed `job-queued` line naming any
admitted runner and get it executed fleet-wide.** The practical rule: **do not run untrusted
prompts, or code you would not run yourself, on a machine whose bus your fleet shares.** Real
enforcement (privilege separation, per-job sandboxing) is unbuilt and tracked; until it exists,
the single-UID trust model is the boundary. This is what the admission-envelope work
(`envelope.py`) calls "a cooperative bound, not a security boundary."

The properties that *are* enforced in code, verified by this pass's own read with file:line
evidence, zero escalations:

- **Every one of the runner's 10 HTTP routes is GET-only and non-mutating** — a pull model, so no
  request to a runner can start work (what it pulls is the known issue at the top of
  [Transport](#transport-your-lan-not-a-tailnet)) (`api.ROUTES`, `api.ALLOWED_METHODS`, and
  `RunnerHandler`'s single 405 sender; `gbd --selftest` checks the live process answers every
  route × every non-GET method with 405).
- **The credential whitelist never leaks a value** into the bus, an exception, a log line, or
  `/api/health` (`creds.py`; `tests/test_creds.py`
  `test_missing_name_raises_with_the_name_and_no_value` is one of the assertions).
- **Bearer auth is constant-time and socket-peer based** — never trusted from a spoofable header
  (`hmac.compare_digest` in `transport.token_ok` and `transport.resolve_bearer`'s lookup;
  `RunnerHandler._principal` and `_from_loopback`; `tests/test_api.py`
  `test_a_spoofed_x_forwarded_for_does_NOT_grant_loopback`).
- **The bind guard refuses unspecified/globally-routable addresses before the allowlist is even
  consulted**, with no hostname resolution in the path (`transport.is_allowed_bind`).
- **Path containment** on every user-supplied path — `ref` is constrained to 40 hex characters
  so it cannot smuggle a git flag or shell metacharacter (`spec.SHA_RE`); `prompt_file` and
  `artifact` are refused if absolute or containing `..` (`spec._relative_path_problems`) and
  `prompt_file` is checked against the worktree's realpath (`runner.default_argv`); `job_id` is
  guarded against path traversal (`claim._safe_job_id`).
- **One documented, deliberate exception**: `requires:` probes run through `/bin/sh -c` /
  `cmd /c` by design (`labels.py`) — functionally `shell=True`. It is not treated as a hidden gap: a spec
  author with the standing to append `job-queued` already has arbitrary execution on the fleet
  via `command:` or `claude -p`, so the probe shares that same trust boundary rather than
  widening it.
- **One known, disclosed leak surface, not a bug**: `GET /api/jobs/<id>/log` serves a job's raw
  stdout/stderr to any bearer holder, and CONTRACT §16.20 rules against redacting it — a
  cockpit that cannot show why a job failed is not visualization, and partial redaction buys
  false confidence. The boundary is the bearer token and the LAN, not the file's 0600 mode. Read
  it before piping a job's output somewhere it shouldn't go.

## Architecture / layout

```
galaxybrain/        the library: spec, placement, claim, worktree, runner, api, transport,
                     sessions, creds, preflight, envelope, federation, dispatch, cloud/,
                     tui/ (the fab client) and more (CONTRIBUTING.md has the full list)
bin/gb               conductor-side CLI (local acts only — posting is never network-exposed)
bin/gbd              the runner daemon
bin/gb-mcp           the MCP server over stdio (8 read tools, no write tools)
bin/fab              the fab TUI — a k9s-style, read-only, stdlib-curses client of the API
install/             install.sh (darwin, linux), install.ps1 and the Windows stack scripts,
                     service definitions
tests/               the full suite, stdlib unittest, no third-party dependencies
docs/                CLI, API, EVENTS, CONTRACT, INSTALL, and the rest (docs/README.md)
branding/            BRAND.md, contrast.py, mark/wordmark SVGs, build.py, and the seven
                     rasters it generates in derived/ (mirrored into site/assets/brand/)
```

Requirements to run any of it: **python3 ≥ 3.8** (declared floor; see the CI caveat in
[Status](#status)), `git`, and `tmux` if you want fabric sessions. Zero third-party imports
across `galaxybrain/` and `bin/` — verified by grep this pass, which is also why there is no
lockfile: there is nothing to lock.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) has the conventions, the invariants a PR must not break and
the repo layout. The short version:

```sh
python3 -m unittest discover -s tests -q     # the whole suite (242 s on an 8-core VM, 2026-11-29; see Status)
ruff check --config ruff.toml .              # lint; CI runs it in its own job
sh tests/install_guard.sh                    # the installer's own guard — laptop-local, NOT run by CI
```

New behavior needs a test whose name says what it guarantees — a reader should be able to tell
what the project claims just from the test names, per this repo's own standard.

## Status

**Pre-1.0, and this section leads with what is not built rather than what is.**

Not yet true, stated plainly:

- **Three releases so far: `v0.1.0` (2026-12-07), the first public one, `v0.2.1` and `v0.3.0`.** The tag `v0.2.0` has no
  release. It is pre-1.0, and
  [STABILITY.md](../STABILITY.md) says what a 0.x version does and does not promise. The
  history before it is private (see the root [CHANGELOG.md](../CHANGELOG.md)).
- **CI runs the full suite on a real Python 3.8 interpreter** (a `python:3.8` container) and on
  3.12 and 3.14, all on Linux, with `ruff` in its own job — so
  the declared **3.8 floor is actually exercised**, not just asserted (an earlier CI run exposed a
  genuine argparse bug under 3.8 and a self-test that mis-parsed `match` under <3.10; both fixed
  2026-08-21). **macOS and Windows are not CI cells** (a cost ruling, 2026-12-03): macOS runs
  by hand on a maintainer's Mac and Windows as job scripts on a real Windows host
  ([docs/CI.md](../docs/CI.md)). The TUI defect this bullet used to name —
  `REP_SAFE_FALLBACKS` listing `xterm-256color`, which declares `rep` on modern ncurses — is
  fixed: the list is now only entries measured `rep`-free on macOS and Linux, and
  `test_fallbacks_are_genuinely_rep_free_in_the_live_terminfo_db` passes.
- **The rename's fleet cutover is done; a few live identifiers stay by design.** The GitHub repo
  is now `galaxy-brain` (the old `skein`/`agent-fabric` URLs redirect) and all three runners are
  redeployed on `gb`/`gbd`/`gb-mcp`. Deliberately UNCHANGED, because a rename must never break a
  running fleet: state directories are still `~/.fabric` and the bus is still `~/.cockpit`; the
  launchd/systemd unit names, `fabricd.log`, and the Windows `ProgramData\agent-fabric` path are
  live identifiers on already-deployed machines (`docs/notes/PLAN-RENAME-GALAXY-BRAIN.md` §2). `GB_STATE`
  falls back to `FABRIC_STATE` then `~/.fabric`, so nothing is broken by the retained names — just
  not yet fully tidy.
- **The `bus_path()` isolation bug is fixed** (2026-08-21, `97bb0e1`, from the private development history) — this bullet described it
  as open for four days after it was closed, which is worth saying rather than quietly deleting.
  It was real: `bus_path()` fell back to the live `~/.cockpit` bus whenever that directory
  existed, even with `GB_STATE` pointed elsewhere, and an earlier ergonomics pass's test daemons
  wrote 9 phantom `runner/*` lines into the maintainer's bus that way. The bus is append-only, so
  those 9 lines are still there and always will be. A non-default state dir now keeps its bus
  inside itself; the default (`~/.fabric`, what the conductor sets) still shares the cockpit's
  bus deliberately, on a machine that has a `~/.cockpit`. The fix shipped without a test, so both halves are now pinned in
  `tests/test_bus_durability.py` — verified to fail against the pre-fix code.
- **Windows is interactive through psmux; Unix uses tmux.** Native command and Codex
  jobs and a persistent Codex conductor are proven on `host-b`. On a Windows machine whose
  cached Claude login has expired, Claude placement is refused until a human logs in
  interactively.
- **No package is published anywhere** — no `pip`, no Homebrew tap, no signed binary. Install is
  clone + shell script only.

Built and proven, with dates, not adjectives:

- **4100 tests pass** on this machine today (`python3 -m unittest discover -s tests -q`,
  a 6-core VM under Python 3.12.3 on 2026-12-25, 8 skips) — job spec/validation, placement, claiming, worktree isolation, the runner loop, crash
  reconciliation and adoption, the GET-only HTTP surface and its bind guard, the `gb` CLI, the
  MCP read tools, `gb preflight`, and the darwin/linux installer.
- **The first cross-machine proof is green** (2026-08-17): a job posted on a laptop was claimed,
  executed and its artifact verified on a separate Proxmox VM runner, over a plain LAN, with the
  auth boundary measured both directions (401 without the token, 200 with it). Full transcript:
  [See it running](#see-it-running).
- **A third live runner, Windows, is proven for command jobs**: `host-d` (Windows 10,
  `win-runner`) ran getvect's engine suite end to end — `77/77` tests passing,
  `test-report.txt` produced, its `job-done` (with `artifact_sha256`) federated back to the
  conductor and the hash re-verified independently (`ROADMAP.md`, 2026-08-18).
- **The conductor is also a runner.** A machine with no `conductor.json` tails its own local bus
  and claims jobs matching its own fingerprint — proven with a `--select os=darwin` job claimed
  and run by the laptop itself, no federation involved (`ROADMAP.md`, 2026-08-18).
- **Fabric sessions are proven end to end**, not just tested in isolation:
  `session-requested → session-started → stream` verified live on `host-e`.
- **The `fab` TUI is built and judge-passed** — a k9s-style, stdlib-`curses`, read-only client
  of the API (runners/jobs/sessions/peers, freshness, `--once/--json`), rebuilt to beat real
  `k9s` in blind side-by-side judging, deployed to the laptop and `host-e`. POSIX-only.
- **The security posture above is verified, not asserted** — see
  [Security posture](#security-posture) for the file:line evidence and the pass's own zero-
  escalation sweep result.

## License & credits

**[MIT License](LICENSE)**; the copyright line is in that file. Use, modify, and redistribute freely; the
only condition is that the copyright notice and permission notice travel with copies or
substantial portions. No warranty.

Zero third-party runtime dependencies — `galaxybrain/` and `bin/` are Python standard library
only, verified by grep this pass. The test suite adds none either. `branding/BRAND.md` names
the intended typefaces (Space Grotesk, IBM Plex Mono, both SIL OFL 1.1) for the mark and
wordmark; the font files and their license text are not vendored (there is no
`branding/fonts/`), though `branding/build.py` and the rasters it generates have landed.
