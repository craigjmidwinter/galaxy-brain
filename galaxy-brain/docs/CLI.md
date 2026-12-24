# CLI reference — `gb` and `gbd`

> Commit ids cited on this page are from the private development history. The public repository starts from
> a single snapshot commit and does not contain them; they stay as references to when a thing was measured
> or fixed.

Every subcommand, every flag, every exit code, every `--json` shape, and — for the several
commands whose refusals are the point of them existing — what each one **will not do**.

This is reference, not instruction. It says what each thing *is*. For "how do I admit a peer"
or "how do I get a job running", read **[TASKS.md](TASKS.md)**, which is one numbered
procedure per goal. For the mental model — job, runner, claim, worktree, placement — read
**[CONCEPTS.md](CONCEPTS.md)**. For the runner's HTTP surface read **[API.md](API.md)**; for
the bus, **[EVENTS.md](EVENTS.md)**.

## Minimal working example

Every subcommand below in one shape: install, ask the binary its own version, then ask it
what it can do — the two smallest real captures in this file (§1 has the full `--help`):

```
$ gb --version
gb 0.1.0-phase1
$ gb identity
fingerprint  SHA256:zekQxZIRjjiSL7eZV/zyS+Wd5+vVZnFpOSd8z7hZsdY
scheme       ssh-ed25519
public key   ~/.fabric/peer/pub
private key  ~/.fabric/peer/key (never leaves this machine)
token        ~/.fabric/token (mode 0600, value not printed)
state        ~/.fabric
```

(`gb identity`'s shape is real output — QUICKSTART.md §2 has the full captured transcript from
the 2026-08-17 first proof; the `--version` line above updates the pre-rename `fabric
0.1.0-phase1` capture in §1 to the current binary name.) Everything past this point is the
exhaustive reference: every subcommand, every flag, every exit code, every refusal.

## How the captures in this document were produced

Every block below is **real output, copied verbatim**, from a run on 2026-08-17 on the operator's
Mac (darwin, python 3.14.7) against this checkout. Nothing is hand-written, trimmed, aligned,
or shortened. Consequences you should expect while reading:

* `FABRIC_STATE` (today's `GB_STATE` — this capture predates the 2026-08-21 CLI rename) was
  pointed at a throwaway directory `/tmp/fabric-doc3`, so paths in the output are that
  directory's, not `~/.fabric`'s. Substitute your own state home.
* This machine had **no `trusted-networks` declared** (this predates the 2026-08-17 LAN-primary
  ruling, CONTRACT §16.1) and **no runner daemon running**, so the `tailscale` and `bind`
  preflight checks fail in every capture below under their pre-ruling names. Those are real
  findings about the fleet as of the morning of 2026-08-17, not doc-writing artifacts; the
  current equivalent checks are `transport`/`bind`, `PASS` on every deployed machine today
  (`docs/QUICKSTART.md` §4).
* Placement captures were made against an inventory containing **one fabricated runner entry**
  (`sandbox`, fingerprint `SHA256:fakefingerprint…`). The dispatch, the placement decision, the
  spec hash and the bus event are all real; the machine named is not.
* Two states could not be captured at all and are documented from source rather than from a
  run: a `gb jobs`/`gb job` listing with a real claim record (needs a runner daemon
  that claimed a job — none has ever run), and `gb sessions` with a live session (needs a
  runner daemon tailing this bus; session creation is wired as of 2026-08-17 — see §14 — but no
  daemon was running for these captures). Both are called out where they appear.
* Commands were invoked as `python3 bin/gb …` from the checkout. Installed, the same
  commands are `gb …` and `gbd …` from `~/.local/bin`.
* **The blocks in §13 (`identity --rotate`) and §13a (`token`) are from a
  different run: 2026-09-26, on Windows, in a throwaway state directory — and they are
  NORMALISED rather than verbatim.** The state path and the fingerprints were rewritten to
  `/tmp/fabric-doc3` and to this document's existing fake fingerprints so the sections
  read consistently with the rest. Every line of text, ordering and wording is what the
  commands actually printed; only those two classes of token were substituted. Disclosed here
  because this document's rule is that quoted output is not edited, and an undisclosed
  exception to that rule is worth more than the tidiness it buys. Nothing was substituted to
  hide a secret: no secret appears in any of those commands' output, which is the property
  §13a exists to state. **Exception, 2026-10-29:** in §13's block, the `WARNING:` line and the
  three "On EVERY other machine" lines were updated to the wording the command prints since
  per-node credentials (auto-join R1), not re-captured on Windows.
* **The blocks in §11 (`revoke`) and §11a (`peer-token`) were captured 2026-10-29 on Linux** in
  a throwaway state directory, with only the state path shortened to `/tmp/gbdoc`. The
  `sha256:` value shown is the hash of a throwaway secret, and a hash is not a bearer.
* **Re-captured 2026-12-01 on main, Linux, in a throwaway state directory (`/tmp/gbdoc`, with a
  throwaway `HOME`):** the `--help` blocks for `gb` (top level), `gb preflight`, `gb post`,
  `gb jobs` and `gbd`, and §2's preflight runs. The 2026-08-17 versions no longer matched the
  code (missing subcommands and flags, the pre-ruling `tailscale` check), so they were replaced
  rather than annotated again; they use today's names, `gb` and `gbd`.
* The `--repo` argument in these captures is `/srv/git/agent-fabric.git`, and the `bin/fabric`
  spelling appears in the command lines — both are what was typed on 2026-08-17, before the
  rename. Neither is a path or a binary you should use today: the binary is `gb`, and the repo
  is whatever bare repo you are actually dispatching against. Left unedited for the reason
  `docs/QUICKSTART.md` states — editing quoted output would misrepresent what was measured.

---

## 0. Conventions

### 0.1 Two binaries, two sides

| binary | runs where | what it is |
|---|---|---|
| `bin/gb` | on the **conductor** machine, as the operator, by hand | The conductor-side control surface. Posting and cancelling are local acts only — CONTRACT §10.2 keeps them off every network route, and a CLI is the smallest surface that satisfies that: it listens on no socket. Also the local diagnostic and file-editing tool on a **runner** (`preflight`, `identity`, `conductor set`). |
| `bin/gbd` | on every **runner** machine, under launchd or systemd `--user` | The runner daemon. Pulls the conductor's bus, claims jobs, runs them in worktrees, and serves a GET-only HTTP surface. |

A third entry point, `bin/gb-mcp`, exposes read tools over stdio and is documented in
**[MCP.md](MCP.md)**, not here.

`gb` never listens on a socket. It makes one kind of outbound call: `gb post`, `gb up` and
`gb submit` fetch the assigned runner's `/api/health` (GET, with this machine's per-node
credential for it) to judge that runner's agent auth before placing an agent job (CONTRACT
§16.14); a runner it cannot reach is a refusal. `gb cloud` runs the `aws` CLI, and only once
`cloud.json` exists (CLOUD.md). Every other subcommand is local. `gbd` binds one socket, to
loopback or a LAN address declared in `trusted-networks`, and only ever answers GET.

### 0.2 Exit codes

Uniform across every `gb` subcommand (`bin/gb` docstring; verified by the captures
below):

| code | meaning |
|---|---|
| `0` | success |
| `1` | a real failure — **including a job that could not be placed.** An unassigned job is a recorded fact and a non-zero exit, because nothing is going to run. |
| `2` | argparse usage error: unknown subcommand, missing required flag, bad type. Also `gbd`'s bind refusal. |
| `130` | `KeyboardInterrupt`; prints `interrupted` to stderr |

Two deliberate exceptions to "failure means non-zero":

* **`BrokenPipeError` exits `0`.** `gb logs <job> | head` is a normal thing to do and must
  not print a traceback.
* **`gb runners` and `gb peers` exit `0` when the file is empty.** An empty fleet is a
  state, not a fault; they print the file's path and the line format to add.

And one deliberate exception in the other direction: **`gb conductor show` exits `1` when
there is no record**, because on a runner that is a machine that will pull nothing.

### 0.3 `--json`

Every subcommand except `admit`, `remove`, `project register`, `project state` and the
verbs of §16c accepts `--json`. It prints exactly one JSON
object, keys sorted, `ensure_ascii=False`, newline-terminated, on stdout — so nothing has to
be scraped out of the human rendering, and the two cannot drift because they come from one
result dict.

`--json` **does not change exit codes.** `gb post --json` on an unassigned job still exits
`1` and still prints the whole result; `gb job --json` on an unknown job prints the empty
skeleton and exits `1`.

`admit` and `remove` have no `--json`. They are the operator's own acts on a file they curate; their
output is addressed to a human comparing two strings.

### 0.4 Environment variables

**Every one of these has two spellings, and `GB_*` wins.** `FABRIC_*` is kept as a fallback so
nothing already exporting it broke across the 2026-08-21 rename. The precedence is not
cosmetic: `gb selftest` redirected only the `FABRIC_*` pair, so a reader who had exported
`GB_STATE`/`GB_BUS` — as this page tells you to — silently defeated its sandbox, and the
command failed on a clean install while appending phantom jobs to the caller's real bus (fixed
2026-08-25, `c5f8908`). **If you set one spelling, set that one; do not mix them.**

This table listed five variables until 2026-08-25 while the code read nineteen — including
`GB_TMUX_SOCKET`, whose *legacy* spelling was the one documented.

| variable (`GB_*` wins) | read by | effect |
|---|---|---|
| `GB_STATE` / `FABRIC_STATE` | everything | The state home. Default `~/.fabric`, created 0700. Holds `token`, `peer/`, `admitted-peers`, `runners`, `conductor.json`, `runner.env`, `jobs/`, and Galaxy Brain's own `events.jsonl`. |
| `GB_BUS` / `FABRIC_BUS` | everything that reads or appends events | Explicit path to the bus file. Beats every rule below. |
| `GB_AGENT_CREDENTIALS` / `FABRIC_AGENT_CREDENTIALS` | `preflight`, placement's auth gate | Path to the agent credentials file, ahead of `$CLAUDE_CONFIG_DIR/.credentials.json` and `~/.claude/.credentials.json`. Point it at a fixture in tests; never at someone's real file. |
| `GB_RUNNER_NAME` / `FABRIC_RUNNER_NAME` | the runner | This host's canonical name, when the pinned `runner-name` file is not being used. |
| `GB_CONDUCTOR` / `FABRIC_CONDUCTOR` | the runner | Overrides the conductor record otherwise read from `state_home()/conductor.json` (CONTRACT §16.22). |
| `GB_ACTIONS_CONFIG` (one spelling) | `gb-actions` | The self-hosted Actions runner config, instead of `/etc/gb-actions/config.json` (`%ProgramData%\gb-actions\config.json` on Windows). No file, or `enabled` not true, means every command refuses: default OFF. [ACTIONS-RUNNERS.md](ACTIONS-RUNNERS.md). |
| `GB_TMUX` / `FABRIC_TMUX` | sessions | Absolute path to the `tmux` binary, or psmux's `tmux.exe` alias on Windows. Exists because supervised daemons inherit a minimal PATH — without it, "tmux is somewhere else" fails looking exactly like "tmux is not installed". |
| `GB_TMUX_SOCKET` / `FABRIC_TMUX_SOCKET` | `attach`, sessions | A tmux server label. Sessions live on `tmux -L <label>`, and `gb attach` puts `-L <label>` into the command it prints. |
| `GB_SESSION_BACKEND` / `FABRIC_SESSION_BACKEND` | sessions, preflight | Explicit session substrate. `tmux` is the default on every platform: native tmux on Unix and psmux on Windows. `wezterm` remains an opt-in compatibility backend only. |
| `GB_WEZTERM` / `FABRIC_WEZTERM` | the `wezterm` backend | Absolute path to the `wezterm` binary, for the same reason `GB_TMUX` exists: a supervised daemon inherits a minimal PATH, and "wezterm is somewhere else" otherwise fails looking exactly like "wezterm is not installed". Only consulted when the session backend is `wezterm`, which is opt-in. |
| `CC_COCKPIT_STATE` | bus resolution | A cockpit state directory. Consulted **only** when the state home is the default — see below. |
| `USER`, then `USERNAME` (one spelling each) | `gb project register`, `gb project state` | The default for `--by`, the name recorded as who did it (`unknown` when neither is set). Every character outside `A-Za-z0-9._@:-` becomes `-`, and it is cut at 64. Set by the operating system; normally do not set it yourself. |
| `CLAUDE_CONFIG_DIR` | the credentials lookup | Where `.credentials.json` is looked for, after the explicit variable above. |
| `GBJOB_KEEP` | `tools/sessions_win_job.py` | `1` keeps the job's scratch directory (and prints its path) instead of deleting it, so a failed run can be read afterwards. A test job's variable, not a runtime setting. |
| `GBJOB_TMP` | `tools/sessions_win_job.py` | The parent directory for that job's scratch directory (default `/tmp`, or `C:\Windows\Temp` on Windows). Keep it short and local. A test job's variable, not a runtime setting. |
| `FAB_TERM` | `fab` (the TUI) | `keep` opts out of terminal-description substitution entirely; `<name>` forces one. |
| `FAB_WORKSPACE_ROOT` | `fab` (the TUI) | Where the TUI looks for project checkouts. Default `~/workspace`. |
| `FABRIC_SESSION` | `gb submit` | **Injected, not configured — and deliberately NOT renamed.** `sessions.create()` sets it inside each session's own environment to that session's subject, and `gb submit` reads it back as the default `--as`. It has no `GB_` twin on purpose: the same code sets and reads it, so there is no precedence to get wrong, and a running session may already reference `$FABRIC_SESSION`. Same deferred class as the `fabric_*` MCP tool names — rename it only as its own act. |
| `FABRIC_PREFIX`, `FABRIC_PYTHON` (`GB_*` too) | `install/install.sh` only | Install root and the interpreter recorded in the service definition. Not read by either binary. |
| `COMPUTERNAME` | Windows host discovery | Windows' host label fallback when selecting this runner's default name. Supplied by Windows; normally do not set it yourself. |
| `LOCALAPPDATA` | Windows state discovery | Base for the native per-user state directory when no `GB_STATE` / `FABRIC_STATE` override is present. Supplied by Windows; normally do not set it yourself. |

**Bus resolution order, corrected.** This paragraph described the behaviour of a bug until
2026-08-25. The order is:

1. `GB_BUS`, else `FABRIC_BUS` — an explicit path always wins.
2. **If the state home is NOT the default `~/.fabric`, the bus is `$GB_STATE/events.jsonl` and
   the cockpit is skipped entirely.** A custom state dir is an explicit isolation choice, and
   honouring it is what makes `GB_STATE` a real sandbox.
3. Only for the DEFAULT state home: `$CC_COCKPIT_STATE/events.jsonl` if that directory exists,
   then `~/.cockpit/events.jsonl` if that one does — so a conductor lands job events in the
   cockpit's existing bus with no configuration, which is the point.
4. Otherwise `$GB_STATE/events.jsonl`.

Step 2 is the correction. Without it, `bus_path()` fell back to the live `~/.cockpit` bus even
when `GB_STATE` pointed elsewhere, and an earlier pass's test daemons wrote **9 phantom
`runner/*` events into the maintainer's real bus** that way. The bus is append-only, so they
are still there. Fixed 2026-08-21 (`97bb0e1`) and pinned by tests in
`tests/test_bus_durability.py`; this page went on describing the pre-fix order for four days,
which is why a reader who wanted an isolated sandbox may have believed they needed `GB_BUS` as
well as `GB_STATE`. They do not.

**Read-only commands create nothing.** Measured 2026-12-01 on main by running each against a
`GB_STATE` path that did not exist: `gb jobs`, `gb job <id>`, `gb logs <id>`, `gb sessions`,
`gb preflight`, `gb peers`, `gb runners`, `gb conductor show` and `gb attach` all left it
absent. (On 2026-08-17 the first four created `$GB_STATE/` and `jobs/` or `sessions/`, through
`jobs_dir()`/`sessions_dir()` creating the directory on the way to a path; that has since been
fixed, and running one with `GB_STATE` unset no longer materializes `~/.fabric`.)

### 0.5 What the whole CLI refuses to do, and why

Five refusals are structural. They are not options with safe defaults; there is no flag, and
in two cases the refusal is the *absence* of code rather than a check.

1. **`attach` prints a command and never runs one.** There is no `subprocess` call in that
   path, no flag that would execute it, and no route on any daemon that accepts input
   (CONTRACT §7, §11). See §15.
2. **`conductor set` takes `--token-stdin` and there is no `--token` flag.** A value in argv is
   in `ps` output, in the process command line, and in your shell history file. See §12.
3. **No command prints a secret.** `identity` prints the token's *path*; `conductor show`
   prints `token present (value not printed)`; `peers` prints fingerprints, which are already
   on the bus; `preflight` `os.stat`s the token and `runner.env` and never opens them. The one
   honest exception is `logs`, which prints a job's own stdout on the machine that already
   holds it — see §7.
4. **`admit` refuses to proceed unattended.** Non-interactive without `--yes` is a refusal, not
   an assumption of consent (C-6). See §10.
5. **`gbd` refuses to bind a routable or unspecified address.** No `--allow-public` exists
   (CONTRACT §5.1). See §17.

---

## 1. `gb` — top level

```
$ python3 bin/gb --help
usage: gb [-h] [--version]
          {preflight,agents,post,shard,up,cloud,project,lane,link,keys,secret,invite,join,down,submit,cancel,jobs,job,logs,runners,peers,admit,remove,revoke,peer-token,conductor,identity,token,sessions,session,attach,selftest}
          ...

Control Galaxy Brain from this machine. Posting and cancelling jobs are local
acts only: neither is ever exposed on the network.

positional arguments:
  {preflight,agents,post,shard,up,cloud,project,lane,link,keys,secret,invite,join,down,submit,cancel,jobs,job,logs,runners,peers,admit,remove,revoke,peer-token,conductor,identity,token,sessions,session,attach,selftest}
    preflight           check this machine and name what is missing
    agents              list registered agent kinds and local probe results
    post                post a job request; placement chooses the runner
    shard               run one test suite as N command jobs; one merged line
    up                  submit a project's declared sessions + jobs
                        (.fabric.yml)
    cloud               cloud runners: price, create, list, images, build-
                        image, destroy, reap, kill (default OFF: needs
                        <state>/cloud.json)
    project             projects across machines
    lane                lanes
    link                links between machines
    keys                access keys
    secret              secrets
    invite              invite a machine to join
    join                join with an invitation
    down                end a project's sessions on THIS machine (.fabric.yml)
    submit              submit an operator-authored operation as a session
                        (admission envelope, OQ4)
    cancel              request cancellation (the runner acts on its next
                        tail)
    jobs                jobs this machine has claim records for
    job                 one job's records in full
    logs                a job's own stdout+stderr, by byte offset
    runners             the machines you have verified (the authority on which
                        exist)
    peers               the machines this one trusts
    admit               trust another machine (you confirm it; never
                        automatic)
    remove              old name for `gb revoke`
    revoke              revoke a peer: every line, and its credential
    peer-token          per-node credentials: create, accept, list, legacy
    conductor           show or set which machine this one takes its jobs from
    identity            this machine's fingerprint and token path
    token               the bearer token's status, and the one way to rotate
                        it
    sessions            gb sessions this machine created
    session             request or end a gb session
    attach              PRINT the ssh command for a human to run
    selftest            dispatch end-to-end in a temp dir, then delete it

options:
  -h, --help            show this help message and exit
  --version             show program's version number and exit
```

Thirty-two subcommands. `token` (§13a) is the command that revokes API access, named here
because someone containing an exposure is the likeliest person to be reading this page in a
hurry. A subcommand is required —
there is no default action.

```
$ python3 bin/gb --version
gb 0.1.0
```

Usage errors exit `2` and name the missing argument:

```
$ python3 bin/gb
usage: gb [-h] [--version]
          {preflight,agents,post,shard,up,cloud,project,lane,link,keys,secret,invite,join,down,submit,cancel,jobs,job,logs,runners,peers,admit,remove,revoke,peer-token,conductor,identity,token,sessions,session,attach,selftest}
          ...
gb: error: the following arguments are required: command
```

(`gb nosuchcommand` prints the same usage, then `gb: error: argument command: invalid choice: 'nosuchcommand' (choose from …)` naming all thirty-two, and exits `2`.)

---

## 2. `gb preflight`

Runs sixteen checks against this machine (seventeen on Windows) and prints one line each, naming the **human action**
on every failure (CONTRACT §13). It is the command the installer runs last, and the answer to
"what is still missing here".

```
$ python3 bin/gb preflight --help
usage: gb preflight [-h] [--json] [--fresh-install]

options:
  -h, --help       show this help message and exit
  --json           structured result
  --fresh-install  the installer's own call: a missing token, claude or agent
                   login is a NOTE with the step that closes it, not a FAIL (a
                   later plain run stays strict)
```

| flag | type | default | meaning |
|---|---|---|---|
| `--json` | boolean | off | print the structured result instead of the report |
| `--fresh-install` | boolean | off | the installer's own call: a missing token, `claude` or agent login is a `note` naming the step that closes it, not a `fail`. A later plain run stays strict |

**Exit codes.** `0` when no check has status `fail`; `1` when any does. A `note` never causes a
non-zero exit — see below.

**Three statuses, not two.** `pass`, `fail`, and `note`. `note` is the honest third case: a
supported configuration that is not a fault and must not be reported as one. The table's last
column says which checks can return it; `agent-auth` on darwin is the subtle one, where the
expiry lives in the Keychain and cannot be read without pulling the token into a process.

**The sixteen checks, in the order they print** (plus `firewall` on Windows) (order is reading order: environment, then the
network boundary, then the agent, then Galaxy Brain's own files):

| check | passes when | can be a `note` |
|---|---|---|
| `python` | ≥ 3.8 (the oldest runner measured runs 3.8.10 — that is the floor, not a guess) | no |
| `git` | on PATH; every job runs in a worktree | no |
| `transport` | `trusted-networks` declares a LAN CIDR (a LAN peer) | yes, loopback-only with none declared |
| `bind` | `transport.resolve_bind()` returns an allowed address | no |
| `claude` | the binary is on PATH. **Never executed** — presence only | no |
| `agent-auth` | an expiry was read and it survives the next hour | yes, on darwin |
| `admitted-peers` | the file exists, is readable, and has ≥ 1 peer | yes, absent on a loopback-only machine |
| `runners` | the file exists and has ≥ 1 usable line | yes, absent on a loopback-only machine |
| `conductor` | present, mode 0600, and validates | yes, when absent |
| `token` | present at **exactly** 0600 | no |
| `runner.env` | absent, or present at exactly 0600 | yes, when absent |
| `loopback-trust` | `loopback-trusted` is absent. Present and honoured is a `note` (a warning) on a loopback-bound unit and a **fail** when the installed unit binds a LAN address; present but refused (symlink, owner, mode) is a `note` | yes, when present |
| `tmux` | on PATH | yes, when absent |
| `bus-capacity` | the bus is under the warning line (1 GiB; hard line 4 GiB, `galaxybrain/bus.py`) | yes, past the warning line; `fail` at the hard line |
| `bus-split` | one bus file is in use | yes, when another bus file was left behind (a cockpit appeared after the daemon started) |
| `service-unit` | the installed unit names a program and an allowed bind | yes, when no unit is installed |
| `firewall` | Windows only: the stack's own rule exists, for this Python, TCP 7431/8787, scoped to `trusted-networks` | no |

**What preflight refuses to do.**

* **It never mutates.** It does not create the token, the `runners` file, or the peer
  identity, even though it knows how — a check that creates what it checks passes the second
  time for the wrong reason. It names `gb identity` and `gb admit` instead, which is
  also how C-6 stays a human act rather than a side effect of a diagnostic.
* **It never opens the token or `runner.env`.** Both are checked with `os.stat`. The one file
  holding a secret that it does read is `conductor.json`, because a *shape* cannot be
  `stat`ed; it reads it through `transport.conductor_summary`, which reduces the token to a
  boolean inside its own frame. `tests/test_preflight.py` plants a sentinel token there and
  sweeps every rendered line and the whole JSON result for it.
* **It never runs `claude`, `git`, or a `requires:` probe and captures output**, because
  captured output is where an environment variable ends up. The single subprocess in the whole
  module is the macOS Keychain **presence** probe, run without `-w`, output to `/dev/null`.
* **It never fails on a check crashing.** An exception becomes one `FAIL` line naming it; the
  others still report.

Real run, against an empty state home (2026-12-01; this sandbox has `claude` installed but not
logged in, hence `agent-auth`):

```
$ python3 bin/gb preflight
gb preflight — 2026-12-01 09:05:43Z (state /tmp/gbdoc)
PASS python           3.12.3 at /usr/bin/python3 (>= 3.8)
PASS git              /usr/bin/git
NOTE transport        loopback-only (no trusted-networks declared) (not a failure: one machine running local jobs needs no declared network. To let other machines on your LAN reach this one, add the LAN's CIDR (for example 192.0.2.0/24) to the trusted-networks file in the state directory; see docs/INSTALL.md)
PASS bind             127.0.0.1 (loopback default; a LAN peer binds its declared trusted-networks address)
PASS claude           /usr/local/bin/claude (not executed here)
FAIL agent-auth       no credentials file at /tmp/gbdoc-home/.claude/.credentials.json and no Keychain item (Claude Code-credentials) -> run `claude` once on this machine to log in. Galaxy Brain never copies an agent's login between machines
NOTE admitted-peers   none yet: /tmp/gbdoc/admitted-peers (loopback-only, no other machine) (not a failure on one machine. When you add a second one, run `gb admit <fingerprint> <name>` after checking its announce bundle yourself)
NOTE runners          none yet: /tmp/gbdoc/runners (loopback-only, one machine) (not a failure on one machine. When you add a second one, create it with one `<fingerprint> <name> <k=v,k=v>` line per verified machine)
NOTE conductor        absent: /tmp/gbdoc/conductor.json (correct on the conductor's own machine: it tails its OWN bus and runs jobs assigned to itself (the conductor is also a runner), and mirrors the other runners' buses. On a RUNNER this absence instead means it tails no conductor and will run nothing: point it with `gb conductor set --name <conductor> --host <lan-addr> --fingerprint <conductor fp>`, then `gb peer-token create --for <conductor>` (a per-machine credential, over the LAN))
FAIL token            missing: /tmp/gbdoc/token -> run `gb identity` on this machine to create it (32 random bytes, 0600); every authenticated route needs it, and a machine with no token refuses everyone
NOTE runner.env       absent: /tmp/gbdoc/runner.env (normal until a job needs a third-party token; create it 0600 when a job needs a `needs:` name)
PASS loopback-trust   off (no /tmp/gbdoc/loopback-trusted): loopback confers no identity
PASS tmux             /usr/bin/tmux — attachable sessions available
PASS bus-capacity     0 B (warn at 1.0 GiB, hard at 4.0 GiB)
PASS bus-split        one bus: /tmp/gbdoc/events.jsonl
NOTE service-unit     no unit installed at /tmp/gbdoc-home/.config/systemd/user/fabricd.service (nothing supervises the daemon; you start gbd by hand and it does not survive a reboot. install.sh writes one)

2 finding(s) to fix: agent-auth, token
  - agent-auth: run `claude` once on this machine to log in. Galaxy Brain never copies an agent's login between machines
  - token: run `gb identity` on this machine to create it (32 random bytes, 0600); every authenticated route needs it, and a machine with no token refuses everyone
[exit 1]
```

Same machine after `gb identity`, a `trusted-networks` line, a `runners` line and `gb admit`:

```
$ python3 bin/gb preflight
gb preflight — 2026-12-01 09:05:44Z (state /tmp/gbdoc)
PASS python           3.12.3 at /usr/bin/python3 (>= 3.8)
PASS git              /usr/bin/git
PASS transport        LAN peer: trusted-networks declares 192.168.0.0/16
PASS bind             127.0.0.1 (loopback default; a LAN peer binds its declared trusted-networks address)
PASS claude           /usr/local/bin/claude (not executed here)
FAIL agent-auth       no credentials file at /tmp/gbdoc-home/.claude/.credentials.json and no Keychain item (Claude Code-credentials) -> run `claude` once on this machine to log in. Galaxy Brain never copies an agent's login between machines
PASS admitted-peers   /tmp/gbdoc/admitted-peers: 1 admitted
PASS runners          /tmp/gbdoc/runners: 1 machine(s) — sandbox
NOTE conductor        absent: /tmp/gbdoc/conductor.json (correct on the conductor's own machine: it tails its OWN bus and runs jobs assigned to itself (the conductor is also a runner), and mirrors the other runners' buses. On a RUNNER this absence instead means it tails no conductor and will run nothing: point it with `gb conductor set --name <conductor> --host <lan-addr> --fingerprint <conductor fp>`, then `gb peer-token create --for <conductor>` (a per-machine credential, over the LAN))
PASS token            /tmp/gbdoc/token present, mode 0600 (value not read)
NOTE runner.env       absent: /tmp/gbdoc/runner.env (normal until a job needs a third-party token; create it 0600 when a job needs a `needs:` name)
PASS loopback-trust   off (no /tmp/gbdoc/loopback-trusted): loopback confers no identity
PASS tmux             /usr/bin/tmux — attachable sessions available
PASS bus-capacity     353 B (warn at 1.0 GiB, hard at 4.0 GiB)
PASS bus-split        one bus: /tmp/gbdoc/events.jsonl
NOTE service-unit     no unit installed at /tmp/gbdoc-home/.config/systemd/user/fabricd.service (nothing supervises the daemon; you start gbd by hand and it does not survive a reboot. install.sh writes one)

1 finding(s) to fix: agent-auth
  - agent-auth: run `claude` once on this machine to log in. Galaxy Brain never copies an agent's login between machines
[exit 1]
```

The two mode failures, which are the ones with a one-command fix — real captures with the
files deliberately at 0644:

```
FAIL runner.env       /tmp/gbdoc/runner.env has mode 0644, must be 0600 -> chmod 600 /tmp/gbdoc/runner.env — until then every `needs:` refuses, by design
```

```
FAIL conductor        /tmp/gbdoc/conductor.json has mode 0644, must be 0600 (it holds the bearer token) -> chmod 600 /tmp/gbdoc/conductor.json
```

### `--json` shape

```json
{"checks": [{"action": "", "detail": "3.14.7 at /opt/homebrew/opt/python@3.14/bin/python3.14 (>= 3.8)", "name": "python", "ok": true, "status": "pass"}, ...],
 "failures": ["tailscale", "bind", "admitted-peers", "runners", "token"],
 "findings": ["tailscale: install Tailscale then run `tailscale up` ...", ...],
 "generated_at": 1786986884,
 "notes": ["agent-auth: logged in via the macOS Keychain (Claude Code-credentials), ...", ...],
 "ok": false,
 "state_home": "/tmp/fabric-doc3"}
```

| key | type | meaning |
|---|---|---|
| `ok` | boolean | true when no check has status `fail` |
| `generated_at` | int | unix seconds |
| `state_home` | string | absolute path |
| `checks` | array of objects | one per check, in print order; keys `name`, `status` (`pass`/`fail`/`note`), `ok` (boolean; a `note` is `true`), `detail`, `action` |
| `failures` | array of strings | names of the failing checks |
| `findings` | array of strings | `"<name>: <action or detail>"` per failure |
| `notes` | array of strings | `"<name>: <detail>"` per `note` |

Every string in the result is collapsed to one line by construction, so each rendered line is
one grep hit.

---

## 2a. `gb agents`

Exports Galaxy Brain's canonical agent-kind registry and this machine's measurement of each
kind. The human form is a short table with `KIND`, `BINARY`, `PRESENT`, `AUTH`, and `SOURCE`
columns. The registry is read at runtime, so a newly registered kind appears without a CLI
change.

```
$ gb agents --help
usage: gb agents [-h] [--json]

List the canonical agent-kind registry with this machine's read-only presence
and auth measurements.

options:
  -h, --help  show this help message and exit
  --json      stable machine-readable registry and probe results
```

| flag | type | default | meaning |
|---|---|---|---|
| `--json` | boolean | off | print the stable cross-repository registry object |

**Exit code.** Always `0` after a successful probe, including when one or every binary is
absent. Absence is a measurement, not a command failure.

### `--json` shape

Exactly one object is written to stdout. Each kind's own registry probe supplies `present` and
the auth state/source; only those auth fields are exported. A source is a public name such as
`macos-keychain` or the literal `~/.codex/auth.json`, never the credential's contents.

```json
{
  "kinds": {
    "claude": {
      "auth": {"source": "macos-keychain", "state": "unverifiable"},
      "binary": "claude",
      "present": true
    },
    "codex": {
      "auth": {"source": "~/.codex/auth.json", "state": "present"},
      "binary": "codex",
      "present": true
    }
  }
}
```

---

## 3. `gb post`

Posts a job **request** and lets placement choose the runner. Appends either `job-queued` or
`job-unassigned` to this machine's bus and reports which.

```
$ python3 bin/gb post --help
usage: gb post [-h] --repo REPO --ref REF [--prompt PROMPT]
               [--prompt-file PROMPT_FILE] [--agent AGENT] [--select k=v]
               [--requires CMD] [--needs NAME] --artifact ARTIFACT
               [--timeout TIMEOUT] [--json]
               [[-- ARGV...] ...]

positional arguments:
  [-- ARGV...]          run this argv as a COMMAND job (a test suite, a build)
                        instead of an agent; needs no `claude`. Put it after a
                        literal `--`. Mutually exclusive with
                        --prompt/--prompt-file.

options:
  -h, --help            show this help message and exit
  --repo REPO           clone source for the job's worktree
  --ref REF             a full 40-hex commit sha (never a branch name)
  --prompt PROMPT       the prompt, inline
  --prompt-file PROMPT_FILE
                        a path INSIDE the repo at that ref, relative to the
                        worktree (not read locally)
  --agent AGENT         which agent runs the prompt (claude, codex, ...);
                        default claude. Placement refuses a runner where that
                        agent is absent or unauthed. Not for command jobs —
                        those already name their argv.
  --select k=v          a label requirement; repeatable, ALL must match.
                        node=<runner name> is built in: it picks the runner
                        admitted under that name, no label needed
  --requires CMD        a probe the runner runs before claiming; must exit 0;
                        repeatable
  --needs NAME          a credential NAME (never a value); repeatable
  --artifact ARTIFACT   the relative path the job must produce
  --timeout TIMEOUT     timeout_s, 1..86400 (default 3600)
  --json
```

| flag | type | required | default | meaning |
|---|---|---|---|---|
| `--repo` | string | **yes** | — | clone source for the job's worktree, as the runner will see it |
| `--ref` | string | **yes** | — | a full 40-hex commit sha |
| `--artifact` | string | **yes** | — | the relative path inside the worktree the job must produce |
| `--prompt` | string | one of the two | `""` | the prompt, inline |
| `--prompt-file` | string | one of the two | `""` | a worktree-relative path **inside the repo at that ref** |
| `--agent` | string | no | `claude` | which agent runs the prompt (`claude`, `codex`, …). Placement refuses a runner where it is absent or unauthed. Refused on a command job. |
| `--select` | `k=v`, repeatable | no | none | a label requirement; **all** must match. **`node=<runner name>` is built in**: it picks the runner admitted under that name (the second column of the `runners` inventory), with no label written; an unknown name is refused as `no runner named X`, and `host=` and the other connection keys never match |
| `--requires` | string, repeatable | no | none | a probe the runner runs before claiming; must exit 0 |
| `--needs` | string, repeatable | no | none | a credential **name** (never a value) |
| `--timeout` | int | no | `3600` | `timeout_s`, valid range 1..86400 |
| `--json` | boolean | no | off | structured result |

Exactly one of `--prompt` / `--prompt-file` must be set: neither is a refusal and both is a
refusal.

**Exit codes.** `0` only when the outcome is `queued`. `1` for `unassigned`, for
`not-recorded` (the bus append failed), and for every refusal. `2` for a missing required
flag. The exit code is the same with and without `--json`.

**Four outcomes**, each a recorded fact rather than a return value nobody sees:

| outcome | bus event | exit | means |
|---|---|---|---|
| `queued` | `job-queued`, payload is the parsed spec verbatim | `0` | placed; the assignee will see it when it next tails |
| `unassigned` | `job-unassigned`, payload carries `reason`, `eligible`, `considered` | `1` | no runner satisfies the selectors, or the chosen machine does not hold a `needs:` name, or its agent auth expires inside this job's own `timeout_s`. **Never silently dropped, never executed** (D-20). |
| `not-recorded` | none — the append failed | `1` | a job that is not on the bus was not dispatched, because the runner pulls the bus and nothing else |
| refused | none | `1` | the request could never have been a spec; nothing was emitted, because there is no absence to explain |

### What `post` refuses to do

* **It refuses a branch or a tag for `--ref`, and refuses to resolve one for you.** A branch
  would make D-18's "the checked-out commit equals the spec's ref" a tautology that passes
  while proving nothing. The sha the operator posted is the sha the acceptance chain compares
  against.

  ```
  $ python3 bin/fabric post --repo /srv/git/agent-fabric.git --ref main --prompt x --artifact out/x.md
  fabric post: --ref must be a full 40-hex commit sha, not a branch or tag (got 'main').
    Resolve it first:  git -C <repo> rev-parse main
  ```

* **It never reads `--prompt-file` locally.** That path names a file inside the repo at that
  ref, on the runner. Reading a local file into the spec would put this machine's contents in
  a document that runs on another one, and CONTRACT §16.7 closes the absolute-path version of
  that as a credential-exfiltration path.

* **It refuses a malformed selector rather than skipping it.** A typo'd selector that silently
  vanished would place the job on a machine the author did not intend — the one placement
  mistake nobody notices.

  ```
  $ python3 bin/fabric post ... --select linux
  fabric post: --select expects k=v, got 'linux'
  ```

  The same refusal covers an empty key or value, and the same key given twice with different
  values.

* **`--needs` carries names, never values.** The value lives in one 0600 file on the runner
  and reaches exactly one process: the child whose spec named it.

* **It refuses an absolute `--artifact`**, an out-of-range `--timeout`, and both-or-neither
  prompt forms — all as `refused, N problem(s)`, listing every problem at once rather than the
  first:

  ```
  $ python3 bin/fabric post ... --prompt x --prompt-file P.md --artifact out/x.md
  fabric post: refused, 1 problem(s):
    - exactly one of prompt / prompt_file may be set; both are

  $ python3 bin/fabric post ... --artifact /etc/passwd
  fabric post: refused, 1 problem(s):
    - artifact must be relative to the worktree, not absolute: /etc/passwd

  $ python3 bin/fabric post ... --timeout 999999
  fabric post: refused, 1 problem(s):
    - timeout_s must be in 1..86400, got 999999

  $ python3 bin/fabric post ... --artifact out/x.md      # no prompt at all
  fabric post: refused, 1 problem(s):
    - exactly one of prompt / prompt_file must be set; neither is
  ```

* **There is no `--requester` flag.** `requester` is the literal string `"conductor"`; anything
  else is refused at spec parse. Sessions as requesters is a wall, not a policy (CONTRACT §8).

* **There is no `--assignee` flag.** You post a request; placement chooses. Binding a machine
  by hand would skip `placement.validate_assignee`, which is the check that the chosen machine
  actually satisfies every selector.

### Real run: a job that could not be placed

The empty-inventory case (D-20), captured live:

```
$ python3 bin/fabric post --repo /srv/git/agent-fabric.git --ref 0000000000000000000000000000000000000000 --prompt 'report only: summarise the repo' --artifact out/report.md --select os=linux --timeout 600
unassigned  20260817-171444-20d42a
  reason      the authoritative inventory is empty (/tmp/fabric-doc3/runners): no machine has been verified and recorded, so nothing can be placed (D-20)
  considered  (no machines in inventory)
  recorded    job-unassigned on /tmp/fabric-doc3/events.jsonl
```

The reason is a *different* string when the inventory is populated but nothing matches — which
is the distinction that makes an unassigned row actionable:

```
$ python3 bin/fabric post ... --select os=linux
unassigned  20260817-171448-7c5174
  reason      no runner satisfies os=linux
  considered  sandbox
  recorded    job-unassigned on /tmp/fabric-doc3/events.jsonl
```

```
$ python3 bin/fabric post ... --select os=darwin --select gpu=cuda
unassigned  20260817-171448-c22790
  reason      no runner satisfies gpu=cuda,os=darwin
  considered  sandbox
  recorded    job-unassigned on /tmp/fabric-doc3/events.jsonl
```

Note `considered` names the machines placement looked at. "No runner satisfies X, and here is
the list I had" is answerable; "unassigned" alone is not.

### Real run: a job that was placed

Against an inventory with one matching entry:

```
$ python3 bin/fabric post --repo /srv/git/agent-fabric.git --ref 0000000000000000000000000000000000000000 --prompt 'report only: summarise the repo' --artifact out/report.md --select os=darwin --timeout 600
queued  20260817-171445-7bbd48 -> sandbox
  spec_sha256 23f677258157d9af1f78eb2ecc8b2f4e45fb43b2b7c59f91f07bf85444a9160c
  bus         /tmp/fabric-doc3/events.jsonl
  auth        agent auth is present but its expiry is UNVERIFIABLE (source: macos-keychain): presence is provable without reading the secret and the expiry is not, so placement proceeds with this recorded rather than refusing a machine that is logged in (CONTRACT §16.13) [measured on this machine, not on sandbox: pass that runner's /api/health payload as place(health=...) to judge the target itself]
```

Read the `auth` line: it says which machine it measured. The CLI's default auth gate reads
**this** machine's credentials (`auth_source: "local-credentials-file"`), which is correct for
a local runner and is evidence about the wrong box for a remote one. There is no CLI flag to
pass a target's `/api/health` payload — that is a library-level input (`dispatch.place(health=…)`).

`note` appears when a check was deferred rather than answered:

```
  note        needs GITHUB_TOKEN not verified here: the runner refuses a name it does not hold before a worktree exists (CONTRACT §6)
```

### `--json` shape

Queued (real capture, one line reformatted onto several for reading — the keys and values are
verbatim):

```json
{"appended": true,
 "assignee": {"fingerprint": "SHA256:fakefingerprintfakefingerprintfakefinger", "name": "sandbox"},
 "auth": "agent auth is present but its expiry is UNVERIFIABLE (source: macos-keychain): ...",
 "auth_source": "local-credentials-file",
 "bus": "/tmp/fabric-doc3/events.jsonl",
 "considered": ["sandbox"],
 "eligible": 1,
 "event": {"cwd": "", "job": {...the spec...}, "last_msg": "", "mid": "", "msg": "queued for sandbox: prompt file prompts/report.md", "ntype": "", "session": "job/20260817-171445-674596", "source": "conductor", "state": "job-queued", "ts": 1786986885, "window": ""},
 "job_id": "20260817-171445-674596",
 "note": "needs GITHUB_TOKEN not verified here: the runner refuses a name it does not hold before a worktree exists (CONTRACT §6)",
 "outcome": "queued",
 "reason": "",
 "spec": {"artifact": "out/report.md", "assignee": {"fingerprint": "SHA256:fakefingerprintfakefingerprintfakefinger", "name": "sandbox"}, "job_id": "20260817-171445-674596", "needs": ["GITHUB_TOKEN"], "prompt": "", "prompt_file": "prompts/report.md", "ref": "0000000000000000000000000000000000000000", "repo": "/srv/git/agent-fabric.git", "requester": "conductor", "requires": ["command -v git"], "restart": "never", "selectors": {"os": "darwin"}, "timeout_s": 3600, "version": 1},
 "spec_sha256": "b9dfc873e171334ca5932e2cccc2d4c6bbb102fb68b3355882916ea1b6fbcf0c"}
```

| key | type | present when | meaning |
|---|---|---|---|
| `outcome` | string | always | `queued`, `unassigned`, or `not-recorded` |
| `job_id` | string | always | `<yyyymmdd>-<hhmmss>-<6 hex>`, UTC, sortable |
| `assignee` | object or null | always | `{name, fingerprint}`, or `null` when nobody was chosen |
| `spec` | object or null | queued | the parsed spec, verbatim — the same bytes the runner reads |
| `spec_sha256` | string | queued | canonical hash of `spec`; `""` when unassigned |
| `event` | object | always | the bus event as appended; `job` holds the spec (queued) or the refusal payload (unassigned) |
| `appended` | boolean | always | false means `outcome` is `not-recorded` |
| `bus` | string | always | the bus file written to |
| `eligible` | int | always | how many inventory machines satisfied the selectors |
| `considered` | array of strings | always | every machine name placement looked at |
| `reason` | string | always | the refusal reason; `""` when queued |
| `auth`, `auth_source` | string | when an auth gate ran | the reason, and which of the three gates produced it (`local-credentials-file`, `target-health`, `injected`). **Kept on the success path too** — §16.13 permits an unverifiable target "with the reason recorded", and a reason reported only on refusal is discarded, not recorded. |
| `note` | string | always | a deferred check, or `""` |
| `missing_credential` | string | needs refusal only | the `needs:` name the assignee does not hold |

The unassigned shape has `spec: null`, `spec_sha256: ""`, `assignee: null` (when nobody was
chosen), and `event.job` carrying `reason`, `eligible`, `considered` instead of a spec.

---

## 3a. `gb shard`

Runs one test suite as N command jobs and prints **one merged line**. It is a client of what
already exists: each shard is posted the way `gb post` posts a command job (§3), the wait reads
this machine's bus, and a shard's result is read back over routes that already exist. No route
or event kind is new, and a runner does not know a job is a shard. The one runner change is two
more fields on its periodic `runner-health` line, `cpus` and `mem_available_bytes` (EVENTS.md),
which placement reads.

```
$ python3 bin/gb shard --help
usage: gb shard [-h] --shards SHARDS --repo REPO --ref REF
                [--checkout CHECKOUT] [--node NAME] [--max-load PER_CORE]
                [--min-free-gb GB] [--select k=v] [--shard-ttl SECONDS]
                [--json]
                suite

positional arguments:
  suite                galaxy-brain, minds-eye, python:<dir>[:<start>] or
                       playwright:<dir>

options:
  -h, --help           show this help message and exit
  --shards SHARDS      how many jobs to split it into
  --repo REPO          clone source for each shard's worktree
  --ref REF            a full 40-hex commit sha (never a branch name)
  --checkout CHECKOUT  a local clone holding --ref, to plan from (default: the
                       current directory)
  --node NAME          a runner shards may go to, placed by its measured load
                       and free memory; repeatable (default: placement
                       chooses)
  --max-load PER_CORE  refuse a --node whose one-minute load per core is over
                       this (default 1.0)
  --min-free-gb GB     refuse a --node with less available memory than this
                       (default 1.5)
  --select k=v         a label requirement for every shard; repeatable
  --shard-ttl SECONDS  the TTL of a cloud machine started for a shard (default
                       1800); the shard's job timeout is this less the boot
                       margin
  --json
```

`SUITE` is `galaxy-brain` or `minds-eye` (each a unittest suite under `tests/`),
`python:<dir>[:<start>]` for another unittest suite (`<start>` defaults to `tests`), or
`playwright:<dir>` for a Playwright project. `<dir>` is relative to the repository.

**What it does, in order:**

1. **Plans from the ref, never the working tree.** `git archive <ref> -- <dir>` from `--checkout`
   (default: the current directory) into a temp directory. A Python suite is discovered there in
   a child process (its own TMPDIR and state homes, run from the suite's directory as the shard
   is) and counted per module as loading that module yields, so a module that imports another
   module's test class is credited with the copy it will run again; modules are dealt
   onto the shards largest first, so the same ref always gives the same plan. That count is the
   **unsharded count**. A Playwright suite's count is `npx --no-install playwright test --list`'s
   `Total:` line (a tree without playwright installed is refused, never fetched from a registry),
   and Playwright splits it itself with `--shard=i/n`.
   **Planning runs the ref's code on this machine**: discovery imports every test module, and
   playwright evaluates its config. So only plan from a ref you would run. The child gets PATH and
   the locale from your environment and nothing else (HOME, TMPDIR and the state homes are a scratch
   directory, so no token reaches it), and it is stopped after 300 s.
2. **Places each shard by measurement, never by the order the nodes were named in.** Each `--node`
   is judged on its last `runner-health` line on this bus: refused when that line is missing or
   older than 660 s, when its one-minute load per core is over `--max-load` (default 1.0), or when
   its available memory is under `--min-free-gb` (default 1.5). A node that does not report memory
   (macOS, Windows) is judged on load alone, and the plan says so. Each shard then goes to the fit
   node whose load per core is lowest counting the shards already given to it, one busy core per
   shard. When no node is fit, nothing is posted and every node's reason is printed. Without
   `--node`, `gb post`'s own placement chooses.
3. **Posts one command job per shard**, each with `--select node=<its node>`
   plus any `--select` on all of them, with `--artifact out/shard-<i>.json`. The argv is
   `python3 -c <wrapper> <config>`: the wrapper travels in the job, so a shard runs in any
   repository at any ref. It gives the test process a **TMPDIR of its own** (`gb-shard-<i>-…`,
   removed after), writes `{tests, failures, errors, skipped, rc, secs, …}` to the artifact, prints
   the same bytes in its log as one `GB-SHARD-RESULT` line, and exits with the tests' status. If any
   shard is not queued, the ones that were are cancelled (`gb cancel`'s request) and nothing waits.
4. **Waits** on this machine's bus for each job's terminal event (`job-done`, `job-failed`,
   `job-unassigned`, `job-refused`, `job-cancelled`), for at most `--shard-ttl` plus two minutes.
   A runner on another machine reaches this bus the usual way (federation's mirror).
   A shard with no terminal event by then is cancelled (`gb cancel`'s request), and so is every
   unfinished shard on Ctrl-C: nothing `gb shard` posted is left queued after it.
5. **Reads each result, and believes it only if it hashes to the `artifact_sha256` the runner put
   on the event.** From the job's worktree when the job ran on this machine; else from the job's
   log here; else from the runner's `GET /api/jobs/<id>/log` (API.md §4), with this machine's
   per-node credential for that runner.
6. **Merges and judges.** **FAIL** when any shard exited non-zero, had a failure or an error, could
   not be placed, did not finish, could not be read, ran a different number of tests than it was
   given, **or when the shards' tests do not sum to the unsharded count.** That last check is the
   point: a module that fell between shards exits 0 with no failures and only the count can tell.

**`--shard-ttl`** (default 1800 s) sizes a cloud machine started for a shard. The shard's job
timeout is the TTL less the 300 s boot margin (`cloud/autoscale.py` `BOOT_MARGIN_S`), and the
autoscaler's plan gives a machine started for jobs that each carry a timeout a TTL of the longest
timeout plus that margin, never more than the cloud file's `ttl_hours` (rule 8 there). The Governor
reserves a machine's whole TTL against the cap, so four half-hour shards reserve four half-hours,
not four times `ttl_hours`. Below 360 s it is refused. (The autoscaler's plan is a pure function
that nothing in this release calls on a timer; the TTL takes effect wherever it is driven.)

**Output.** The plan and one line per shard go to stderr; the one merged line goes to stdout:

```
gb shard: ok, galaxy-brain at <ref12>: 4 shards, <n> tests (unsharded <n>), 0 failures, 0 errors, <k> skipped, slowest shard <s>s
gb shard: FAIL, python:suite at <ref12>: 2 shards, 6 tests (unsharded 7), 0 failures, 0 errors, 0 skipped, slowest shard 3.1s
  - shard 1 on node-a: ran 3 of its 4 tests
  - the shards ran 6 tests, the unsharded suite has 7 (-1)
```

(The second is the dropped-module fault `tests/test_shard.py` plants.) **Exit codes:** 0 ok; 1 any
FAIL or refusal (a bad `--ref`, a suite name it does not know, a ref the checkout does not hold,
more shards than modules, no `--node` fit for a shard); 2 usage. **`--json`:** `{ok, line,
problems, jobs: [{index, job_id, node}], placement: {assignment, measured, refused}, plan: {suite, kind, dir, start, ref, of, total}, shards: [{index, tests, artifact}]}`.

**What `shard` refuses to do:** plan from a working tree (only a committed ref); merge a result
whose bytes do not hash to what the runner reported; call a run green on exit codes alone; send
a shard to a node it has no fresh measurement of, or one over the load or under the memory floor.

---

## 4. `gb cancel`

Requests cancellation of a job. Appends `job-cancel-requested` to this machine's bus.

```
$ python3 bin/fabric cancel --help
usage: fabric cancel [-h] [--reason REASON] [--json] job_id

positional arguments:
  job_id

options:
  -h, --help       show this help message and exit
  --reason REASON
  --json
```

| argument | type | required | default | meaning |
|---|---|---|---|---|
| `job_id` | positional | **yes** | — | as printed by `gb post` |
| `--reason` | string | no | `""` → `"cancel requested on the conductor"` | one human line, recorded on the event |
| `--json` | boolean | no | off | structured result |

**Exit codes.** `0` when the event was appended; `1` when the append failed or the job id was
refused.

**It reports `requested`, never `cancelled`.** Cancellation flows by pull, exactly like
dispatch: the runner sees this while tailing, kills the child, and reports `job-cancelled`
itself. There is deliberately **no cancel route on a runner** — "no inbound route can cause
execution or mutation" (D-10) is worth more than the seconds a push would save. So the only
truthful thing this command can report is that the request is recorded. Claiming the job is
cancelled would be a verdict about a process on another machine, sourced from the one party
that cannot observe it.

There is no `--force`, no `--kill`, and no `--wait`. Whether the child actually died is the
runner's fact to report.

```
$ python3 bin/fabric cancel 20260817-171445-7bbd48 --reason 'no longer needed'
requested  20260817-171445-7bbd48
  requested, not cancelled: the runner emits job-cancelled after it acts (cancellation flows by pull — D-10)
  recorded    job-cancel-requested on /tmp/fabric-doc3/events.jsonl
```

**It refuses a job id that is not one**, rather than appending an event naming a nonexistent
job — a row no human could resolve. This is also the only one of the three job-id commands
that validates the id (see §6 and §7):

```
$ python3 bin/fabric cancel not-a-job-id
fabric cancel: not a job id: 'not-a-job-id' — expected <yyyymmdd>-<hhmmss>-<6 hex> as printed by `fabric post`
```

Note that cancel does **not** check that the job exists — it will happily record a request for
a well-formed id that was never posted. The id is validated for shape, not for existence,
because the conductor is not the machine holding the job's records.

### `--json` shape

```json
{"appended": true,
 "bus": "/tmp/fabric-doc3/events.jsonl",
 "event": {"cwd": "", "job": {"job_id": "20260817-171445-7bbd48", "reason": "no longer needed", "requested_by": "conductor"}, "last_msg": "", "mid": "", "msg": "cancel requested for 20260817-171445-7bbd48: no longer needed (the runner acts on its next tail)", "ntype": "", "session": "job/20260817-171445-7bbd48", "source": "conductor", "state": "job-cancel-requested", "ts": 1786986885, "window": ""},
 "job_id": "20260817-171445-7bbd48",
 "note": "requested, not cancelled: the runner emits job-cancelled after it acts (cancellation flows by pull — D-10)",
 "outcome": "requested",
 "reason": "no longer needed"}
```

`outcome` is `requested` or `not-recorded`. Never `cancelled`.

---

## 5. `gb jobs`

Lists every job **this machine has a claim record for**, newest first.

```
$ python3 bin/gb jobs --help
usage: gb jobs [-h] [--json] {archive,unarchive} ...

positional arguments:
  {archive,unarchive}
    archive            move finished jobs older than --older-than into jobs-
                       archive/ (records move and unarchive restores them; the
                       finished job's worktree is REMOVED, not restorable,
                       unless --keep-worktrees)
    unarchive          move archived jobs back into jobs/

options:
  -h, --help           show this help message and exit
  --json
```

(`archive` and `unarchive` are §5a.)

| flag | type | default | meaning |
|---|---|---|---|
| `--json` | boolean | off | structured result |

**Exit code.** `0` always, including when there are no jobs.

**Read this carefully: it is a runner-side command.** It reads `$GB_STATE/jobs/*.claim`,
not the bus. Run on the conductor, it lists nothing even immediately after a successful
`post`, because the conductor placed the job and the *runner* will claim it. Real capture,
after two successful queued posts on the same machine:

```
$ python3 bin/fabric jobs
no jobs on this machine (/tmp/fabric-doc3/jobs)
```

That is not a bug and not an empty-state message standing in for a failure — a job with no
claim record on this machine is a job this machine did not run. To see what the conductor
dispatched, read the bus (**[EVENTS.md](EVENTS.md)**) or a runner's `GET /api/jobs`
(**[API.md](API.md)**).

Claim/done/child records are read rather than the bus because they are written *first* — the
done record lands before the result event (CONTRACT §4.3) — so they are never behind the bus,
and a machine that could not reach the bus still knows what it did.

The populated table's header and format come from source; a run with real claim records could
not be captured on this machine, which has no daemon that has ever claimed a job:

```
JOB                      STATE      ASSIGNEE     LOG BYTES
```

`STATE` is the done record's `outcome` if the job finished, `claimed` if there is a claim and
no done record, `unknown` if neither.

### `--json` shape

`{"jobs": [ <row>, ... ], "state_home": "<path>"}`, newest first. Each row is the same object
`gb job --json` prints — see §6.


### 5a. `gb jobs archive` and `gb jobs unarchive`

Added 2026-12-01, after a Windows runner with 4,117 job records took 8 to 87 s to answer
`GET /api/jobs`. Archiving keeps `jobs/` the size of recent work; it is **off by default**:
nothing archives unless someone runs this (gbd has no schedule for it).

```
$ gb jobs archive --help
usage: gb jobs archive [-h] --older-than OLDER_THAN [--dry-run]
                       [--keep-worktrees] [--json]

options:
  -h, --help            show this help message and exit
  --older-than OLDER_THAN
                        age of the done record: 7d, 12h, 30m, 90s, or days
  --dry-run             report, move and remove nothing
  --keep-worktrees      archive the records but leave every job's worktree
                        directory (by default a finished job's worktree is
                        removed, unless a child may still be running)
  --json
$ gb jobs unarchive --help
usage: gb jobs unarchive [-h] [--all] [--dry-run] [--json] [job_ids ...]

positional arguments:
  job_ids

options:
  -h, --help  show this help message and exit
  --all       every archived job
  --dry-run   report, move nothing
  --json
```

| flag | meaning |
|---|---|
| `archive --older-than AGE` | required. A job qualifies when its done record's `ended_at` (else the file's mtime) is older than AGE. |
| `--dry-run` | list what would move and which worktrees would go; move, remove and create nothing. |
| `--keep-worktrees` | the escape: archive the records, leave every worktree directory. |
| `unarchive JOB_ID ...` / `--all` | one or more ids, or every job in the archive. Exactly one of the two. |
| `--json` | the report as one object (below). |

**What moves, and what never does.** Every file named `<job_id>.<suffix>` in `jobs/` (spec,
claim, child, done, log, and any other suffix on a real job id) moves into `jobs-archive/`, a
sibling of `jobs/` under the state home, under the same name, by rename: **the records move,
and none is ever deleted**; `unarchive` puts them back. **The worktree directory is the one
thing removed, and `unarchive` cannot restore it**; `--keep-worktrees` keeps it. Only a job with a **done record** qualifies (any outcome: done, failed, refused,
cancelled). A claim with no done record is running and an id with no claim is not this
runner's yet: neither is ever touched. **Worktree directories (`jobs/<job_id>/`) are never
moved**, because another repository's git metadata may point at one. They are **removed** after
the records have moved (`git worktree remove`, then the directory, then `prune`, with the repo
named in the job's `.spec`), since nothing else removes a finished job's checkout. A worktree
**stays**, named with its reason under `worktree_left` / `worktree_left_reasons`, when
`--keep-worktrees` is given; when the `.child` sidecar or the claim names a process that is
still alive (pid and start time both match), or the sidecar exists but cannot be read; when a
session record whose `cwd` is inside it is live or of unknown liveness; or when the path is a
link or resolves outside `jobs/`. A removal that did not finish is under `worktree_failed`
(the records stay archived); removed ids are under `worktree_removed`, and `--dry-run` lists
`would_remove_worktree`. A worktree is also kept when the job's `.spec` is missing (no repo
to prune git's record in), or when the pid in `.child` or the claim has **no recorded start
time**, or its current start time **cannot be read** while the OS still shows the pid (always
the case on Windows when PowerShell fails or times out): an unverifiable process is a live
one here, the opposite of how reconciliation adopts a child. The session check uses the `cwd`
recorded when the session started, not where its shell is now, and a jobs-only install (no
sessions module, no session list) simply has none to check.

**Atomic per job.** The done record moves last; if any rename fails, the files already moved
are renamed back and the job is reported under `failed`. A file that already exists at the
destination is never overwritten: the job is `skipped`. `unarchive` reads the archive
directory itself, so records moved there by hand come back too; files there that are not a
job's records (a move list `.tsv`, an undo `.ps1`) are never moved and never parsed.

**Why `jobs-archive/`, a sibling.** It is where an operator had already moved 3,252 finished
jobs by hand on a Windows runner (2026-12-01), so `GET /api/jobs/<job_id>` and its `/log` find
those records with no migration. Beside `jobs/` under one state home it is the same filesystem
in any normal install, so each move is one atomic rename; and being outside `jobs/`, no scanner
of `jobs/` (`gb jobs`, `GET /api/jobs`, reconciliation) can see it. An archived id still
resolves on the detail and log routes (API.md §8, `archived: true`).

**Manifest.** `jobs-archive/manifest.jsonl`, one line per job per operation, appended and
fsynced after the moves (a failed manifest write moves the job back):
`{"op": "archive", "job_id", "files": [names], "at": epoch, "ended_at": epoch, "outcome"}` and
`{"op": "unarchive", "job_id", "files", "at"}`.

**Exit codes.** `0` when nothing failed; `1` when a job failed to move (or, for `unarchive`, an
id was not in the archive); `2` for a bad `--older-than` or neither/both of ids and `--all`.

`--json` shapes: archive `{"archived": [id], "would_archive": [id], "skipped": [{job_id, reason}],
"failed": [{job_id, reason}], "too_recent": n, "unfinished": n, "worktree_left": [id], "archive_dir": path, "dry_run": bool}`;
unarchive `{"unarchived", "would_unarchive", "skipped", "failed", "missing", "dry_run"}`.

---

## 6. `gb job`

One job's records in full: the claim record, the child-identity sidecar, the done record, the
log's size.

```
$ python3 bin/fabric job --help
usage: fabric job [-h] [--json] job_id

positional arguments:
  job_id

options:
  -h, --help  show this help message and exit
  --json
```

| argument | type | required | meaning |
|---|---|---|---|
| `job_id` | positional | **yes** | the job id |
| `--json` | boolean | no | structured result |

**Exit codes.** `0` when there is a claim record or a done record; `1` when there is neither
— in both the text and the `--json` form. The `--json` form still prints the full skeleton on
exit 1, so a consumer gets `state: "unknown"` rather than nothing.

```
$ python3 bin/fabric job 20260817-171445-7bbd48
fabric job: no records for 20260817-171445-7bbd48 under /tmp/fabric-doc3/jobs
```

```
$ python3 bin/fabric job 20260817-171445-7bbd48 --json
{"assignee": null, "child": {}, "claim": {}, "done": {}, "job_id": "20260817-171445-7bbd48", "log": "/tmp/fabric-doc3/jobs/20260817-171445-7bbd48.log", "log_bytes": null, "log_state": "absent", "pid": null, "pid_start": "", "spec_sha256": "", "state": "unknown", "worktree": "/tmp/fabric-doc3/jobs/20260817-171445-7bbd48"}
```

| key | type | meaning |
|---|---|---|
| `job_id` | string | echoed |
| `state` | string | the done record's `outcome`, else `claimed`, else `unknown` |
| `assignee` | string or null | the runner's name, from the claim or done record |
| `pid`, `pid_start` | int/null, string | the child's identity — a pid **plus** its start time, because a bare pid is not an identity |
| `spec_sha256` | string | from the claim record |
| `worktree` | string | the job's worktree path, which contains the job id (D-18) |
| `log`, `log_bytes`, `log_state` | string, int or null, string | the log's path; its size only when `log_state` is `measured`, else null with `absent` or `unreadable` (the text form prints that word, never a 0) |
| `claim`, `child`, `done` | objects | the raw records, `{}` when absent |

The text form prints the same fields as aligned lines, plus `done` as compact JSON when the
job has finished.

**A note on the positional argument.** Unlike `cancel`, `job` does not validate the id against
the job-id format — it validates only that the string is safe as a filename component. A
non-job-id is therefore reported as "no records" rather than as "not a job id":

```
$ python3 bin/fabric job not-a-job-id
fabric job: no records for not-a-job-id under /tmp/fabric-doc3/jobs
```

---

## 7. `gb logs`

A job's own stdout and stderr, read by byte offset — the same cursor discipline as the bus.

```
$ python3 bin/fabric logs --help
usage: fabric logs [-h] [--from N] [--json] job_id

positional arguments:
  job_id

options:
  -h, --help  show this help message and exit
  --from N
  --json
```

| argument | type | required | default | meaning |
|---|---|---|---|---|
| `job_id` | positional | **yes** | — | the job id |
| `--from N` | int | no | `0` | start at byte offset N. Negative values are clamped to 0. |
| `--json` | boolean | no | off | structured result |

**Exit codes.** `0` on a successful read (including an empty file); `1` when the file cannot
be opened, with the errno named. `0` on `BrokenPipeError`, so `gb logs <job> | head` is
clean.

**This is the one command that can print a leaked secret, and that is a considered decision.**
CONTRACT §4.3 requires the child's output to be a file from the first instant — otherwise
adopting a running child after a daemon restart is unimplementable — and PROPOSALS §2.3 names
that file as the single surface where a credential value can linger. The file is 0600, it stays
on the machine that ran the job, and **it is not fetchable over any route in phase 1**.
Printing it locally is the operator reading their own file.

There is no `--follow`. Re-run with `--from` set to the previous `next` value; that is the same
resumable-by-offset discipline the bus and the session stream use, and it needs no long-lived
process.

The byte range goes to **stderr**, so piping stdout gives you exactly the log bytes:

```
$ python3 bin/fabric logs 20260817-171200-7e27ff
starting job
reading the repo
wrote out/report.md
-- /tmp/fabric-doc3/jobs/20260817-171200-7e27ff.log bytes 0..50
```

```
$ python3 bin/fabric logs 20260817-171200-7e27ff --from 13
reading the repo
wrote out/report.md
-- /tmp/fabric-doc3/jobs/20260817-171200-7e27ff.log bytes 13..50
```

(The log file in those two captures was written by hand into the sandbox so the offset
behaviour could be shown; the commands, the offsets and the byte counts are real, but no
`claude` job produced that text. A real job's log is written by `proc.spawn_to_file`.)

Missing file:

```
$ python3 bin/fabric logs 20260817-171445-7bbd48
fabric logs: cannot read /tmp/fabric-doc3/jobs/20260817-171445-7bbd48.log (errno 2)
```

Bytes that are not valid UTF-8 are decoded with `errors="replace"` rather than refused: a
partial multi-byte character at the end of a live log is normal, and a reader that raised on
it would be unusable exactly while the job is running.

### `--json` shape

```json
{"from": 0, "job_id": "20260817-171200-7e27ff", "log": "/tmp/fabric-doc3/jobs/20260817-171200-7e27ff.log", "next": 50, "text": "starting job\nreading the repo\nwrote out/report.md\n"}
```

| key | type | meaning |
|---|---|---|
| `job_id` | string | echoed |
| `log` | string | the file read |
| `from` | int | the offset requested (clamped to ≥ 0) |
| `next` | int | `from + bytes read` — pass this as the next `--from` |
| `text` | string | the bytes, UTF-8 decoded with replacement |

---

## 8. `gb runners`

Prints the **authoritative inventory** (D-20) — the operator's `runners` file, read back to them.

```
$ python3 bin/fabric runners --help
usage: fabric runners [-h] [--json]

options:
  -h, --help  show this help message and exit
  --json
```

| flag | type | default | meaning |
|---|---|---|---|
| `--json` | boolean | off | structured result |

**Exit code.** `0` always, including when the file is missing or empty.

**There is no command that writes this file.** It is edited by hand, on purpose: a runner's
self-report never overrides it, and D-20's whole point is that a machine is in the fleet
because a human verified it and wrote it down. One line per machine:

```
<fingerprint> <name> [<k=v,k=v>]
```

`#` comments and blank lines are ignored. The labels field is optional — a machine with no
labels only ever runs selector-free jobs. A line with **fewer than two fields is skipped**
rather than half-read (a fingerprint with no name cannot be reported to a human), and a
duplicate fingerprint keeps the **first** entry, so an appended line cannot silently re-label
an admitted machine.

Empty or missing:

```
$ python3 bin/fabric runners
no runners in /tmp/fabric-doc3/runners
add one `<fingerprint> <name> <k=v,k=v>` line per verified machine (D-20)
```

Populated. Rows are sorted by name; the `LABELS` column is a fixed 16 wide and a longer label
set runs into the fingerprint column, as here:

```
$ python3 bin/fabric runners
NAME           LABELS           FINGERPRINT
sandbox        gpu=none,os=darwin SHA256:fakefingerprintfakefingerprintfakefinger
```

A one-field line appended to the same file produces no row and no warning — it is simply not
there when you look:

```
$ python3 bin/fabric runners
NAME           LABELS           FINGERPRINT
sandbox        gpu=none,os=darwin SHA256:fakefingerprintfakefingerprintfakefinger
```

That silence is the one sharp edge in this file's handling: if a machine you added does not
appear, the line is malformed. `gb preflight`'s `runners` check names the same rule.

### `--json` shape

```json
{"path": "/tmp/fabric-doc3/runners", "runners": {"SHA256:fakefingerprintfakefingerprintfakefinger": {"labels": {"gpu": "none", "os": "darwin"}, "name": "sandbox"}}}
```

Keyed by fingerprint, because the fingerprint is the identity and the name is a label on it.

---

## 9. `gb peers`

Prints the admitted peers — the file C-6 is about.

```
$ python3 bin/fabric peers --help
usage: fabric peers [-h] [--json]

options:
  -h, --help  show this help message and exit
  --json
```

| flag | type | default | meaning |
|---|---|---|---|
| `--json` | boolean | off | structured result |

**Exit code.** `0` always.

Fingerprints and names only. **It never prints the file's contents beyond that** — fingerprints
are already on the bus in every `peer-admitted` event and are not secrets; nothing else in that
file is anybody's business.

```
$ python3 bin/fabric peers
no admitted peers in /tmp/fabric-doc3/admitted-peers
admit one with `fabric admit <fingerprint> <name>` after verifying the out-of-band announce bundle by hand (C-6)
```

```
$ python3 bin/fabric peers
sandbox        SHA256:fakefingerprintfakefingerprintfakefinger
```

### `--json` shape

```json
{"path": "/tmp/fabric-doc3/admitted-peers", "peers": {"SHA256:fakefingerprintfakefingerprintfakefinger": "sandbox"}}
```

`peers` maps fingerprint to name.

---

## 10. `gb admit`

Admits a peer. **The operator's own act** (C-6), which is why it confirms before it writes.

```
$ python3 bin/fabric admit --help
usage: fabric admit [-h] [--yes] fingerprint name

positional arguments:
  fingerprint
  name

options:
  -h, --help   show this help message and exit
  --yes        skip the confirmation prompt (for a scripted install)
```

| argument | type | required | meaning |
|---|---|---|---|
| `fingerprint` | positional | **yes** | `SHA256:<base64>`, as `gb identity` prints on the other machine, or `ssh-keygen -lf <pub>` |
| `name` | positional | **yes** | a short `[A-Za-z0-9._-]` machine name |
| `--yes` | boolean | no | skip the prompt. For a scripted install where the fingerprint was already verified. |

**No `--json`.** This command's output exists so a human can compare two strings.

**Exit codes.** `0` when the peer was written; `1` on abort, on a non-interactive run without
`--yes`, and on a malformed fingerprint or name.

**What it refuses to do.** It prints the fingerprint back **before** anything happens, because
the failure this gate exists to prevent is admitting the wrong machine after a copy-paste, and
the only defence against that is a human comparing two strings on purpose. In a
non-interactive shell without `--yes` it **refuses**: silence is not consent, and an installer
that admitted a peer because nobody was watching would make C-6 a comment.

```
$ python3 bin/fabric admit SHA256:fakefingerprintfakefingerprintfakefinger sandbox
about to admit this peer to /tmp/fabric-doc3/admitted-peers:
  fingerprint  SHA256:fakefingerprintfakefingerprintfakefinger
  name         sandbox
Verify it against the out-of-band announce bundle (`ssh-keygen -lf <pub>` prints the same string). This admits a keyboard-adjacent surface — C-6 is your gate, not a daemon's.
fabric admit: refusing to admit without confirmation in a non-interactive shell. Re-run with --yes if you have already verified the fingerprint.
```

Interactively, it reads `yes` from a tty; anything else — including EOF or Ctrl-C — aborts with
`aborted, nothing written`. With `--yes`:

```
$ python3 bin/fabric admit SHA256:fakefingerprintfakefingerprintfakefinger sandbox --yes
about to admit this peer to /tmp/fabric-doc3/admitted-peers:
  fingerprint  SHA256:fakefingerprintfakefingerprintfakefinger
  name         sandbox
Verify it against the out-of-band announce bundle (`ssh-keygen -lf <pub>` prints the same string). This admits a keyboard-adjacent surface — C-6 is your gate, not a daemon's.
admitted SHA256:fakefingerprintfakefingerprintfakefinger as sandbox
```

Both arguments are validated, after the confirmation and before the write:

```
$ python3 bin/fabric admit not-a-fingerprint somebox --yes
fabric admit: not a fingerprint: 'not-a-fingerprint' — expected 'SHA256:<base64>' as printed by ensure_identity() or `ssh-keygen -lf`

$ python3 bin/fabric admit SHA256:fakefingerprintfakefingerprintfakefinger 'bad;name' --yes
fabric admit: not a peer name: 'bad;name' — expected a short [A-Za-z0-9._-] machine name, because this name appears in bus `session` fields and in file paths
```

Admitting appends a `peer-admitted` event to this machine's bus. Admission does **not** put the
machine in the `runners` inventory — those are two separate acts on two separate files:
`admitted-peers` says who may authenticate, `runners` says what the fleet is.

---

## 11. `gb revoke` (and `gb remove`)

Revokes a peer: every file that knows it loses it, and its credential stops working on the next
request. This is the one command that actually cuts a peer's access (auto-join R1, R7).

```
$ python3 bin/gb revoke --help
usage: gb revoke [-h] peer

positional arguments:
  peer        its name or fingerprint

options:
  -h, --help  show this help message and exit
```

| argument | type | required | meaning |
|---|---|---|---|
| `peer` | positional | **yes** | its name, or its fingerprint when a name is ambiguous |

What it does, in order:

1. moves the peer's `peer-tokens` line(s) to `peer-tokens.revoked` (a tombstone, so a later use
   of that secret is reported as `auth-refused {reason: revoked}`, not as a stranger);
2. removes its `admitted-peers` line;
3. removes its `runners` line, keeping every other line and comment;
4. deletes this machine's own outbound secret for it (`peer-creds/`);
5. appends `peer-revoked` — name, fingerprint, who, what was removed, and any job it had claimed
   and not finished. Never a secret or a credential hash.

Authorization is the AND of `peer-tokens` and `admitted-peers`, both read on every request, so the
next request carrying its credential gets a 401 with no daemon restart.

**No `--json`, and no confirmation.** A gate on the *closing* of a door is a gate that gets skipped
in the one situation where speed matters.

**Exit codes.** `0` when the peer was found and revoked; `1` when nothing names it.

```
$ python3 bin/gb revoke sandbox
revoked sandbox (SHA256:StvjuAozqr3m4mdszT9e9C4R2Yo/59d4qu9RPskFt68)
  peer-tokens     1 credential(s) moved to the tombstones
  admitted-peers  line removed
  runners         line removed
  peer-creds      this machine's secret for it deleted
Its next request is refused (401). It still holds the secret it presented, and that secret is now dead here; revoke this machine on its side too if it is to stay out.

$ python3 bin/gb revoke sandbox
gb revoke: sandbox is not in admitted-peers, peer-tokens or runners; nothing changed
```

**What it cannot do.** A job already running there is not killed; the conductor has no reach into
another machine. It can no longer report back, and the output lists it as orphaned. While the
legacy switch is on (§11a), a revoked peer that still holds the **shared** token keeps that
access until the switch is off everywhere — which is why the migration ends with every `token`
file deleted.

**`gb remove <fingerprint>` is the old name.** It used to delete the `admitted-peers` line only,
which gated placement and nothing on the wire, and printed three caveats saying so. It now runs
`gb revoke` and says it did.

---

## 11a. `gb peer-token`

Per-node credentials, replacing the one shared bearer token (auto-join R1). Every directed pair of
machines has its own secret. **The sender generates it and keeps it** (`peer-creds/`, 0600); only
its `sha256:` hash reaches the receiver, which keeps it in `peer-tokens`. A hash cannot be
presented as a bearer, so either half of the exchange may ride a gb job, the bus, or a chat
message. There is no flag that prints a secret.

```
$ python3 bin/gb peer-token --help
usage: gb peer-token [-h] {create,accept,list,legacy} ...

positional arguments:
  {create,accept,list,legacy}
    create              make THIS machine's credential for a peer; prints only
                        its hash
    accept              record a peer's credential hash (never a secret)
    list                inbound credentials: names, roles, never values
    legacy              the shared-token switch: status, on, off (M-6)
```

| subcommand | arguments | meaning |
|---|---|---|
| `create` | `--for PEER` (required), `--role runner\|conductor`, `--rotate` | on the **sender**: write a new secret for an admitted peer, print its hash and the `accept` line to run there. Refuses to replace an existing one without `--rotate` |
| `accept` | `NAME HASH`, `--role runner\|conductor` (default `runner`) | on the **receiver**: record the hash for an admitted peer. A name or hash that does not validate is refused before anything is written; an earlier hash for the same peer is tombstoned |
| `list` | `--json` | the legacy switch's state, then one line per inbound credential (name, role, fingerprint, `issued` time and `via`), then how many revoked ones are kept as tombstones; malformed lines counted, never read; never a value |
| `legacy` | `status\|on\|off`, `--force` | the `legacy-token-ok` switch (below) |

```
$ python3 bin/gb peer-token create --for sandbox
created this machine's credential for sandbox (SHA256:StvjuAozqr3m4mdszT9e9C4R2Yo/59d4qu9RPskFt68)
  stored   /tmp/gbdoc/peer-creds/SHA256-StvjuAozqr3m4mdszT9e9C4R2Yo_59d4qu9RPskFt68 (value not printed)
On sandbox, run:
  gb peer-token accept fabric sha256:bc121f5acfa98e07855fad0b14909c1bd5f4f070940c145b761c36655dab4997 --role runner
(--role is the role sandbox grants THIS machine: conductor only if this machine conducts it.)
```

The `peer-creds` file is named `SHA256-` plus the url-safe fingerprint, because `:` is not a legal
path character on Windows.

**Roles.** A `conductor` credential reaches every route. A `runner` credential reads
`/api/health` and `/api/bus` and nothing else: any other route answers 403.

**`peer-tokens` is strict.** One line per inbound credential, exactly
`<fingerprint> <name> sha256:<64 hex> role=<runner|conductor> issued=<UTC> via=<admit|join|migrate>`.
Unlike `admitted-peers`, it is written by commands, so a line that is not exactly their output is
skipped and counted, and can only ever refuse.

### The legacy switch

While `state_home()/legacy-token-ok` exists, the shared `token` is still honoured — today's full
rights, on the nine routes on the legacy list (the eight that predate per-node credentials, and `/api/sessions/<name>/screen`; `api.LEGACY_PATHS`) and no others — and this machine
still presents it (or a token a record carries) to a peer it holds no `peer-creds` for. With the
switch off it presents neither, and `gb conductor set --token-stdin` is refused. Each use leaves `legacy-auth` on the bus
(at most once an hour per source). With the file gone, the shared token gets a 401 and one
`legacy-auth-refused`, which is an ask trigger.

`gb peer-token legacy off` refuses unless the evidence says it is safe: **zero legacy hits in the
last 24 h AND a per-node success from every expected client**, read from `auth-stats.json`. The
expected clients are every machine in `admitted-peers` and in `runners`, migrated or not. An
offline or never-migrated machine has no successes, so it blocks the switch-off instead of
passing it. `--force` overrides and the `legacy-switch` event records that it did.

The shared token on a **loopback** `/api/health` request is not a legacy hit. That route is served
from loopback with no bearer at all, so switching legacy off does not refuse it. It is counted on
its own (`legacy_loopback` in `auth-stats.json`, with the caller's User-Agent as data), emits **no
`legacy-auth` event**, and does not block. The evidence still names it, with what that caller loses
once legacy is off: the anonymous payload has no `agent_auth` (placement is refused), no labels or
`bus.size` (`sync_remote`), and no `X-Fabric-Fingerprint` header. A real client there (an `ssh -L`
forward, say) wants a per-node credential. The socket peer decides loopback (`127.0.0.1`, `::1`,
`::ffff:127.0.0.1`), and only the exact path `/api/health` is exempt.

**Re-enabling after a switch-off** (`token.retired` exists) is refused without `--force`, because it
re-opens a token this node already retired. A forced one emits `legacy-switch {on, via: "hand",
after_retire: true}`, which is an ask trigger. A first `legacy on` needs no force.

Switching off also:

* records `sha256` of the shared token in `token.retired` (0600), so after the `token` file is
  deleted the old token still gets `legacy-auth-refused` rather than an anonymous 401;
* removes a token left in `conductor.json`, so nothing keeps presenting it.

With the `token` file already missing, `legacy off` is refused unless `--force` is given: there
is nothing to record in `token.retired`, so a later use of the old token would be an anonymous
401. `--force` switches off with a warning.

**On upgrade the switch turns itself on, once.** The first `gbd` start or `gb` command on code
with per-node credentials creates `legacy-token-ok` only when a shared `token` exists AND neither
`peer-tokens` nor `token.retired` exists AND the one-shot marker `legacy-switch.init` does not.
That is a node upgrading from pre-M1 code, which would otherwise refuse the fleet token at once.
The marker is written first and never removed, so it fires at most once, even if `token.retired`
is later deleted. The one exception is a switch-on cut off half-way: a marker saying `upgrade`
with no switch, no `token.retired` and no `peer-tokens` is a kill between the two writes, and
the next start finishes it (`resumed: true`; preflight shows it as INTERRUPTED until then). A
corrupt marker is moved aside by exactly one process and replaced. A switch-on that keeps failing
prints to stderr every time but emits `legacy-switch-failed` once a day. It emits `legacy-switch {on, via: "upgrade"}` and starts the 14-day step-4
clock: `gb peer-token legacy` and `gb preflight` show `legacy ON (upgrade), sunset deadline
<date>`, and preflight fails once the date has passed. A fresh install (a token minted by this
code), a hand `legacy on` and any `legacy off` each write the marker too, so none of them is ever
switched on automatically afterwards. `legacy off` REPLACES an upgrade marker with `via: hand`,
keeping the upgrade's time as `upgrade_ts` so the deadline stays visible; that is what keeps a
deliberate switch-off from being taken for an interrupted switch-on. `gb peer-token legacy on` still works by hand.

Every read-check-write of the switch (the upgrade's switch-on, its resume, and a hand `legacy on`
or `off`) holds one lock, `legacy-switch.lock` in the state directory, so concurrent starts give
exactly one `legacy-switch` event and a resume can never undo a switch-off. A start that cannot
take the lock in 5 s does nothing and retries next time; `legacy on`/`off` says so and changes
nothing.

**Deleting `legacy-switch.init` (with `token.retired`) re-arms the upgrade, and deleting `legacy-token-ok` by hand counts as an interruption and is resumed; use `gb peer-token legacy off`.**

```
$ python3 bin/gb peer-token legacy
legacy shared token: OFF
  legacy hits in window: 0
  sandbox: NO per-node success in the window
ready to switch off: no
```

---

## 12. `gb conductor`

Shows or sets `$GB_STATE/conductor.json` — the record that says **whose bus this runner
pulls** (CONTRACT §16.22).

```
$ python3 bin/fabric conductor --help
usage: fabric conductor [-h] {show,set} ...

positional arguments:
  {show,set}
    show      print the record with the token redacted
    set       write the record (validated, atomic, 0600)

options:
  -h, --help  show this help message and exit
```

`gb conductor` with no action **shows**, because the read is the safe default and a
subcommand that prints usage and nothing else is a round-trip for nothing.

This command exists because §16.22 fixed the file and its keys and then named the gap: `install/`
and `dispatch` had to agree on who writes it, and nobody did. A runner that is installed, has an
identity, has a token, and has admitted the conductor still pulls nothing without this file — and
before this command the only way to create it was to hand-type JSON on a remote box, correctly,
without a validator. It performs **no network act at all**: no announce, no fetch, no DNS lookup.
The operator already has the conductor's name, address, fingerprint and token out-of-band.

### 12.1 `gb conductor show`

```
$ python3 bin/fabric conductor show --help
usage: fabric conductor show [-h] [--json]

options:
  -h, --help  show this help message and exit
  --json
```

**Exit codes.** `0` when the record is present and validates; `1` when it is absent, or present
with problems. Absent exiting non-zero is the point: on a runner, no record means a machine
that will pull nothing.

```
$ python3 bin/fabric conductor show
no conductor record at /tmp/fabric-doc3/conductor.json
correct on the conductor's own machine — it pulls nobody. On a runner, point it at its conductor:
  fabric conductor set --name <conductor> --host <tailnet-addr> --token-stdin
```

```
$ python3 bin/fabric conductor show
path         /tmp/fabric-doc3/conductor.json (mode 0600)
name         cockpit
address      127.0.0.1:8787
fingerprint  not pinned
token        present (value not printed)
```

**The token is never printed.** `transport.conductor_summary` reduces it to a boolean before
this file ever sees it; the CLI can only print `present (value not printed)` or `ABSENT —
authenticated fetches will be refused`.

A hand-edited record shows its problems on stderr and exits `1`:

```
$ python3 bin/fabric conductor show
path         /tmp/fabric-doc3/conductor.json (mode 0600)
name         cockpit
address      :8787
fingerprint  not pinned
token        present (value not printed)
problem: unknown key 'hostname': a conductor record carries name, host, port, token, fingerprint (and optionally url)
problem: host is required (or url): a record with no address is a runner that pulls from nowhere
```

Unknown keys are **refused, not ignored**. A record is five keys long and typed by hand once
per machine; a silently dropped `hostname:` is a runner that pulls nothing and a support call
that starts with "but I configured it".

`--json` shape:

```json
{"fingerprint": "", "has_token": true, "host": "127.0.0.1", "mode": "0600", "name": "cockpit", "path": "/tmp/fabric-doc3/conductor.json", "port": 8787, "present": true, "problems": [], "url": ""}
```

| key | type | meaning |
|---|---|---|
| `present` | boolean | the file exists and parsed |
| `path` | string | absolute path |
| `mode` | string | four-digit octal, e.g. `"0600"`; `""` when unknown |
| `name` | string | the conductor's machine name |
| `host`, `port` | string, int | address form; `port` defaults to `8787` |
| `url` | string | full base url form; empty when `host` is used |
| `fingerprint` | string | the pinned fingerprint, or `""` for not pinned |
| `has_token` | boolean | **whether**, never what |
| `problems` | array of strings | validation problems; `[]` means usable |

### 12.2 `gb conductor set`

```
$ gb conductor set --help
usage: gb conductor set [-h] [--name NAME] [--host HOST] [--url URL]
                        [--port PORT] [--fingerprint FINGERPRINT]
                        [--token-stdin] [--json]

options:
  -h, --help            show this help message and exit
  --name NAME           the conductor's machine name
  --host HOST           its loopback or LAN address (never a public one)
  --url URL             a full base url, overriding host/port
  --port PORT           default 8787
  --fingerprint FINGERPRINT
                        SHA256:... as printed by `gb identity` there
  --token-stdin         read the bearer token from stdin (never from argv:
                        argv is in `ps` and in your shell history)
  --json
```

| flag | type | default | meaning |
|---|---|---|---|
| `--name` | string | keep existing | the conductor's machine name; must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` |
| `--host` | string | keep existing | its loopback or LAN address (inside `trusted-networks`). **Clears `url`** — the newer statement wins. |
| `--url` | string | keep existing | a full `http://` or `https://` base url. **Clears `host`.** |
| `--port` | int | `8787` | 1..65535 |
| `--fingerprint` | string | keep existing | `SHA256:...`, as `gb identity` prints on the conductor |
| `--token-stdin` | boolean | off | read the LEGACY shared bearer token from stdin; refused while the legacy switch is off (the default) |
| `--json` | boolean | off | print the redacted summary as JSON |

**The default path is per-node and needs no token here.** Write the record with `--name`, `--host` and
`--fingerprint`, then `gb peer-token create --for <conductor>` and type the `accept` line it prints on the
conductor (§11a; TASKS.md task 4). `conductor show` then reports `credential per-node`. The
`--token-stdin` examples below are the legacy shared-token form, accepted only while `legacy-token-ok` exists;
their captures predate the rename (`fabric` = `gb`).

**Every flag is optional, and the write is a merge over what is already there.** `--host` alone
re-addresses a runner without making you re-paste the token you pasted last month. A merge is
the honest default for a record whose fields are provisioned at different times by different
acts.

**Exit codes.** `0` on a successful write; `1` on a validation refusal (nothing written) and on
`--token-stdin` with empty stdin (nothing written).

**`--token-stdin` exists and `--token` deliberately does not.** A value in argv lands in `ps`
output, in this process's command line, and in your shell history file — three places a secret
must not be. The token is read from stdin, assigned into the record, and `del`eted from the
frame as early as the language allows.

```
$ printf '%s\n' "$TOKEN" | fabric conductor set --name cockpit --host 100.83.14.7 --token-stdin
```

Real run (token piped in):

```
$ python3 bin/fabric conductor set --name cockpit --host 127.0.0.1 --token-stdin
wrote /tmp/fabric-doc3/conductor.json (mode 0600)
  name         cockpit
  address      127.0.0.1:8787
  fingerprint  not pinned
  token        present (value not printed)
This runner will pull that conductor's bus on its next tail. Nothing was sent anywhere: this is local configuration.
```

`--url` replacing `host`, with a fingerprint pinned:

```
$ python3 bin/fabric conductor set --url http://100.83.14.7:8787 --fingerprint SHA256:gqKlIlRg9KebsVYzHKtgmnQKVF++NIoMErNtmVwOjP0
wrote /tmp/fabric-doc3/conductor.json (mode 0600)
  name         cockpit
  address      http://100.83.14.7:8787
  fingerprint  SHA256:gqKlIlRg9KebsVYzHKtgmnQKVF++NIoMErNtmVwOjP0
  token        present (value not printed)
This runner will pull that conductor's bus on its next tail. Nothing was sent anywhere: this is local configuration.
```

### What `conductor set` refuses to do

* **It refuses an IP literal outside loopback and the tailnet, here and now**, because writing
  this file is the moment a public address becomes a standing instruction to send the bearer
  token there:

  ```
  $ python3 bin/fabric conductor set --host 8.8.8.8
  fabric conductor set: refused, nothing written
    - host 8.8.8.8 is not loopback and not inside the tailnet (100.64.0.0/10, fd7a:115c:a1e0::/48): the bearer token is a symmetric secret sent in cleartext, so pointing a runner at that address would hand it to the path (PROPOSALS §3.1)
  ```

* **It does not resolve a hostname**, because that would be the network step §16.22 forbids. A
  hostname is written as given and the boundary is applied to every resolved address at fetch
  time, which is where the name finally means something. So this is accepted:

  ```
  $ python3 bin/fabric conductor set --url http://example.com:8787
  wrote /tmp/fabric-doc3/conductor.json (mode 0600)
    name         cockpit
    address      http://example.com:8787
    ...
  ```

  A hostname that resolves outside the tailnet will be refused later, by `peer_url`, not here.

* **It writes nothing when `--token-stdin` gets nothing.** An empty stdin is a mistake, and
  clearing the token silently would be a runner whose fetches start refusing for no visible
  reason:

  ```
  $ python3 bin/fabric conductor set --token-stdin < /dev/null
  fabric conductor set: --token-stdin was given but stdin was empty; nothing written (pipe the token in: `pbpaste | fabric conductor set ... --token-stdin`)
  ```

* **It writes atomically at 0600**, and refuses the whole record if any field is invalid —
  never a partial write. There is also no `--clear` or `--unset`: to remove the record, delete
  the file.

---

## 13. `gb identity`

This machine's peer identity and bearer token. **Creates them if absent.**

```
$ python3 bin/gb identity --help
usage: gb identity [-h] [--json] [--rotate] [--confirm]

options:
  -h, --help  show this help message and exit
  --json
  --rotate    replace peer/key and peer/pub, keeping the old pair aside. Does
              NOT revoke API access — see `gb token --rotate`. Needs --confirm
  --confirm   required by --rotate: every peer must re-admit the new
              fingerprint
```

| flag | type | default | meaning |
|---|---|---|---|
| `--json` | boolean | off | structured result |
| `--rotate` | boolean | off | mint a new keypair, moving the old one aside. Requires `--confirm` |
| `--confirm` | boolean | off | required by `--rotate` |

**Exit code.** `0`; `1` from `--rotate` without `--confirm`, or when the write fails.

**The one mutating diagnostic, and deliberately separate from `preflight` for that reason** — a
check that creates what it checks passes the second time for the wrong reason. Run it once per
machine; it is idempotent, and a second run prints the same fingerprint rather than rotating
the key.

```
$ python3 bin/fabric identity
fingerprint  SHA256:StvjuAozqr3m4mdszT9e9C4R2Yo/59d4qu9RPskFt68
scheme       ssh-ed25519
public key   /tmp/fabric-doc3/peer/pub
private key  /tmp/fabric-doc3/peer/key (never leaves this machine)
token        /tmp/fabric-doc3/token (mode 0600, value not printed)
state        /tmp/fabric-doc3
Give the fingerprint and your label claims to the other machine's operator out-of-band; admission is a human act there (C-6).
```

**The token's path is printed; its value never is.** Likewise the private key: the path, and
the standing statement that it never leaves this machine. There is no `--show-token` and no
`--print-token`.

### `--rotate` — and the sentence that used to be here

This paragraph used to end: *"and no rotate flag — rotation means deleting the files and
re-running, which also means re-admitting on every peer, and that is a deliberate cost."*

That sentence is why a leaked credential stayed live for ten days. On 2026-09-16 a job printed
`$GB_STATE/peer/key` into its own persistent log, and the bearer token was in the same log.
Containment was not performed until 2026-09-26, and the reason recorded at the time was this
document's standing answer. A cost described as deliberate was in fact just undocumented work:
when it was finally done it took five manual steps across two machines. **A deliberate act and
an absent command are not the same thing.** The deliberateness now lives in `--confirm` and in
the follow-through both rotations print.

```
$ python3 bin/gb identity --rotate --confirm
rotated this machine's peer identity (ssh-ed25519)
  old fingerprint  SHA256:StvjuAozqr3m4mdszT9e9C4R2Yo/59d4qu9RPskFt68
  new fingerprint  SHA256:TLirf04CBQpvy3HCYtpYwcvNUGYzMrJlfmgOqxZXrHU
  private key      /tmp/fabric-doc3/peer/key (never leaves this machine)
  moved aside      /tmp/fabric-doc3/peer/key.rotated-20260926-151454
  moved aside      /tmp/fabric-doc3/peer/pub.rotated-20260926-151454

WARNING: this does NOT revoke API access. The fingerprint is never checked on the wire — authorization is a per-node credential or (while the legacy switch is on) the shared token (loopback is no identity unless loopback-trusted is set) — so whoever holds a credential keeps it. The step that revokes a peer is: gb revoke <name>; the shared token is rotated with gb token --rotate --confirm

On EVERY other machine, replace the old fingerprint with the new one — the old line still names this host at a reachable address, and placement reads it:
  gb revoke SHA256:StvjuAozqr3m4mdszT9e9C4R2Yo/59d4qu9RPskFt68
  gb admit SHA256:TLirf04CBQpvy3HCYtpYwcvNUGYzMrJlfmgOqxZXrHU <this machine's name>
  then re-add this machine's `runners` line there with the new fingerprint (revoke removed it), and redo `gb peer-token create`/`accept` in both directions: per-node credentials are bound to the fingerprint.
```

**The WARNING is the point of the command, not decoration.** The 2026-09-16 containment order
said "rotate the peer private key, then verify the old identity is refused", and *neither half
is reachable*: the fingerprint is never presented on the request path, so rotating the key
revokes nothing on the wire, and "verify the old identity is refused" is unprovable because
nothing ever presents that identity for something to refuse. Rotate the key because it was in
the leaked log and because it is the cheaper half — not because it closes a door.

**The old pair is moved aside, not deleted**, under `peer/key.rotated-<UTC stamp>`. The old
public half is what lets you type `gb revoke <old fingerprint>` on every peer afterwards, and in
an exposure the old private half is evidence. The move is an `os.replace` within `peer/`, which
is a rename: the file's own security descriptor travels with it, so a non-inherited Windows ACL
is preserved rather than re-inherited from the parent. A copy-then-delete would have widened a
secret while archiving it.

**Both fingerprints are printed, and that is not a leak.** A fingerprint is a name, not a
secret; a token is the opposite. The old fingerprint is printed because it is the string you
have to type into `gb revoke` elsewhere, and after the rotation the file that held it is gone.

### `--json` shape

```json
{"fingerprint": "SHA256:StvjuAozqr3m4mdszT9e9C4R2Yo/59d4qu9RPskFt68", "key_path": "/tmp/fabric-doc3/peer/key", "pub_path": "/tmp/fabric-doc3/peer/pub", "scheme": "ssh-ed25519", "state_home": "/tmp/fabric-doc3", "token_mode": "0600", "token_path": "/tmp/fabric-doc3/token", "token_present": true, "version": "0.1.0-phase1"}
```

| key | type | meaning |
|---|---|---|
| `fingerprint` | string | `SHA256:<base64>` — the string a peer admits |
| `scheme` | string | `ssh-ed25519` |
| `pub_path`, `key_path` | string | public and private key paths |
| `token_path` | string | the bearer token's path |
| `token_present` | boolean | whether the file exists after this run |
| `token_mode` | string | protection summary: `"0600"` on POSIX or `"windows-acl"` on Windows |
| `state_home` | string | absolute path |
| `version` | string | `gb` version, e.g. `0.1.0-phase1` |

---

## 13a. `gb token`

The bearer token's status, and the one deliberate way to rotate it.

**While the legacy switch is on (§11a), this credential still grants access everywhere.** The
fingerprint is never checked on the wire, so `gb admit` and `gb identity --rotate` leave API
access exactly as it was; `gb revoke` cuts one peer's per-node credential but not this one. If
you are containing an exposure of the shared token before the migration is finished, this is the
command. When every machine has switched legacy off and deleted its `token` file, it retires.

The token is a **symmetric shared secret**: the same bytes on every machine in the fabric and
inside `conductor.json`. One machine's leak is the fabric's leak, which is what made
2026-09-16 a fleet incident rather than a host incident.

```
$ python3 bin/gb token --help
usage: gb token [-h] [--json] [--rotate] [--confirm]

Show whether this machine holds a bearer token and who else holds it, or mint
a new one. The value is never printed and there is no flag that prints it.

options:
  -h, --help  show this help message and exit
  --json
  --rotate    mint a new token; every peer holding the old one is refused
              until you copy the new value there. Needs --confirm
  --confirm   required by --rotate, because a peer locked out by surprise
              looks exactly like a compromise
```

| flag | type | default | meaning |
|---|---|---|---|
| `--json` | boolean | off | structured result |
| `--rotate` | boolean | off | mint a new 32-byte token. Requires `--confirm` |
| `--confirm` | boolean | off | required by `--rotate` |

**Exit codes.** Without `--rotate`: `0` when a token is present, `1` when there is none — a
machine with no token refuses everyone and is refused by everyone, which is a real condition a
script should be able to detect. With `--rotate`: `0` on success, `1` without `--confirm` or when
the write fails (in which case the old token is still in place).

### Reading it

```
$ python3 bin/gb token
token        /tmp/fabric-doc3/token
present      yes (value not printed)
protection   0600
peers holding this token: 2
  fabric           SHA256:fakefingerprintfakefingerprintfakefinger (admitted-peers,runners)
  host-a        SHA256:otherfingerprintotherfingerprintotherfin (runners)
Rotate with `gb token --rotate --confirm`. There is no way to print the value.
```

The peer list is read from **both** `admitted-peers` and `runners`, and each row says which. A
machine can be in either without the other, so a checklist built from one file would omit
exactly the peer whose absence is a foot-gun.

### Rotating

```
$ python3 bin/gb token --rotate
gb token --rotate: refusing without --confirm; nothing was written.
  A new token locks out EVERY peer still holding the old one until you copy the new value to each of them, and a peer locked out by surprise looks exactly like a compromise. Re-run as `gb token --rotate --confirm` when you are ready to re-key:
    fabric           SHA256:fakefingerprintfakefingerprintfakefinger (admitted-peers,runners)
    host-a        SHA256:otherfingerprintotherfingerprintotherfin (runners)

$ python3 bin/gb token --rotate --confirm
rotated the bearer token at /tmp/fabric-doc3/token (32 random bytes, protection 0600, value not printed)
It bites immediately: the API re-reads this file on every request, so no daemon restart is needed here.

THESE PEERS NOW HOLD A STALE TOKEN and will be refused until you copy the new value to each one, out of band and never through this tool:
  fabric           SHA256:fakefingerprintfakefingerprintfakefinger (admitted-peers,runners)
  host-a        SHA256:otherfingerprintotherfingerprintotherfin (runners)
On each of them: `gb conductor set --token-stdin` if it pulls this machine's bus, or replace its own token.
This machine's own conductor.json is NOT updated by this command — if it points at this machine, run `gb conductor set --token-stdin` here too.
```

Four properties worth stating, each one a defect that occurred:

* **The value is never printed and there is no flag that prints it.** Copy it out of band, the
  way it got there. `gb conductor set --token-stdin` takes it on stdin and not in argv, because
  argv is in `ps` and in your shell history.
* **The follow-through list is read before the write.** Afterwards this machine can no longer
  tell which peers were stale, and a rotation that succeeded while naming nobody to re-key is
  the five-manual-step afternoon this command exists to remove.
* **It bites with no restart.** Authorization re-reads the token file on every request.
  Measured on 2026-09-26: the new value was accepted immediately on both machines and the old
  one returned 401 on both.
* **`--confirm` is the gate, and it is not decorative.** The refusal without it prints the
  same peer list, so the confirmation step is also the moment you see the cost.

**Rotating the token while a mirror is polling is safe.** It used to look unsafe: a 401 logged
in the same second the file was rewritten latched the mirror into a condition whose advice said
retrying would not help, and it needed a daemon restart. The mirror now retries a 401 with
backoff up to `federation.REFUSED_RETRY_LIMIT` (4) consecutive refusals before it latches —
roughly 35 seconds at the default poll — and says `mirror refused once` until then. See
`docs/ERRORS.md` §3.3.

### `--json` shape

```json
{"bytes": 32, "had_previous": true, "peers": [{"fingerprint": "SHA256:fakefingerprintfakefingerprintfakefinger", "name": "falcon", "sources": ["admitted-peers", "runners"]}], "protection": "0600", "rotated": true, "token_path": "/tmp/fabric-doc3/token"}
```

| key | type | meaning |
|---|---|---|
| `token_path` | string | the token's path |
| `token_present` | boolean | read-only form only: whether a token exists |
| `protection` | string | `"0600"` on POSIX, `"windows-acl"` on Windows |
| `rotated` | boolean | `--rotate` form only; always `true` when present |
| `bytes` | integer | `--rotate` form only: 32 |
| `had_previous` | boolean | `--rotate` form only: whether this replaced an existing token |
| `peers` | array | `{fingerprint, name, sources}` — who must be re-keyed |

There is no key carrying the token's value, in either form.

---

## 14. `gb sessions`

Lists Galaxy Brain sessions on this machine.

```
$ python3 bin/fabric sessions --help
usage: fabric sessions [-h] [--json]

options:
  -h, --help  show this help message and exit
  --json
```

| flag | type | default | meaning |
|---|---|---|---|
| `--json` | boolean | off | structured result |

**Exit codes.** `0` when the sessions module is importable, including when there are none; `1`
when it is not — in which case the message says the feature is *absent*, not broken:

```
gb sessions: galaxybrain/sessions.py is not in this checkout — a jobs-only install
has no tmux (or psmux on Windows) and hosts no sessions (CONTRACT §13). Cockpit attach is read-only by design
(CONTRACT §7): a session stream is resumable by byte offset and no route accepts input.
```

That refusal path is deliberate rather than a stub. A command that printed "no sessions" on a
machine where the feature is not installed is indistinguishable from one where it is, and that
ambiguity is how a human concludes a feature is broken rather than absent. In **this** checkout
`galaxybrain/sessions.py` is present, so the command answers:

```
$ python3 bin/fabric sessions
no fabric sessions on this machine
  (this lists what THIS machine created, not the tmux server's sessions. Ask for one with `fabric session request <name> --select k=v`; the runner that matches creates it on its next tail.)
```

It lists Galaxy Brain's **own records**, not the tmux server's sessions. Two reasons, the second
being the important one: a session with no record is not a Galaxy Brain session, and a daemon that
enumerated a human's tmux fleet would be one careless line from acting on it. On a machine
without tmux the answer is an empty list, not an error — `GET /api/sessions` has to answer on a
jobs-only runner (OQ9) and "none" is the true answer there.

**Session creation is wired (CONTRACT §16.28).** It was not when the captures above were made,
and the earlier text here said so; that gap is closed. `gb session request` appends a
`session-requested` event to **this** machine's bus with the chosen assignee in it, and the
runner daemon that is tailing that bus validates the spec, checks `needs:`, runs `requires:` and
calls `sessions.create()`, which emits `session-started` on the machine that actually has the
tmux server. Nothing is pushed: the runner is GET-only (CONTRACT §10.1) and learns about the
request by reading a byte offset, exactly as it learns about a job.

What this command lists is therefore populated by **a runner daemon on this machine**, and the
honest limitations that remain are:

* a **jobs-only install has no tmux and therefore no sessions** (CONTRACT §13, OQ9). On Windows
  `galaxybrain/sessions.py` is not installed at all, this command exits `1` naming the absence,
  and a `session-requested` addressed to such a machine comes back as `session-refused` with
  reason `sessions are not installed on this runner` — recorded rather than silently ignored;
* on a machine with no runner daemon running, or a conductor that hosts no sessions, the list is
  empty and that is the true answer;
* **`gb attach` still only prints** the ssh command, and accepts no input (§15, CONTRACT §7).
  There is no verb here that types into a session.

The captures in this document were made with no daemon running, so a listing with live sessions
still could not be captured. From source, `--json` prints
`{"sessions": [ <record>, ... ]}`, newest first, each record enriched with liveness — where
liveness is `None`, not `false`, when tmux cannot be asked, because a runner that has lost tmux
is not evidence that the sessions died. The human rendering prints one line per session.

---

## 15. `gb attach`

**Prints** the command a human runs to attach interactively. It never executes it.

```
$ python3 bin/fabric attach --help
usage: fabric attach [-h] [--json] runner name

positional arguments:
  runner
  name

options:
  -h, --help  show this help message and exit
  --json
```

| argument | type | required | meaning |
|---|---|---|---|
| `runner` | positional | **yes** | the runner's name, as `ssh` will resolve it |
| `name` | positional | **yes** | the session name |
| `--json` | boolean | no | structured result |

**Exit codes.** `0` when the command was printed; `1` when either name is unsafe.

**This is the CLI's sharpest boundary, so read what it is.** Human interactive attach is
`ssh -t <runner> tmux attach -t <name>` — the operator's own credentialed hands over the tailnet, their
ssh keys, their terminal (CONTRACT §7, §11). This command's entire job is to compose that string
correctly and hand it over. It:

* **spawns nothing.** There is no `subprocess` call in this path. "No keystroke entry off-box"
  is not a documented wish here; it is the *absence* of a call.
* **reads no input.** Not from stdin, not from a tty, not from a file.
* **passes nothing to a shell.** The string is printed for a human to paste.
* **has no flag one edit away from executing it.** Writing into a Galaxy Brain session over the
  network stays unbuilt and undesigned.

```
$ python3 bin/fabric attach host-a fabric-job-1
Run this yourself — the fabric does not attach for you (CONTRACT §7):

    ssh -t host-a tmux attach -t fabric-job-1

Read-only observation is the other half: the cockpit opens the session's output stream by byte offset. No route accepts input.
```

With `GB_TMUX_SOCKET` set (legacy `FABRIC_TMUX_SOCKET` still read), the printed command gains `-L <label>`, because Galaxy Brain's
sessions then live on a non-default tmux server and §11's bare literal would send you to an
empty one:

```
$ FABRIC_TMUX_SOCKET=fabric python3 bin/fabric attach host-a fabric-job-1
Run this yourself — the fabric does not attach for you (CONTRACT §7):

    ssh -t host-a tmux -L fabric attach -t fabric-job-1

Read-only observation is the other half: the cockpit opens the session's output stream by byte offset. No route accepts input.
```

**Both names are refused rather than quoted if they are not safe.** This prints a command a
human will paste into a shell, so a name carrying `;` or `$(...)` would be a second command
smuggled into that terminal by whoever named the session. Sanitizing silently would produce a
command that attaches to the wrong thing:

```
$ python3 bin/fabric attach 'host-a;rm -rf /' x
fabric attach: runner 'host-a;rm -rf /' is not a safe name. This prints a command you will paste into a shell, so anything that could smuggle a second command is refused rather than quoted.
```

The safe shape is `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`. Note that the check applies to *both*
positionals and does not require the session to exist — this command reads no state and asks no
daemon anything.

### `--json` shape

```json
{"command": "ssh -t host-a tmux attach -t fabric-job-1", "executed": false, "name": "fabric-job-1", "note": "printed for a human to run; the fabric never types into a session (CONTRACT §7)", "runner": "host-a"}
```

`executed` is a constant `false`. It is in the payload so a consumer cannot mistake this for a
result, and so that any future change to it would be a visible contract change.

The read-only half of attach — `GET /api/sessions/<name>/stream`, resumable by byte offset — is
**not** what this prints. See **[ATTACH.md](ATTACH.md)** for the two kinds of attach and
**[API.md](API.md)** for the route.

**This command validates nothing about the world.** It composes a correct string from its two
arguments and stops — it does not check that the runner exists or that the session does. A
session *can* now exist (session creation is wired; see §14), but whether the one you
named does is between you and the runner: if it does not, the printed `tmux attach -t <name>`
connects and finds nothing. The string is correct either way, and it is still only printed.

---

## 16. `gb selftest`

Proves this install can dispatch, **without touching the real bus**.

```
$ python3 bin/fabric selftest --help
usage: fabric selftest [-h] [--json]

options:
  -h, --help  show this help message and exit
  --json
```

| flag | type | default | meaning |
|---|---|---|---|
| `--json` | boolean | off | structured result |

**Exit codes.** `0` when every step passed; `1` on any failure.

It creates a `mkdtemp` directory, redirects `GB_STATE` and `GB_BUS` into it, writes a
one-line `runners` file naming a `selftest` machine with this platform's `os=` label, runs the
whole request → placement → spec → `job-queued` path, then the negative placement case, then a
cancel request — and deletes the directory. **Nothing is appended to the live bus**, which is
the one thing a selftest must not do: a diagnostic that writes fake jobs into real history is
worse than no diagnostic. The final check verifies exactly that, by asserting the bus path it
wrote to is inside the temp directory.

```
$ python3 bin/fabric selftest
PASS dispatch.queued        20260817-171446-659462 -> selftest
PASS spec.roundtrip         the queued payload re-parses as a spec
PASS placement.unassigned   no runner satisfies os=nonexistent-os
PASS cancel.requested       job-cancel-requested (never 'cancelled': it flows by pull)
PASS bus.isolated           job-queued,job-unassigned,job-cancel-requested in /var/folders/k6/_py40cl57678ddpyg3r9fs2w0000gn/T/fabric-selftest-_98zwjs2/events.jsonl

selftest passed (nothing was written outside the temporary directory)
run `fabric preflight` for what this machine is still missing
```

**No job is executed** — the auth gate is stubbed for the duration (`selftest: not checked`)
and no child process is spawned. `--json` prints `{"ok": <bool>, "steps": [<line>, ...]}` with
the same lines as strings.

What it proves and what it does not: it proves this install's dispatch path is coherent — a
request validates, places, becomes a spec that re-parses, and lands on a bus as the right three
events in the right order. It says nothing about the tailnet, the agent binary, the runner
daemon, or whether a job would succeed. That is `gb preflight`'s job, which the last line
points at.

---

## 16a. The project and envelope tier — `gb up`, `down`, `submit`, `session`

**These four were missing from this reference entirely** until 2026-08-25, while §0 called it
"the exhaustive reference: every subcommand, every flag, every exit code, every refusal" and
`gb --help` advertised all nineteen. Four of nineteen were undocumented, including `submit`,
which is the *entire* admission-envelope door (`docs/EVENTS.md` §7a). Numbered 16a rather than
inserted as 17 so §17–§19 keep their numbers.

Grouped rather than given four sections, because they are one tier: the commands above operate
on a single job, and these operate on a **project** or a **session's right to ask**. The help
text below is real `--help` output captured 2026-08-25 with the `gb` binary — later than this
document's other captures (2026-08-17, pre-rename), which is why these say `gb` throughout.

### `gb up` — submit a project's declared sessions and jobs

Reads a project file (`.fabric.yml|.yaml|.json`) and submits what it declares.

```
$ gb up --help
usage: gb up [-h] [-f FILE] [--repo-local REPO_LOCAL] [--select k=v]
             [--only {sessions,jobs}] [--dry-run] [--json]

options:
  -h, --help            show this help message and exit
  -f, --file FILE       the project file (default: ./.fabric.yml|.yaml|.json)
  --repo-local REPO_LOCAL
                        the LOCAL repo to resolve job refs against (default:
                        the project file's own directory)
  --select k=v          a selector added to EVERY session and job; repeatable
  --only {sessions,jobs}
                        submit only the sessions, or only the jobs
  --dry-run             resolve refs and print what would be submitted; touch
                        nothing
  --json
```

**`--dry-run` is the flag to reach for first.** It resolves refs and prints what *would* be
submitted without touching anything — the same posture as `gb preflight`: find out before you
act, not after. `--repo-local` exists because a job's `--ref` must be a full sha that already
exists in a repo **local to the runner** (§3): `up` resolves those refs here, so it needs to be
told which local repo to resolve them against.

#### The project file's keys

Read from `galaxybrain/projectfile.py`; an unknown key at any level is refused by name. A working example is
[examples/fabric.yml](../examples/fabric.yml).

| Level | Key | Required | What it is |
|---|---|---|---|
| top | `version` | yes | must be `1` |
| top | `project` | yes | a slug (letters, digits, `-`, `_`); labels the sessions, which is how `gb down` finds them |
| top | `sessions`, `jobs` | no | lists of mappings, below |
| top | `remote` | for a lane | a git URL (`git@host:path`, `ssh://` or `https://`), at most 300 characters; `ssh://` and `https://` are printable ASCII with no `?` or `#` |
| top | `runbook` | no | a relative path inside the repo |
| top | `roles` | no | a mapping of role name to a role mapping, below |
| top | `lifecycle` | no | `states`: custom state name to the four booleans `places`, `reaps_idle`, `evicts`, `quiet`, all required; `active`, `dormant` and `archived` are built in |
| session | `name` | yes | a slug; the tmux session's name |
| session | `kind` | no | `pinned` (default), `job` or `lane`; `gb up` skips a lane |
| session | `command` | no | an argv list, never a shell string; refused on a lane |
| session | `cwd` | no | a directory that exists on the runner; refused on a lane |
| session | `select`, `labels` | no | mappings of `k: v` strings: placement selectors, extra labels |
| session | `requires`, `needs` | no | lists of strings: host-prerequisite probes; credential **names** (never values) |
| session | `role` | on a lane | the name of a declared role |
| session | `lane` | no | on a lane only: a mapping, below. A lane's `<project>--<name>` is at most 64 characters and its name has no `--` |
| role | `instructions` | yes | a relative path inside the repo |
| role | `harness` | no | `claude` (default) or `codex` |
| role | `model` | no | letters, digits, `.`, `_`, `:`, `-`, at most 64 characters |
| role | `worker_class` | no | a lowercase slug; default `agent` |
| role | `priority` | no | `commercial` or `internal` (default) |
| lane | `push` | no | `none` (default) or `branch`; `branch` needs `template` and `isolation` `uid` or `docker` |
| lane | `template` | with `push: branch` | a lowercase slug; refused otherwise |
| lane | `ref` | no | default `HEAD` |
| lane | `worktree_owner` | no | `self` (default) or another lane session in the same file |
| lane | `ttl`, `idle_reap` | no | a request only: 1 to 9999 followed by `h` or `d` |
| lane | `on_merged` | no | `reap` or `keep` (default) |
| lane | `isolation` | no | `none` (default), `uid` or `docker` |
| job | `artifact` | yes | the relative path the job must produce |
| job | `command` **or** `prompt` | one of them | an argv list, or a prompt string; not both |
| job | `name` | no | a label |
| job | `repo` | no | default `.`; resolved against `--repo-local` |
| job | `ref` | no | default `HEAD`; resolved to an immutable sha before posting |
| job | `timeout` | no | seconds, 1 to 86400; default 3600 |
| job | `select`, `labels`, `requires`, `needs` | no | as for sessions |
| job | `agent` | no | belongs on a `prompt` job only |

A role or a lane may not carry `branches`, `budget`, `may_run`, `permission_mode`, `worker`, `host`, `node`, `key` or
`deploy_key`: those are authority and come from a grant or the operator's policy. A lane example is
[examples/fabric-lanes.yml](../examples/fabric-lanes.yml).

Every `gb up` posts each job again under a new job id; sessions fold, because the runner refuses a name that is
already live.

### `gb down` — end a project's sessions ON THIS MACHINE

```
$ gb down --help
usage: gb down [-h] [-f FILE] [--project PROJECT] [--dry-run] [--json]

options:
  -h, --help         show this help message and exit
  -f, --file FILE    the project file, read only for its project name
  --project PROJECT  the project name (overrides the file; lets you run
                     without one)
  --dry-run          list the sessions that would be ended; end nothing
```

**"On this machine" is the whole caveat.** `gb down` has no remote form: it ends only the sessions
this machine holds. `--project` lets you run it where no project file exists. To ask another node to
end one session, use `gb session end NAME --node NODE` below.

### `gb cloud` — cloud runners (DEFAULT OFF)

Starts and destroys machines on a cloud account through the provider's own CLI (AWS first). **Off until the operator creates `cloud.json`**, and it spends money, so every
step is guarded. The page for a stranger, with the file's fields and what it can and cannot cost, is [CLOUD.md](CLOUD.md); the design is the katra epic `cloud-runners`,
the code is `galaxybrain/cloud/`.

```
gb cloud price   --type T --ttl-hours H        what one machine would reserve against the cap; a static price table, no provider call
gb cloud create  --type T --ttl-hours H --yes  start one machine (refuses without --yes)
gb cloud create  ... --yes --join --name N     also admit it to this fleet as N (default off; needs cloud.json "join"; see CLOUD.md "First-class nodes")
gb cloud list    [--json]                      the machines the provider lists under the owner tag
gb cloud images  [--json]                      the private testbox images, and whether each matches today's install.sh
gb cloud build-image --type T --ttl-hours H --yes   build a scrubbed, checked, private testbox image (explicit; see CLOUD.md)
gb cloud destroy ID                            destroy one machine (refused for a machine that does not carry the owner tag)
gb cloud reap                                  destroy every owned machine whose TTL has passed
gb cloud kill --yes                            the kill switch: destroy everything the owner tag marks (asked of the provider, not the ledger), then refuse new creates
gb cloud reset                                 lift the kill switch
```

**Every subcommand refuses, exit 2, before a provider is built or a credential read, unless `<state>/cloud.json` exists** (a regular file, not a symlink, owned by you, not
writable by group or other) **and has every field** (`provider`, `region`, `cap_usd`, `window_hours`, `max_instances`, `max_ttl_hours`, `allowed_types`, `owner_tag`, `image`,
`repo_url`, `ref`, optionally `user`): there are no built-in values, and a missing field is a refusal that names it. There is no default machine type or lifetime either:
`--type` and `--ttl-hours` are required. Credentials are never in the file: the provider's CLI reads them from the environment and its own configuration.

What the guards do: the cap is a worst-case **reservation** (`price per hour x ttl` when a machine is created; what ended machines cost inside the last `window_hours` also
counts), refused before the provider is called; so are a type outside `allowed_types`, a TTL over `max_ttl_hours` and a count over `max_instances` (counted from what the
provider lists under the owner tag, not only from the ledger). A machine is destroyed at its TTL by `reap` (run before every `create`) and by a self-destruct the cloud-init
arms as its FIRST command; machines are found by the owner tag, so the account's other machines are never listed or destroyed: `destroy` looks the machine up first and
**refuses one that does not carry the tag** (nothing is terminated), and `create` stamps a `gb-expires` tag (epoch seconds) in the same `--tag-specifications` as the owner
tag. The cloud-init (`galaxybrain/cloud/cloudinit.py`) installs git and tmux, clones the repository at the pinned commit and runs `install.sh`; it carries no secret, and
**admission stays manual** (`gb admit`).

`destroy`, `reap` and `kill` first **revoke** any machine that was joined (its tunnel, its credentials, its `runners` line and its admission, the same code as `gb revoke`) and then destroy it; a revoke that cannot finish never keeps the machine alive, and its record stays so the next `reap` retries.

`create` launches from the **newest private testbox image whose `gb-install-sha` equals the sha256 of today's `install.sh`**, and otherwise from cloud-init, and **says which** it
did; `build-image` is the only thing that makes an image, it is never implicit, and it needs `claude_code_version` (a pinned `x.y.z`) in `cloud.json`. No image is ever made public.
An image is a snapshot that costs about $0.40 a month (8 GB) for as long as it exists, whether or not anything runs; at most two are kept. **The cap counts it:** each image that exists reserves a month of storage against `cap_usd` (outside the window), and `build-image` reserves the next one before it starts.

Exit codes: `0` done; `1` a refusal by the cap, the limits or the provider (including a build whose own check found leftovers, and a public image); `2` not allowed to run (no, unsafe or incomplete `cloud.json`, a bad argument, or `--yes` missing).

### `gb submit` — ask the admission envelope for an operator-authored operation

```
$ gb submit --help
usage: gb submit [-h] [--as REQUESTER] [--json] operation

positional arguments:
  operation       the operation name defined in the project's envelope

options:
  -h, --help      show this help message and exit
  --as REQUESTER  the requester session subject (default: $FABRIC_SESSION)
  --json
```

**A session NAMES an operation; it never supplies a repo, ref, command, credential, probe or
target.** The operator writes the menu in the project's envelope and the session picks off it —
that is the narrow OQ4 answer, and it is why `spec.parse` accepting an `fsession/...` requester
is a *format* gate and this command is the *authorization* gate (CONTRACT §4.1).

Every outcome lands on the bus as `envelope-admitted` or `envelope-refused`
(`docs/EVENTS.md` §7a), and an admission is appended **before** the job it authorises — if that
append fails the job is not posted, so the bus never holds a job whose authorising decision it
has no record of.

**On a single-UID deployment this is a cooperative bound plus an audit trail, not a security
boundary.** Code that wants to bypass it posts as `conductor` directly and emits no envelope
event at all. See the trust-model note at the top of `galaxybrain/envelope.py`.

### `gb session` — request or end one session

Two subcommands. `gb sessions` (§14, plural) *lists*; this one *acts*.

```
$ gb session --help
usage: gb session [-h] {request,end} ...

positional arguments:
  {request,end}
    request      ask for a session; placement chooses the runner, which
                 creates it on its next tail
    end          end a session on this machine, or with --node request its end
                 on another (a signed session-end-requested)
```

```
$ gb session request --help
usage: gb session request [-h] [--kind {pinned,job}] [--cwd CWD]
                          [--select k=v] [--label k=v] [--needs NAME]
                          [--requires CMD] [--json]
                          name [-- ARGV... ...]

positional arguments:
  name                 the session name: letters, digits, '-' and '_' only
  -- ARGV...           the argv to run, after a literal `--`. Omit for an idle
                       shell.

options:
  --kind {pinned,job}  sess.kind (default pinned)
  --cwd CWD            a directory ON THE RUNNER; it is checked there, not
                       here
  --select k=v         a label requirement; repeatable, ALL must match.
                       node=<runner name> is built in: it picks the runner
                       admitted under that name, no label needed
  --label k=v          a label recorded ON the session; repeatable
  --needs NAME         a credential NAME the runner must hold (never a value);
```

Three of those flags carry rules worth stating outright:

* **`--cwd` is checked on the RUNNER, not here.** The conductor deliberately does not validate
  it, because its filesystem is the wrong one to ask. An empty `--cwd` means "the runner's
  default directory" — rejecting `""` once refused every session requested without the flag.
* **`--needs NAME` is a credential NAME, never a value.** The runner resolves it from
  `runner.env`. A value in a spec would be a value on an append-only bus that is replayed
  forever (CONTRACT §0 rule 5).
* **`--` separates the argv.** Omit it entirely for an idle shell. The argv is a list, never a
  shell string: a pulled spec is remote text, and one shell string would let it inject a
  command line through tmux's `/bin/sh`.

```
$ gb session end --help
usage: gb session end [-h] [--node NODE] [--reason REASON] [--json] name

positional arguments:
  name

options:
  -h, --help       show this help message and exit
  --node NODE      the inventory node to ask (signed request; its gbd
                   decides). Omit to end locally
  --reason REASON  with --node: a slug, default 'requested'
  --json
```

**Without `--node`**, `end` acts on this machine only, as `down` does.

**With `--node NODE`** it ends nothing itself. It appends one `session-end-requested`, signed by the
conductor and addressed to that inventory node, prints `requested end of <name> on <node>` and
returns without waiting. That node's `gbd` verifies the signature and freshness and then applies
`end`'s own identity checks: it answers with `session-ended`, or with `session-end-refused` and a
`rule` ([EVENTS.md](EVENTS.md) §6). An unsigned request gets no answer. Exit `0` requested; `2`
refused here with nothing appended (`bad-reason`, `unknown-node`, `unsigned`, `not-recorded`).

## 16b. `gb project` — the project registry, lifecycle state and working copies

A registration is a pinned copy of a project file (`.fabric.yml`, `.yaml` or `.json`; example:
[`examples/fabric-lanes.yml`](../examples/fabric-lanes.yml)) under `$GB_STATE/projects/<id>/`,
with the file's sha256 in `record.json`. Everything downstream reads the pinned copy, so an edited
file takes effect at the next `register`. `register` and a state change work on the conductor
only. The events are in [EVENTS.md](EVENTS.md).

| command | what it does |
|---|---|
| `gb project register [-f FILE] [--by WHO] [--ack-repo-config NAMES]` | Validate and pin a project file (default: the first of `.fabric.yml`, `.fabric.yaml`, `.fabric.json` here). `NAMES` is a comma-separated list of repo-level agent configuration you have read and accept: `.codex`, `.claude`, `AGENTS.md`, `.mcp.json`. |
| `gb project list [--json]` | Every registered project with its state, since when, lane count and remote. A lane count of `?` means the pinned copy does not verify. |
| `gb project show ID [--json]` | One project's record, state, roles, lanes and any problems with the pinned copy. |
| `gb project state ID [NEW] [--reason TEXT] [--by WHO]` | Without `NEW`, print the state and its four effects (`places`, `reaps_idle`, `evicts`, `quiet`). With `NEW`, change it. `--reason` never goes on the bus. |
| `gb project open ID --node NODE [--ref REF] [--wait SECS] [--json]` | Ask the runner `NODE` to clone or update the project's working copy, `$GB_STATE/projects-work/<id>/_main` on that runner, at `REF` (default `HEAD`), and wait up to `SECS` (default 120) for its answer. Refused here when the project's state does not place work. |
| `gb project evict ID --node NODE [--name NAME] [--wait SECS] [--json]` | Ask the runner to delete a working copy (`NAME`, default `_main`). |
| `gb project evictable [--days N] [--json]` | Read-only: copies idle for more than `N` days (default 7) whose last observation found nothing unsaved. A copy never observed is listed as `safety: unknown` and not counted. It reads at most the last 8 MiB of the bus. |

**States.** `active` (the default) places work. `dormant` places none, reaps idle sessions and is
quiet. `archived` is as `dormant` and also has `evicts` set. A project file may declare further
states under `lifecycle`. Moving from a state that does not place work to one that does needs a
`project-wake` clearance: without one the command prints the `stem-grant check` command to run and
exits `2`.

**`open` and `evict`** send a request signed by the conductor, and only the runner acts on it. It
computes the path from the two slugs, so a request cannot name a path. `evict` has no force flag:
the runner keeps the copy and answers with rule codes when it finds uncommitted or untracked files,
a stash, unpushed commits, a branch with no `origin` upstream, a live session, an `origin` that
is not the remote the copy was opened from, or anything it could not check.

**Exit codes.** `0` done. `1` the runner refused (`open`, `evict`; the codes are printed on
stderr). `2` a usage error, or a refusal on this machine so that nothing was changed or requested.
`3` requested, but no answer within `--wait`: the request may still be acted on.

Values taken from a project file or from a runner's answer are printed only when they look like a
slug or a path, and as `...` otherwise. `register` and `state` have no `--json`.

---

## 16c. The pass-through verbs — `gb lane`, `link`, `keys`, `secret`, `invite`, `join`

Each of these verbs hands everything after it, flags and `--help` included, to a module of its own.
`gb` parses none of it, so the flags and exit codes are the module's.

| verb | module | what the module receives |
|---|---|---|
| `gb project` | `galaxybrain.projectcli` | the arguments after the verb |
| `gb lane` | `galaxybrain.lanecli` | the arguments after the verb |
| `gb link` | `galaxybrain.linkcli` | the arguments after the verb |
| `gb keys` | `galaxybrain.keyscli` | the arguments after the verb |
| `gb secret` | `galaxybrain.secretcli` | the arguments after the verb |
| `gb invite` | `galaxybrain.joincli` | `invite`, then the arguments after the verb |
| `gb join` | `galaxybrain.joincli` | `join`, then the arguments after the verb |

When the module is absent from this install, the verb prints `gb <verb>: not built in this version`
and exits `2`:

```
$ python3 bin/gb lane ls
gb lane: not built in this version
```

### `gb link`

In this version only `gb link` has its module; the other six verbs print `gb <verb>: not built in this version`
and exit `2`.

`gb link` declares how this machine reaches a peer (`<state>/links/<peer>.json`):

```
gb link add PEER --mode direct|tls|ssh-tunnel|remote-tunnel [--ssh user@host[:port]] [--forward L:LPORT:THOST:TPORT]... [--probe-port N]
gb link keygen PEER                    make the tunnel's own key; print the far side's authorized_keys line
                                       (install it in a dedicated tunnel account, or set AllowStreamLocalForwarding no)
gb link trust-host PEER --line "..."   pin one known_hosts line (never scanned)
gb link list [--json]
gb link show PEER
gb link up PEER                        start the ssh tunnel, detached
gb link down PEER
gb link rm PEER                        delete the declaration and its key (refused while up)
gb link status [--json]                probe every link once
gb link watch [--interval 60] [--once] emit link events and keep this side's tunnels alive
```

A `--forward` direction is `L` or `R`; listen addresses are always `127.0.0.1`. `tls-init`, `pin` and `unpin` are designed
and not built: each exits `2`. Exit codes are `0` done and `2` refused; `status` exits `1` when a probed link is not up.

`keygen` and `up` refuse (exit `2`, nothing written or started) while this node honours the `loopback-trusted` file: every
loopback caller is then treated as trusted, so a tunnel's loopback listener would hand that trust to whoever is at the far
end. `watch` does not restart a tunnel then either. A `loopback-trusted` that is present but refused (symlink, owner, mode)
is not honoured and does not block. A tunnel already running when the file appears is stopped by the next `watch` pass
(`link-down`, reason `loopback-trusted`; if it cannot be stopped cleanly it is left alone, reason
`loopback-trusted-stop-failed`, and `watch --once` exits `2`), `status` reads it `refused (loopback-trusted)` until then,
and nothing here can check the far node's file.

The `status` probe proves that a gbd answered, not which one. It sends no credential. `http: yes` needs a `200` with a JSON
content type and a body of at most 64 KiB that is an object with exactly `ok`, `version`, `methods` and `routes`, the
anonymous `/api/health` shape, which anything can imitate. The whole HTTP exchange (connect, request, status line, headers,
body) has 5 seconds, however slowly the answer drips; headers over 16 KiB or a chunked answer are not healthy. `identity` is `unverified` for such an answer (it carries no
identity). If a response does carry `X-Fabric-Fingerprint` and `runners` or `admitted-peers` records a fingerprint under
the peer's name, it reads `match` (still only the responder's claim) or `mismatch`, which fails the probe. `n/a` means no
HTTP answer was examined. A far node that honours `loopback-trusted` answers with the full health payload, so its link
reads `stale`.

---

## 16d. Keys and secrets — `gb keys`, `gb secret`

Two operator doors, built by the keys-access epic. What each key is, who holds it, how it is rotated and what is only
planned: [KEYS.md](../../docs/KEYS.md). Numbered 16d so §17–§19 keep their numbers. Their exit codes are their own,
not §0.2's, and `--json` exists only where a verb's flags list it. The help blocks are real output from a scratch
state home.

### `gb keys` — deploy keys: the ledger and the key-admin door

```
$ gb keys --help
usage: gb keys [-h]
               {request,add,in-use,revoke,retry-revokes,audit,list,ruleset-plan,ruleset-check,inventory}
               ...

Deploy keys: the ledger and the key-admin door.

positional arguments:
  {request,add,in-use,revoke,retry-revokes,audit,list,ruleset-plan,ruleset-check,inventory}
    request             record a key request
    add                 put a requested key on the forge
    in-use              mark an added key in use
    revoke              remove keys from the forge
    retry-revokes       revoke every revoke-failed key again
    audit               compare the forge with the ledger
    list                keys in the ledger
    ruleset-plan        print the rulesets a repo needs; applies nothing
    ruleset-check       verify a repo's rulesets and Actions settings
    inventory           this node's keys and credentials, names only

options:
  -h, --help            show this help message and exit
```

| verb | arguments | what it does |
|---|---|---|
| `request` | `--repo OWNER/REPO` `--lane PROJECT/NAME` `--node NODE` `--template T` `--spec-sha8 HEX8`, all required; `--write` | record a key request; prints the key id and the title. Ledger only |
| `add` | `KEY_ID` `--pubkey-file F` | put a `requested` key on the forge through the door (the public key goes on stdin). A private key file is refused |
| `in-use` | `KEY_ID` | mark an `added` key in use |
| `revoke` | exactly one of `KEY_ID`, `--lane PROJECT/NAME`, `--template T` | remove keys from the forge. A key that is only `requested` is cancelled in the ledger; `--template` also prints the lanes affected |
| `retry-revokes` | none | try every `revoke-failed` key again |
| `audit` | `--repo OWNER/REPO` (repeatable, also audit this repo) | compare the forge with the ledger: `orphan` (a `lane:` key the ledger does not hold), `missing`, `foreign` |
| `list` | `--json` `--all` | keys in the ledger; `--all` includes revoked ones |
| `ruleset-plan` | `OWNER/REPO` | print the rulesets the repo needs and the `gh api` command for each. Applies nothing |
| `ruleset-check` | `OWNER/REPO` `--from-files RULESETS.json ACTIONS.json` | verify rulesets and Actions settings, through the door or from two files. Prints `S2 PASS OWNER/REPO` or the problems |
| `inventory` | `--json` | this node's keys and credentials as `KIND NAME DETAIL` rows, names and hashes only |

Exit codes: `0` done; `1` refused, failed, found an orphan or a missing key, S2 not passed or not verified, stopped by the
door's rate limit, or (`inventory`) a source could not be read; `2` bad usage, a bad door or input file, or no door.

**The door is not built yet.** It runs as `sudo -n -u gb-keyadmin /usr/local/lib/gb/gb-keyadmin-door VERB ...`;
`<state>/keyadmin-door.json` (`{"argv": [...]}`) replaces that prefix. Without it `add`, `audit`, a `revoke` of a key
that is on the forge, and `ruleset-check` without `--from-files` exit `2` naming operator action KA-A1.

**Will not do:** print a private key or a token, put key text or forge error text on the bus, or apply a ruleset.

### `gb secret` — private secret files

```
$ gb secret --help
usage: gb secret [-h] {put,list,rm,expose,drift,mirror} ...

Store secrets as private files.

positional arguments:
  {put,list,rm,expose,drift,mirror}
    put                 store a value read from stdin (no echo on a terminal)
    list                names, sizes, hashes; no values
    rm                  delete a secret
    expose              set which projects' jobs may receive a secret
                        (replaces the list)
    drift               find credential files that are neither stored nor
                        known
    mirror              send age-encrypted copies to a configured sink
                        (optional)

options:
  -h, --help            show this help message and exit
```

| verb | arguments | what it does |
|---|---|---|
| `put` | `name` `--replace` | store a value read from stdin (no echo on a terminal) as `<state>/secrets/<name>`, at most 65536 bytes |
| `list` | `--json` | name, size, short hash, which projects it is exposed to. No values |
| `rm` | `name` | delete the file. Revoke the secret at its issuer as well |
| `expose` | `name`, then one of `--project P` (repeatable), `--all`, `--none` | set which projects' jobs may receive it; replaces the list. Recorded only today: jobs carry no project label, so none receives a stored secret |
| `drift` | `--json` `--home DIR` | find credential-shaped files that are neither stored nor known |
| `mirror` | `--apply` `--only NAME` (repeatable) | send age-encrypted copies to the sink in `<state>/secret-mirror.json`. Off without that file; a dry run without `--apply` |

A name matches `^[a-z0-9][a-z0-9._-]{0,63}$` and does not end `.expose`.

Exit codes for `put`, `list`, `rm`, `expose`: `0` done, `1` the store is unsafe or unreadable, `2` bad usage, name or
size, `3` the secret exists (`put` without `--replace`), `4` unknown secret.

```
$ gb secret drift --help
usage: gb secret drift [-h] [--json] [--home DIR]

Scan this node for credential-shaped files (names and hashes; never content).
ok-store: equals a stored secret. ok-known: gb's own key material, or a glob in
<GB_STATE>/secret-known (one `<glob>  # reason` per line). drift: anything else.
Files over 70000 bytes are skipped; symlinks are not followed.

exit status: 0 no drift, 1 drift, 2 scan error

Another node: run the same verb there as a command job,
  gb post --select node=<n> --repo REPO --ref SHA --artifact drift.txt \
      -- sh -c 'gb secret drift > drift.txt'

options:
  -h, --help  show this help message and exit
  --json
  --home DIR  scan this home directory (default: yours)
```

```
$ gb secret mirror --help
usage: gb secret mirror [-h] [--apply] [--only NAME]

Copy stored secrets, age-encrypted, to the sink named in <GB_STATE>/secret-mirror.json.
Without that file nothing happens. The default is a dry run: it prints the plan, sends
nothing and does not run `command`, but it does run `list_command` to ask what the sink has.

config (mode 0600): {"adapter": "exec", "recipient": "age1...", "command": [argv],
                     "list_command": [argv] or null, "exclude": [globs]}

exit status: 0 done, 1 a failure, 2 not configured or bad config, 6 no `age` binary

options:
  -h, --help   show this help message and exit
  --apply      send (default: dry run)
  --only NAME  repeatable
```

**Will not do:** print a value (there is no `get`), take a value from argv, or echo a rejected argument.

## 16e. `gb lane` — lane sessions: up, down, holds, inventory

A lane is a `.fabric.yml` session with `kind: lane` (§16a lists its fields), named `<project>/<name>`;
its gb session is `<project>--<name>`. `gb lane up` opens a working copy on a node and starts the
session there, from the pinned copy of the project file (§16b). Where it runs is decided by the
operator's `<GB_STATE>/lane-policy.json` on the conductor (mode 0600, owned by you; example:
[`examples/lane-policy.example.json`](../examples/lane-policy.example.json)): a role's
`worker_class` selects nodes by label, with floors, lane caps, closed windows and a reserve.

**What is built.** Only lanes with `push: none` and `isolation: none` start; anything else is refused
as `not-built`. A lane does not push: its work is handed back as the runbook says, and no verb
collects it. `gb lane down` is the only take-down path this adds: it has no force flag, and a hold
or a copy that evict calls unsafe stops it. Nothing closes a lane because it is idle. Idle reaping is
report-only: brainstem's `stem-lane report` lists candidates.

**Folder trust.** A new directory raises the harness's folder-trust dialog. `up` does not clear it:
the session reads `dialog` until a person, or the conductor under its own rule, accepts it. Expect
this once per new lane.

| command | what it does |
|---|---|
| `gb lane up PROJECT/LANE [--node NODE] [--task RELPATH] [--by WHO] [--dry-run] [--wait SECS] [--json]` | Place the lane, open its copy on branch `lane/<name>/work`, start the session. `--node` places only there; `--task` names a file in the repo in the first prompt; `--wait` is per answer (default 180); `--dry-run` prints the plan and appends nothing. A lane whose `worktree_owner` is another lane runs in that lane's copy. `--resume` is not built. |
| `gb lane down PROJECT/LANE [--by WHO] [--reason SLUG] [--override-hold HOLD_ID] [--pin PIN_ID] [--wait SECS] [--json]` | Check holds, dry-run the evict, end the session, evict the copy. One live hold can be passed with `--override-hold` together with `--pin` (the alert pin the owner was shown, `YYYYMMDD-` plus 6 hex). A lane that does not own its copy is ended and not evicted. Run again, it resumes a take-down that stopped part-way. |
| `gb lane hold LANE --by WHO --reason REASON [--until YYYY-MM-DD]` | Keep a live or `failed:<step>` lane from being taken down. `REASON` is `review`, `protect`, `ask`, `template-revoked`, `operator` or `other`; `--until` holds through the end of that UTC day. Prints `[hold:h-xxxxxxxx]`. |
| `gb lane unhold LANE HOLD_ID --by WHO` | Release one live hold. |
| `gb lane holds [--json]` | Every live hold, soonest expiry first. |
| `gb lane list [--json] [--all]` | Live lanes (`requested`, `seeding`, `running`, `reaping`); `--all` includes the rest. |
| `gb lane show LANE [--json]` | One lane's record, holds and last observation. |
| `gb lane inventory [--json] [--all] [--emit]` | Lanes with their drift: `running-no-session`, `unobserved`, `undeclared`, `project-not-placing`, `ttl-expired`, `copy-no-lane`, `key-no-lane`, `lane-no-key`. `--emit` appends one `lane-drift` per new (lane, class). |
| `gb lane import-protect FILE --by WHO [--dry-run]` | Turn each `[machine:]session [until YYYY-MM-DD]` line that matches a live lane into a `protect` hold; others are printed as `unmatched:` or `expired:`. |
| `gb lane record PROJECT/LANE` | Print a plain-text placement record, with the take-down command, to stdout. |

`up`, `down`, `hold`, `unhold`, `import-protect` (also with `--dry-run`) and `inventory --emit` run on
the conductor only. The rest read this machine's bus.

**States.** `requested`, `seeding`, `running`, `reaping`, `reaped`, and `failed:<step>`. A take-down
that is stopped by a hold or the dry check leaves the lane `running` with the rule recorded.

**`up` refusals** (exit `2`, nothing appended): `unknown-project`, `unknown-lane`, `pinned-file`,
`project-state` (the project's state places no work), `already`, `not-built`, `owner-not-running`,
`owner-node`, `bad-task`. A failure after that appends `lane-up-failed` with a step (`policy`,
`open`, `repo-config`, `session`) and a rule, and exits `1`. Every repo-level agent configuration in
the opened copy must have been accepted with `gb project register --ack-repo-config`, else the step
`repo-config` fails. A copy that this run created is evicted again on such a failure, if evict allows.

**`down` refusals** (exit `2`): `unknown-lane`, `state` (only `running`, `reaping` or `failed:<step>`
is accepted), `team-live` (a live or `failed:<step>` lane uses this lane's copy). An open ask does **not** stop `down`;
only holds and the evict checks do.

| exit | meaning |
|---|---|
| `0` | done (`down`: reaped) |
| `1` | a step of `up` failed; `down` was held or failed; the bus could not be read or written. `up --dry-run` uses it for a plan that would fail |
| `2` | a usage error or a refusal; `inventory` could not read its inputs |

A node also observes its lane copies (`lane-observed`), and can be given a disk floor (`disk-floor`;
[INSTALL.md](INSTALL.md) §2) and daily job archiving (`gbd --jobs-keep-days N`, §17). `fab lanes` (§17a) shows the
table. The events and their payloads are in [EVENTS.md](EVENTS.md) §7b.

---

## 17. `gbd` — the runner daemon

```
$ python3 bin/gbd --help
usage: gbd [-h] [--bind BIND] [--port PORT] [--name NAME] [--selftest]
           [--once] [--foreground] [--no-http] [--no-mirror]
           [--jobs-keep-days N] [--version]

Galaxy Brain's runner daemon: pulls jobs, serves a GET-only surface.

options:
  -h, --help          show this help message and exit
  --bind BIND         address to serve on (loopback or a declared trusted
                      network only; no override exists for a public address),
                      or `lan` for loopback plus every trusted LAN address,
                      re-bound as they change. Default: 127.0.0.1.
  --port PORT         port to serve on (default 8787; 0 asks the kernel)
  --name NAME         this runner's name. Default: the name the authoritative
                      `runners` inventory gives this fingerprint (D-20).
  --selftest          run the fast assertions, including the live route-method
                      enumeration, then exit
  --once              reconcile, tail once, decide, exit
  --foreground        stay in the foreground (this daemon never detaches
                      anyway)
  --no-http           do not serve the HTTP surface (tailing and jobs only)
  --no-mirror         do not mirror any peer's bus, even on the conductor
                      (§16.28). For diagnosis: the mirror only ever runs on a
                      machine with no conductor.json, and this turns that
                      machine into an observer of its own bus alone.
  --jobs-keep-days N  once a day, archive jobs finished more than N days ago
                      (N >= 1), never forcing a worktree: a locked or dirty
                      one keeps its job. Default: off.
  --version           show program's version number and exit
$ python3 bin/gbd --version
gbd 0.1.0
```

Ten flags, each present for a measured reason rather than for symmetry.

| flag | type | default | meaning |
|---|---|---|---|
| `--bind` | address, or `lan` | `127.0.0.1` | The address to serve on: loopback, or an address inside a CIDR declared in `trusted-networks`. `lan` serves loopback plus every trusted LAN address and re-binds as they change (what `install.sh` writes into the unit by default). |
| `--port` | int | `8787` | The port. `0` asks the kernel for one. |
| `--name` | string | the name the `runners` inventory gives this fingerprint (D-20) | This runner's name. |
| `--selftest` | boolean | off | Run the fast assertions — including the live route-method enumeration — then exit. |
| `--once` | boolean | off | Reconcile, one tail-and-decide pass, then exit. Binds nothing. |
| `--foreground` | boolean | off | Accepted and honoured, and it is what happens anyway: this daemon never forks or detaches. |
| `--no-http` | boolean | off | Do not serve the HTTP surface. Tailing and jobs only; binds nothing. |
| `--no-mirror` | boolean | off | Do not mirror any peer's bus, even on the conductor (§16.28). The mirror only ever runs on a machine with no `conductor.json`; this makes that machine an observer of its own bus alone. For diagnosis. |
| `--jobs-keep-days` | int `N` >= 1 | off | Once a day, archive jobs finished more than `N` days ago (LN-14; `jobarchive.archive(safe_worktrees=True)`). Never forces a worktree: one that is locked, dirty (any change, untracked or ignored file) or cannot be checked keeps its whole job, records and worktree, and is logged with its code (`locked`, `dirty`, `unchecked`); dirty includes a tracked file flagged assume-unchanged or skip-worktree, and a sparse checkout. The check runs again right before the removal: a blocker then leaves the directory (`changed`), and so does a plain `git worktree remove` that git still refuses (`remove_refused`); the log line names the job id and the worktree path. A flag and not a file: the switch is not under the state home and not in any file gb reads; the daemon's argv is set by the operator's service unit, and a change there takes effect only when gbd restarts. A `jobs-keep-days` file under the state home is ignored. `0` or anything not a whole number exits `2`. |
| `--version` | — | — | Print `gbd <version>` and exit `0`. |

**Exit codes.** `0` on a clean run or a passing `--selftest`; `1` on a failing `--selftest`;
`2` on a bind refusal and on argparse usage errors.

**`--foreground` is accepted and does nothing new, on purpose.** launchd and systemd `--user`
both want a foreground process, and a double-fork would take the child-reaping story with it.
The flag exists so a unit file that passes it is not rejected.

**When the bind guard is consulted.** When there is going to be a socket (neither `--once` nor
`--no-http`), **or** when the operator named an address explicitly. `--once` and `--no-http`
bind nothing, so there is no address to guard, and refusing to tail the bus on a machine with
no declared LAN would be the guard blocking something it is not about. But an explicitly named
public address is refused in *every* mode, whether or not the run would have used it.

### What `gbd` refuses to do

**It refuses to bind the unspecified address or any globally-routable one, with no override
anywhere** (CONTRACT §5.1). There is deliberately no `--allow-public`: host-a's primary
address is a public IP, and a daemon that bound it would put a job-execution surface on the
open internet. Both refusals exit `2` before any socket is opened:

```
$ python3 bin/fabricd --bind 0.0.0.0
fabricd: refusing to bind 0.0.0.0: the unspecified address binds EVERY interface, including any public address this machine has. That would put a job-execution surface on the open internet. No flag overrides this (CONTRACT §5.1).
```

```
$ python3 bin/fabricd --bind 8.8.8.8
fabricd: refusing to bind 8.8.8.8: it is globally routable, and the fabric's boundary is members-only with nothing public (D-19). No flag overrides this (CONTRACT §5.1).
```

With no `--bind`, the tailnet address is discovered. On a machine with no tailnet that is a
**refusal that names what is missing**, not a silent fallback to loopback — a daemon quietly
bound to loopback looks healthy while being invisible to every peer, which is the failure that
takes a day to find.

**It serves only GET.** Every route in the table is GET-only, and no route accepts input, so no
inbound request can cause execution or mutation (D-10). Jobs arrive because the runner *pulls*
the conductor's bus.

### `--selftest`: proving the GET-only invariant against a live process

Five checks. The route enumeration is done **twice on purpose**, because the two halves prove
different things and neither implies the other: `api.route_table_problems()` proves the *table*
says GET-only, and the live probe proves the *server* agrees with the table.

```
$ python3 bin/fabricd --selftest
ok    routing table is exactly CONTRACT §10.1, every route GET-only
ok    the table's method set is exactly {GET}
ok    the bind guard refuses public and unspecified addresses
ok    live process: every route x every non-GET method -> 405
ok    the suite's fast route and auth assertions
PASSED: 5 check(s), 0 failure(s)
```

What the fourth line actually did, and why it is worth more than a unit test: it started a
**real server** on `127.0.0.1:0`, then for every route in the table crossed with every probe
method sent a **hand-written HTTP/1.1 request over a real socket**, and required `405` plus
`Allow: GET` on each. The request is hand-written because `http.client` validates methods
against its own ideas, and a probe that can only send verbs a client library approves of
cannot prove anything about the ones an attacker would send. PLAN D-18 requires this observed
against the live daemon, not a unit stub. It then asserts `GET /api/health` answers `200` with
`methods == ["GET"]` and publishes exactly as many routes as the table holds.

The fifth check runs the repo's own `GetOnlyInvariant` and `AuthGuard` test cases when `tests/`
is importable — the same code the suite runs, which is what keeps `--selftest` from drifting
into a second, weaker definition of the invariant. An installed copy under
`~/.local/lib/galaxybrain` need not ship tests, and their absence is not a failure; it prints
`(tests/ not importable; the built-in checks stand alone)`.

The whole selftest runs under a throwaway `GB_STATE`/`GB_BUS`, so running it on the operator's
laptop cannot touch `~/.cockpit/events.jsonl` or `~/.fabric` (CONTRACT §0.2).

### `--once`

Reconciles, tails once, decides, exits — printing a JSON report to stdout. This is the shape a
cron or a manual poke wants, and it is also the shape that makes the cursor discipline
observable: **run it twice and the second run does nothing.** The report's keys are `runner`,
`bind`, `handled`, `finished`, `reconciled`, `fetch_error`, `bus`.

`--once` **can claim and execute a job**, so it is not a read-only diagnostic. It is not
captured in this document for that reason.

### Signals

`SIGINT` and `SIGTERM` set a stop event and nothing else. The shutdown path emits a bus event
and closes a socket, and doing either from inside a signal handler is how a daemon deadlocks on
its own logging.

### Service definitions

`install/install.sh` writes, but does **not** load, one of:

* darwin: `~/Library/LaunchAgents/org.galaxybrain.fabricd.plist`
* linux: `~/.config/systemd/user/fabricd.service`

Log: `$GB_STATE/fabricd.log`. See **[TASKS.md](TASKS.md)** for the enable and recover
procedures and **[INSTALL.md](INSTALL.md)** for the per-target install.

---

## 17a. `fab` — the TUI

**`install/install.sh` puts `fab` on your PATH beside `gb` and `gbd`, and this reference did
not mention it until 2026-08-25.** §0 calls this "the exhaustive reference", §17 documents
`gbd`, and the third installed binary had no entry anywhere in `docs/`. Numbered 17a so
§18–§19 keep their numbers.

It is a **read-only** client: every table is a fold over this machine's **local event bus** —
no network, no token, nothing to authorize. That is the whole security story, and it is why
`fab` needs no section in `docs/API.md`: it is not an API client.

Help text below is real `--help` output captured 2026-08-25.

```
$ fab --help
fab — the Fabric TUI (k9s for the agent fabric)

usage: fab <resource> [--once] [--json]

resources:
  runners   (ru)   name, labels, bind, agent-auth state, last-health age
  sessions  (se)   name, runner, kind, state, age, pinned
  jobs      (jo)   job-id, assignee, state, artifact, age, duration
  peers     (pe)   fingerprint, name, admitted
  projects  (ps)   project, sessions, running, runners, age -- a project's live footprint,
                   folded from the sessions `gb up` labelled `project=<name>`
  lanes     (la)   lane, project, state, node, role, push, holds, ttl, drift, age

workspace:
  work             build (or re-enter) the persistent multi-panel workspace
  slots            show the layout
  slot <id> ...    point a slot at a session, at any command, or set its hop cycle
  hop [<id>]       move a slot along its cycle
                   (`fab work --help` for the whole workspace grammar)

flags:
  --once    print the table once and exit (non-interactive)
  --json    print the rows as JSON and exit (implies --once)
```

**Bare `fab` (or `fab top`) launches the live screen**; `fab <resource>` launches it on that
resource; `--once`/`--json` print a table instead and exit. `--once`/`--json` with no resource
is refused rather than guessed at — there is no table to print without one.

`fab lanes` (`fab la`) has one row per lane of `gb lane inventory` (§16e), reaped and failed lanes
included. In `--json` each of its rows also carries `record`, the whole inventory row. If the lanes
cannot be read, the table is empty.

### `fab work` — the workspace

```
$ fab work --help
fab work — a persistent multi-panel workspace

usage:
  fab work [--reset]            build (or re-enter) the workspace
  fab slots                     show the current layout
  fab slot <id> <session>       point a slot at a session
  fab slot <id> --cmd <argv...> point a slot at any command
  fab slot <id> --cycle a,b,c   set a slot's hop cycle
  fab slot --add <id> [--cmd ...]   add a slot
  fab slot --remove <id>        remove a slot
  fab hop [<id>] [--prev|--set <session>]   move a slot along its cycle
```

A workspace is a tmux session composed from **slots**. A slot either shows a fabric session —
interactively, a real attach with real typing — or runs any command at all: an editor, a log
tail, a shell. `fab` does not know what a note is; it knows a slot hosts a command.

**Notes that bite people**

- **The workspace layout is state.** It lives in `$GB_STATE/fab-workspace.json`
  (`docs/INSTALL.md` §2). Deleting it loses an arrangement, not any fabric state.
- **A slot showing a session is a real attach, so it accepts your keystrokes.** That is a local
  human at a local tmux, which is not the thing CONTRACT §7 forbids — §7 refuses a *route* that
  accepts input off-box. `gb attach` still only prints an ssh line and never runs it.
- **`fab` reads the local bus only.** It shows what this machine knows. A runner's events appear
  here only once federation has mirrored them onto this bus.

### `fab --json` — the shape, for scripting

`--json` is a machine-readable surface and therefore a contract, so here it is. One envelope
for every resource:

```
$ fab runners --json
{
  "resource": "runners",
  "columns": ["PIN", "NAME", "STATUS", "OS", "LOAD", "DISK", "JOBS", "LABELS",
              "BIND", "AUTH", "AGE", "DETAIL"],
  "rows": [
    {
      "id": "host-a",
      "status": "ok",
      "fresh_ts": 1787648339,
      "cells": {"PIN": "-", "NAME": "host-a", "STATUS": "up", "OS": "linux",
                "LOAD": "-", "DISK": "-", "JOBS": "0", "LABELS": "-", ...}
    }
  ]
}
```

Real capture, 2026-08-25, against a bus seeded with one `runner-online` event; `columns` is
elided in the block above only for line width — the full list is shown above it.

| field | meaning |
|---|---|
| `resource` | which table this is — the same word you passed on the command line |
| `columns` | the header row, **in display order**. Read the order from here rather than assuming it: it is what the live screen uses, and a column added to a view lands here first. |
| `rows[].id` | the row's stable identity (a runner name, a job id, a session name). This, not the row's position, is what a script should key on. |
| `rows[].status` | a coarse health word (`ok`, `warn`, `stale`, …) — what colours the row on the live screen. |
| `rows[].fresh_ts` | the epoch second the underlying fact was last seen, so a script can apply its own staleness rule instead of inheriting the screen's. |
| `rows[].cells` | every column's **rendered string**, keyed by column name. Strings, not typed values: `"-"` is the empty cell everywhere, and a number is already formatted for display. |

**`cells` values are display strings, not data.** `"JOBS": "0"` is a string, an absent value is
`"-"` rather than `null`, and an age is already humanised. If you need typed values, read the
bus — `docs/EVENTS.md` is the contract for that, and it is what `fab` itself folds.

**An empty `rows` is a real answer, not an error.** A fresh machine with no bus history prints
`"rows": []` and exits 0. That is the same posture as `gb preflight` reporting findings: the
absence of data is information, and inventing an error for it would be worse.

## 18. Indexes

### 18.1 Flags at a glance

| subcommand | positional | flags |
|---|---|---|
| `preflight` | — | `--json` `--fresh-install` |
| `agents` | — | `--json` |
| `post` | `-- ARGV` (a command job) | `--repo`\* `--ref`\* `--artifact`\* `--prompt` `--prompt-file` `--agent` `--select` `--requires` `--needs` `--timeout` `--json` |
| `up` | — | `--file` `--only` `--select` `--repo-local` `--dry-run` `--json` |
| `cloud` | `VERB …` (price, create, list, images, build-image, destroy, reap, kill, reset; its own flags, CLOUD.md) | — |
| `project` | `…` (passed to `galaxybrain.projectcli`, §16b) | — |
| `lane` | `…` (passed to `galaxybrain.lanecli`, §16c) | — |
| `link` | `…` (passed to `galaxybrain.linkcli`, §16c) | — |
| `keys` | `…` (passed to `galaxybrain.keyscli`, §16c; verbs in §16d) | — |
| `secret` | `…` (passed to `galaxybrain.secretcli`, §16c; verbs in §16d) | — |
| `invite` | `…` (passed to `galaxybrain.joincli`, §16c) | — |
| `join` | `…` (passed to `galaxybrain.joincli`, §16c) | — |
| `down` | — | `--file` `--project` `--dry-run` `--json` |
| `submit` | `operation` | `--as` `--json` |
| `cancel` | `job_id` | `--reason` `--json` |
| `jobs` | — | `--json` |
| `jobs archive` | — | `--older-than`\* `--dry-run` `--json` |
| `jobs unarchive` | `job_ids` | `--all` `--dry-run` `--json` |
| `job` | `job_id` | `--json` |
| `logs` | `job_id` | `--from` `--json` |
| `runners` | — | `--json` |
| `peers` | — | `--json` |
| `admit` | `fingerprint` `name` | `--yes` |
| `remove` | `fingerprint` | — |
| `revoke` | `peer` (a name or fingerprint) | — |
| `peer-token create` | — | `--for`\* `--role` `--rotate` |
| `peer-token accept` | `name` `hash` | `--role` |
| `peer-token list` | — | `--json` |
| `peer-token legacy` | `status\|on\|off` | `--force` |
| `conductor show` | — | `--json` |
| `conductor set` | — | `--name` `--host` `--url` `--port` `--fingerprint` `--token-stdin` `--json` |
| `identity` | — | `--json` `--rotate` `--confirm` |
| `token` | — | `--json` `--rotate` `--confirm` |
| `sessions` | — | `--json` |
| `keys` | `VERB …` (§16d; its own flags) | — |
| `secret` | `VERB …` (§16d; its own flags) | — |
| `session request` | `name` `-- ARGV` | `--select` `--label` `--needs` `--requires` `--kind` `--cwd` `--json` |
| `session end` | `name` | `--node` `--reason` `--json` |
| `lane` | `VERB …` (§16e; its own flags) | — |
| `attach` | `runner` `name` | `--json` |
| `selftest` | — | `--json` |
| `gbd` | — | `--bind` `--port` `--name` `--selftest` `--once` `--foreground` `--no-http` `--no-mirror` `--version` |

Generated from `docs/SURFACE.json` (the parsers, `tools/stability.py`) on 2026-12-01; this
table had fallen eight subcommands behind.

\* required.

### 18.2 Non-zero exits that are not errors

| command | exits `1` when | not a fault because |
|---|---|---|
| `preflight` | any check has status `fail` | it is a diagnosis; the findings are the output |
| `post` | outcome is `unassigned` | the refusal is recorded on the bus; nothing is going to run |
| `job` | no records for that id on this machine | the conductor is not the runner |
| `conductor show` | no record present | on a runner that machine will pull nothing |
| `remove` | the fingerprint was not there | "already gone" is a different fact from "just removed" |
| `token` | there is no token on this machine | a machine with no token refuses everyone and is refused by everyone — a real state, not a crash |

### 18.3 Every refusal, and the flag that does not exist

| refusal | command | the flag that deliberately does not exist |
|---|---|---|
| a branch or tag as `--ref` | `post` | none — no auto-resolve |
| a selector that is not `k=v` | `post` | none — never skipped |
| binding a routable or unspecified address | `gbd` | `--allow-public` |
| pointing at a non-tailnet IP literal | `conductor set` | none |
| a token in argv | `conductor set` | `--token` |
| printing a token or key value | `identity`, `conductor show`, `token` | `--show-token`, `--print-token` |
| rotating a credential unasked | `token --rotate`, `identity --rotate` | none — `--confirm` is required, and `transport.ensure_token` still refuses to rotate on any other path |
| unattended admission | `admit` | none — `--yes` is explicit consent, not a bypass |
| an unsafe runner or session name | `attach`, `admit` | none — refused, not quoted |
| executing the attach command | `attach` | none, and no code to enable one |
| cancelling a job for real | `cancel` | `--force`, `--kill`, `--wait` |
| writing the `runners` inventory | — | there is no `gb runners add` |

---

## 19. Not in this reference

* **How to achieve anything.** One numbered procedure per goal is **[TASKS.md](TASKS.md)**.
* **What a job, claim, worktree or placement *is*.** **[CONCEPTS.md](CONCEPTS.md)**.
* **The runner's HTTP routes**, their parameters and error bodies. **[API.md](API.md)**.
* **The bus line format and every event state.** **[EVENTS.md](EVENTS.md)**.
* **The two kinds of attach, in depth.** **[ATTACH.md](ATTACH.md)**.
* **The MCP tools.** **[MCP.md](MCP.md)**.
* **Installing.** **[INSTALL.md](INSTALL.md)** and `install/install.sh --help`.
* **The module signatures and invariants these commands enforce.**
  **[CONTRACT.md](CONTRACT.md)**, authoritative over this document.
* **The conductor-side HTTP control surface** of CONTRACT §10.2. Not built. Today the only
  conductor-side control is this CLI, run by a human on that machine.
