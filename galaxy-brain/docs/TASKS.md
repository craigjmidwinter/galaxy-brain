# Tasks — how to do one thing with Galaxy Brain

Fifteen procedures. Each is one goal, with its prerequisites, numbered steps you can paste, and
a **success criterion that is a specific observable** — not "no error". A task guide whose test
is the absence of a traceback has not told you whether the thing worked.

This document does not explain what a job or a runner *is* — that is
**[CONCEPTS.md](CONCEPTS.md)**. It does not enumerate flags — that is **[CLI.md](CLI.md)**. It
tells you the order to do things in and how to know you are done.

## Read this first: what is not possible today

> **CORRECTION (2026-08-21).** The paragraphs below describe the fleet as measured on the
> **morning** of 2026-08-17, hours before the first proof went green, and are kept for the
> record. Since then: three runner daemons run for real (`laptop`, `host-f`, `host-e` —
> LAN-primary transport, no Tailscale involved, per the §16.1 transport ruling), jobs are
> claimed/executed/logged daily, federation mirrors runner events back to the conductor's bus,
> and both agent and command jobs have completed end to end. The table and each task's first
> line below say what main does (re-checked 2026-12-01); the 2026-08-17 paragraphs that follow
> are the morning's record. One correction to task 5's
> prerequisites: `--repo` must be a git directory **local to the runner** — Galaxy Brain never
> clones URLs (measured 2026-08-19: a URL repo fails with `worktree failed: repo is not a
> directory`). For the working seed→post→collect procedure, see
> [task 14](#14-run-a-one-off-command-job-on-a-remote-runner-seed--post--collect).

Phase 1's code is built and tested. The **fleet** is not yet in the state the code needs.
Measured 2026-08-17 on the two real machines:

* **Neither machine has Tailscale installed.** `tailscale` is not on PATH and neither has a
  `100.64.0.0/10` address. So `gbd` cannot bind, and no runner daemon can serve or be
  reached.
* **No runner daemon has ever run**, so no job has ever been claimed, executed, or logged.
* **Session creation is wired** (CONTRACT §16.28), as of 2026-08-17 — the earlier text here said
  it was not, and that gap is closed. `gb session request` appends `session-requested` to the
  conductor's own bus and the runner that is tailing validates it and calls `sessions.create()`,
  which emits `session-started`. **But no runner daemon has ever run**, so today no session has
  ever been created and there is still nothing to attach to. That is the bullet above, not a
  session-specific gap. Two limitations are permanent rather than pending: a **jobs-only install
  has no tmux and therefore no sessions** (CONTRACT §13, OQ9; Windows has since gained sessions
  through psmux), and **`gb attach`
  prints the ssh command and never executes it** (CONTRACT §7).
* **Nothing mirrors anything.** `federation.mirror_once` and `mirror_loop` likewise have no
  production caller — only tests. The daemon never federates, so a conductor **cannot currently
  see a remote runner's events on its own bus at all.** Also a wiring gap. Verified 2026-08-17.

That morning, four of the thirteen tasks then written could not be started at all (6, 7, 9,
10), and four more (1, 3, 4, 8) completed their local step while its effect could not be
observed. **Nothing here is written in the aspirational present tense.** Where a step's effect
could not be observed, that is stated at the step.

| # | task | completable today? |
|---|---|---|
| 1 | [Install a runner on a new machine](#1-install-a-runner-on-a-new-machine) | **yes**, including starting the daemon, once `trusted-networks` is declared |
| 2 | [Generate this machine's identity](#2-generate-this-machines-identity) | **yes** |
| 3 | [Admit a peer](#3-admit-a-peer-c-6) | **yes**, including the connection it authorizes |
| 4 | [Point a runner at its conductor](#4-point-a-runner-at-its-conductor) | **yes**, the record and the pull it enables |
| 5 | [Post a job](#5-post-a-job) | **yes** — it queues; the assigned runner claims it when it next tails this bus |
| 6 | [Watch a job](#6-watch-a-job) | **yes** |
| 7 | [Read a job's log](#7-read-a-jobs-log) | **yes** |
| 8 | [Cancel a job](#8-cancel-a-job) | **yes** — the request here; the kill is the runner's, when it tails the request |
| 9 | [Attach to a session read-only](#9-attach-to-a-session-read-only) | **yes**, on a runner with tmux |
| 10 | [Attach interactively as a human](#10-attach-interactively-as-a-human) | **yes**, on a runner with a matching session |
| 11 | [Provision `runner.env` for a job that needs a credential](#11-provision-runnerenv-for-a-job-that-needs-a-credential) | **yes** |
| 12 | [Recover a runner that will not start](#12-recover-a-runner-that-will-not-start) | **yes** — this is today's actual state |
| 13 | [Diagnose a job stuck unassigned](#13-diagnose-a-job-stuck-unassigned) | **yes** |
| 14 | [Run a one-off command job on a remote runner](#14-run-a-one-off-command-job-on-a-remote-runner-seed--post--collect) | **yes** — proven procedure, 2026-08-19 |
| 15 | [Seal and archive the bus at the capacity line](#15-seal-and-archive-the-bus-when-it-reaches-the-capacity-line) | **yes** — and every mirror of this machine will stop, by design |

## Conventions for every task below

**Know which machine you are on.** Almost every mistake in this document's subject matter is a
command run on the wrong box. Each task states its machine as **[conductor]** or **[runner]**.
The conductor is where you sit and where `gb post` runs; a runner is a machine that
executes jobs. One machine can be both.

**`GB_STATE` defaults to `~/.fabric`** (`FABRIC_STATE` is accepted as a fallback name for the
same variable). Every command below reads and writes there unless
you set it. If you are testing, export it somewhere disposable *before* the first command
(see [CLI.md §0.4](CLI.md#04-environment-variables)). The read-only commands `jobs`, `job`,
`logs` and `sessions` create nothing there: a fresh state directory is still empty after all four.

**Commands are written as the installed names** `gb` and `gbd`. From a checkout, prefix
with `python3 bin/`.

---

## 1. Install a runner on a new machine

**Machine:** [runner] — the new one.

**Completable today, including step 8** — this task has run for real on all three current
machines. Step 8, starting the daemon, only succeeds once a `trusted-networks` file declares
this machine's LAN CIDR (CONTRACT §16.1); without it `gbd` refuses to bind anything but
loopback. The installer knows this and deliberately leaves the service **written but not
loaded** for exactly that reason: a runner that cannot bind must stay down and visible rather
than flap.

**Prerequisites**

* python ≥ 3.8 on the target (3.8 is the floor; the oldest runner measured runs 3.8.10).
* `git` on the target — every job runs in a git worktree, so a runner without git runs nothing.
* The checkout present on the target (scp it, or clone it there).
* No sudo. The installer needs none and uses none.
* For a machine that should host attachable sessions, `tmux` (psmux on Windows). Without it the
  machine is the supported **jobs-only** shape, which preflight labels rather than fails.

**Steps**

1. Read what the installer will and will not do:

   ```
   sh install/install.sh --help
   ```

   It never downloads anything, never installs Tailscale or node, never starts the service, and
   never modifies anything under `$GB_STATE` except creating the directory at 0700.

2. Install:

   ```
   sh install/install.sh
   ```

   Defaults: code and symlinks under `$HOME/.local`, state at `$HOME/.fabric`. Override with
   `--prefix DIR`, `--state DIR`, `--python PATH`. For Windows use
   `install/install.ps1` (and `install-windows-stack.ps1` for the interactive stack) and see
   **[INSTALL.md](INSTALL.md)** §6.

3. Confirm `~/.local/bin` is on your PATH, then check the binary resolves:

   ```
   gb --version
   gbd --version
   ```

4. Create this machine's identity — see [task 2](#2-generate-this-machines-identity). The
   installer deliberately does not do this: the fingerprint it prints is the thing you carry
   out-of-band, and that is a sitting, not a side effect.

5. Declare this machine's LAN. **This is the operator's own act** and no script may do it,
   because it is a trust boundary, not a config default:

   ```sh
   echo 192.168.0.0/16 > ~/.fabric/trusted-networks   # your actual LAN CIDR
   ```

   Reaching that LAN from somewhere else is your own existing WireGuard, set up independently
   of Galaxy Brain (CONTRACT §16.1) — there is no tailnet step here.

6. Point the runner at its conductor — see
   [task 4](#4-point-a-runner-at-its-conductor).

7. Run the check that makes the install honest:

   ```
   gb preflight
   ```

   Fix every `FAIL` line. Each one names the action; `NOTE` lines are supported configurations
   and are not faults.

8. **Only once preflight is clean**, load the service the installer wrote.

   darwin:

   ```
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.galaxybrain.fabricd.plist
   launchctl print gui/$(id -u)/org.galaxybrain.fabricd
   ```

   linux:

   ```
   systemctl --user daemon-reload
   systemctl --user enable --now fabricd
   systemctl --user status fabricd
   ```

   (The systemd unit keeps its pre-rename name, `fabricd.service`, on purpose — see §2 of
   `docs/INSTALL.md`. It runs the `gbd` binary.)

   On linux also enable lingering, or the unit dies at logout — on a headless runner you are
   not logged in most of the time, so this is not optional:

   ```
   loginctl enable-linger $(id -un)
   loginctl show-user $(id -un) --property=Linger    # expect Linger=yes
   ```

**Success looks like**

* `gb preflight` exits `0` and prints `all required checks pass on this machine`.
* `gbd --selftest` prints `PASSED: 5 check(s), 0 failure(s)`.
* After step 8, `GET http://<this-runner>:8787/api/health` returns `200` with
  `"methods": ["GET"]` (see [API.md](API.md)), and `$GB_STATE/fabricd.log` has a startup
  line rather than a bind refusal.

**Not success:** the installer exiting `0`. It exits `0` even with preflight findings, on
purpose — "the copy worked" and "this machine is ready" are different facts, and conflating them
is what §13 exists to prevent.

---

## 2. Generate this machine's identity

**Machine:** [runner] or [conductor] — every machine in the fleet needs one, once.

**Completable today.** Exercised 2026-08-17.

**Prerequisites** — the code installed, or a checkout. Nothing else; this is offline.

**Steps**

1. Run it:

   ```
   gb identity
   ```

   This is the one mutating diagnostic: it **creates** the ed25519 keypair and the 32-byte
   bearer token if they are absent. It is kept out of `preflight` for that reason — a check that
   creates what it checks passes the second time for the wrong reason.

2. Copy the `fingerprint` line. That string, and nothing else, is what the other machines'
   operators need.

3. Confirm it is stable and that the token is 0600:

   ```
   gb identity --json
   gb preflight
   ```

**Success looks like**

* `gb identity` printed a `fingerprint  SHA256:…` line, a `public key` path, a
  `private key` path, and `token  …/token (protection 0600, value not printed)`.
* A **second** run prints the **same** fingerprint — it did not rotate the key.
* `gb preflight`'s token line reads
  `PASS token  <path>/token present, mode 0600 (value not read)`.

Real output:

```
$ gb identity
fingerprint  SHA256:StvjuAozqr3m4mdszT9e9C4R2Yo/59d4qu9RPskFt68
scheme       ssh-ed25519
public key   /tmp/gb-doc3/peer/pub
private key  /tmp/gb-doc3/peer/key (never leaves this machine)
token        /tmp/gb-doc3/token (protection 0600, value not printed)
state        /tmp/gb-doc3
Give the fingerprint and your label claims to the other machine's operator out-of-band; admission is a human act there (C-6).
```

**What this does not do.** It prints no secret — not the token, not the private key. There is no
flag that would. It does not announce anything to anyone: carrying the fingerprint to the other
machine is a human step, deliberately.

---

## 3. Admit a peer (C-6)

**Machine:** [conductor] and [runner] — admission is per-machine and both sides need it.

**Both the write and what it authorizes are completable today.** Verifying that an admitted
peer can now authenticate, and that a removed one is refused, needs two daemons reachable over
the trusted LAN — exercised as part of the 2026-08-17 first proof (`docs/QUICKSTART.md`).

**This is the operator's own act and is never delegated.** Admitting a peer admits a keyboard-adjacent
surface. That is why the command confirms, and why it refuses to proceed unattended.

**Prerequisites**

* The other machine's fingerprint, carried **out-of-band** — not fetched, not announced. If you
  received an announce bundle, verify it by hand first: `ssh-keygen -lf <pub>` prints the same
  string the other machine's `gb identity` printed.
* Its short machine name, `[A-Za-z0-9._-]`, 64 chars or fewer.

**Steps**

1. Have the fingerprint from the out-of-band channel and the fingerprint from
   `ssh-keygen -lf <pub>` in front of you. Compare them **character by character**. This is the
   whole gate: the failure it exists to prevent is admitting the wrong machine after a
   copy-paste, and the only defence is a human comparing two strings on purpose.

2. Admit:

   ```
   gb admit SHA256:<fingerprint> <name>
   ```

   It prints the fingerprint and name back and waits. Type `yes` to proceed; anything else,
   EOF, or Ctrl-C aborts and writes nothing.

3. Confirm the file:

   ```
   gb peers
   ```

4. Repeat on the **other** machine, with **this** machine's fingerprint. Admission is not
   symmetric and is not transitive.

**In a scripted install** where the fingerprint was already verified by a human, pass `--yes`.
Without a tty and without `--yes`, the command refuses — silence is not consent:

```
$ gb admit SHA256:fakefingerprintfakefingerprintfakefinger sandbox
about to admit this peer to /tmp/gb-doc3/admitted-peers:
  fingerprint  SHA256:fakefingerprintfakefingerprintfakefinger
  name         sandbox
Verify it against the out-of-band announce bundle (`ssh-keygen -lf <pub>` prints the same string). This admits a keyboard-adjacent surface — C-6 is your gate, not a daemon's.
gb admit: refusing to admit without confirmation in a non-interactive shell. Re-run with --yes if you have already verified the fingerprint.
```

**Success looks like**

* `admitted SHA256:… as <name>` on stdout, exit `0`.
* `gb peers` lists that name and fingerprint.
* `gb preflight`'s line reads `PASS admitted-peers  <path>: N admitted` — where before it
  read `FAIL admitted-peers   missing:` or `has no admitted peers` (or, on a machine with no
  `trusted-networks`, `NOTE admitted-peers   none yet:`, which is not a failure on one machine).
* A `peer-admitted` event is on this machine's bus.

**To un-admit, revoke** — see [Revoke a node](#revoke-a-node) below.

### Give each peer its own credential

Admission says who a machine is; what it presents on the wire is a **per-node credential**, one per
direction (auto-join R1). The machine that will present a secret makes it, and only its hash
travels:

1. On the **sender** (the machine that will call the other): `gb peer-token create --for <peer>`.
   It prints a `gb peer-token accept <this machine> sha256:<hex> --role <role>` line and never the
   secret.
2. On the **receiver**: run that line. `--role conductor` only for the machine that conducts this
   one; everything else is `runner` (reads `/api/health` and `/api/bus` only).
3. Repeat in the other direction.

The hash is not a bearer, so the line may be carried by a gb job, the bus, or chat.

**Until every machine has one, the shared token still works** while `legacy-token-ok` exists in
the state directory. A node upgrading from pre-M1 code switches it on by itself on its first
`gbd` start or `gb` command (once, recorded by `legacy-switch.init`); `gb peer-token legacy on`
does it by hand. `gb peer-token legacy off` switches it off only
when the last 24 h show no legacy use and a per-node success from every admitted or inventoried
machine; when every machine is off, delete every `token` file.

* **Scope:** every machine on the shared token, including any interim node admitted while the
  migration runs (the studio-lights Pi, if it is admitted). Deleting the last `token` file is
  what makes losing such a node no longer a fleet-wide rotation.
* **Deadline:** every `token` file is deleted within **14 days** of the conductor running
  per-node credentials. A machine not migrated by then is revoked and rejoined, not waited for.
* **Caveat while any switch is on:** a machine holding the shared token, even one already
  revoked, can still present it to a receiver whose switch is on, and so can still report
  addresses there under today's rules. `gb revoke` cuts that only after the receiver's switch-off
  or a shared-token rotation.

### Revoke a node

```
gb revoke <name|fingerprint>
```

It does not confirm — this fails in the safe direction, and a gate on closing a door is a gate that
gets skipped when speed matters. It removes the peer's `peer-tokens` line (kept as a tombstone, so
a later use is reported as reuse), its `admitted-peers` line and its `runners` line, deletes this
machine's own secret for it, and appends `peer-revoked`. Its **next request is refused**, with no
restart. It exits `1` if nothing names the peer. It does not kill a job already running there; the
output lists any such job as orphaned. `gb remove <fingerprint>` is the old name and does the same.

**A common confusion worth stating.** `admitted-peers` and `runners` are two different files
doing two different jobs. `admitted-peers` says who may authenticate. `runners` says what the
fleet is and what each machine can do. Admitting a machine does **not** make it eligible for
jobs; see [task 13](#13-diagnose-a-job-stuck-unassigned).

---

## 4. Point a runner at its conductor

**Machine:** [runner]. **Not the conductor** — the conductor pulls nobody, and having no
conductor record there is correct.

**Both the record and the pull it enables are completable today**: verifying that the runner
actually tails that bus needs a reachable conductor over the trusted LAN, exercised as part of
the 2026-08-17 first proof.

Until this record exists, the runner serves health and its own bus and **runs nothing** — while
looking identical to a runner whose daemon is broken. `gb preflight` says so in one line,
which is the difference.

**Prerequisites**

* The conductor's short machine name.
* Its **loopback or LAN** address (a CIDR declared in `trusted-networks`). A routable address
  outside that is refused at write time, because
  writing this file is the moment a public address becomes a standing instruction to send a
  bearer there.
* The conductor's fingerprint, from `gb identity` there, compared out of band.
* The conductor already admitted here (task 3): `gb peer-token create --for <name>` refuses a
  name that is not in `admitted-peers`, `peer-tokens` or `runners`.
* For brainstem on this machine, the conductor's line in this machine's `runners` file with a
  `bearer=lan-http` label whose `host=` equals the `--host` below (the galaxy-brain README's
  Quickstart step 4 has the line): brainstem's stemd reads that label before it sends a bearer
  over plain HTTP. `gbd`'s own pull presents the per-node credential of step 2 and does not read
  the label.

**Steps**

1. Write the record:

   ```
   gb conductor set --name cockpit --host 10.255.1.10 --fingerprint SHA256:<conductor-fingerprint>
   ```

2. Make this machine's per-node credential for the conductor. Only its hash travels:

   ```
   gb peer-token create --for cockpit
   ```

   It prints the line to type **on the conductor**:
   `gb peer-token accept <this runner's name> sha256:<64 hex> --role runner`. The secret stays in
   this machine's `peer-creds/`; it is never printed.

3. Confirm:

   ```
   gb conductor show
   ```

4. Re-run `gb preflight` and check the `conductor` line.

**The older shared-token form** (`printf '%s\n' "$TOKEN" | gb conductor set ... --token-stdin`) is
refused by a default install; it works only while the legacy switch (`legacy-token-ok`) is on, and
there is no `--token` flag at all, deliberately: a value in argv is in `ps` output and in your
shell history.

**Success looks like** (captured 2026-11-30 in a scratch state directory; the fingerprint shortened)

```
$ gb conductor show
path         <state>/conductor.json (mode 0600)
name         cockpit
address      127.0.0.1:8787
fingerprint  SHA256:HbA6...
credential   per-node, peer-creds for SHA256:HbA6... (value not printed)
```

* Exit `0` — `conductor show` exits `1` when the record is absent or has problems, so the exit
  code alone is a usable check.
* `mode 0600`, and `credential per-node ... (value not printed)`.
* `gb preflight` reads
  `PASS conductor  <path> -> cockpit at 127.0.0.1:8787, per-node credential present (value not read), …`.

**What this does not do.** No announce, no fetch, no DNS lookup: it is local configuration and
nothing else. A **hostname** is written as given and is *not* resolved here — the boundary is
applied to every resolved address at fetch time instead. An **IP literal** outside loopback and
every CIDR declared in `trusted-networks` is refused immediately:

```
$ gb conductor set --name cockpit --host 8.8.8.8
gb conductor set: refused, nothing written
  - host 8.8.8.8 is not loopback and not inside a declared trusted network (~/.fabric/trusted-networks): the bearer token is a symmetric secret sent in cleartext, so pointing a runner at that address would hand it to the path (PROPOSALS §3.1)
```

**Never hand-edit `conductor.json`.** Unknown keys are refused rather than ignored, so a typo'd
`hostname:` is a runner that pulls nothing — and `conductor show` is what tells you:

```
problem: unknown key 'hostname': a conductor record carries name, host, port, token, fingerprint (and optionally url)
problem: host is required (or url): a record with no address is a runner that pulls from nowhere
```

Rewrite it with `gb conductor set`, which validates before it writes.

---

## 5. Post a job

**Machine:** [conductor]. Posting is a local act with no network route at all (CONTRACT §10.2).

**Completable today** — a post really does place a job and really does append `job-queued`.
The assigned runner's daemon claims it when it next tails this bus. Posting and running are
separate facts and this task only covers the first.

**Prerequisites**

* At least one machine in `$GB_STATE/runners` whose labels satisfy your selectors. **There
  is no command that writes this file** — it is hand-edited on purpose (D-20): a machine is in
  the fleet because a human verified it. One line per machine:

  ```
  <fingerprint> <name> <k=v,k=v>
  ```

  e.g. `SHA256:abc… host-a os=linux,docker=true,host=10.255.1.20`. A line with fewer than two
  fields is **silently skipped**, so if a machine you added does not show up in `gb runners`,
  the line is malformed.

* That machine **admitted** here as well (task 3). Once any peer is admitted, placement refuses
  a machine that is in `runners` but not in `admitted-peers`: nothing that is not admitted can
  claim from this bus.

* For an **agent** job (a `--prompt`), the assigned runner's `/api/health` reachable from here
  (its address is the `host=` or `url=` label on its `runners` line) and its agent logged in.
  `gb post` fetches that health and judges the target's own agent auth before placing; if it
  cannot fetch it, the post is refused (see [task 13 (d)](#13-diagnose-a-job-stuck-unassigned)).
  A command job (argv after `--`, task 14) needs no agent auth.

* A **full 40-hex commit sha**. Resolve it yourself:

  ```
  git -C <repo> rev-parse <branch>
  ```

  A branch is refused. It would make D-18's "the checked-out commit equals the spec's ref" a
  tautology that passes while proving nothing.

* A git directory **local to the runner** (Galaxy Brain never clones a URL; see task 14), and
  a relative artifact path the job must produce.

> **`/srv/git/agent-fabric.git` below is the example repo from the 2026-08-17 capture, not a
> path you should use.** Substitute the bare repo your own runner can reach. Whether that
> particular repo still exists under that name on the server is **unverified from here** —
> CONTRACT §0.4 forbids this repo connecting to `host-a`, so it is recorded as unchecked
> rather than asserted either way. The `gb post` invocation is what the step is teaching; the
> path is filler.

**Steps**

1. Check the fleet the conductor believes in:

   ```
   gb runners
   ```

2. Resolve the sha:

   ```
   SHA=$(git -C /srv/git/agent-fabric.git rev-parse main)
   ```

3. Post:

   ```
   gb post \
     --repo /srv/git/agent-fabric.git \
     --ref "$SHA" \
     --prompt 'report only: summarise the repo' \
     --artifact out/report.md \
     --select os=linux \
     --timeout 600
   ```

   Repeat `--select` for each requirement; **all** must match. Use `--prompt-file
   prompts/report.md` instead of `--prompt` for a prompt that lives in the repo at that ref —
   the path is worktree-relative and is **not read locally**. Add `--needs GITHUB_TOKEN` for a
   credential the job requires (a **name**, never a value — see
   [task 11](#11-provision-runnerenv-for-a-job-that-needs-a-credential)), and `--requires
   'command -v docker'` for a probe the runner must pass before claiming.

4. Record the `job_id`. You need it for [watching](#6-watch-a-job),
   [logs](#7-read-a-jobs-log), and [cancel](#8-cancel-a-job).

**Success looks like** (a command job, captured on main 2026-12-01 in a scratch state directory)

```
$ gb post --repo /srv/git/agent-fabric.git --ref 0000000000000000000000000000000000000000 --artifact out/r.txt --select os=darwin -- echo hi
queued  20261201-082453-95dd0e -> sandbox
  spec_sha256 fe31cf0750a83a530000dbacb772d125295b413b1364861331e587cba9079213
  bus         /tmp/gb-doc3/events.jsonl
  auth        command job runs a declared argv, not an agent; no agent auth required
```

An agent job prints the same lines, with `auth` saying how the target's own `/api/health` was
judged.

Concretely, all four of:

* the first word is `queued`, and a machine name follows the arrow;
* the exit code is `0` — an unassigned job exits `1`;
* a `spec_sha256` was printed, which means the bound spec re-parsed as a valid spec;
* a `job-queued` line naming that `job_id` is the last line of the bus file.

**Read the `auth` line rather than skipping it.** For an agent job it is the verdict on the
**assigned runner's** agent auth, from that runner's own `/api/health`, fetched by `gb post`
before placing (CONTRACT §16.14). There is no flag to skip it, and a health that cannot be
fetched is a refusal, never an approval.

**If it says `unassigned`, the job is not queued and will never run.** Exit code `1`, a
`job-unassigned` event recorded, and nothing executing. Go to
[task 13](#13-diagnose-a-job-stuck-unassigned).

**What posting does not do.** It does not push anything to any runner — the runner *pulls*. It
does not let you choose the machine (`placement` chooses; there is no `--assignee`). `gb post` posts as the conductor. A session posts as itself
(`fsession/<runner>/<name>`) only through `gb submit`, where the admission envelope decides what
it may ask for (`galaxybrain/envelope.py`, CONTRACT §4.1).

---

## 6. Watch a job

**Machine:** [runner] for records, [conductor] for the bus.

**Completable today**, once a runner daemon has claimed the job.

**The trap this task exists to remove:** `gb jobs` on the **conductor** lists nothing, even
seconds after a successful `post`, and that is correct. It reads
`$GB_STATE/jobs/*.claim` — the *runner's* files — not the bus. Real capture, taken
immediately after two successful queued posts on the same machine:

```
$ gb jobs
no jobs on this machine (/tmp/gb-doc3/jobs)
```

Claim and done records are read instead of the bus because they are written **first** — the done
record lands before the result event (CONTRACT §4.3) — so they are never behind the bus, and a
machine that could not reach the bus still knows what it did.

**Prerequisites**

* The `job_id` from `gb post`.
* For steps 1–2, shell access on the machine that was assigned the job.
* For step 3, HTTP access to the runner over the trusted LAN with a credential it accepts as
  your conductor (task 4), or the conductor's bus.

**Steps**

1. On the **assigned runner**, list what it has:

   ```
   gb jobs
   ```

   Columns are `JOB`, `STATE`, `ASSIGNEE`, `LOG BYTES`. `STATE` is the done record's outcome if
   the job finished, `claimed` if it is running, `unknown` if neither record exists.

2. On the same machine, get one job in full:

   ```
   gb job <job_id>
   ```

   Note `pid` **and** `pid_start`: a bare pid is not an identity, so Galaxy Brain records both.

3. From anywhere, poll the **runner's own** read-only routes:

   ```
   GET http://<runner>:8787/api/jobs
   GET http://<runner>:8787/api/jobs/<job_id>
   ```

   See **[API.md](API.md)**. Both are GET; nothing you can send to a runner causes execution or
   mutation.

   **The conductor's bus has the runner's events too**, a poll later: on the conductor (the
   machine with no `conductor.json`) `gbd` mirrors each runner's bus into its own
   (`federation`; `gbd --no-mirror` turns it off), so `job-claimed` and the terminal `job-*`
   event appear there under `session: job/<id>` (**[EVENTS.md](EVENTS.md)**). The records on
   the runner are still the first place a fact lands.

**Success looks like**

* `gb jobs` on the assigned runner shows a row for your `job_id` with a non-empty
  `ASSIGNEE`, and `LOG BYTES` **increasing** between two runs while the job is live.
* `gb job <job_id>` exits `0` and shows `state claimed` with a `pid` and a `pid_start`.
* On completion, `state` becomes the done record's outcome and a terminal `job-*` event for that
  id is on the bus.

**Not success:** `gb job` exiting `1` with "no records" — that means this machine never
claimed the job. Either you are on the wrong machine, or nothing claimed it (task 13).

---

## 7. Read a job's log

**Machine:** [runner] — the one that ran the job; or, from the conductor,
`GET http://<runner>:8787/api/jobs/<job_id>/log` with a conductor credential (**[API.md](API.md)**).

**Completable today.** The captures below were taken against a log file placed in a scratch
state by hand (re-taken on main 2026-12-01): the commands, offsets and byte counts are real, but
no `claude` job produced that text.

**Prerequisites**

* The `job_id`, and shell access on the assigned runner.
* Nothing else — the log is a plain file at `$GB_STATE/jobs/<job_id>.log`, mode 0600.

**Steps**

1. Read it from the beginning:

   ```
   gb logs <job_id>
   ```

   The byte range is printed to **stderr**, so piping stdout gives you exactly the log bytes.

2. Resume from where you stopped. There is no `--follow`; pass the previous end offset:

   ```
   gb logs <job_id> --from 13
   ```

3. For a machine consumer, take the offset from the JSON rather than parsing the stderr line:

   ```
   gb logs <job_id> --json
   ```

   `next` is the offset to pass as the following `--from`.

**Success looks like**

```
$ gb logs 20260817-171200-7e27ff
starting job
reading the repo
wrote out/report.md
-- /tmp/gb-doc3/jobs/20260817-171200-7e27ff.log bytes 0..50
```

```
$ gb logs 20260817-171200-7e27ff --from 13
reading the repo
wrote out/report.md
-- /tmp/gb-doc3/jobs/20260817-171200-7e27ff.log bytes 13..50
```

* Exit `0`, and the stderr footer's second number equals the file's current size.
* Two successive reads with `--from` set to the previous `next` produce no duplicated and no
  skipped bytes.

**Failure looks like** exit `1` and `cannot read <path> (errno 2)` — the log does not exist,
which on the assigned runner means the job was never claimed here.

**Understand what you are printing.** This is the one command that can print a value which
leaked into a job's output. The child's output must be a file from the first instant (CONTRACT
§4.3) or adopting a running child after a daemon restart is unimplementable, and PROPOSALS §2.3
names that file as the single surface where a credential can linger. It is 0600, it stays on the
machine that ran the job, and no route serves it. Printing it locally is the operator reading their own
file — but it is still the one place to be careful about who is looking at your terminal.

---

## 8. Cancel a job

**Machine:** [conductor].

**Completable today.** The request is this machine's; the kill is the assigned runner's, when
its daemon tails the request.

**Prerequisites** — the `job_id`. Nothing else; this is a local append.

**Steps**

1. Request cancellation, with a reason that will make sense in six months:

   ```
   gb cancel <job_id> --reason 'superseded by the rerun'
   ```

2. Confirm the request is on the bus (the last line names the file it was appended to).

3. Watch for the runner's own answer. **This command's job is done when the request is
   recorded**; whether the child died is the runner's fact to report, as a `job-cancelled`
   event. Follow it with [task 6](#6-watch-a-job).

**Success looks like**

```
$ gb cancel 20260817-171445-7bbd48 --reason 'no longer needed'
requested  20260817-171445-7bbd48
  requested, not cancelled: the runner emits job-cancelled after it acts (cancellation flows by pull — D-10)
  recorded    job-cancel-requested on /tmp/gb-doc3/events.jsonl
```

* The first word is `requested`. It is **never** `cancelled` — that would be a verdict about a
  process on another machine, sourced from the party that cannot observe it.
* Exit `0`.
* The job is actually stopped only when a `job-cancelled` event for that id appears, or
  `gb job <job_id>` on the runner shows a terminal state.

**What cancel does not do.** There is no `--force`, no `--kill`, and no `--wait`. Cancellation
flows **by pull**, exactly like dispatch: the runner sees the request while tailing and kills
the child itself. There is deliberately no cancel route on a runner — "no inbound route can
cause execution or mutation" (D-10) is worth more than the seconds a push would save.

Note also that cancel validates the id's **shape**, not its existence: it will record a request
for a well-formed id that was never posted. A malformed one is refused:

```
$ gb cancel not-a-job-id
gb cancel: not a job id: 'not-a-job-id' — expected <yyyymmdd>-<hhmmss>-<6 hex> as printed by `gb post`
```

---

## 9. Attach to a session read-only

**Machine:** any — this is an HTTP read against a runner.

**Completable today** on a runner with tmux and a `trusted-networks` declared. Session creation
is wired (CONTRACT §16.28): `gb session request <name> --select k=v` appends
`session-requested` to the conductor's bus, and the runner that is tailing validates the spec,
checks `needs:`, runs `requires:` and calls `sessions.create()`, which emits `session-started`.
Step 1 returns an empty list on a runner with no daemon running, or none started yet — not a
sign of misconfiguration by itself.

One thing about step 1's emptiness that stays true regardless: a **jobs-only install (no tmux,
or no psmux on Windows) hosts no sessions at all** (CONTRACT §13), and this lists only what
**that** machine created.

**Prerequisites**

* A runner with `gbd` serving, reachable over the trusted LAN.
* A credential that runner accepts (a per-node credential, task 3). Loopback confers no
  identity unless that runner has `loopback-trusted` set
  (**[MIGRATION-loopback-identity.md](MIGRATION-loopback-identity.md)**).
* A live gb session — ask for one with `gb session request <name> --select k=v` on the
  conductor, then wait for that runner's next tail. The outcome printed there is **"requested",
  never "started"**: nothing is pushed to a runner, and `session-started` is the runner's event
  to emit on the machine that actually has the tmux server. If nothing can take it, the request
  is recorded as `session-unassigned` and the command exits `1`; if the runner will not start it,
  the runner records `session-refused`. Neither is `session-ended` — that state means a session
  that really ran (**[EVENTS.md §6](EVENTS.md)**).

**Steps**

1. Find the session:

   ```
   GET http://<runner>:8787/api/sessions
   ```

   Or, on the runner itself, `gb sessions`. Note that this lists **Galaxy Brain's own
   records**, not the tmux server's sessions: a session with no record is not a Galaxy Brain session,
   and a daemon that enumerated a human's tmux fleet would be one careless line from acting on
   it. On a machine with no tmux the answer is an empty list, not an error — that is the
   supported jobs-only shape.

2. Open the stream, resuming by byte offset:

   ```
   GET http://<runner>:8787/api/sessions/<name>/stream?from=<offset>
   ```

3. Keep the offset you were given and pass it next time. Same cursor discipline as the bus and
   as `gb logs`.

**Success looks like** a `200` with session output in the body and an offset you can resume
from, where a second request with that offset returns only bytes you have not seen. Exact
parameters, headers, status codes and the ring buffer's real limits — including the measured
`pipe-pane` startup gap — are in **[API.md](API.md)** and **[ATTACH.md](ATTACH.md)**.

**What this is not.** It is **not** interactive. No route accepts input; there is no way to type
into a session over any network path Galaxy Brain provides. This is observation. To interact, you
are the one at the keyboard — [task 10](#10-attach-interactively-as-a-human).

Do not confuse this with `gb attach`, which prints an ssh command and is that other task.

---

## 10. Attach interactively as a human

**Machine:** [conductor] to get the command; then your own terminal.

**Completable today**, on a runner that has an actual session for the printed command to find.
`gb attach` printing the command is pure string building — it reads no state, asks no daemon
anything, and **never executes what it prints** (CONTRACT §7); that last part is the design and
is not going to change. Running the command against a runner with no matching session connects
and then fails to find it.

**Prerequisites**

* The runner's name as **your ssh** will resolve it, and your ssh keys working to that host.
  This is your own credentialed access, not Galaxy Brain's — Galaxy Brain has no part in it.
* The session name.
* If Galaxy Brain's sessions live on a non-default tmux server on that runner, `GB_TMUX_SOCKET`
  (`FABRIC_TMUX_SOCKET` accepted as a fallback)
  set to the same label in the environment where you run `gb attach`, so the printed command
  includes `-L <label>`.

**Steps**

1. Get the command:

   ```
   gb attach <runner> <session-name>
   ```

2. Read it. Then **you** run it — paste it into your own shell:

   ```
   ssh -t host-a tmux attach -t gb-job-1
   ```

3. Detach with tmux's own `Ctrl-b d`. Detaching leaves the work running; that is the entire
   reason sessions are tmux.

**Success looks like**

```
$ gb attach host-a gb-job-1
Run this yourself — the fabric does not attach for you (CONTRACT §7):

    ssh -t host-a tmux attach -t gb-job-1

Read-only observation is the other half: the cockpit opens the session's output stream by byte offset. No route accepts input.
```

* The command was printed and exit was `0`.
* With `GB_TMUX_SOCKET=gb`, the printed command reads `tmux -L gb attach -t …` — if
  the label is missing you will attach to an empty tmux server and conclude the session is gone.
* After you run it yourself, you have an interactive pane, and detaching leaves the job running.

**This command never attaches for you, and that is the design, not a limitation.** It spawns
nothing, reads no input, passes nothing to a shell, and there is no flag one edit away from
executing it. Human interactive attach is the operator's own credentialed hands over ssh — their
keys, their terminal, their machine's identity — which is categorically different from a route on a
daemon that types into a pane. The moment Galaxy Brain ran the command, it would be the thing
holding the keyboard.

For the same reason, unsafe names are **refused rather than quoted** — this prints a string you
will paste into a shell:

```
$ gb attach 'host-a;rm -rf /' x
gb attach: runner 'host-a;rm -rf /' is not a safe name. This prints a command you will paste into a shell, so anything that could smuggle a second command is refused rather than quoted.
```

---

## 11. Provision `runner.env` for a job that needs a credential

**Machine:** [runner] — the machine that will run the job. Never the conductor.

**Completable today**: the file, its mode, and preflight's verdict on both.

**The model.** `--needs GITHUB_TOKEN` on a post carries a **name**. The value lives in exactly
one 0600 file on the runner and reaches exactly one place: the environment of the one child
process whose spec named it. Values are never on the bus, never in an event, never in a log
line, never in an exception string, and never counted or summarized. Assume every string
Galaxy Brain produces will one day be replayed in front of someone, because the bus is
append-only forever.

Phase 1's first proof needs **no** third-party tokens — only `claude` logged in on the runner.
`runner.env` absent is normal and preflight reports it as a `NOTE`, not a failure.

**Prerequisites**

* The credential's value, on the runner, obtained out-of-band.
* The exact NAME the job's spec will use. `[A-Z][A-Z0-9_]*` is the shape `needs:` accepts.

**Steps**

1. Create the file with the correct mode **before** writing anything into it, so the value never
   exists at a wider mode even briefly:

   ```
   touch "$GB_STATE/runner.env"
   chmod 600 "$GB_STATE/runner.env"
   ```

2. Add one `KEY=value` line per credential, using an editor rather than a shell command, so the
   value does not land in your history:

   ```
   GITHUB_TOKEN=<value>
   ```

   **No shell evaluation happens on this file** — it is parsed as `KEY=value`, never sourced.
   Parsing it by evaluating it would let a credential file execute code on the runner. So no
   `export`, no `$(…)`, no quoting tricks; write the literal value.

3. Verify the mode without reading the file:

   ```
   gb preflight
   ```

4. Post the job naming the credential (from the conductor):

   ```
   gb post ... --needs GITHUB_TOKEN
   ```

**Success looks like**

* `gb preflight` reads
  `PASS runner.env  <path>/runner.env present, mode 0600 (contents not read)`.
* The job runs and its work sees the value, while **no** event on the bus and no line in the
  job's log contains it.

**The failure this task exists to prevent**, with its real output — the file at 0644:

```
FAIL runner.env       /tmp/gb-doc3/runner.env has mode 0644, must be 0600 -> chmod 600 /tmp/gb-doc3/runner.env — until then every `needs:` refuses, by design
```

The mode check **refuses rather than warns**. The measured runner is a publicly-addressable
host running unrelated workloads with eight keys in `authorized_keys`; a world-readable
credential file there is a finding to stop on. It must be **exactly** 0600 — not "no wider
than" — because one expected value is what a human can verify by eye.

Discovering the wrong mode here is a `chmod`. Discovering it at job time is a `job-refused` that
somebody has to interpret at 3am.

**What this file is not for.** It is not for agent auth. Galaxy Brain **never distributes** the
`claude` CLI's OAuth record: it is not in `needs:`, not in a job env, not on the bus. The operator logs
in by hand once per runner (`claude`, interactively). Galaxy Brain's only interest in it is
*when it expires*, which is why placement reads timestamps and never a token.

---

## 12. Recover a runner that will not start

**Machine:** [runner].

**Completable today.** Shape A's capture is the 2026-08-17 record and is marked so; the others
were re-taken on main 2026-12-01.

The daemon is designed to **stay down and visible** rather than flap or fall back. A daemon
quietly bound to loopback looks healthy while being invisible to every peer, which is the
failure that takes a day to find. So a refusal here is the system working.

**Prerequisites** — shell access on the runner. Nothing else.

**Steps**

1. Ask the machine what is missing, before touching the service manager:

   ```
   gb preflight
   ```

   Read the `transport` and `bind` lines first; they are the two that stop a daemon starting.

2. Confirm the daemon's own invariants are intact, so you know you are chasing configuration
   rather than a broken install:

   ```
   gbd --selftest
   ```

   `PASSED: 5 check(s), 0 failure(s)` means the code is fine and the problem is the machine.

3. Reproduce the refusal in the foreground, where you can read it:

   ```
   gbd --foreground
   ```

4. Match what you saw against the three shapes below and apply the fix.

5. Re-run `gb preflight` until the `bind` line passes, then start the service
   ([task 1](#1-install-a-runner-on-a-new-machine) step 8).

### Shape A — no `trusted-networks` declared

**SUPERSEDED capture kept below for the shape of the tool, not the transport** — this is what
`preflight` printed on 2026-08-17, before the LAN-primary ruling (CONTRACT §16.1), when the
checks were named `tailscale`/`bind` against a tailnet that was never brought up. The current
equivalent finding is `transport`/`bind` against a missing `trusted-networks` file, and it is
`PASS` on both real machines today (`docs/QUICKSTART.md` §4).

```
FAIL tailscale        not on PATH and no tailnet address -> install Tailscale then run `tailscale up` (measured 2026-08-17: absent on both machines; the tailnet is what keeps strangers off the socket, PROPOSALS §1.1)
FAIL bind             no bindable address: no tailnet address on this machine, so there is nothing safe to bind -> bring up the tailnet (`tailscale up`), or pass an explicit loopback address for a single-machine test — the fabric refuses to bind a routable address (CONTRACT §5.1)
```

**Fix, current:** declare your LAN's CIDR:

```sh
echo 192.168.0.0/16 > ~/.fabric/trusted-networks   # your actual LAN CIDR
gb preflight | grep -E 'transport|bind'
```

There is no Tailscale step in the current design (CONTRACT §16.1-OLD is superseded); roaming
onto the LAN from outside it is your own WireGuard, set up independently of Galaxy Brain.

**For a single-machine test only**, bind loopback explicitly: `gbd --bind 127.0.0.1`. Do not
leave a runner like that and expect peers to reach it.

### Shape B — an address the guard refuses

```
$ gbd --bind 0.0.0.0
fabricd: refusing to bind 0.0.0.0: the unspecified address binds EVERY interface, including any public address this machine has. That would put a job-execution surface on the open internet. No flag overrides this (CONTRACT §5.1).
```

```
$ gbd --bind 8.8.8.8
fabricd: refusing to bind 8.8.8.8: it is globally routable, and the fabric's boundary is members-only with nothing public (D-19). No flag overrides this (CONTRACT §5.1).
```

Both exit `2` **before any socket is opened**. (The prefix is `fabricd:`, the daemon's name
before the rename; the binary is `gbd`.)

**Fix:** pass a loopback address, or an address inside a CIDR you have declared in
`trusted-networks`, or none at all so loopback is used by default. **Do not look for a flag**
— there is no `--allow-public` and there will not be one. A daemon that bound a globally
routable address would put a job-execution surface on the open internet.

### Shape C — it starts but does nothing

The daemon is up, `/api/health` answers, and no job ever runs. Check the conductor record:

```
$ gb conductor show
no conductor record at <state>/conductor.json
correct on the conductor's own machine — it tails its OWN bus and runs jobs assigned to itself (the conductor is also a runner). On a runner, point it at its conductor:
  gb conductor set --name <conductor> --host <lan-addr> --fingerprint <fp>
  gb peer-token create --for <conductor>
```

**Fix:** [task 4](#4-point-a-runner-at-its-conductor). Note the exit code is `1` here, so this
is scriptable. If the record is present but wrong, `conductor show` prints each problem on
stderr — rewrite it with `gb conductor set`, never by hand.

**Where the service manager's own view lives**

* Daemon log, both platforms: `$GB_STATE/fabricd.log` (the filename itself predates the
  rename — the binary it logs is `gbd`).
* darwin: `launchctl print gui/$(id -u)/org.galaxybrain.fabricd`;
  stop with `launchctl bootout gui/$(id -u)/org.galaxybrain.fabricd`.
* linux: `systemctl --user status fabricd`, and `journalctl --user -u fabricd` for unit-level
  reasons such as why it refused to start (the systemd unit is still named `fabricd.service`).
* linux, the one that bites: a `systemd --user` unit **dies at logout** unless lingering is on.
  `loginctl show-user $(id -un) --property=Linger` must print `Linger=yes`.

**Success looks like**

* `gb preflight`'s `bind` line reads `PASS bind  <addr> (loopback default; a LAN peer binds
  its declared trusted-networks address)`.
* `gbd --selftest` exits `0` with 5 checks and 0 failures.
* The service is loaded, `$GB_STATE/fabricd.log` shows a startup rather than a refusal, and
  `GET /api/health` returns `200`.

**Not success:** a daemon that started after you passed it an address you do not recognise. If
you cannot say which interface it bound, you have not fixed this.

---

## 13. Diagnose a job stuck unassigned

**Machine:** [conductor].

**Completable today** — every capture below is real, from live dispatches.

**First, understand what happened, because "stuck" is the wrong word.** An unassigned job is not
waiting. Placement happens **once, at dispatch**, and there is no continuous reconciliation:
nothing will pick it up later. `gb post` exited `1`, recorded a `job-unassigned` event, and
finished. The job will never run. You fix the cause and post again.

That the refusal is *recorded* is the point (D-20): a job that existed in the operator's head and
nowhere else has no answer to "did it run?" an hour later.

**Prerequisites** — the `post` output, or the `job-unassigned` event from the bus.

**Steps**

1. Read the `reason` line. It is the diagnosis, and there are six distinct ones below.

2. Read the `considered` line. It names every machine placement looked at. "No runner satisfies
   X, and here is the list I had" is answerable; "unassigned" is not.

3. Match the reason against the table below and apply the fix.

4. Post again. Nothing re-places the old job.

### The six reasons, and what each one means

**(a) The inventory is empty.**

```
$ gb post ... --select os=linux
unassigned  20260817-171444-20d42a
  reason      the authoritative inventory is empty (/tmp/gb-doc3/runners): no machine has been verified and recorded, so nothing can be placed (D-20)
  considered  (no machines in inventory)
  recorded    job-unassigned on /tmp/gb-doc3/events.jsonl
```

The `runners` file is missing, empty, or every line in it is malformed. **Fix:** add one
`<fingerprint> <name> <k=v,k=v>` line per verified machine. Then confirm with `gb runners` —
a line with fewer than two fields is **silently skipped**, so "I added it and it is not there"
means the line is malformed, not that the command is broken. A line that is read but whose fingerprint or name
cannot be carried in a job spec is refused at placement as `inventory entry cannot be bound into
a spec: …`, naming the problem.

**(b) No runner satisfies the selectors.**

```
$ gb post ... --select os=linux
unassigned  20260817-171448-7c5174
  reason      no runner satisfies os=linux
  considered  sandbox
  recorded    job-unassigned on /tmp/gb-doc3/events.jsonl
```

The inventory has machines; none carries every label you asked for. **Every selector must match
exactly, and a missing label is a mismatch, never a wildcard** — absence of a claim is not a
claim. This is what makes two selectors much stricter than one:

```
$ gb post ... --select os=darwin --select gpu=cuda
unassigned  20260817-171448-c22790
  reason      no runner satisfies gpu=cuda,os=darwin
  considered  sandbox
  recorded    job-unassigned on /tmp/gb-doc3/events.jsonl
```

A `node=<name>` selector that no runner answers to says so instead: `no runner named <name>`.

**Fix:** compare `gb runners --json` against your selectors, character by character —
`os=darwin` does not match `os=macos`. Then either relax the selector or add the label to the
machine that genuinely has the capability. Do not add a label a machine does not deserve: the
failure mode is a `docker=true` job landing on the machine that has no docker precisely because
nobody wrote the label down.

Two traps worth naming explicitly:

* **Admitting a peer does not put it in the inventory.** `admitted-peers` and `runners` are
  different files with different jobs. Check `gb runners`, not `gb peers`.
* **A runner's self-report never overrides the `runners` file.** A machine that has grown a GPU
  is still not eligible for `gpu=true` work until a human writes that down.

**(c) The chosen machine does not hold a `needs:` credential.**

The reason names the machine and the credential name, and the `--json` result carries
`missing_credential`. **Fix:** provision it on **that runner** —
[task 11](#11-provision-runnerenv-for-a-job-that-needs-a-credential).

Note the default gate does not check this at all and says so, because the conductor genuinely
cannot know which names a remote runner holds (`/api/health` does not report them, and it must
not — a list of the names a machine holds is a map of what is worth stealing from it). Instead
you get a `note` on the queued result, and the runner refuses a missing name **before a
worktree exists**:

```
  note        needs GITHUB_TOKEN not verified here: the runner refuses a name it does not hold before a worktree exists (CONTRACT §6)
```

So a `needs:` problem may surface as a `job-refused` from the runner rather than as an
unassigned job from placement. Both are recorded; neither costs a worktree.

**(d) Agent auth refuses placement.**

The reason begins `agent auth refuses placement on <machine>:` and **names the date**. This gate
exists because of a measurement: on 2026-08-17 host-a's Claude OAuth refresh token showed an
expiry of 2026-08-09. The failure that shape produces is a job dying minutes in with an auth
error, at 3am, after a dispatch and a worktree have been spent. A refusal the operator can read beats
that.

**Fix:** run `claude` interactively **on that machine** once, to log in. Galaxy Brain never
distributes agent auth.

Read which machine was measured. `gb post` judges the target's own `/api/health`, which is the
shape CONTRACT §6 asks for (`auth_source: target-health` in the `--json` result; the library
also accepts `local-credentials-file` and `injected`). When that health cannot be fetched (no
`host=`/`url=` label on the runner's line, unreachable, or no credential), the reason says so,
and the fix is the address or the credential, not a login:

```
  reason      agent auth refuses placement on sandbox: no /api/health payload for sandbox, so its agent auth is unverified: refusing rather than approving auth nobody measured (CONTRACT §16.14)
```

On a darwin runner the expiry lives in the Keychain and cannot be read without pulling the token
into a process, so its health says `unverifiable` and **placement proceeds with the reason
recorded** — refusing would block every placement on a Mac that is logged in, and a check that
tells the operator to log in while they are logged in is a check that gets ignored.

**(e) `not-recorded` — the bus append failed.**

Not an unassigned job: this is worse. The outcome is `not-recorded`, `appended` is `false`, and
the reason says the refusal itself was not written down. **Fix:** the bus file's disk or
permissions. A job that is not on the bus **was not dispatched**, because the runner pulls the
bus and nothing else.

**(f) The chosen machine is not admitted.**

```
  reason      assignee sandbox (SHA256:…) is not an admitted runner: a job placed on a machine you have not admitted (C-6) is unclaimable by construction — nothing tails this conductor to claim it, and it would sit in the queue forever. Admit it with `gb admit`, or remove it from the runners inventory (D-20).
```

Placement chose it from `runners`, but `admitted-peers` does not list it. This fires only once
some peer is admitted (a fresh conductor with an empty `admitted-peers` cannot say "not
admitted"). **Fix:** [task 3](#3-admit-a-peer-c-6) for that machine, or take its line out of
`runners`.

### Success looks like

* You can state, in one sentence, which of (a)–(f) applied and which machine it was about.
* After the fix, `gb post` prints `queued  <job_id> -> <machine>` and exits `0`.
* `gb runners` shows the machine you expected, with the labels you expected.

**Not success:** re-posting until it works without reading the reason. The six reasons have six
different fixes, and most of them are on a different machine from the one you are typing on.

---

## 14. Run a one-off command job on a remote runner (seed → post → collect)

**Machine:** [conductor], plus one ssh round-trip to the runner to seed. **Completable today** —
this is the procedure that ran getvect's suite on `host-e` (2026-08-18) and the agent-job
probes on 2026-08-19, written down so the next session skips the discovery round-trip. The
audience includes other project sessions doing fleet-wide checks (e.g. a PROJECT-STANDARDS
ergonomics pass): if you can run `gb` on the conductor, this is the whole recipe.

**Prerequisites**

* The runner is in `gb runners` with labels you can select on (e.g. `os=windows`), and its
  daemon is up (its `runner-health` on the bus is fresher than its health interval).
* **The repo must already exist as a git directory ON the runner** — `--repo` is a runner-local
  path and Galaxy Brain never clones URLs (a URL fails with `worktree failed: repo is not a
  directory`). The job gets a fresh **worktree** of that repo at your pinned sha — fresh
  checkout, but a warm machine: preinstalled toolchains, caches, the runner user's own login.
  Do not describe a result as a pristine-machine test; it is not one.

**Steps**

1. **Seed** (once per repo per runner). Convention on host-e: `C:\ProgramData\fabric-repos\<name>`;
   on linux runners any path the daemon's user owns.

   ```
   ssh <runner> git clone --no-checkout <url-or-bundle> <runner-local-path>
   ```

   On Windows remember the double-shell trap: the default ssh shell is PowerShell, so run any
   nontrivial box-side PowerShell as an scp'd `-File` script, never inline `-Command` with
   `$vars`. To refresh an existing seed: `ssh <runner> git -C <path> fetch --all`.

   **The trap is wider than `-Command` with `$vars`, measured on `host-e` 2026-08-28.** It bites
   plain `ssh <runner> "cmd /c ..."` too, because PowerShell parses the string *before* `cmd`
   ever sees it. Three shapes that each failed, in one sitting:

   | what was sent | what happened |
   |---|---|
   | `cmd /c dir ... 2>nul` | PowerShell read `2>nul` as its own redirect: `out-file : FileStream was asked to open a device that was not a file` |
   | `cmd /c find /c "x" "C:\Users\you\My Docs\...\f.js"` | `FIND: Parameter format not correct` — the spaced path did not survive quoting |
   | `cmd /c findstr /m /c:x C:/Users/.../f.js` | `FINDSTR: Cannot open C:main-a97189bd.js` — forward slashes split at the drive colon |

   What worked: no shell redirects at all, and **8.3 short paths** (the `~1` form of a spaced profile folder) to
   avoid spaces entirely — `dir /s /b`, `type` and `git -C` were all fine that way. The general
   rule: send argv a single shell can parse, or send a file. Anything that needs quoting,
   redirection or a spaced path should be a script, not a command line.

   This matters beyond seeding: a job's `command` is argv, and on Windows it is assembled into
   a shell string. The same class of defect is a live suspect in the first real job placed on
   this runner (willow's voice failure), so do not treat it as a footnote about `ssh`.

   **If the repo uses git-LFS, set skip-smudge on the seed or every job fails at `worktree
   failed`.** Measured on `host-e` 2026-08-28, seeding willow-toolbox. A clone copies git
   objects but **not** `.git/lfs/objects`, so the seed holds LFS *pointers* with no blobs, and
   `git worktree add` runs the smudge filter and dies:

   ```
   Downloading test-proj/sample.mp4 (1.3 GB)
   Error downloading object: ... [0] remote missing object 8447d0be...
   error: external filter 'git-lfs filter-process' failed
   fatal: test-proj/sample.mp4: smudge filter lfs failed
   ```

   The runner reports this only as `reason: worktree failed`, with **no job log at all** (the
   command never ran), so the cause is invisible from the conductor — reproduce the
   `worktree add` by hand on the runner to see it. Fix on the seed, once:

   ```
   git -C <seed> config filter.lfs.smudge "git-lfs smudge --skip -- %f"
   git -C <seed> config filter.lfs.process "git-lfs filter-process --skip"
   ```

   Jobs then check out LFS *pointer files* instead of blobs, which is correct for anything that
   does not need the large assets. A job that genuinely needs them must fetch them itself.
   (`git lfs install --local --skip-smudge` does the same thing and is the documented spelling;
   the two `config` lines are what it writes.)

   **Seeding from a clone already on the runner beats cloning over the network.** That repo's
   `.git` is 3.5 GB and `host-e` cannot authenticate to GitHub headlessly (`Unable to persist
   credentials with the 'wincredman' credential store`, no `/dev/tty`). A local
   `git clone --no-checkout --no-hardlinks <existing-checkout> <seed>` is fast, needs no
   credentials, and `--no-hardlinks` keeps the seed independent of a working tree the operator
   may later move or delete. Push any newer branch to the seed from the conductor over ssh —
   only the delta travels:

   ```
   git push "<runner>:C:/ProgramData/fabric-repos/<name>" <branch>
   ```

2. **Pin the sha yourself** — the ref must be a full 40-hex sha that exists in the seeded repo
   (a branch name is refused; a sha the seed does not have fails at worktree):

   ```
   SHA=$(ssh <runner> git -C <runner-local-path> rev-parse HEAD)
   ```

3. **Post** from the conductor (the argv after `--` makes it a command job — no agent, no
   `claude`, no agent-auth gate):

   ```
   gb post \
     --repo '<runner-local-path>' --ref "$SHA" \
     --select os=windows \
     --artifact test-report.txt --timeout 1800 \
     -- cmd /c "npm ci && npm test > test-report.txt 2>&1"
   ```

   The job is judged by its artifact: produce the named file in the worktree or the job is
   `failed` even on exit 0. On linux runners the argv is whatever `execvp` accepts; on Windows
   invoke `.cmd` shims (npm and friends) through `cmd /c`.

4. **Watch and collect.** Job events federate to the conductor's bus; watch for
   `job-done`/`job-failed` under `session: job/<id>`. Note that `gb job <id>` and
   `gb logs <id>` read **this machine's** records, so for a remote job they answer
   "no records" — use the runner's HTTP surface and ssh instead:

   ```
   GET http://<runner>:8787/api/jobs/<id>        # records incl. artifact_sha256 (bearer token)
   GET http://<runner>:8787/api/jobs/<id>/log    # the job's own stdout+stderr
   scp <runner>:<worktree>/<artifact> .          # worktree path is in the done record
   shasum -a 256 <artifact>                      # must equal the bus's artifact_sha256
   ```

**Success criterion:** `job-done` on the bus naming your artifact with a nonempty
`artifact_sha256`, and the sha256 of the file you copied off the runner equal to it — not
merely exit 0.

**Variations that are supported, with their honesty cost**

* **The job's real input is not the repo** (e.g. fetch a published release binary and execute
  it — the cross-compiled-binary smoke test). Supported: a command job's argv is unconstrained
  and jobs have network. The seeded repo is then only the anchor that buys you a worktree, and
  the spec's `ref` pins **nothing about what you actually tested** — so the job must record its
  real input's identity itself: write the fetched artifact's version and sha256 into the report
  before exercising it. A tiny dedicated anchor repo is fine; what is not fine is citing the
  job's `ref` as evidence of what ran.
* **First-execution-ever probes: capture raw output, not a verdict.** When the finding you are
  hunting is "does this binary run at all on this OS", the valuable bytes are the exact
  missing-runtime message, loader error, or stack text — so the artifact should be the child's
  verbatim stdout+stderr plus its exit code (`... > report.txt 2>&1` and append the code), never
  a summarised pass/fail. A verdict the artifact cannot back is the confidently-wrong-finding
  shape this procedure exists to prevent.

**Etiquette on shared runners:** one job runs at a time per runner, so keep jobs short; the
worktree and records under the runner's `~/.fabric/jobs/<id>` belong to Galaxy Brain — read
them, never hand-delete; and never write to a seeded repo you did not create.

## 15. Seal and archive the bus when it reaches the capacity line

**When:** `gb preflight` reports `bus-capacity` as `NOTE` (past the warning line) or `FAIL`
(at the hard line). Thresholds and their reasoning live in `galaxybrain/bus.py`; the summary
is warn at **1 GiB**, hard at **4 GiB**, both against a measured ~1.19 MB/day for one
operator.

**Why there is no rotation.** The bus is append-only by design — nothing in this project
truncates, rotates, or compacts it, and that is a rule rather than a missing feature. Every
consumer's position is a **byte offset** into the file, so a tool that rewrote it in place
would silently redefine every cursor in the fleet. Archiving is therefore a deliberate act
with a stop in the middle of it, not a cron job.

**What makes this safe now:** the bus **generation** (CONTRACT §16.3a). A sealed archive
replaces the file, so every mirror's next poll sees a different generation and **stops with a
named event** instead of quietly mirroring new content under offsets that already mean
something else. Before generations existed, this procedure lost events in silence — which is
why it is written down only now.

**Steps**

1. **Check what you are about to seal.**

   ```
   gb preflight            # read the bus-capacity line
   ```

2. **Stop every writer on this machine.** The daemon, and anything else appending — the
   archive must be of a file nobody is mid-write on.

   ```
   # launchd (darwin)
   launchctl unload ~/Library/LaunchAgents/org.galaxybrain.fabricd.plist
   # systemd --user (linux)
   systemctl --user stop fabricd.service
   ```

3. **Move the bus aside, named by its generation.** The generation is the archive's identity;
   naming the file after it is what lets you match a mirror's stopped cursor to the archive it
   stopped on.

   ```
   GEN=$(cat "$GB_STATE/events.jsonl.generation")
   mv "$GB_STATE/events.jsonl"            "$GB_STATE/events-$GEN.jsonl"
   mv "$GB_STATE/events.jsonl.generation" "$GB_STATE/events-$GEN.jsonl.generation"
   ```

4. **Start the writers again.** The next append creates a fresh bus and mints a fresh
   generation — you do not create either by hand.

5. **Expect every mirror of this machine to stop, and restart each one deliberately.** This is
   the designed outcome, not a fault: each conductor mirroring this runner will emit
   `federation-reset` with reason *"origin bus was replaced (generation changed)"* and stop.
   Restarting a mirror means deciding what to do about the offsets it already holds — see
   §16.3/§16.3a and the module docstring in `galaxybrain/federation.py`, which is explicit
   that neither re-mirroring from 0 nor skipping ahead is a machine's call.

**Notes that bite people**

- **Do not delete the archive** until you are certain nothing needs to replay it. It is the
  only copy; the bus is the record.
- **Do not do this on a network filesystem.** The bus lock is `flock`/`msvcrt`, neither of
  which is reliable over NFS or SMB, so a bus on a share has no working mutual exclusion at
  any size. The capacity thresholds assume a local disk.
- **The thresholds are single-operator numbers.** They come from one person's measured fleet
  and say nothing about a multi-tenant deployment, which this project does not claim to
  support.

## Where to go next

* Flags, exit codes, `--json` shapes, and every refusal: **[CLI.md](CLI.md)**.
* What these words mean: **[CONCEPTS.md](CONCEPTS.md)**.
* Consuming the bus: **[EVENTS.md](EVENTS.md)**. Consuming a runner's HTTP surface:
  **[API.md](API.md)**.
* The two kinds of attach, in depth: **[ATTACH.md](ATTACH.md)**.
* Per-target install detail and troubleshooting: **[INSTALL.md](INSTALL.md)**.
* The invariants every refusal above is enforcing: **[CONTRACT.md](CONTRACT.md)**, authoritative
  over this document.
