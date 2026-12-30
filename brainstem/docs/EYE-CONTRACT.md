# eye-contract/1: the routes the first-party eye reads

The eye (the operator's terminal client) is built against a **numbered contract**, not against
[API.md](API.md)'s stable/UNSTABLE classes. This page is that contract: every route shape the eye reads, in
full, with one fixture per case. **First-party eye only.** The routes keep the class API.md gives them for
everyone else; an UNSTABLE route documented here is still UNSTABLE for any other client, and
[STABILITY.md](../../STABILITY.md) is not changed by it.

The operator loop these routes serve (which route closes which part of it) is the operator-surface spec,
`OPERATOR-SURFACE.md` (story D-01). This page does not restate it; it fixes the shapes.

## The number, and what changes it

- `GET /api/health` carries `eye_contract`. Today it is `1`. One source: `EYE_CONTRACT` in `bin/stemd`.
- **Removing, renaming or retyping a field, or changing what a `code` means, bumps the number.** Adding a key,
  a route, a fixture or a new `code` does not.
- **A client must ignore keys it does not know**, and must refuse to write against a number it does not know.
- The fixtures for number N live in `fixtures/eye-contract/N/`. A contract change is a fixture change in the
  same commit. A port copies them byte for byte; there is no second copy anywhere.

## Fixtures, and how they are checked

One JSON file per route and case, `fixtures/eye-contract/1/<route>.<case>.json`:

```
{route: "GET /api/fleet", case, note?, given?, request: {method, path, headers?}, status, exact?: [path],
 body | stream}
```

`given` names the world a case needs when its request alone cannot select it (the same path answers
differently). It is a closed word, and a fake serving these files picks the fixture by it:

| `given` | the world |
|---|---|
| (absent) | the selftest's one seeded world |
| `no-focus` | a session index that has folded no focus line |
| `index-unreadable` | a session index that cannot be read (missing, not JSON, or not a `sessions-index/1` index) |

`stemd --selftest-part eye-contract` replays every fixture's request through the real `Handler.do_GET` and
`handle()` (a fake tmux, a scratch bus and board, faked runners) and compares the answer **by key and JSON
type**: every key the fixture has must be in the answer with the same type; `null` must be `null`; a number is
an int or a float, never a bool; a fixture list's every element must have the shape of some element of the
answer, so a fixture lists the cases a client must handle (a row with values beside a row of nulls). Paths
listed in `exact` (`$.code`, `$.agents[0].clients`) are compared by value. The same part checks that the read
table and the fixture set agree both ways, that every read route is one stemd serves and API.md lists, that this
page names every route and fixture, and that replaying the whole table writes nothing (below).

`stream` is for `/events`: the frames in order, each `{comment}` or `{event?, id?, data}`.

## Rules for every route

- **Errors** keep `error` (a sentence, for people) and gain a closed `code` where this page lists one. Status
  codes do not change. A client switches on `code`, never on `error`.
- **null means "this machine cannot say"**, never zero and never a guess. Where the multiplexer does not report a
  value (psmux, an older tmux, WezTerm), the field is `null`.
- **Every string that came from a session is untrusted**: session names, pane text, ask text, bus lines.
- **Reads have no side effects.** No GET in the read table writes a file under the state home, an ask state, a
  board record or a request record, and the only bus line one can cause is the daemon's own rate-limited
  `fed-bearer-withheld` (or `fed-bearer-legacy`) diagnosis when `/api/federation` or a remote screen meets a
  runner whose bearer is withheld (source `stemd`, names and reason words only). The selftest asserts exactly
  that. The one file a later story may let a read write is `eye-last-seen.json`.

## The read table

`EYE_READ_ROUTES` in `bin/stemd`; `eye_routes()` is every route an eye door may serve, and `tools/route_drift.py`
and `tools/stability.py` read it beside `served_routes()`, so a route only a door serves is never invisible to
them. SC-05 added `GET /api/sessions-index` and `GET /api/focus`; the screen stream is added here with its
fixtures when it lands.

| route | fixtures | class in API.md |
|---|---|---|
| `GET /api/health` | `health.ok.json` | stable |
| `GET /api/fleet` | `fleet.ok.json` | stable |
| `GET /api/federation` | `federation.ok.json` | stable |
| `GET /api/asks` | `asks.ok.json` | stable |
| `GET /api/board` | `board.ok.json` | stable |
| `GET /api/requests` | `requests.ok.json` | stable |
| `GET /api/decided` | `decided.ok.json` | stable |
| `GET /api/queue` | `queue.ok.json` | stable |
| `GET /api/bus` | `bus.ok.json` | stable |
| `GET /api/dialog/<x>` | `dialog.ok.json`, `dialog.no-such-session.json` | stable (pane-derived) |
| `GET /api/screen/<x>` | `screen.local.json`, `screen.local-unreported.json`, `screen.no-such-session.json`, `screen.remote.json`, `screen.remote-no-such-session.json`, `screen.remote-withheld.json`, `screen.remote-too-large.json`, `screen.remote-unreachable.json`, `screen.remote-upstream-error.json`, `screen.remote-upstream-refused.json` | **UNSTABLE** |
| `GET /events` | `events.frame.json`, `events.resync.json` | stable (SSE) |
| `GET /api/sessions-index` | `sessions-index.ok.json`, `sessions-index.unavailable.json` | **UNSTABLE** |
| `GET /api/focus` | `focus.ok.json`, `focus.none.json`, `focus.unavailable.json` | **UNSTABLE** |

For the routes API.md documents as stable, API.md is the prose and the fixture is the shape. The rest of this
page is what API.md does not say, or says for a different reader. Not in this table are the door's routes that need a
signature first: the write routes, and `GET /api/chat/<x>` ([EYE-WRITES.md](EYE-WRITES.md)).

### `GET /api/health`

API.md has the whole body. The eye reads `ok`, `eye_contract`, `now` (stemd's clock, epoch seconds with a
fraction, to measure its own offset), `conductor` (`true` only on the conductor machine; a runner's stemd holds
part of the fleet, and the eye refuses a door whose health says `false`), and the counters it shows.

From the eye door it also reads `writes`, `chat`, `eye_send_algs` and `eye_answer_algs`: what the door takes, and which keys may sign a
send and an answer. An absent list means an older stemd that takes neither without a prompt ([EYE-WRITES.md](EYE-WRITES.md)).

### `GET /api/fleet`

`{agents: [...], stale, surveys}`, one row per LOCAL session (other runners' sessions are in
`/api/federation`). Each row carries API.md's fields plus five that are always present:

| field | type | meaning |
|---|---|---|
| `clients` | int or null | multiplexer clients attached to the session now (`#{session_attached}`) |
| `window_size` | string or null | the session's `window-size` option: `latest`, `largest`, `smallest` or `manual` |
| `mux` | `{name, version}` | `name` is `tmux`, `psmux` or `wezterm`, decided from the platform; `version` is `#{version}` or null |
| `ctx_tokens` | int or null | the context size stemd last measured for its rotation rules. Only the Conductor and the lanes in `LANE_ROTATE_ALLOW` are ever measured; every other row is null. Never measured for a request |
| `ctx_limit` | null | the harness's context window. stemd knows none today, so it is always null and the eye draws the token count alone. Serving a number later is an addition |

**How the eye draws context (product ruling, 2026-12-23; RO stories test it).** When `ctx_tokens` is a
number, the eye draws it. When it is null, the eye shows the row's `note` (the harness's own "/clear to save N
tokens" nudge) if there is one, marked as the harness note and never as a measurement. With neither, it shows a
dash meaning not measured: never `0`, and never a bar. `ctx_limit` stays null in v1, so no row draws a fraction
of a window; measuring every lane is out of v1 scope.

`clients`, `window_size` and `mux` come from the survey's one `list-panes` call; there is no extra fork per
session. **An eye that reads `clients: null` must assume another client may be attached.** `pinned` is `false` or
the session's group number, so the fixture leaves it out rather than pin one type. `pane` is the footer
class (`working`, `prompt-idle`, `dialog`, `dead`, `stalled`, `never-started`, `unknown`). For L1's "context",
`note` carries the harness's own "/clear to save N tokens" nudge where it shows one.

### `GET /api/federation`, `GET /api/asks`, `GET /api/board`, `GET /api/requests`, `GET /api/decided`, `GET /api/bus`

As API.md, nothing added. `/api/asks`, `/api/board` and `/api/decided` are **503** `{available: false, at,
kind, error}` when their store cannot be read, never an empty 200. The board is read only in the eye: no eye
credential answers a board decision.

### `GET /api/queue`

`{queue: [...], refused: [...]}`. eye-contract/1 fixes the two lists. Today a queued message is `{id, session,
target, text, source, waiting, tries, why, collapse, harness, stuck}` and a refusal carries `age`; treat the
element keys as informative.

On the eye door, and only there, the answer may also hold `settled`, how the eye's own sends ended ([API.md](API.md#the-read-only-eye-door)). Absent means
the door cannot say, and an id in none of the lists is unknown, never delivered.

### `GET /api/dialog/<x>`

**200** `{session, state, ask, options, keys}`. `ask` and `options` are the session's own words. **404**
`{error, code: "no-such-session", session}`.

### `GET /api/screen/<x>`

The visible screen of one session, read only. `<x>` is a local session name, or `<name>@<runner>` (URL-encoded,
`%40`) for a session on a runner this stemd lists, proxied from that runner.

**Local, 200:**

```
{session, window, text, html, rows, cols, height, captured_at, cursor, mode: "read-only", lines_asked, truncated}
```

- `text`: SGR kept, every other escape dropped. **Read `text`; never read `html`** (it is for the bundled web UI
  and styles runs with attributes the cockpit's policy refuses).
- `cols`, `height`: the pane's size, from the same `list-panes` call that resolves the session; null when not
  reported.
- `rows` is the number of lines returned, as it always was on this path. **Do not read `rows`**: on the remote
  path it is the pane's height instead. `cols` and `height` mean the same on both.
- `captured_at`: epoch float, stemd's clock.
- `cursor`: `{x, y, visible}` when the multiplexer reports all three, else null.
- `?lines=N` asks for N lines of scrollback, clamped to 1..5000 (default 60). `lines_asked` is what was asked;
  `truncated` is true when the cap returned fewer lines than asked, so a clamp is never silent.

**Remote, 200:** `{session, runner, remote: true, name, cols, rows, height, captured_at, text, truncated, bytes,
mode: "read-only", status}`. No `html`, no `cursor`. `captured_at` is the runner's clock (an int today).
`truncated` here means the runner cut the text at 256 KiB.

**Errors.** Every error body has `error`; the remote ones also carry `session`, `runner`, `remote: true` and
`status`.

| status | `code` | when |
|---|---|---|
| 404 | `no-such-session` | no local session by that name; or a remote name that is not a Galaxy Brain session name (nothing sent) |
| 403 | `withheld` | the runner's line grants no bearer, or this machine holds no credential for it (`reason` says which); never connected to |
| 502 | `withheld` | a fetch-time refusal (`tls-failed`, `pin-mismatch`, `redirect`, `not-tailnet`) |
| 502 | `too-large` | the runner's answer was over the cap |
| 502 | `unreachable` | the network failed |
| 502 | `upstream-error` | the runner answered something that is not a screen, or for another session |
| 502 | `upstream-refused` | the runner refused this machine's credential |
| 404, 409, 429, 503 | the runner's own | passed through from the runner with only `error`, `code`, `scope`, `retry_after`, `name`, `detail`, `type`; a 429 also has `Retry-After` |

### `GET /events`

Server-Sent Events, `text/event-stream`, as API.md describes:

- the stream opens with `: open`, and sends `: keepalive` after 15 s of silence;
- each bus line is one frame, `id: <offset>` and `data: <the line>`, where the offset is the byte just after
  that line, so reconnecting with `Last-Event-ID: <last id>` resumes exactly;
- with no `Last-Event-ID` the stream starts at the end of the bus;
- a `Last-Event-ID` more than 1 MiB behind, or past the end, restarts near the end and first sends
  `event: resync` with `data: {asked, from}`;
- a client more than 4 MiB behind is disconnected, and reconnects with its last id.

`data` is a bus line as [schema/events.md](../schema/events.md) describes it. Expect states it does not list.

### `GET /api/sessions-index`

Which sessions exist, on every device, from this machine's session index: exactly what `stem-sessions --json
--all` prints, plus one key. **Not `/api/sessions`**: Galaxy Brain's daemon serves that path with another shape,
and stemd calls it on runners.

**200** `{schema: "sessions-index/1", at, reconciled_at, self, sessions: [...], snoozed: [...], focus, records:
[...]}`

- `sessions` rows are `{id, name, runner, state, live, ts, kind, project, source, observed, harness, pane}`,
  newest first, ended and `unconfirmed-gone` rows included. `live` is `believed`, `confirmed`,
  `unconfirmed-gone`, `ended` or `refused`: the index never asserts a session dead, so an eye that wants a jump
  list drops what it does not want itself. `pane` is the footer class for this machine's own sessions (from
  stemd's last survey; it may say `stalled`, which only the daemon measures) and `""` for any other.
- `snoozed` lists the names of sessions in snoozed projects; the eye hides them by default.
- `focus` is the same value `GET /api/focus` serves, or `null` (an added key of `sessions-index/1`; the schema
  string does not change for it).
- `records` is `stem-sessions --records --json`'s `records` list (`session-records/1`): `{id, host, session,
  project, harness, instance, state, prev, since, observed_at, source, ts, mirrored, shown, heard}` per agent
  pane. `shown` is what to draw (`unknown (stale)` and `unknown (unreachable)` included); `heard` may be null for
  a host never heard from.
- **Nothing is folded for a request.** The index is the file stemd's session loop keeps (every 10 s), and the
  records are stemd's own copy of the same fold, kept in memory, so the route reads and never writes. The answer
  is cached up to 2 s.
- **503** `{available: false, at, kind: "sessions-index", error}` when the index is missing, unreadable or not
  one, or the records have not been folded yet (a daemon's first seconds): never an empty list.

### `GET /api/focus`

What the operator last pointed the mirror pane at, from the session index's focus fold: the newest `focus` line
on this machine's bus (`stem-focus`, `cockpit-focus`), never the `focus` file, and never a line mirrored from a
peer.

- **200** `{session, ts, source}`. The session may have ended since; the eye decides what to do with that.
- **200** `{session: "", ts: null, source: ""}` when no focus line has been folded.
- **503** `{available: false, at, kind: "focus", error}` when the index cannot be read.

The value changes when stemd's session loop next folds the bus (within about 10 s of the line), not at the
request. Writing focus is not part of eye-contract/1.
