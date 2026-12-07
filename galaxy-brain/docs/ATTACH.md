# Attach and detach — the two kinds, and why they differ

There are **two** attaches in Galaxy Brain and they are not variations of one thing. One is a
read-only stream a program opens over the network; the other is the operator's own hands on a
terminal, over ssh. Everything in this document follows from keeping them separate.

Authority: `galaxybrain/sessions.py` and `galaxybrain/api.py` as written; CONTRACT §7 and §11
are the design, CONCEPTS §10 is the boundary they serve. `docs/API.md` §9 is the wire contract
for the stream route. Measurements dated 2026-08-17 were taken on this Mac (tmux 3.6a) against
an isolated tmux server, with state in a `tempfile.mkdtemp()`.

---

## 1. The constraint that produced the split

The operator's requirement: **the cockpit must attach to and detach from sessions running in
Galaxy Brain.** The standing constraint: **no runner exposes keystroke entry off-box.**

Both hold, because attach is two different things:

| | **cockpit attach** | **human interactive attach** |
|---|---|---|
| what it is | `GET /api/sessions/<name>/stream` | `ssh -t <runner> tmux attach -t <name>` |
| who does it | a program (the cockpit's server) | The operator, in a terminal |
| direction | **output only** | full read/write terminal |
| credential | the runner's bearer token (loopback is no identity, API.md §3) | **the operator's own ssh credentials** |
| what the daemon does | serves bytes | **nothing — it only prints the line** |
| bus events | `session-attached` / `session-detached` | none |
| resumable | yes, by byte offset | it is a terminal; there is nothing to resume |

The distinction is not about capability, it is about **whose credentials act**. A route on a
daemon that types into a pane is the daemon acting, reachable by anything that holds one
symmetric token. `ssh -t` is a human acting, authenticated by keys Galaxy Brain never sees and
cannot use. That is the entire security argument, and it is the same distinction the cockpit
already draws between reading a pane and its loopback-only `/api/type`.

---

## 2. Cockpit attach: a read-only, offset-resumable stream

**Attach is opening the stream. Detach is closing it.** There is no attach verb, no session
lock, no handshake, and nothing about the session changes when an observer arrives or leaves.

```
GET /api/sessions/<name>/stream?from=<byte offset>
```

- The body is the session's output from that offset, then new output as it appears. Raw pane
  bytes: CRLF endings, escape sequences included. Not JSON, not line-framed.
- `X-Fabric-Stream-Offset` / `-Next-Offset` / `-Base` / `-End` carry the position
  arithmetic (API.md §4 and §9).
- **Resumable by offset is what makes detach cheap, and cheap is what makes it honest.** A
  cockpit that reconnects with `?from=<n>` loses nothing **that is still in the buffer** (§5
  bounds that), so closing the stream costs nothing, and nobody is tempted to hold one open
  forever "just in case".
- **`api.py` is the single emitter of `session-attached`/`session-detached`** (CONTRACT
  §16.17). It owns the observer's real lifecycle, because it is the thing an observer actually
  opens and closes.

The two events say **somebody started or stopped reading**, and nothing else. Real, captured
from the bus during a real attach:

```json
{"ts": 1786982675, "session": "fsession/mac-laptop/chatty", "window": "", "state": "session-attached", "msg": "loopback attached read-only to chatty", "cwd": "", "ntype": "", "source": "runner/mac-laptop", "mid": "", "last_msg": "", "sess": {"observer": "loopback", "mode": "read-only", "stream": "chunked", "offset": 0, "runner": "mac-laptop", "name": "chatty"}}
```
```json
{"ts": 1786982677, "session": "fsession/mac-laptop/chatty", "window": "", "state": "session-detached", "msg": "loopback detached from chatty", "cwd": "", "ntype": "", "source": "runner/mac-laptop", "mid": "", "last_msg": "", "sess": {"observer": "loopback", "mode": "read-only", "duration_s": 2, "offset": 879, "runner": "mac-laptop", "name": "chatty"}}
```

`observer` is `"loopback"` or the peer address — coarse on purpose: **a peer address is not a
secret and not an identity.** `mode` is always `"read-only"` and there is no other value; the
field exists so that a future *gated* write mode could never be confused with this one, not
because one is planned.

**Not every reader is visible here.** `fabric_session_output` over MCP is a one-shot read with
no observer lifecycle, and a read-only surface must not append to the bus, so it emits nothing
(CONTRACT §16.25). The stated cost: **"who is watching this session" is answerable for HTTP
observers and not for MCP ones.** Closing that would mean giving a read-only surface a write,
which is a worse trade.

### Detach on an idle session — fixed since it was measured

The handler used to learn its client was gone only when a **write failed**, and it writes only when the
session produces output. `/events` covers the same problem with a `: keepalive` comment every 15 s; this route
cannot, because the body is raw pane bytes with no framing to hide a comment in.

Measured 2026-08-17, before the fix, two attaches on one runner:

| session | behaviour | result then |
|---|---|---|
| printing every 0.3 s | client closed the socket | `session-detached` on the bus **2 s later** |
| idle (had printed a burst, then quiet) | client closed the socket | **no `session-detached`** until the session printed again or the daemon stopped, and the handler thread stayed alive |

**Now an idle stream checks for a departed client on every poll** (`api._client_gone`, every
`STREAM_POLL_S` = 0.25 s while there is nothing to write): a closed peer makes the socket readable with zero
bytes, which costs no write and injects nothing into the body. So an idle session's `session-detached`
arrives promptly and its handler thread ends. `tests/test_api.py`'s
`test_an_idle_session_detaches_when_its_client_disconnects` is the guard, and it asserts the daemon was not
stopping, so a shutdown cannot pass for a detach.

Polling reads (`?from=<n>`, read the chunk, close) still make the tidiest records: each read is a complete
attach/detach pair, and the offset headers make it exact.

### Why `/stream` reads 0 bytes for a full-screen TUI, and what to read instead

The stream serves what the pane **printed**, framed on newlines. A full-screen TUI, a Claude
Code session among them, prints almost no newlines: it redraws its screen in place with
cursor moves. So the ring fills and `/stream` still serves **0 bytes** (measured 2026-10-06: a
211 kB ring gave 0 bytes). Nothing is wrong with the session or the buffer; the stream is the
wrong question for that program.

For "what does this session look like right now", read the rendered screen instead:

```
GET /api/sessions/<name>/screen
```

It is a **read, not an attach**: one request, one `tmux capture-pane` of the visible screen,
JSON back (`{name, cols, rows, captured_at, text, truncated, bytes, ...}`). It emits no
`session-attached`/`session-detached`, holds no connection and takes no input. It is
SENSITIVE (it reads a pane), and it is deliberately narrow: the visible screen only, never
scrollback; SGR colour kept and every other escape stripped on the server; the pane taken from
gbd's own session record, never from the URL; rate-limited to one read per caller per session
per second (429 with `retry_after`). API.md §9 is the wire contract.

---

## 3. Human interactive attach: The operator's own credentialed hands

```
ssh -t <runner> tmux attach -t <name>
```

`sessions.attach_hint(runner, name)` returns exactly that string. **It does not execute it,
and nothing in the module ever will.** `gb attach <runner> <name>` prints it with the
line "Run this yourself — the fabric does not attach for you (CONTRACT §7):" (`bin/gb`).

Why a string and not an action: Galaxy Brain hands a human a line of text; **the human's own
credentials do the rest.** Their ssh keys, their terminal, their machine's identity. Nothing the
daemon holds can produce that session, which means a stolen bearer token cannot either.

Both names are validated before the string is built, so a line handed to a human's shell
cannot carry a `;` or a `$(...)` that arrived in a spec off the bus. When
`GB_TMUX_SOCKET` is set (legacy `FABRIC_TMUX_SOCKET` still read) the hint includes `-L <label>`, because Galaxy Brain's sessions then
live on a non-default tmux server and the contract's bare literal would send the operator to an empty
one — a hint that does not work is worse than a hint that differs from the contract by four
characters.

**tmux sessions survive detach.** That is the whole reason sessions are tmux and not pipes: a
reader closing a stream, a daemon restart, and the operator's ssh dying must all leave the work
running.

---

## 4. No route accepts input. This is a design, not a gap.

There is no send, no keys, no `input=`, no `write_stream` — **not even unused, not even
disabled, and not "for later."**

- Writing into a Galaxy Brain session over the network **is** keystroke entry off-box, which the
  security boundary forbids (CONCEPTS §10, CONTRACT §0 rule 7).
- **A parameter that already exists is a parameter someone wires up.** If the operator ever wants
  network input, it gets its own decision and its own gate — the loopback-only shape of D-17 —
  not a field that was already sitting there.
- `sessions.py` invokes no tmux verb that types into a pane, and never uses `pipe-pane`'s
  input direction (`-I`), only its default output direction.
- `tests/test_sessions.py` **enumerates the forbidden verbs and fails if one appears in that
  source**, so the boundary is checked mechanically rather than remembered.

Nothing in the event vocabulary describes input either. That is why `sess.mode` has one value.

---

## 5. The ring buffer: a bounded live tail, not history

tmux pipes the pane's output into `state_home()/sessions/<name>.stream`, created 0600 inside a
0700 directory. That file is **not a transcript**:

| constant | value | meaning |
|---|---|---|
| `RING_BYTES` | 262144 (256 KiB) | high-water mark |
| `RING_KEEP_BYTES` | 196608 (192 KiB) | what a trim leaves behind |

256 KiB is a few thousand lines, or roughly twenty full redraws of a dense 200×50 pane —
enough that a cockpit reconnecting a minute later has missed nothing, and deliberately far too
little to be a transcript. **History lives in the bus and in a job's log, not here.** Trimming
to 192 KiB rather than to the high-water mark means a chatty session is trimmed occasionally
instead of on every tick. The precedent is deliberate: the cockpit's own pane capture was
shrunk to exactly this shape, because an unbounded pane log is a disk-eating credential store
nobody reads.

**Offsets are logical, not file positions.** The count of bytes ever served, with the number
already dropped recorded in a cursor file beside the buffer. So a trim does not renumber
anybody's position.

### What a reader observes when it wraps

`read_stream` compares your offset against the base and, if you have fallen behind, returns a
**one-line in-band notice naming the exact byte count you missed**, then resumes at the oldest
surviving byte. In band because the return shape is fixed at `(text, new_offset)`, and because
**a silent jump is the one outcome that must never happen.**

Real capture, after a real trim (the buffer had grown to 7890 bytes and was trimmed with a
4096-byte high-water mark, dropping 5847):

```
$ GET /api/sessions/ring/stream?from=0
HTTP/1.1 200
Content-Type: text/plain; charset=utf-8
X-Fabric-Stream-Offset: 5847
X-Fabric-Stream-Next-Offset: 7952
X-Fabric-Stream-Base: 5847
X-Fabric-Stream-End: 7952
Connection: close

[fabric] stream gap: 5847 bytes dropped before offset 0; resuming at 5847
tick 97: filling the ring buffer with plausible pane output
tick 98: filling the ring buffer with plausible pane output
...
```

The trim that produced it, verbatim from `sessions.trim_stream`:

```json
{"name": "ring", "trimmed": true, "dropped": 5847, "size": 2043, "base": 5847}
```

The same notice covers the rarer case of an offset **ahead** of the buffer — a session
recreated under the same name starts a fresh buffer, and replaying it silently would show old
content at new offsets:

```
[fabric] stream gap: buffer holds 0..48, past requested offset 999999; resuming at 0
```

Two rules a reader depends on:

1. **`new_offset` (and `X-Fabric-Stream-Next-Offset`) is authoritative.** It counts buffer
   bytes only and **excludes the notice**, so `offset + len(body)` would be short by the
   notice's length and would re-read bytes you already had.
2. **`X-Fabric-Stream-Base` / `-End` say the same thing structurally**, so a client can detect
   the gap by comparing integers instead of parsing an English sentence. Prefer that.

### Two honest costs of a bounded buffer

- **Output produced while a trim is in progress is lost.** The trim stops the pipe, rewrites
  the file while nothing else holds it open, and restarts the pipe — because the alternative,
  an in-place rewrite underneath a live appender, loses bytes *mid-line and unaccounted for*.
  What is lost in the stopped window was never counted, so no reader's offset comes to mean
  something different afterwards. That is the trade, chosen deliberately.
- **Only the runner trims.** Readers are plural; a reader that dropped bytes would manufacture
  gaps for every other reader.

---

## 6. The `pipe-pane` startup gap — measured, and why it cannot be fixed here

**tmux starts the pane's command as the session is created, and `pipe-pane` attaches one
command later.** Anything the program prints in that window is never captured — `pipe-pane`
forwards new output and does not replay what the pane already holds.

`sessions.py` records this as "a loop printing immediately loses its first line or two". The
measurement is worse than that, and worth stating precisely. Three sessions, each created the
normal way and read 2–3 s later:

| the session's command | what it printed | what the buffer holds |
|---|---|---|
| `python3 -u -c` printing 400 lines immediately | `burst line 1` … `burst line 400` | **all 400.** Interpreter startup (~25 ms) is slower than tmux's pipe attach, so nothing was missed |
| `/bin/sh -c` looping 200 `echo`s, then `sleep 600` | `sh line 1` … `sh line 200` | **nothing at all — 0 lines** |
| `/bin/sh -c 'echo FIRST-LINE-OF-THE-PANE; sleep 600'` | one line | **nothing at all — 0 lines** |

So the honest statement is not "the first line or two". It is: **whatever the program prints
before `pipe-pane` attaches is gone, and for a fast shell that can be everything it printed
before it first blocked.** A slow-starting interpreter hides the problem; it does not fix it.

The only closure available is to start an idle shell and then **type** the command into it —
exactly the keystroke path §4 refuses to have. So the gap is documented instead of papered
over, and it produces a rule:

> **"Needs the first byte" means it is a job, not a session.**

A job has no such gap: `proc.spawn_to_file` opens `jobs/<job_id>.log` **before the fork**, so
the child's very first byte is in the file, and `GET /api/jobs/<job_id>/log?from=0` returns it
(API.md §8).

---

## 7. A tmux name is not an identity

Measured on tmux 3.6a, against Galaxy Brain's own isolated server, with one session named
`chatty`:

```
tmux has-session -t chatt    -> exit 0
tmux has-session -t =chatt   -> exit 1   can't find session: chatt
tmux has-session -t =chatty  -> exit 0
```

tmux resolves a target by exact match, then fnmatch, then **prefix**. So `-t chess` matches
`orchard` — a live session of the operator's with real work in it — and `kill-session -t chess`
would kill it. **Every target in `sessions.py` uses the exact-match form `-t =<name>`.** That
`=` is the one thing standing between a session-name typo and somebody's running work.

Exact match is necessary and not sufficient, because a name can be recycled by an entirely
different session. So:

- **`end()` requires the live session's `#{session_created}` to equal the value recorded at
  create.** A mismatch, or a record with no recorded stamp, **refuses to kill** and says so.
  Same argument as `proc.alive()`'s `(pid, pid_start)`: refusing is the conservative failure,
  and a human with ssh can always finish the job by hand.
- **Galaxy Brain never touches a tmux session it did not create.** `create()` refuses a name
  that exists on the machine without a Galaxy Brain record ("that session may be somebody's running
  work. Pick another name"), `end()` refuses to kill one, and `list_sessions()` **never
  enumerates the tmux server** — it iterates Galaxy Brain's own records. A human's live fleet is
  not Galaxy Brain's to list, let alone to act on.
- `GB_TMUX_SOCKET=<label>` (`FABRIC_TMUX_SOCKET` accepted as a fallback) puts Galaxy Brain's sessions on their own tmux server, where the
  daemon physically cannot see, let alone kill, anything a human started on the default
  server. That is the strongest available form of the same promise, and it is a supported
  deployment choice, not a test seam. Its cost: `tmux attach` then needs `-L <label>`, which is
  why `attach_hint` adds it.
- Session names are restricted to letters, digits, `-` and `_` (max 64). A name becomes a
  filename, a tmux target and part of an ssh command line, and tmux itself forbids `.` and `:`.

---

## 8. The credential boundary on a session's output

**A session's buffer holds whatever the program printed, and a program that was handed a
credential can print it.**

- The buffer is 0600 in a 0700 directory, and **nothing ever copies buffer content into a bus
  event.**
- **But `GET /api/sessions/<name>/stream` makes the bearer token and the trusted LAN the real
  boundary, not the file mode** — exactly as CONTRACT §16.20 states for a job's log. Anyone
  who can read the bus can read the stream.
- `GET /api/sessions/<name>/screen` shows a subset of the same thing (the visible screen,
  rendered), so the boundary is the same: whoever may read `/stream` may read `/screen`, and a
  credential printed on screen is on its answer. The legacy shared token may read it, like
  `/stream`, because `/stream` already gives that token a superset (the whole ring); it leaves
  the legacy list together with `/stream` when per-node credentials (#4b) retire the token.
- A session spec **may not carry `env`**: it is refused outright, because a spec arrives over
  the bus and the bus is replayed forever in front of anyone. `needs` carries **names**, and
  this module never resolves them.
- Redacting values from served output was rejected for the log route and the reasoning is the
  same here: it would require holding the values to compare against, and partial redaction
  buys false confidence.

---

## 9. What is not built

- **No input path of any kind in this layer.** No API route, no CLI command, no module function. Writing into
  a Galaxy Brain session over the network stays **unbuilt** here. Brainstem's remote typing goes through each
  machine's own stemd and its own gate, and is off by default (`brainstem/docs/REMOTE-SEND.md`).
- **No history.** The ring buffer is a bounded live tail; there is no transcript, no archive,
  no `?until=`, no download, and no retention API.
- **No session on a runner without a multiplexer.** A runner with neither tmux nor (on Windows) psmux is a
  **jobs-only** shape (OQ9): `create()` refuses with an actionable install line, `list_sessions()` is `[]`, and the
  session routes answer **503** naming what is missing. Windows runs interactive sessions through psmux; feature by
  feature in the repository's `docs/WINDOWS.md`.
- **No adoption of a human's tmux session.** By design, permanently.
- **No multiplexed attach protocol, no framing, no per-chunk offsets in the body.** The stream
  is bytes; the arithmetic is in headers and is exact for the first chunk only (§2).
- **Sessions post jobs only through the admission envelope.** `spec.parse` accepts `"conductor"` or a session
  subject `fsession/<runner>/<name>` as a format check (the narrow OQ4 amendment); what a session may post is
  `galaxybrain/envelope.py`'s decision at `gb submit` (CONTRACT §4.1). The MCP surface stays read-only: no write
  tools are registered.
