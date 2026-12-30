# stemd HTTP API

`stemd` is the per-machine daemon. Besides its unix control socket it serves an
HTTP surface on **:7431** (and https on **:7432** when it has a certificate, see
[STEMD-TLS.md](STEMD-TLS.md)). This page is the reference for that surface:
every route, its method, who may call it, and what goes in and comes out.

**Nothing here is versioned yet.** Routes marked **stable** are the ones a
third-party front-end may build on; shapes may still gain keys, so ignore keys
you do not know. Routes marked **UNSTABLE** are listed so the set is complete,
and are deliberately *not* documented in full: they type into sessions, read
pane or transcript contents, or trade a credential. Their trust rules are in
[SECURITY.md](../SECURITY.md#unstable-http-routes). Do not call them from a
third-party client.

A numbered contract, `eye-contract/1`, documents the shapes of the routes the first-party eye reads, UNSTABLE
ones included: first-party eye only; see [EYE-CONTRACT.md](EYE-CONTRACT.md). It changes no route's class here.

The route list below is checked by `stemd --selftest`: the set of paths that
`Handler.do_GET` / `do_POST` serve must equal the set in the index, so a new
route without an entry here fails the selftest.

## Route index

`<x>` is one path segment (a session name, or a request id). Auth column:
**LAN** = the LAN token as a bearer, or a browser session cookie (see
below), when called off this machine; loopback callers need nothing unless
stated.

<!-- routes:begin (stemd --selftest compares this table with Handler.do_GET/do_POST) -->
| route | auth off loopback | class |
|---|---|---|
| `GET /api/health` | LAN | stable |
| `GET /health` | LAN | stable (alias of `/api/health`) |
| `GET /api/fleet` | LAN | stable |
| `GET /api/cloud` | LAN | stable |
| `GET /api/queue` | LAN | stable |
| `GET /api/ledger` | LAN | stable |
| `GET /api/plans` | LAN | stable |
| `GET /api/plan/<x>` | LAN | stable |
| `GET /api/work` | LAN | stable |
| `GET /api/work/<x>` | LAN | stable |
| `GET /api/board` | LAN or `board-read-token` | stable |
| `GET /api/asks` | LAN or `board-read-token` | stable |
| `GET /api/requests` | LAN or `requests-read-token` | stable |
| `GET /api/decided` | LAN or `decided-read-token` | stable |
| `GET /api/federation` | LAN | stable |
| `GET /api/bus` | LAN | stable |
| `GET /api/dialog/<x>` | LAN | stable (pane-derived) |
| `GET /events` | LAN | stable (SSE) |
| `POST /api/requests/<x>/respond` | `requests-respond-token`, **on loopback too** | stable; **closed until the operator configures it** (`operator.json`, `answer-keys.json`, below), see [INTERACTION-REQUESTS.md](INTERACTION-REQUESTS.md) |
| `POST /api/requests/<x>/snooze` | `requests-respond-token`, **on loopback too** | stable, see [INTERACTION-REQUESTS.md](INTERACTION-REQUESTS.md) |
| `GET /api/screen/<x>` | LAN | **UNSTABLE**: reads a pane (a remote one too, below); first-party eye only: see [EYE-CONTRACT.md](EYE-CONTRACT.md) |
| `GET /api/sessions-index` | LAN | **UNSTABLE**: every session the index knows, with records and focus; first-party eye only: see [EYE-CONTRACT.md](EYE-CONTRACT.md) |
| `GET /api/focus` | LAN | **UNSTABLE**: what the mirror pane was last pointed at; first-party eye only: see [EYE-CONTRACT.md](EYE-CONTRACT.md) |
| `GET /api/pane/<x>` | LAN | **UNSTABLE**: reads a pane |
| `GET /api/transcript/<x>` | LAN | **UNSTABLE**: reads a transcript |
| `GET /api/secret-inventory` | LAN or `secret-inventory-read-token` | **UNSTABLE**: secrets inventory |
| `POST /api/unlock` | none | **UNSTABLE**: trades the LAN token for a session cookie |
| `POST /api/logout` | none (ends the session the caller presents) | **UNSTABLE**: ends a browser session |
| `POST /api/cloud/stop` | LAN, plus `X-Stem-Client` and the Origin gate | **UNSTABLE**: asks the operator's reaper to stop a cloud machine (writes one request file) |
| `POST /api/send` | LAN | **UNSTABLE**: types into a session (queued) |
| `POST /api/enqueue` | LAN | **UNSTABLE**: alias of `/api/send` |
| `POST /api/press` | loopback only | **UNSTABLE**: presses a key in a pane |
| `POST /api/type` | loopback only | **UNSTABLE**: types raw keys into a pane |
| `POST /api/upload` | LAN | **UNSTABLE**: writes a file for a session |
| `POST /api/board/answer` | LAN | **UNSTABLE**: records the owner's decision |
| `POST /api/plan/<x>` | LAN | **UNSTABLE**: changes a session's autonomy grant |
<!-- routes:end -->

Any other `GET` path serves a file from `web/` (the bundled UI) or answers
**404** `{"error":"not found","path":...}`. Any other `POST` is a 404 with the
same body.

## Gates on every request, in order

A `GET` passes the Host gate, then auth. A `POST` passes the Host gate, then the write checks that need no body,
then auth, then the body checks: **a write is refused for its headers before it is asked who it is** (measured on
a scratch stemd, 2026-12-01: a POST with no token and no `X-Stem-Client` is 403, not 401).

1. **Host.** The `Host` header must be an IP literal, `localhost`, this
   machine's own name, or a name in `STEMD_ALLOWED_HOSTS` or
   `$CC_COCKPIT_STATE/stemd-allowed-hosts`. Anything else is **421**.
2. **Writes (POST), before auth:** a cross-site `Origin` or
   `Sec-Fetch-Site: cross-site` is **403**; no `X-Stem-Client` header (any
   value) and no verified bearer is **403**, even on loopback; any
   `Transfer-Encoding` is **400**; a `Content-Type` other than
   `application/json` is **415**. Off this machine, once stemd has a certificate, a plain-http
   POST to the two `/api/requests/<x>/…` routes is **403** (answers go over https only).
3. **Auth.** A loopback caller (decided on the socket peer, never on
   `X-Forwarded-For`) passes, except on the two `/api/requests/<x>/…` routes,
   which need `requests-respond-token` from every caller.
   With no `lan-token` file, or when started with `--loopback-only`, stemd binds `127.0.0.1` only. Off loopback a caller
   needs one of:
   - the LAN token as `Authorization: Bearer <token>`, which opens every
     route **except** the two `/api/requests/<x>/…` routes; or a **session cookie** from `POST /api/unlock`, which opens the
     same routes (and, like
     everything off loopback, never `/api/press` or `/api/type`). The cookie
     is `__Host-stem_session` over TLS and `stem_session` over plain http,
     and only that name is read on each. It carries a random session id,
     never the token: 7 days absolute, 24 h idle, ended by `POST /api/logout`
     or `stemd --revoke-sessions`. The old `cockpit_lan` cookie is refused
     and cleared. A session never counts as a verified bearer, so a session
     write still needs `X-Stem-Client`.
   - a **narrow token** (a 0600 file under `$CC_COCKPIT_STATE`, bearer only,
     never a cookie), which opens exactly one route family and is limited to
     60 requests a minute (**429** past that): `board-read-token`,
     `requests-read-token`, `decided-read-token`,
     `secret-inventory-read-token`, `requests-respond-token`.
   - Otherwise **401** `{"error","hint"}`.
4. **Writes (POST), after auth:** a `Content-Length` that is not a number is **400**; a body over
   64 KiB is **413** (both answered before the body is read); a body that is not a JSON object is **400**.

Every response body is JSON with `Cache-Control: no-store`, except `/events`
and the static UI. An error body always has an `"error"` key.

## Stable routes

### `GET /api/health`, `GET /health`

Response **200**:

```
{ok, pid, uptime, surveys, agents, streams, writes, phase, serves:"fleet", scope,
 queued, delivered, refused, watching, silent_found, http_refused:{...},
 sessions, sessions_file_refused, unlock_throttled, xfp_ignored, trusted_proxies_refused, infra_members_refused,
 bind, lan, lan_suppressed, eye_door, tls_key_acl, code_stale, code_stale_secs, build, commit, version, operator, answer_keys,
 federation:{pinned:[name], downgraded:[name], tailnet:[name], withheld:[{name, reason}], legacy:[name],
             conductor?},
 eye_contract, eye_send_algs, eye_answer_algs, now, conductor}
```

`eye_contract` is the number of the first-party eye's contract (`1`; see [EYE-CONTRACT.md](EYE-CONTRACT.md)),
`eye_send_algs` lists what a send may be signed with, `eye_answer_algs` an answer ([EYE-WRITES.md](EYE-WRITES.md));
`now` is stemd's clock in epoch seconds with a fraction, and `conductor` is `true` on the conductor machine and
`false` on a runner (whose stemd holds only part of the fleet).

The browser-session counters, counts and reasons only (never a hash or a token): `sessions` is how many
browser sessions are live; `sessions_file_refused` is `null`, or why the saved sessions file was refused at
start (stemd then starts with none); `unlock_throttled` counts `POST /api/unlock` calls answered 429;
`xfp_ignored` counts `X-Forwarded-Proto` headers ignored because the peer is not a trusted proxy (below);
`trusted_proxies_refused` counts lines in `stemd-trusted-proxies` that are not one exact IP. `infra_members_refused`
is `""`, or why the `infra-members` list was refused (over 64 KiB): then EVERY project counts as infrastructure and
every snooze is refused until the file is fixed.

`operator` and `answer_keys` say whether the answer route is configured (see
[Config files](#config-files-operatorjson-and-answer-keysjson)): `operator` is
`"ok"`, and `answer_keys` is `"ok (N kids)"` (N valid entries, at least one of
them active). Anything else is the reason, and the route answers 503:
`"absent"`, `"unsafe: <why>"` (a symlink, not a regular file, group or other
can write it, another owner, over 64 KiB), `"malformed: <why>"` (not JSON, an
unsupported `version`, an identity value outside `[a-z0-9][a-z0-9-]{0,39}`,
`keys` not an object), or for `answer_keys` `"empty: no valid active key"`.
Never a key, a name or a path. A front-end should grey out its answer actions
when either is not ok; the route stays the gate.

`tls_key_acl` says how the TLS key file was judged when https started: `""` when stemd serves no
https, `"checked"` on Linux and macOS (a 0600 regular file this user owns), and on Windows
`"checked (Windows ACL: owner-only, no other principal holds rights)"`: there is no uid or mode to check,
so the key's ACL is read by SID and must be strictly owner-only (this user, SYSTEM, Administrators).

**A missing or unsafe `operator.json` also refuses grants.** `granted_by` must
equal the file's `name`, and the grant fold runs from the start of the bus, so
while `operator` is not `"ok"` every grant already on the bus folds as refused
(`granted-by-not-operator`, `stem-grant list --why`). They fold back as soon as
the file is right again; nothing is rewritten.

`federation` says who this daemon will send the federation bearer to (see
[SECURITY.md, "Federation"](../SECURITY.md#federation-who-is-sent-a-bearer)):
`pinned` peers get it over pinned https, `downgraded` peers over cleartext
`lan-http`, `tailnet` peers over `tailnet-http` (plain HTTP inside the
tailnet's WireGuard: not TLS, and not a downgrade), and `withheld` peers get
nothing, with the reason word (`not-granted`, `paused`, `bad-label`, `not-private`,
`not-tailnet`, `runners-unsafe`, or the last fetch-time `tls-failed` /
`pin-mismatch` / `redirect` / `not-tailnet` / `no-credential`). On a runner, `conductor` is
`pinned`, `downgraded`, `tailnet` or `withheld:<reason>` for its pull of
the conductor's bus. `legacy` lists the peers whose `runners` line carries the
rollout opt-in `legacy-token=1` (empty on a fresh install; ignored after
2026-12-31; see [SECURITY.md](../SECURITY.md#federation-who-is-sent-a-bearer)).
Names and reason words only; never a pin or a token.

`build` is the fingerprint of the running code: the first 12 hex digits of
the sha256 of `bin/stemd`, the id `daemon-start` logs. `commit` is the git
commit it was loaded from (`+dirty` when edited; empty without git), an
annotation only. `version` is `<release>+<build>` when the repo has a
`VERSION` file, and `build` alone when it does not (today's case).

`lan` is true when the daemon is bound beyond loopback. `lan_suppressed` is true
when a LAN credential exists and `--loopback-only` kept the bind on `127.0.0.1`.
`eye_door` is the read-only eye door's port on `127.0.0.1`, or 0 when it is off
([below](#the-read-only-eye-door)).
The token itself is never in the response.

### `GET /api/fleet`

Response **200** `{agents:[...], stale, surveys}`. Each agent:
`{id, session, window, cc_state, activity, pane, note, why, harness, viewer,
seen_at, pane_id, pane_pid, created, quiet_for, cc_role, clients, window_size, mux, ctx_tokens,
ctx_limit, ...}`, sorted by `pane` class. `cc_role` is
the pane's `@cc_role` tmux option (`conductor`, or `""`).

Five fields are always present and `null` when this machine cannot say, never a guess (added for the first-party
eye, [EYE-CONTRACT.md](EYE-CONTRACT.md)): `clients`, how many multiplexer clients are attached to the session;
`window_size`, its `window-size` option (`latest`, `largest`, `smallest` or `manual`); `mux`, `{name, version}` of
the multiplexer (`version` may be `null`); `ctx_tokens`, the context size stemd last measured for its rotation rules
(only the Conductor and lanes named in `LANE_ROTATE_ALLOW` are ever measured); and `ctx_limit`, the harness's
context window, which stemd does not know today and serves as `null`. The first three come from the survey's one
`list-panes` call; nothing is measured for a request.
`pane` is the live footer class (`working`, `prompt-idle`, `dialog`, `dead`,
`stalled`, `never-started`, `unknown`; see [CONCEPTS.md](CONCEPTS.md)).
`stale` is the survey's age in seconds.

Two fields are folded from the bus rather than read from the pane, both through
the session index stemd keeps (never a bus scan per request):

- `snoozed`: `{project, since}` when the session belongs to a snoozed project
  (`stem-project`'s fold of `project-snoozed` / `project-woken`, mapped to
  sessions as `stem-sessions` does: the project id, the sessions its snooze
  recorded, and its registry members), else `null`. `since` is the snooze
  event's ts.
- `last_turn`: the ts of the session's newest turn line on this machine's bus
  (a hook's `done`, `working`, `idle` or `needs_me`, or stemd's
  `session-state` moving the pane to `working`, `idle` or `dialog`), else
  `null`. Not `activity`: that is tmux's window activity, which any repaint
  resets.
- `pinned`: the session's GROUP (`1`, `2`, ...) when the operator listed it in `$CC_COCKPIT_STATE/cockpit-pinned`
  (one session name per line, `#` comments; a `[header]` line starts the next group, so groups display in file order),
  else `false`. A number is truthy: a reader that only asks whether a row is pinned still works. The file is owner-only like the trust files: one that another
  user or the group can write, a symlink, a non-regular file, or one over 64 KiB pins nothing; absent means no pins; stemd
  never writes it, and re-reads it only when its stat changes.

### `GET /api/cloud`

Read only. The cloud panel's one read: it serves `$CC_COCKPIT_STATE/cloud-status.json`, a file written by
the operator's own tooling (stemd holds no cloud credential and starts nothing). The file is read on every
request like a trust file: opened without following a symlink, a regular file owned by the daemon's user
with no group or other write bit, at most 64 KiB (read as 64 KiB + 1, so a file that grew is refused).

Response **200**, always, with `available`:

| file | answer |
|---|---|
| absent | `{available: false, reason: "no cloud status"}` |
| unsafe, or over 64 KiB | `{available: false, reason: "unsafe: ..."}` (a fixed phrase, never the file) |
| not a JSON object | `{available: false, reason: "malformed: ..."}` |
| ok | `{available: true, stale, at, source, cap_usd, window_hours, spent_usd, committed_usd, deadline, status, error, boxes, stops}` (`error_text` too, when `error` is true) |

`boxes` is `[{name, id, type, lane, region, state, launched_at, expires_at, price_per_hour,
cost_so_far_usd}]`, at most 200. `status` is the file's own word (`active`). `error` is `true` when the file
carries an `error`, and then `error_text` is the fixed phrase `AWS read failed`: **the file's own string is never
served** (it may carry account details). `stops` is the reaper's record of stop requests, `[{id, requester, at, outcome}]`
(strings only, at most 200; any other key in an entry is dropped). The file's `drift` and `runners` are not served. **Only those fields are served**: anything else in the file, at either
level, is dropped, whatever its name or value. A number that is absent or not a finite number, or a string
that is not a string, is `null`, never `0`. Strings are cut to 120 printable characters. `stale` is true when
`at` is more than 15 minutes from now, or is not a time.

### `POST /api/cloud/stop`

UNSTABLE; what it can do is in [SECURITY.md](../SECURITY.md#unstable-http-routes). Body `{id, confirm}` and nothing
else (any other key is a 400). It writes ONE file, `$CC_COCKPIT_STATE/cloud-stop/<id>`, holding the line
`requester: NAME` (the operator's configured name, `operator` when none), for the operator's own reaper to act on and
record in `cloud-status.json`'s `stops`. stemd calls no cloud API and holds no credential, and a request is not a stop:
the reaper decides.

| answer | when |
|---|---|
| **200** `{ok, requested, id, name}` | the file was created |
| **400** | any key but `id` and `confirm`; an `id` that is not exactly `i-` and 8 to 17 lowercase hex digits (the same check keeps it from being a path) |
| **401 / 403** | no token; a cookie without `X-Stem-Client`; a cross-origin `Origin`; the same gates as every write |
| **404** | no box with that `id` in `cloud-status.json`: a machine the file does not list cannot be stopped from here |
| **409** | `confirm` is not exactly `stop <name>` (the box's name, its id when it has none; the answer carries `expected`), or a request for that box is already on disk |
| **503** | the cloud status is unavailable (absent, unsafe, over 64 KiB, malformed), so there is no box to name; or it is **stale** (`at` over 15 minutes old, in the future, or missing): a stop is never requested on the strength of a status nobody has refreshed |
| **500** | `cloud-stop` is not an owner-only directory of this user (a symlink, or any group or other access: 0700 exactly, the ACL on Windows), or the file could not be made owner-only or written |

The file is created with `O_EXCL | O_NOFOLLOW`, mode 0600, in a 0700 directory (on Windows both are made owner-only
with `restrict()` before any bytes land, and nothing is written if that fails): an existing request is never
overwritten, and a planted symlink is never followed. There is no bus event; the file is the request.

### `GET /api/queue`

Response **200** `{queue:[...], refused:[...]}`: messages waiting to be typed,
and recent refusals.

### `GET /api/ledger`

Response **200** `{ledger: "<text>"}`, the legacy `ledger.md` prose.

### `GET /api/plans`, `GET /api/plan/<x>`

`/api/plans` is **200** `{plans:[plan, ...]}`, one per live session.
`/api/plan/<x>` is **200** `{plan}`, or **400** `{"error":"session required"}`.
A plan is `{session, goal, notes, session_autonomy, on_deck:[...], exists, live:[...], in_progress:[...],
status_updated}`; a session with no plan file still gets one (empty fields, `exists: false`). `live`,
`in_progress` and `status_updated` are the status lines `stem-status set` writes.

### `GET /api/work`, `GET /api/work/<x>`

**200** `{work: ...}`: the katra work items for all sessions, or for one.
**400** when the session is missing. The item shape follows katra and is not
frozen.

### `GET /api/board`, `GET /api/asks`

**200** `{available:true, at, count, board:[...]}` (or `asks:[...]`); cached up
to 15 s. An ask is `{id, project, text, state, opened (epoch), changed,
src_offset, by, snoozed_until?}`. When the store cannot be read the answer is
**503** `{available:false, at, kind, error}`, never an empty list.

### `GET /api/requests`

**200** `{generated, requests:[{id, kind, store, project, text, opened (ISO
8601), version, options?, image?, option_images?, spec?, by?, origin?, gated?, snoozed_until?,
priority?, dismissal?, dismiss}]}`. This is the public shape of the same asks `/api/asks` serves
(note `opened` is ISO here, epoch there). `origin` is present only on an ask mirrored from another
machine and names it. `gated` is the class of an ask that only the operator's typed words grant (`stem-ask
--gated`). `dismiss` is on every item and always
its last key: the label of the reserved final option, `Dismiss / not needed`
(see [INTERACTION-REQUESTS.md](INTERACTION-REQUESTS.md)).
`dismissal: "unverified"` marks an open card somebody wrote an UNSIGNED dismissal for.
That claim is advisory only: the card is still open and answerable, and the operator's
signed answer or signed dismissal is the one acted on.
Both are outside `version` and outside the signed `ask_sha256`. The answer routes are in
[INTERACTION-REQUESTS.md](INTERACTION-REQUESTS.md).

### `GET /api/decided?limit=N`

**200** `{available, at, count, total, decided:[...]}`: answered asks, newest
first. A resolved ask the operator dismissed carries `why: "dismissed"`,
`verdict: "no"` and `dismissal`: `verified` when its close verifies as the operator's signed
dismissal, else `unverified`. When a later signed answer verifies instead, it is the ruling:
the item keeps `dismissal: "unverified"` but drops `why` and `verdict`. An unsigned dismissal
closes nothing, so it is never listed here. `limit` defaults to 200, at most 1000. **503** when unreadable.

### `GET /api/federation`

**200** `{at, self, runners:[{runner, host, os, reachable, error, bearer, addr,
sessions:[{session, runner, live, harness, cwd, kind, created, brief, state,
by, ts, msg, last_msg, recent, source}]}]}`, cached 5 s. stemd asks each
configured runner's daemon for its sessions and merges in the bus, so a
front-end needs only stemd for a whole-fleet view.

A session that is not live is left out once its last sign of life (its newest
bus line, or the runner's `created`) is more than `ENDED_KEEP_S` (24 hours)
old. This filters the answer only; no bus or state file is changed.

A host that is not a runner but is read by stem-sweep's pane adapter (a worker machine) is a row with
`observed: true`, `host`, `os`, `addr` and `bearer` empty, and `reachable: true`: its sessions come from that
adapter's state file, read-only.

`bearer` is `pin`, `lan-http`, `tailnet-http` or `withheld`. Only a runner whose `runners`
line carries a `bearer=` label is asked at all. Any other runner is listed with
`reachable:false` and `error` set to `bearer not granted` or
`bearer withheld: <reason>`. `addr` is the address the request went to, which
shows drift for a pinned hostname.

### `GET /api/bus`

**200** `{unconsumed, cursor, size, behind, watching, watch_every, watch_age,
silent_found}`: how far the Conductor's cursor is behind the bus.

### `GET /api/dialog/<x>`

**200** `{session, state, ask, options, keys}`, parsed from the pane's footer
when it shows a dialog. **404** `{"error":"no such session", "code":"no-such-session"}`. It reads only
the footer, not the pane, but the `ask` text is whatever the session printed.

### `GET /events` (Server-Sent Events)

`Content-Type: text/event-stream`. The stream opens with the comment `: open`
and sends `: keepalive` after 15 s of silence. Each bus line is one frame:

```
id: <offset>
data: <one JSON event line>

```

- **`id` is the byte offset just after that line's newline in
  `events.jsonl`.** Every line has its own id, so reconnecting with
  `Last-Event-ID: <the last id you processed>` yields exactly the lines that
  followed it, with no replay.
- With no `Last-Event-ID` the stream starts at the current end of the bus
  (there is no `?from=`).
- A resume more than 1 MiB behind, or past the end of the bus, restarts near
  the end and first sends `event: resync` with `data: {"asked", "from"}`.
- A client more than 4 MiB behind is disconnected; reconnect with your last id.
- From a browser, the only credential `EventSource` can send off loopback is
  the session cookie. A stream opened on a session is closed within 30 s of
  that session ending (logout, expiry or revoke), and the reconnect is a 401.

The line format is documented in [`schema/events.md`](../schema/events.md).
Expect `state` values it does not list, and ignore them.

**A minimal live front-end in 80 lines:** [examples/client/live_feed.py](../examples/client/live_feed.py) follows
this stream with the standard library only, prints one line per event, reconnects with `Last-Event-ID` and backs
off while stemd is away. Off this machine it sends the LAN token from `STEMD_TOKEN` as `Authorization: Bearer`.
[examples/client/ci_feed_check.sh](../examples/client/ci_feed_check.sh) runs it against a throwaway stemd; CI
runs it on every push to `main`, on every pull request, and when `release.yml` calls it, and a change to it is gated on the fleet node.

### `POST /api/requests/<x>/respond`, `POST /api/requests/<x>/snooze`

The answer path for an open ask. They need `requests-respond-token` even on
loopback, an `Idempotency-Key` header, and https off this machine when TLS is
on.

**What `/respond` trusts is operator configuration**, not source: the ed25519
keys in `$CC_COCKPIT_STATE/answer-keys.json`, and exactly one resolver,
`board:<board_login>` from `$CC_COCKPIT_STATE/operator.json`, whose `name` is
also the signed `for`. Both files are described under
[Config files](#config-files-operatorjson-and-answer-keysjson). A client of your
own answers through this route by signing with a key the operator listed.

`/respond` is checked in this order:

1. the Host gate and the write checks before auth (421, 403, 400, 415), as on every POST;
2. the respond token: anything else is **401** (429 when rate-limited);
3. **503** when answering is not configured, before the body is read:
   - `{"code": "operator_not_configured"}`: `operator.json` is absent, unsafe or
     malformed;
   - `{"code": "answering_not_configured"}`: `answer-keys.json` holds no valid
     active key (absent, unsafe, malformed, empty, or every key revoked);
4. then the route's own checks (Idempotency-Key, 404, 409, 422 `bad_attest`, ...).

An unauthenticated caller therefore never learns whether answering is
configured. Both files are re-read when they change, so a revocation or a
rotation takes effect without a restart. `/snooze` needs no signature and is
not gated on the two files. Full request, response and error reference:
[INTERACTION-REQUESTS.md](INTERACTION-REQUESTS.md).

## Config files: `operator.json` and `answer-keys.json`

Two files in `$CC_COCKPIT_STATE`, both trust-bearing. Each counts only when it
is a regular file (not a symlink), owned by the user stemd runs as, with no
group or other write bit, at most 64 KiB, a JSON object, and `"version": 1`
(a missing `version` reads as 1; any other is refused with the reason). An
unsafe or malformed file counts as absent, with the reason once on stderr and
in `/api/health`. [examples/our-fleet/](../examples/our-fleet/) shows both.

```
operator.json     {"version": 1, "name": "<id>", "board_login": "<login>",
                   "overview_actor": "<actor>", "s1_fallback_before"?: "<UTC time>"}
answer-keys.json  {"version": 1,
                   "keys": {"<kid>": {"alg": "ed25519", "status": "active",
                                      "pub": "<base64url, 32 bytes>"}},
                   "keys_url": "https://<your overview>/.well-known/<keys>.json"}
```

- `name`, `board_login` and `overview_actor` must each match
  `[a-z0-9][a-z0-9-]{0,39}`, or the file is malformed. `name` is the only
  `granted_by` a grant may carry, the only value `stem-ask --for` takes, and
  the `for`/`by` of answer and snooze records; `board_login` makes the resolver;
  `overview_actor` is the `by` of a project snoozed or woken from Overview.
  With no valid file, those labels read `operator` / `operator-overview`, and
  nobody may grant or answer.
- `s1_fallback_before` is optional: one UTC time, `YYYY-MM-DDTHH:MM:SSZ`. A question's text keeps its line
  breaks and inner spaces now; it was served on one line before, and an answer signed over that one line no
  longer verifies. Set this to the time stemd was upgraded, and a signed answer to a question opened before
  it is checked against the one-line text too (`stem-ask --verify` and the grant fold). Without it there is
  no second check, and a value that is not such a time, or is later than now when the file is read, counts as
  none, said once on stderr. An answer an eye
  device signed never gets the second check. Remove it once
  no such answer or grant matters.
- A `kid` must be the first 16 hex digits of sha256 over the raw key, and the
  key canonical and not of small order; an entry that is not is **dropped**
  (the reason on stderr), and the rest are kept. `status` is `active`,
  `verify-only` (with an integer `not_after`, a rotation's 7-day tail) or
  `revoked`. Rotate by adding the new kid, keeping the old one `verify-only`
  for 7 days, then `revoked`.
- `keys_url` is optional and only ever **compared** with `keys` by the daily
  check in `stem-sweep` (https only, no redirect, no token, 64 KiB, 15 s); a
  difference or a failed fetch is a bus finding. Without it nothing is
  compared, and the sweep logs one `answer-keys-unchecked: no keys_url` line a
  day.

**Config files are public surface.** `operator.json` and `answer-keys.json`
are at version 1. A minor change may add new optional keys (ignore keys you do
not know); removing or renaming a key, or changing what one means, is a new
major `version`, which this build refuses with a reason rather than misreads.

## Example: answering an ask from your own client

All the example clients, and how to run them, are listed in [examples/client](../examples/client/README.md). The same routes, drawn as a read-only browser page, are the [operator console](CONSOLE.md).

[examples/client/answer_ask.py](../examples/client/answer_ask.py) is a complete client: standard library only,
about 200 lines, including the Ed25519 signer (checked against RFC 8032 TEST 1 by `--selftest`).
**The example's Ed25519 is for illustration, not constant-time. For real keys sign with a vetted library
(for example `cryptography`'s `Ed25519PrivateKey`), and keep the seed in a 0600 file, not in an environment
variable (the example reads `ANSWER_SEED` from the environment only to stay short).**
[examples/client/ci_answer_check.sh](../examples/client/ci_answer_check.sh) runs it against a throwaway stemd;
CI runs it on every push to `main`, on every pull request, and when `release.yml` calls it. The steps, as that script does them:

1. **Pick an identity and a key.** In `$CC_COCKPIT_STATE` write `operator.json` (`name`, `board_login`,
   `overview_actor`) and `answer-keys.json` with your key's public half: `kid` = the first 16 hex digits of
   sha256 over the raw 32-byte public key, `pub` = that key in base64url, `status: active`. Both files 0600,
   owned by the user stemd runs as. `/api/health` should now say `operator: ok` and `answer_keys: ok (1 kid)`.
2. **Make a respond token.** Generate a random value where your client runs and store only its hash in
   `$CC_COCKPIT_STATE/requests-respond-token` as `sha256:<hex>` (or let stemd mint one with
   `stemd --mint-narrow-token requests-respond-token`, which writes the value to that file).
3. **Read the open ask.** `GET /api/requests` returns each ask with its `id`, `kind`, `version`, `options`
   and the other fields the signature covers.
4. **Sign it.** The signed object is built from that item and your identity (`for` = `name`, `resolver` =
   `board:<board_login>`); the message is `midwinter.ask-answer.v1\n` followed by its RFC 8785 JSON, signed
   with the seed. stemd rebuilds the same object from the open ask, so the signature binds the ask as it
   stands, and an ask that changed since you read it answers **409** `version_changed`.
5. **POST it.** `POST /api/requests/<id>/respond` with `Authorization: Bearer <respond token>`,
   `Idempotency-Key: <id>`, `Content-Type: application/json` and the body
   `{resolver, version, kind, choice | decision | text | dismiss: true, attest: {alg, kid, sig}, answered_at, seq, ask_sha256, class}`.
   `dismiss: true` is the reserved "Dismiss / not needed", signed with `outcome: "dismissed"` and no answer field.
   `200` resolves it; `stem-ask --verify <id>` then exits 0 (3 for a dismissal).

What the check proves, on a throwaway stemd: a signature from a key the operator did not list is refused
(**422** `bad_attest`, "kid not pinned") and the ask stays open; a wrong respond token is refused; the listed key
resolves the ask and `stem-ask --verify` agrees.

**A wrong respond token without `X-Stem-Client` answers 403**, not 401 ("writes without a verified bearer token
need an X-Stem-Client header"): the write checks come before auth (see the gate order above). With
`X-Stem-Client` it is 401. A client that sends the right token never sees either.

## `POST /api/unlock`, `POST /api/logout`

The browser's way in, for the bundled UI. Both pass the Host/Origin gate and
need `X-Stem-Client` like any cookie write.

- `POST /api/unlock` with `{"token": "<the LAN token>"}` answers `200
  {"ok", "expires_in", "idle_timeout"}` and sets the session cookie
  (`HttpOnly; SameSite=Strict; Path=/`, `Max-Age` = what is left of the 7-day
  lifetime, `Secure` and the `__Host-` name over TLS). Every unlock mints a
  new id and deletes the session the request presented. It also clears the
  other two cookie names. An optional `"scope"` must be `"lan"`; anything else
  is **401**.
  - A wrong token is **401** after a 1 s delay. Past 10 wrong tokens a
    minute, counted over every client, it is **429** with `Retry-After`, and
    no token is compared.
  - **404** when stemd is not serving the LAN.
- `POST /api/logout` with `{}` ends the session the request presents and
  answers `200 {"ok", "ended"}` with `Set-Cookie` clearing `cockpit_lan`,
  `stem_session` and `__Host-stem_session`. It is idempotent: an unknown or
  expired session gets the same 200 with `"ended": 0`.

"TLS" means stemd's own https listener, or a socket peer listed as an exact
IP in `$CC_COCKPIT_STATE/stemd-trusted-proxies` that sends
`X-Forwarded-Proto: https`. From any other peer that header is ignored and
counted as `xfp_ignored` in `/api/health`.

## UNSTABLE routes

The routes marked UNSTABLE in the index exist so the bundled UI can work. They
are not an API: they type into sessions that may run with bypass-permissions,
read pane and transcript contents, change an autonomy grant, or exchange a
credential for a session cookie. Their shapes change without notice. Read
[SECURITY.md](../SECURITY.md#unstable-http-routes) and
[ENFORCEMENT.md](ENFORCEMENT.md) before going near them.

### `GET /api/screen/<x>` for a session on another runner

`<x>` is `<name>@<runner>` (URL-encoded, so `%40`), the key the UI uses for a
remote session, and `<runner>` is a runner listed in `runners` other than this
machine. stemd then proxies that runner's Galaxy Brain
`GET /api/sessions/<name>/screen`, which returns the session's **visible**
screen, rendered by tmux, with every escape except SGR colour stripped on the
runner. Still UNSTABLE, and still read-only: there is no remote input path.

- **Access is the federation grant.** It goes through the same bearer path as
  `/api/federation`: only a runner whose `runners` line carries a `bearer=`
  label is asked. Any other runner answers **403**
  `{code: "withheld", reason, error}` and is never connected to.
- **Limits:** the name must be a Galaxy Brain session name before anything is
  sent; the read stops at 256 KiB plus a 16 KiB envelope; the wait is 5 s;
  a redirect is refused, never followed.
- **200** `{session, runner, remote: true, name, cols, rows, height, captured_at,
  text, truncated, bytes, mode: "read-only", status}`. `height` is the runner's `rows` (the pane's height); on a
  local screen `rows` is the number of lines returned instead, so the eye contract reads `cols` and `height` on
  both. A name that is not a Galaxy Brain session name is **404** with `code: "no-such-session"`. Unlike a local screen
  there is no `html`: `text` is SGR-coloured text, and the bundled UI turns
  it into spans as DOM text nodes, never as HTML. A local screen carries the
  same `text` (SGR kept, every other escape dropped) beside its `html`, and the
  bundled UI draws only `text`: `html` styles its runs with `style=`
  attributes, which the cockpit's Content-Security-Policy refuses.
- **The runner's 404, 409 (`no-pane`), 429 (rate-limited, with `retry_after`
  and a `Retry-After` header) and 503 come back as themselves**, carrying only
  `error`, `code`, `scope`, `retry_after`, `name`, `detail` and `type` from its
  body. Anything else is **502** with `code`: `withheld` (a fetch-time refusal:
  `tls-failed`, `pin-mismatch`, `redirect`, `not-tailnet`), `too-large`,
  `unreachable`, `upstream-error`, or `upstream-refused`.
- **The bearer is this machine's per-node credential for that runner** (#4b,
  [SECURITY.md](../SECURITY.md#federation-who-is-sent-a-bearer)); the shared token only while Galaxy Brain's
  legacy switch is on. With neither, the answer is **403** `{code: "withheld", reason: "no-credential", error}`
  and the runner is never connected to. `upstream-refused` means the runner refused the credential (not yet
  accepted there with `gb peer-token accept`, or revoked).
- **No runner string reaches the UI unfiltered, and the session is checked.** The kept error fields and
  `captured_at` go through the same filter as `text`; a `name` in an error is replaced by the name asked
  for; a 200 whose `name` is not the requested session is **502** `upstream-error`.
- **stemd filters the text again** (SGR colour only, Unicode format controls
  stripped) before the cockpit gets it, whatever the runner sent.
- A `<name>@<runner>` whose runner is not listed is looked up as a local
  session, as before.

### `GET /api/sessions-index`, `GET /api/focus`

Read-only views of the session index stemd's session loop keeps: `/api/sessions-index` is what
`stem-sessions --json --all` prints plus `stem-sessions --records --json`'s `records`, and `/api/focus` is the
index's focus fold (`{session, ts, source}`, or `{session: "", ts: null, source: ""}`). An index that cannot be
read is **503** `{available: false, at, kind, error}`, never an empty answer. They are UNSTABLE, with no promise
about their shape; first-party eye only, see [EYE-CONTRACT.md](EYE-CONTRACT.md). The name is not
`/api/sessions` because Galaxy Brain's daemon serves that path with another shape.

Each row's `pane` is stemd's own last survey, so it can say `stalled` (or another live class) where
`stem-sessions` run at the same moment does not: the CLI has no live footer reading of its own. Read `pane` as
the daemon's view. The focus fold reads local lines only: a focus line mirrored from another machine never sets
this machine's focus. Until the session loop's first pass after a start, both routes answer **503**.

## The read-only eye door

Off by default. `stemd --eye-door` adds a second listener, bound to the constant
`127.0.0.1` (port 7441, `--eye-door-port PORT`: 0 is off, else 1..65535), for a read-only viewer
that reaches this machine through an ssh tunnel limited to that port. It serves no
route of its own: it answers **`GET` only**, on this allowlist, with 7431's
handlers, trimmed as the list after the table says:

| route on the door | as on 7431 |
|---|---|
| `GET /api/health` | [above](#get-apihealth-get-health) |
| `GET /api/fleet` | [above](#get-apifleet) |
| `GET /api/federation` | [above](#get-apifederation) |
| `GET /api/asks`, `GET /api/board` | [above](#get-apiboard-get-apiasks) |
| `GET /api/requests` | [above](#get-apirequests) |
| `GET /api/decided` | [above](#get-apidecidedlimitn) |
| `GET /api/queue` | [above](#get-apiqueue) |
| `GET /api/bus` | [above](#get-apibus) |
| `GET /api/dialog/<x>` | [above](#get-apidialog) |
| `GET /api/screen/<x>` | UNSTABLE, as on 7431 |
| `GET /api/chat/<x>` | the door only, for a signed read request: [EYE-WRITES.md](EYE-WRITES.md#reading-a-chat) |

How the door's answers differ from 7431's:

- **Query:** only a screen's `lines` (clamped to 1..100) and decided's `limit`
  are passed on; every other key is dropped.
- **Bodies:** every `last_msg` and `brief` key is removed at any depth; a
  federation session row also loses `msg` and `recent` (its `cwd` is kept, the
  viewer shows it); a queued message's `text` is `""` with its length in
  `text_redacted`, and its `why` is removed.
- **Queue:** `GET /api/queue` also has `settled`, how the eye's own signed sends ended (never any other sender's):
  `[{id, state, took, verified}]`, at most 200 rows from the last 15 minutes. `id` is the send's `mid`; `state` is
  its last bus line's (`sent`, `send-refused`, `send-unsubmitted`, `send-lost`, `send-cancelled`; a stuck send is still in
  `queue`); `took` is seconds from accepted to Enter for a `sent` one, else to its end; `verified` is `true` only for a
  `sent` one whose text was seen to leave the composer, which says nothing of a turn having run. A send that leaves
  `queue` has its row by then. The rows are in memory only: after a restart, or 15 minutes, an `id` is in neither
  list, and a reader must say it does not know. A read does not say which device asks, so `settled` is there (`[]` when
  empty) only while the operator's key store names exactly one eye device, and holds that device's sends only; with two,
  none, or a store that cannot be read it is left out.
- **Health:** `writes` and `chat` are `true` and `door` is `"eye"` while the signed write
  routes are served (below), else both are `false` and `door` is
  `"eye-read-only"`; every
  top-level key naming a stream or an event feed is left out (today `streams`).
  There is **no stream of any kind** on the door, so a viewer polls.
- **Limits:** a screen or dialog capture that waits 5 s for one of 4 slots is a
  **503**; past 120 remote (`name@runner`) screens a minute is a **429** with
  `Retry-After`; past 16 connections at once a connection gets a bare **503**
  and is closed; a connection silent for 15 s is dropped, and so is one whose
  request line and headers have not all arrived within 20 s.

`<x>` is exactly one path segment that decodes to `[A-Za-z0-9._~@:+-]` (no
encoded `/` or `\`, NUL, `%25`, non-ASCII or dot segment). Everything else is
refused with **404** `{"error":"not found"}`: every other method (`POST`,
`PUT`, `PATCH`, `DELETE`, `HEAD`, `OPTIONS`, any token), every other path (the
write routes, `/events`, `/api/screen/<x>/stream`, `/api/pane/<x>`,
`/api/transcript/<x>`, `/api/secret-inventory`, `/health`, `/` and the static
UI), a `GET` that carries a body, any request with an `Origin` header or a
`Sec-Fetch-Site` of `cross-site` or `same-site`, a `Host` that is not this
machine's, and anything http.server rejects on its own (malformed, over-long).
The door reads no token or cookie and sets none. Each refusal is counted onto an
`eye-door-refused` bus line that wakes the coordinating agent
([schema/events.md](../schema/events.md#the-read-only-eye-door)); see
[SECURITY.md](../SECURITY.md#the-read-only-eye-door).

**The signed writes.** While `$STEM_EYE_PROTECTED_SESSIONS` is set (empty for none)
(read when stemd starts), the door also answers `POST` on exactly four routes,
`POST /api/requests/<id>/respond`, `POST /api/eye/unlock`, `POST /api/eye/read` and `POST /api/send`,
each authenticated by an enrolled device's signature and nothing else
([EYE-WRITES.md](EYE-WRITES.md)). The rules above still come first: a `POST`
from a peer that is not loopback, with a foreign `Host`, from a browser, with a
query string or to any other path is the same **404** and line (`route` for a
path or a query). While the list is unset every `POST` is refused as before
(`method`). No `POST` on the door reaches 7431's handler.

## Not on HTTP

`cancel`, `mail` and `fyi` are unix-socket operations with no HTTP route; use
`stem-send` (see [CLI.md](CLI.md)).
