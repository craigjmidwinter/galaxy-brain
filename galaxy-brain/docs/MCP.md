# MCP — Galaxy Brain as tools an agent can call

The operator's requirement 5, verbatim: **expose Galaxy Brain over MCP so agents and tools can drive
it.** `bin/gb-mcp` is that surface. It speaks MCP over stdio, JSON-RPC 2.0, standard
library only, Python 3.8.

It registers **eight read tools and no write tools.** That omission is the most important
thing on this page, so it is stated twice: once here and once in §8, *Not built*, with the
question that gates it.

Authority: `docs/CONTRACT.md` §12 is the interface; §10.1 is the HTTP surface these tools
mirror; §16.20 is the credential ruling that governs two of them. Where this file and the
contract disagree, the contract wins and this file is wrong. D-numbers cite `docs/notes/PLAN.md`.

**State of the world, first, because the rest assumes it.** This server exists and its tests
pass; as of this writing it has **never been registered with a live Claude Code session, and
no agent has ever called it** — the fleet's first proof (2026-08-17, `docs/QUICKSTART.md`)
exercised the CLI and the HTTP surface end to end, not this one. It reads the machine it runs
on and nothing else, so whether it can see anything useful depends only on whether *this*
machine has a runner daemon up — `fabric_preflight` will tell you.

(This paragraph previously named a blocker that no longer applies — a fleet-wide missing
tailnet. That transport model is superseded (CONTRACT §16.1); a bindable runner today needs
only a declared `trusted-networks` CIDR, not a tailnet.)

---

## Minimal working example

```bash
gb-mcp --list-tools          # the registry as JSON: 8 tools, "readOnly": true
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"fabric_health","arguments":{}}}' \
  | gb-mcp
```

`fabric_health` mirrors `GET /api/health` (§4.1, `docs/API.md` §5) — identity, labels,
version, job counts, agent-auth timestamps, no write tools registered. The rest of this page
is every tool's full input/output shape, the protocol frames, and the eight-vs-two write-tool
question in §8.

## 1. What it is, and what it can see

```
   Claude Code (or any MCP client)
            |  stdin/stdout, newline-delimited JSON-RPC 2.0
            v
      bin/gb-mcp                 one child process, no socket, no port, no network
            |  imports
            v
      galaxybrain.api / preflight / labels / claim / sessions
            |  reads
            v
      $GB_STATE on THIS machine   (default ~/.fabric)
```

**It reads one machine: the one it runs on.** There is no `runner` parameter on any tool and
no HTTP client in the file. To read another machine you run `gb-mcp` on that machine (over ssh,
as a remote MCP command) or you call its own `GET /api/health` — see `docs/API.md`.
Galaxy Brain's cross-machine story is read federation over `/api/bus` (D-12), not this server.

**It binds nothing.** No socket, no port, no listener. Its only channel is the pipe its parent
opened, so the trust boundary is process ownership: whoever can start this process can already
read `$GB_STATE` directly. That is why there is no token here — a bearer token on a stdio
pipe would authenticate the caller to itself.

**It writes nothing.** No bus append, no claim, no done record, no session created or ended,
no key generated. In particular it does **not** call `transport.ensure_identity()`: minting an
Ed25519 keypair as a side effect of a health read would be a write with a friendly name. It
reads `peer/fingerprint` if it exists and reports an empty fingerprint if it does not. Nor
does it create a directory: the shared path helpers used to be `ensure_dir()` around a `join`,
so naming `jobs/`, `peer/` or `sessions/` was enough to make them, and CONTRACT §16.27 ended
that. A server that answers questions about a machine now leaves no trace on it at all.

**A consequence worth stating: MCP reads are invisible to the bus.** The HTTP stream route
emits `session-attached`/`session-detached` because opening and closing it *is* the observer's
lifecycle (CONTRACT §11, and §16.17 makes `api.py` the single emitter). A tool call has no such
lifecycle, and a read-only server may not append to the bus, so `fabric_session_output` emits
nothing. If you want an attach recorded on the bus, open the HTTP stream; if you want a cheap
peek, call the tool and accept that no event says you did.

---

## 2. Registering it

### Claude Code

```bash
# from a checkout
claude mcp add gb -- /path/to/galaxy-brain/bin/gb-mcp

# after `install/install.sh`, which symlinks bin/ into ~/.local/bin
claude mcp add gb -- ~/.local/bin/gb-mcp

# reading a state directory that is not ~/.fabric
claude mcp add gb --env GB_STATE=/srv/gb -- ~/.local/bin/gb-mcp

claude mcp list          # confirm it is registered
```

The entry point is executable and starts with `#!/usr/bin/env python3`, so it needs no
interpreter prefix. It resolves the package with `os.path.realpath(__file__)` — **not
`abspath`** — which is what makes the `~/.local/bin` symlink work; `abspath` does not follow a
symlink, the repo root resolves to `~/.local`, and `import galaxybrain` fails only in the
*installed* copy. That bug was found and fixed once in `bin/gb`; `tests/test_mcp.py` drives
this file through a symlink in a temp directory so it cannot come back.

### Any other MCP client

Same shape, in whatever config file it uses:

```json
{
  "mcpServers": {
    "gb": {
      "command": "/home/you/.local/bin/gb-mcp",
      "args": [],
      "env": {"GB_STATE": "/home/you/.fabric"}
    }
  }
}
```

### Verifying the read-only claim without an MCP client

```bash
gb-mcp --list-tools          # the registry as JSON: 8 tools, "readOnly": true
gb-mcp --version
```

Or drive the protocol by hand — it is newline-delimited JSON on stdin:

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"fabric_health","arguments":{}}}' \
  | gb-mcp
```

### Environment

| Variable | Effect |
|---|---|
| `GB_STATE` (`FABRIC_STATE` fallback) | which state directory this server reads (default `~/.fabric`) |
| `GB_BUS` (`FABRIC_BUS` fallback) | bus path reported by `fabric_health` (never written) |
| `GB_RUNNER_NAME` (`FABRIC_RUNNER_NAME` fallback) | name used when the `runners` inventory does not name this fingerprint |
| `GB_AGENT_CREDENTIALS` (`FABRIC_AGENT_CREDENTIALS` fallback) | the agent OAuth record whose **expiry** health reports |
| `GB_TMUX`, `GB_TMUX_SOCKET` (`FABRIC_TMUX`, `FABRIC_TMUX_SOCKET` fallback) | which tmux the session tools ask about |

A launchd/systemd-style minimal `PATH` matters here too: `fabric_preflight` reports `claude`
or `tmux` as absent if they are not on the PATH *this process* inherited, which is a true
statement about this process and a common source of confusion. See `docs/INSTALL.md` §7.

---

## 3. The protocol, as implemented

Newline-delimited JSON-RPC 2.0 on stdin/stdout, one message per line, **stdout carries protocol
frames and nothing else** (nothing is logged to it, ever). Non-ASCII is escaped on output, so a
job's output cannot smuggle a frame boundary.

| Method | Result |
|---|---|
| `initialize` | `{protocolVersion, capabilities: {tools: {listChanged: false}}, serverInfo: {name: "agent-fabric", title, version}, instructions}` — `name` really is still `agent-fabric`; see the note below. |
| `ping` | `{}` |
| `tools/list` | `{tools: [{name, title, description, inputSchema}, ...]}` — always all eight, no pagination |
| `tools/call` | `{content: [{type: "text", text}], structuredContent, isError}` |

> **`serverInfo.name` is `agent-fabric`, and that is not a stale doc.** `bin/gb-mcp` sets
> `SERVER_NAME = "agent-fabric"` on purpose. It is a wire identifier an external client
> registers and binds, so it sits in the same deferred set as the MCP tool names
> (`fabric_health` etc.), `~/.fabric`, and the launchd/systemd unit names:
> `docs/notes/PLAN-RENAME-GALAXY-BRAIN.md` §2/§4 hold these on the old spelling deliberately, to be
> renamed only as separate, individually-justified acts. **Do not "correct" this line to
> `galaxy-brain` in a docs sweep** — the doc would then disagree with what the server
> actually sends, which is the failure mode this file exists to prevent.

- **Protocol version.** The server speaks `2025-06-18` and echoes `2025-03-26` or `2024-11-05`
  if a client asks for one of those. Any other requested version is answered with
  `2025-06-18`, which is the spec's rule: the server states what it supports and the client
  decides whether to continue.
- **Capabilities.** `tools` only. No `resources`, no `prompts`, no `logging`, no sampling, no
  `listChanged` notifications — the tool list is a constant.
- **Notifications** (a message with no `id`) are processed and **never answered**, including
  malformed ones: JSON-RPC forbids a response to a notification, and a client that got an error
  frame back for its own `notifications/initialized` would be right to consider the session
  broken. The server holds no per-session state, so nothing can be called out of order.
- **Batching is refused** with `-32600`. It was removed from MCP in the 2025-06-18 revision;
  half-supporting it would be worse than saying so.
- **One bad line does not end the session.** A parse error is reported and the next line is
  read.

### Errors

Two channels, and the split is deliberate.

**JSON-RPC errors — the client's problem.** The call could not be dispatched.

| Code | When |
|---|---|
| `-32700` | the line is not valid JSON (`id` is `null`) |
| `-32600` | not a JSON-RPC 2.0 object, or a batch array |
| `-32601` | unknown method; `data.supported` lists the four that exist |
| `-32602` | `tools/call` with no tool name, an **unknown tool name** (`data.available` lists all eight and `data.note` points here), non-object `arguments`, a missing required argument, a wrong argument type, a value below `minimum`, or an **unrecognised argument name**. Every argument refusal carries `data.tool` and **`data.inputSchema`** — the schema comes back with the refusal, which is the half a caller can act on |
| `-32603` | a handler raised. The message names the exception's **type** only — handler messages are authored in this repository and safe to relay, an arbitrary exception's text is not something this file can promise about. `data.tool` names the tool |

An unrecognised argument is refused rather than ignored on purpose (`additionalProperties:
false` on every schema): a silently-dropped argument is an instruction that silently did not
happen, and the caller most likely to send one is a model reaching for a parameter this
surface does not have.

**Tool errors — the model's problem.** The call was well-formed and the answer is "no": an
unknown job id, a job with no log, a session this runner did not create, or a jobs-only runner
with no sessions module at all. These come back as a normal result with `isError: true`, a
sentence in `content`, and `structuredContent.error` carrying the same sentence. They are
results because the model is the participant who can do something about them.

`structuredContent` on a failure is **`error` merged with the tool's own identifying keys**, so
a caller can act on it without re-parsing the sentence: `job_id` from `fabric_get_job`,
`job_id` + `path` from `fabric_job_log`, `name` from `fabric_session_output`, and the whole
503 body (`detail`, `sessions`, `count`) from either session tool on a jobs-only runner — from
the same function the HTTP route uses, so the two cannot drift into describing that runner
differently. Every message text is catalogued in `docs/ERRORS.md` §7.2.

**Four tools have no error path at all**: `fabric_health` wraps every section, `fabric_preflight`
turns a raising check into a `fail` line, `fabric_list_runners` reads a missing inventory as
`{}`, and `fabric_list_jobs` reads an empty jobs directory as an empty list. An empty inventory
is an answer, not an error.

### Result shape

Every tool returns both halves and they cannot disagree:

- `content[0].text` — what a model reads. For six tools this is the payload as pretty JSON; for
  `fabric_job_log` and `fabric_session_output` it is the **raw text** of the log or pane buffer.
- `structuredContent` — the same payload as data. For the two text tools it carries the offsets
  and *not* a second copy of the bytes: those are the two calls that can return megabytes, and
  sending them twice down one pipe would double a token bill for no reader.

Every payload that mirrors an HTTP route is produced by the **same function `api.py` serves**
(`health_payload`, `jobs_payload`, `job_payload`, `sessions_payload`, `read_file_from`). This is
CONTRACT §16.24's reasoning applied to MCP: a second hand-written shape drifts from what
consumers actually receive, silently, in a repository where nobody can ask. If a field below
disagrees with what you receive, the code is right and this table is stale.

---

## 4. The eight tools

Every result additionally carries `isError: false` on success. Sizes are for one call.

### 4.1 `fabric_health`

Identity and liveness of the machine this server runs on. **Mirrors `GET /api/health`.**

| Parameter | Type | Required | Meaning |
|---|---|---|---|
| — | | | takes no arguments |

Result (`structuredContent`, identical to the route's body):

```
ok            bool          always true — this route answers or nothing does
runner        str           name from the `runners` inventory, else $FABRIC_RUNNER_NAME, else hostname
fingerprint   str           this machine's peer fingerprint, "" if none has been created
labels        dict          from the operator-verified inventory, NOT self-reported (D-20)
version       str           Galaxy Brain's version
python        str           interpreter version
platform      str           "darwin" / "linux" / ...
bind          {addr, port}  see the caveat below
started_at    int           epoch seconds
uptime_s      int
now           int
jobs          {total, claimed_not_done, done, failed, refused, cancelled}
jobs_running  int           claimed with no done record
agent_auth    {present, state, source, path, expires_at, refresh_expires_at, subscription}
bus           {path, size, readable}
sessions      {available, count}
methods       ["GET"]       the runner's whole inbound method set
routes        [{path, note, methods}, ...]  the full HTTP route table
addresses     list          this machine's current LAN addresses, [] if they cannot be read
agents        {kind: {present, auth}}  every agent kind this runner knows; agents["claude"] mirrors agent_auth
screen        dict          counts only, per caller, of rendered screens served and refused
loopback_trusted  bool      whether this node treats loopback callers as the conductor
```

The last four have their full meanings in `docs/API.md` §5, the route's own table.

- **`agent_auth` is timestamps and a tier — never a token, not even truncated** (CONTRACT §6).
  `state` is one of **five**: `verified-ok`, `verified-expired`, `unverifiable`, `absent`,
  `malformed`. `unverifiable` is darwin, where the record lives in the Keychain and the expiry
  cannot be read without pulling the secret into the process, which §16.13 refuses — presence
  there is `security find-generic-password` **without `-w`**, exit status only. `source` says
  which store answered (`credentials-file`, `macos-keychain`, `none`) and `path` is a path, not
  a value. **Render `state`, never `present` alone:** on darwin `present` is `false` for a
  fully logged-in machine, so a boolean would report the operator's own laptop as unauthenticated.
  `verified-ok` and `unverifiable` permit placement; the other three refuse it. `docs/ERRORS.md`
  §5.4 and §5.6 give the ladder and every reason it returns.
- **Caveat, and it is a real one:** `bind`, `port`, `started_at` and `uptime_s` describe *this
  process*, which serves no socket — `bind` is `{"addr": "", "port": 0}` because reporting a
  plausible address would be a fabrication. For a live daemon's bind address and uptime, call
  that runner's own `/api/health`.
- **Errors:** none. This is the tool that answers when things are broken; every section is
  wrapped and a section that cannot be computed degrades to a default rather than failing.
- **Cost:** cheap. One scan of `$GB_STATE/jobs`, a few small file reads, no subprocess, no
  network.

### 4.2 `fabric_preflight`

Can this machine actually run Galaxy Brain, and if not, what must a human do. Same checks as
`gb preflight` (CONTRACT §13), same structured result.

| Parameter | Type | Required | Meaning |
|---|---|---|---|
| — | | | takes no arguments |

`content` is the rendered report (one line per check, a failure carries its action on the same
line). `structuredContent`:

```
ok            bool                 false iff any check FAILED (a `note` is not a failure)
generated_at  int
state_home    str
checks        [{name, status, ok, detail, action}, ...]
failures      [name, ...]
findings      ["name: action", ...]
notes         ["name: detail", ...]
next          ["name: step", ...]  on a fresh machine, what to do first: identity, then the agent login; [] otherwise
```

`status` is `pass`, `fail`, or `note`. The check names, in order: `python`, `git`, `transport`,
`bind`, `claude`, `agent-auth`, `admitted-peers`, `runners`, `conductor`, `token`,
`runner.env`, `loopback-trust`, `tmux`, `bus-capacity`, `bus-split`, `service-unit`. There is no
`tailscale` check: `transport` reports which `trusted-networks` CIDRs are declared (CONTRACT §16.1). `note` exists for the honest third case — no `tmux` means "jobs only",
which is a supported shape and not a fault (D-20/OQ9).

- **Reads no credential value.** `token` and `runner.env` are checked with `os.stat` and never
  opened; the darwin Keychain probe is `security find-generic-password` **without `-w`**, exit
  status only.
- **Errors:** none. A check that raises becomes a `fail` line naming the exception, because ten
  findings plus one crash tells a human more than a traceback.
- **Cost:** moderate. PATH lookups, `ip addr`/`ifconfig` for this machine's addresses, and on darwin
  one Keychain presence probe (measured 9 ms). Well under a second, no network.

### 4.3 `fabric_list_runners`

The fleet, as a human verified it.

| Parameter | Type | Required | Meaning |
|---|---|---|---|
| — | | | takes no arguments |

```
count     int    number of inventory entries
path      str    $GB_STATE/runners
runners   {fingerprint: {name, labels}}
note      str    a reminder that this is not a liveness check
```

This file is **authoritative for placement** (D-20) and a runner's self-report never overrides
it. It says a human verified the machine; it says nothing about whether the machine is up. An
empty inventory is the normal state before the operator admits anything, and it is an answer, not an
error.

- **Errors:** none. A missing or unreadable file is `{}`.
- **Cost:** one small file read.

### 4.4 `fabric_list_jobs`

Every job this machine has a record for, newest first. **Mirrors `GET /api/jobs`.**

| Parameter | Type | Required | Meaning |
|---|---|---|---|
| `limit` | integer ≥ 1 | no | keep only the newest N rows |

```
runner     str
count      int    the TRUE total, even when `limit` trimmed the rows
returned   int    how many rows are in this result
truncated  bool   present when `limit` was given; true if rows were dropped
jobs       [row, ...]
```

Each row: `job_id`, `state`, `assignee`, `pid`, `pid_start`, `started_at`, `ended_at`,
`exit_code`, `outcome`, `reason`, `artifact`, `artifact_sha256`, `worktree`, `spec_sha256`,
`log_bytes`, `log_state` (`log_bytes` is null unless `log_state` is `"measured"`).

`state` is `running` (a claim with no done record), `done`, `failed`, `refused`, `cancelled`, or
`unknown`. **A job refused before its worktree existed has no claim at all and still appears** —
a claim-only scan would hide exactly the jobs whose absence is hardest to explain later. The
list reads claim and done records, never the bus: the bus is what was *said*, these files are
what is *recorded*, and where they disagree the disagreement is the finding.

- **No log content.** Ever. Sizes only.
- **Errors:** none.
- **Cost:** one directory scan plus up to four small file reads per **returned** job. With
  `limit` only that many records are opened (the total comes from the scan); without it the
  cost grows with job history. Pass `limit` on a runner with a long one.

### 4.5 `fabric_get_job`

One job in full. **Mirrors `GET /api/jobs/<job_id>`.**

| Parameter | Type | Required | Meaning |
|---|---|---|---|
| `job_id` | string | **yes** | e.g. `20260817-120000-a1b2c3` |

```
job_id     str
state      str            as in §4.4
spec       dict           the spec this runner acted on, or {} — fields in docs/EVENTS.md §5.1
claim      dict           the exclusion token: job_id, pid, pid_start, started_at, worktree,
                          assignee, spec_sha256. `pid` is null and `pid_start` is "" in it, by
                          design — a pre-spawn claim cannot carry a pid that does not exist yet
child      dict           the identity sidecar: pid, pid_start, recorded_at (CONTRACT §16.1)
result     dict           the done record — the complete key set per outcome is in
                          docs/EVENTS.md §5.2 (done/failed), §5.4 (refused) and §5.5
                          (cancelled); every one carries job_id, outcome and ended_at
log        {path, bytes, state, route}   `state` as `log_state` in §4.4
worktree   str
```

`{}` for any of `spec`, `claim`, `child` and `result` is a real shape, not a missing case: a
job **refused** before its worktree existed has no claim, no child and no persisted spec —
only a result. See `docs/API.md` §8 for that capture.

`claim` and `child` are two files on purpose (§16.1): the claim is created *before* the spawn so
`O_EXCL` is real arbitration, and a pre-spawn claim cannot carry a pid that does not exist yet.
A consumer asking "which process is this job" must be told which file answered, or it cannot
tell a claim with no pid from a claim whose pid it did not look for.

- **No log content** — read `log.bytes` here to decide whether §4.6 is worth its size.
- **Errors:** `isError` with `no such job on this machine: <id>` when nothing is recorded;
  `isError` with `not a job id: ...` for an id that could escape the jobs directory. Unsafe ids
  are refused, never sanitized — a "cleaned" id names a file nobody can find again.
- **Cost:** four small file reads.

### 4.6 `fabric_job_log` — can contain a credential

The child process's stdout and stderr. **Mirrors `GET /api/jobs/<job_id>/log?from=<n>`.**

| Parameter | Type | Required | Meaning |
|---|---|---|---|
| `job_id` | string | **yes** | |
| `from` | integer ≥ 0 | no (default 0) | byte offset to read from |

`content` is the raw log text from `from` to end of file. `structuredContent`:

```
job_id       str
path         str
offset       int   where the returned bytes actually begin
next_offset  int   pass this as `from` next time
size         int   the file's size right now
note         str   the credential statement, restated beside the bytes
```

Offsets are **raw byte counts**, never lengths of decoded text: a job's output is arbitrary
bytes and `decode(errors="replace")` turns one bad byte into a three-byte replacement
character, so computing your next cursor from the string you received would drift it
permanently. `offset` is stated rather than assumed, for the same reason `/api/bus` states its
own (§16.3): a file that shrank would otherwise have you stamping replayed bytes with fresh
positions.

> **This tool can return a credential a job printed, and nothing here removes it.**
> CONTRACT §16.20 rules that the log route ships — the operator asked for cockpit visualization, and a
> cockpit that cannot show why a job failed is not visualization — and states the honest
> consequence: **the boundary on that file is the bearer token and the trusted LAN, not its 0600
> mode.** Anyone who can read the bus can read the logs. The same ruling **explicitly rejects**
> redacting known `needs:` values from the served output, because redaction would require
> holding the values to compare against, and partial redaction buys false confidence, which is
> worse than a stated exposure. So no redaction is attempted here either. The real controls are
> unchanged: agents should not print secrets, and T6.4's canary scan *measures* whether one did.
> Practical consequence for a model calling this tool: assume every byte you receive is now in
> a transcript, and do not echo more of it than the question needs.

- **Errors:** `isError` with `no log for this job` (a job refused before its worktree existed
  never wrote one — CONTRACT §6), or `not a job id: ...` for an unsafe id.
- **Cost:** proportional to the log. The entire tail from `from` is returned in one frame, so
  read `fabric_get_job`'s `log.bytes` first and page with `from` on a large log.

### 4.7 `fabric_list_sessions`

Galaxy Brain's tmux sessions on this machine. **Mirrors `GET /api/sessions`.**

| Parameter | Type | Required | Meaning |
|---|---|---|---|
| — | | | takes no arguments |

```
runner    str
count     int
sessions  [row, ...]
```

Each row, complete (`sessions._enrich` of the on-disk record — the same rows
`GET /api/sessions` serves, where `docs/API.md` §9 gives the per-field meanings):

```
name                     str    Galaxy Brain session name
runner                   str    the runner hosting it
kind                     str    "pinned" or "job"
subject                  str    fsession/<runner>/<name> — the bus `session` value
tmux                     str    the tmux session name (identical to `name`)
tmux_created             str    tmux's #{session_created}, recorded at create
tmux_socket              str    the `tmux -L <label>` server, or "" for the default
tmux_server              str    psmux only: the session's own server, `gb-<name>` (absent otherwise)
command                  list   the argv the session runs — an argv list, never a shell string
cwd                      str    working directory, or ""
labels                   dict   from the session spec
needs                    list   credential NAMES; this module never resolves them
spec_sha256              str    hash of the session spec
created                  int    epoch seconds
ended_at                 int    0 while live
reason                   str    why it ended, or ""
live                     bool|null   null means "could not ask", not "no"
tmux_pane                str    present only when a live probe succeeded, e.g. "%0"
tmux_identity_matches    bool   present with tmux_pane
stream                   str    path of the ring-buffer file on the runner
stream_base              int    oldest logical byte offset still buffered
stream_end               int    one past the newest
ring_bytes               int    the high-water mark, 262144
backend                  str    "tmux", or "wezterm" for a session in WezTerm (a record that predates the field is "tmux")
harness                  str    the agent harness the session runs, as recorded at create
```

A WezTerm session also carries `wezterm_identity`, and when its live probe succeeds `pane_id`, `workspace` and
`wezterm_identity_matches` in place of the two `tmux_` probe fields.

- **These are the sessions Galaxy Brain created — never a human's own tmux sessions.** A session
  with no record in `$GB_STATE/sessions` is not a Galaxy Brain session, and a daemon that
  enumerated the operator's tmux fleet would be one careless line from acting on it.
- `live` is `true`, `false`, or **`null` meaning "could not ask"** — a runner that has lost
  tmux is not evidence that its sessions died. `tmux_identity_matches` compares the live
  session's `#{session_created}` against the value recorded at create, which is what stands
  between a name collision and destroyed work (§16.18).
- **Errors:** `isError` with `sessions are not available on this runner` where
  `galaxybrain.sessions` is not installed. That is a real deployment, not a bug: a Windows
  runner is a jobs-only shape with no tmux surface at all (D-20/OQ9). The HTTP equivalent is a
  503 with the same body.
- **Cost:** one directory scan, plus one short tmux probe per session where tmux is installed.

### 4.8 `fabric_session_output` — can contain a credential

One read of a session's buffered pane output. **Mirrors `GET /api/sessions/<name>/stream?from=<n>`,
minus the live tail.**

| Parameter | Type | Required | Meaning |
|---|---|---|---|
| `name` | string | **yes** | a Galaxy Brain session name |
| `from` | integer ≥ 0 | no (default 0) | byte offset to read from |

`content` is the buffered text from `from`. `structuredContent`:

```
name          str
offset        int   where the returned bytes actually begin
next_offset   int   authoritative — do NOT compute it from the text (see below)
stream_base   int   logical offset of the buffer's oldest surviving byte  (conditional)
stream_end    int   one past its newest                                   (conditional)
note          str   the credential statement
```

`stream_base` and `stream_end` are **present only when the sessions module can report bounds**
(`stream_bounds`); a reduced module without it still serves, it just cannot state the gap
structurally — and the gap is stated in band regardless, by the notice line below. Do not treat
their absence as zero.

- **One shot, not a tail.** It returns what is buffered and stops. The streaming half is the
  HTTP route, whose open and close *are* attach and detach; a tool call has no lifecycle, so
  this emits nothing on the bus (§1, §16.17).
- **`next_offset` is authoritative.** If the ring buffer has wrapped past `from`, the text
  begins with one line — `[fabric] stream gap: N bytes dropped before offset X; resuming at X`
  — which is a notice, not buffer content, so `next_offset - len(text)` would be short by its
  length and a reader trusting that arithmetic would re-read bytes it already had. A gap is
  always reported, by exact byte count, and never silent.
- **No input parameter exists, and none is coming.** Writing into a Galaxy Brain session over the
  network is keystroke entry off-box, which CONTRACT §7 forbids. Human interactive attach is
  `ssh -t <runner> tmux attach -t <name>` — the operator's own credentialed hands — and `gb attach`
  prints that string without executing it. See `docs/ATTACH.md`.
- **Same credential exposure as §4.6**, same ruling, same absence of redaction: a session can
  print a secret into its pane exactly as a job can print one into its log.
- **Errors:** `isError` with `cannot read session output: no such gb session: <name> ...`
  for an unknown or unsafe name, or `sessions are not available on this runner` on a jobs-only
  runner.
- **Cost:** proportional to the bytes between `from` and the buffer's end.

---

## 5. Reading these tools safely

Three rules, in the order they matter.

1. **Two tools return raw process output** (§4.6, §4.8) and can contain a credential. Nothing
   redacts them, by ruling. Quote the failing line, not the whole log.
2. **Nothing else can leak a value at rest.** By construction, not by review: this server never
   opens `runner.env`, the `api.Context` is built with `token=""` so no code path can read
   `$GB_STATE/token`, and `agent_auth` is `creds.agent_auth_expiry()` — timestamps and a
   subscription tier. `tests/test_mcp.py` plants a sentinel value in the bearer token,
   `runner.env`, the peer private key and the agent's OAuth record, then calls **all eight
   tools** and asserts the sentinel appears in none of their results. The same test asserts a
   value a job *printed* **does** come back from `fabric_job_log`, because that exposure is real
   and a test that pretended otherwise would document a control that does not exist.
3. **`needs:` carries names, never values** (CONTRACT §0.5). A spec in `fabric_get_job` names
   the credentials a job required; the values are only ever in `runner.env`, which this server
   does not read.

---

## 6. Cost at a glance

| Tool | Subprocesses | Grows with | Can return a credential |
|---|---|---|---|
| `fabric_health` | none | job count | no |
| `fabric_preflight` | a few, local, fast | — | no |
| `fabric_list_runners` | none | inventory size | no |
| `fabric_list_jobs` | none | job history (use `limit`) | no |
| `fabric_get_job` | none | — | no |
| `fabric_job_log` | none | **log size** | **yes** |
| `fabric_list_sessions` | one tmux probe per session | session count | no |
| `fabric_session_output` | none | **buffer size** | **yes** |

---

## 7. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| The client reports the server exited immediately | Run `gb-mcp --list-tools` by hand. An `ImportError` here means the `galaxybrain` package is not beside `bin/` — check the symlink points into a real checkout or installed tree. |
| `ModuleNotFoundError: galaxybrain` only through `~/.local/bin` | The bootstrap used `abspath` instead of `realpath`. That is a bug in the file, not your configuration; `tests/test_mcp.py::RealSubprocess` covers it. |
| `fabric_health` shows `fingerprint: ""` | This machine has no peer identity yet. Run `gb identity` — this server will not create one for you, on purpose. |
| `fabric_health`'s `bind` is empty | Correct. This process serves no socket; ask the runner's `/api/health` for the live bind (§4.1). |
| `fabric_preflight` says `claude` or `tmux` is missing but they are installed | The process inherited a minimal `PATH`. Set `GB_TMUX` (legacy `FABRIC_TMUX`) to tmux's full path, or fix the PATH the client starts the server with. `docs/INSTALL.md` §7. |
| Every session tool says sessions are unavailable | `galaxybrain.sessions` is not installed (a jobs-only runner) or tmux is absent. Both are supported shapes, not faults. |
| Job counts here disagree with the cockpit | This server reads claim/done records; the cockpit reads the bus. The disagreement is a finding — see `docs/EVENTS.md`. |
| A tool answered `isError` | That is a Galaxy Brain answer ("no such job"), not a protocol fault. Read the sentence in `content`. |

---

## 8. Not built

Named in the present tense so nobody reaches for what does not exist.

### 8.1 The two write tools — `fabric_post_job` and `fabric_cancel_job`

**They are not registered, and they are not in the file in any form.** No handler, no
commented-out registration, no flag. Their names are not spelled anywhere in `bin/gb-mcp`,
deliberately: an absence a person can undo by deleting a `#` is not a gate, and a grep of the
server for either name should find nothing to revive. `tests/test_mcp.py::WriteToolsAreAbsent`
asserts all of that — the registry, the module namespace, the source text, and every comment
token in the file — and drives the running process to confirm both names come back `-32602
unknown tool`.

**Why.** CONTRACT §12: an agent posting a job through MCP *is* a session posting a job, which
is exactly what **OPEN-QUESTIONS #4** gates:

> **Authorization:** which sessions may post jobs, with what selectors, at what spend? A
> runaway session could queue unbounded work. Per-plan grant, like autonomy?

and **OPEN-QUESTIONS #5** leaves open where the answer would go:

> **Result addressing:** results "addressed to the requester" — delivered how? Bus event the
> requester's machine relays into its composer at idle (the guarded path), or a file the
> session reads?

Shipping the write tool would deliver sessions-as-requesters through the back door:
unauthorized, unmetered, and while the plan still lists it as not built (CONTRACT §8).
`spec.parse` accepts `"conductor"` or a session subject `fsession/<runner>/<name>` as the
`requester` (`galaxybrain/spec.py`, the narrow OQ4 amendment), and that is a FORMAT gate:
what a session may post, and at what budget, is bounded by `gb submit`'s admission envelope
(`galaxybrain/envelope.py`, CONTRACT §4.1), which an MCP tool would bypass. This is a decision
on the record, not an oversight.

**What would have to be answered first**, concretely, before either tool is registered:

1. **Who may post** — which sessions, granted how, recorded where. A per-plan grant like
   autonomy is the shape OQ4 suggests; nothing implements it.
2. **What they may ask for** — which selectors, which repos, which refs. An unrestricted
   selector set is an unrestricted machine choice.
3. **What it may cost** — a spend or concurrency ceiling per requester, enforced somewhere that
   a runaway session cannot edit.
4. **Where the result goes** (OQ5) — the requester is not the conductor, so `job-result`
   addressed to a session needs a delivery path that does not become a second control plane.
5. **How a refusal is recorded** — a denied post must land on the bus as a fact, or the
   authorization layer is unauditable.
6. **The admission envelope** — a posting tool must go through the same envelope `gb submit` uses
   (`spec.parse` already accepts a session subject; the envelope is what bounds it), or it is a
   second, unbounded way in.

**What to do instead, today.** Posting and cancelling are **local acts on the conductor
machine** (CONTRACT §10.2), loopback only, run by the operator:

```bash
gb post --repo <path> --ref <40-hex-sha> --select os=linux ...
gb cancel <job_id>
```

**The CLI is the whole of it today.** CONTRACT §10.2 also specifies loopback-only
`POST /api/jobs` and `POST /api/jobs/<id>/cancel` routes on the conductor, but **neither exists
— there is no conductor-side HTTP server in this repository at all** (`docs/API.md` §11). Do
not design against them. A runner's own inbound surface is GET-only — every route, every
method, 405 for anything else (§10.1) — which is why cancellation flows by pull rather than by
push, and why the cancel route's specified `202` is not a formality: the runner acts on its next
tail, and claiming "cancelled" would be a verdict the bus is not allowed to carry.

### 8.2 Everything else this server does not do

- **No remote reads.** One machine per server process; no `runner` parameter, no HTTP client.
  Cross-machine reading is read federation over `/api/bus` (D-12).
- **No streaming and no subscriptions.** No SSE equivalent, no `notifications/*` from the
  server, no live tail. `fabric_session_output` is one shot.
- **No `resources` and no `prompts` capability.** Only `tools`.
- **No bus events emitted.** An MCP read is invisible to the bus, including attach (§1).
- **No authentication or authorization of the caller.** The channel is a pipe from the parent
  process; whoever started it can already read `$GB_STATE`. Do not register this server for
  a client you would not hand that directory to.
- **No redaction of any served text.** §16.20, and §4.6's box.
- **No writing into a session, ever, from any tool** (CONTRACT §7). Not a parameter that
  defaults to off — an absence.

---

## 9. See also

- `docs/CONTRACT.md` §12 (this surface), §10.1 (the routes it mirrors), §16.20 (the credential
  ruling), §16.24 (why the payloads are imported and not written)
- `docs/API.md` — the HTTP surface, generated from the same payload builders
- `docs/CONCEPTS.md` — the mental model, and where the k8s analogy breaks
- `docs/ATTACH.md` — the two kinds of attach and why they differ
- `docs/EVENTS.md` — the bus vocabulary these payloads are recorded against
- `docs/notes/OPEN-QUESTIONS.md` — items 4 and 5, the gate on §8.1
