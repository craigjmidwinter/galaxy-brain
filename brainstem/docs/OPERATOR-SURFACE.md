# The operator surface

An **operator surface** is any client that closes one loop with brainstem: **an agent needs the operator, and the
operator answers.** This page is that loop, the model behind it, and the routes and tokens a surface reads. It is a
map, not a reference: each route's full shape is in [API.md](API.md), and the answer route's errors are in
[INTERACTION-REQUESTS.md](INTERACTION-REQUESTS.md). Where this page and those disagree, they win.

**brainstem pushes to no surface.** A surface pulls from stemd's documented routes and answers through one signed
route. Nothing in the loop needs a surface to be configured: an operator can answer from a terminal with
`stem-answer-sign`.

Some of the model below is accepted but **not built yet**. Each such line says so and names its story (M-01, M-02,
M-03, D-03, D-07, SC-11), from the operator-surface plan tracked in the repository's katra; nothing on this page
describes unbuilt behaviour as if it shipped. `tools/route_drift.py` checks this page: every route it names must be
one stemd serves.

## The loop

| | what the operator gets | how a surface does it | today |
|---|---|---|---|
| **L1** | Each session's state, including **stopped on a permission dialog** ("needs you") | `GET /api/fleet` (this machine), `GET /api/federation` (every runner), `GET /events` for changes | built |
| **L2** | The open asks addressed to the operator, every kind (below) | `GET /api/requests`, or `GET /api/asks` | built |
| **L3** | The answer goes back as a signed bus line, and wakes the session that asked | `POST /api/requests/<x>/respond`; snooze with `POST /api/requests/<x>/snooze` | the answer is built; the wake is built but **off by default** (below) |
| **L4** | A session stopped on a permission dialog | Shown as "needs you" on the session (L1), and answered by typing into that session's terminal. `GET /api/dialog/<x>` reads the dialog's question and options | built. **A dialog is not an ask and has no answer route** |
| **L5** | brainstem's own board: pins, notes a session owns, read and never answered | `GET /api/board` | built; the board also still holds decisions (below) |

A surface that does L1 to L5 is complete. Anything richer (images, reports, status pages) is that surface's own
business, built against these routes.

## The model

### Sessions

A **session** is one agent in one terminal session, the unit everything else is labelled with. Its state is a class
read from its screen (`pane` in `/api/fleet`): `working`, `prompt-idle`, `dialog`, `dead`, `stalled`, `never-started`
or `unknown` ([CONCEPTS.md](CONCEPTS.md) and [concepts/liveness.md](concepts/liveness.md)). `dialog` is "needs you".
A session whose project is snoozed carries `snoozed` (set with `stem-project`).

**Status is session state.** A surface shows a session's state from L1 and nothing else. `GET /api/plans` also
serves `live`, `in_progress` and `status_updated`, which `stem-status set` writes; those three are planned to stop
being written (D-07, not built) and are not part of this interface.

### Asks

An **ask** is the one thing the operator answers. It is minted once, with `stem-ask`, and referred to by its id
forever. Its state is a fold over the bus ([CONCEPTS.md](CONCEPTS.md)), so it cannot be edited, only resolved.

**Five kinds**, the `kind` of each item in `/api/requests`:

| kind | the operator's answer | minted today with |
|---|---|---|
| `choose` | one of 2 to 6 options | `stem-ask <session> --for NAME "Q" --option A --option B`; or `stem-board decide` (a board decision, below) |
| `answer` | free text | `stem-ask <session> --for NAME "Q" --free-text`, or a plain `stem-ask` |
| `approve` | `approve` or `deny` | `stem-request raise approve` |
| `live-control` | `grant` or `deny` | `stem-request raise live-control` |
| `enter-secret` | a delivery receipt, never the value | `stem-request raise enter-secret`; closed only from the sink host, never over the answer route |

- **One mint command.** Accepted, not built (M-02): `stem-request raise` becomes an alias of `stem-ask --kind`.
  Today there are two mint commands, as the table shows. The words "card" and "request" name the same thing; this
  page says "ask", and "requests" is only a route name.
- **An image is a URL.** `image` and `option_images` are https URLs the asker supplies. brainstem hosts no image and
  checks none with an outside service. A surface that shows one fetches it at its own risk, or shows the link.
- **Two labels.** `project` is a grouping. The session that asked is `by` when it differs from `project` (an ask
  minted with `--project`); otherwise `project` is that session's name. The model names these two labels `session`
  and `project`; the wire keeps `by` and `project`.
- **Two endings.** An ask is closed either by the operator's signed answer, or by anyone else's `stem-ask --resolve`.
  Today a signed answer's `ask-resolved` line carries `outcome: "answered"` and its `attest`; an unsigned close
  carries neither. `/api/decided` items carry `resolver` and `attest` where the closing line had them, so a surface
  tells the two apart by `attest`, and a session acts only when `stem-ask --verify <id>` exits 0. **An unsigned close
  must never be shown as an answer.** Accepted, not built (M-02): every close carries `outcome: answered` or
  `withdrawn`, and `/api/decided` items carry it. Note the order rule today: an unsigned close written first closes
  the ask, and the operator's later signed answer is refused with `409 answered`.
- **The answer wakes the asker.** Built, but off: stemd queues one message to a session that registered with
  `stem-wait <id>`, only while `$CC_COCKPIT_STATE/ask-wake.json` says `{"enabled": true}`. Accepted, not built
  (M-03): on by default, with `stem-ask` registering the wait for its own session. That change types into the
  asker's pane, so it ships only after a security review.

### The board

The board holds **pins**: alerts and todos that a session owns, each with an owner and a maximum age, which the
operator reads and never answers (`stem-board pin`, `stem-board dismiss`). `/api/board` serves the open board.

Today the board also holds **decisions** (`stem-board decide`). They appear in `/api/requests` as `choose` items
with `store: "board"`. They can be answered on the signed route, but also with `POST /api/board/answer`, which is
unsigned, and `stem-ask --verify` does not cover them. Accepted, not built (M-01): a board decision becomes a
`choose` ask, `POST /api/board/answer` is deprecated and then removed, and the board keeps pins only. Also under M-01,
the setting `decisions: board | ask` chooses where a decision is minted; a fresh install defaults to `ask`. Until then a
surface should answer decisions on the signed route.

## Routes a surface reads

Every route below is stable in [API.md](API.md) unless marked. Shapes may gain keys: ignore keys you do not know.

| route | what it gives | opened off loopback by |
|---|---|---|
| `GET /api/health` | `operator` and `answer_keys`: whether answering is configured. Grey out answer actions unless both are ok | LAN token |
| `GET /api/fleet` | this machine's sessions and their state (L1) | LAN token |
| `GET /api/federation` | every runner's sessions, merged with the bus (L1) | LAN token |
| `GET /events` | the bus as Server-Sent Events, resumable with `Last-Event-ID` | LAN token |
| `GET /api/dialog/<x>` | the question and options of a dialog on a session's screen (L4) | LAN token |
| `GET /api/requests` | the open asks, every kind, with `version` and the fields an answer signs (L2) | `requests-read-token` |
| `GET /api/asks` | the same asks in the fold's own shape | `board-read-token` |
| `GET /api/board` | the open board (L5) | `board-read-token` |
| `GET /api/decided` | what was answered or closed, newest first, with `resolver` and `attest` | `decided-read-token` |
| `POST /api/requests/<x>/respond` | answers an ask with a signed body (L3) | `requests-respond-token`, **on loopback too** |
| `POST /api/requests/<x>/snooze` | snoozes an ask until a time, at most 14 days ahead; the feed then carries `snoozed_until` | `requests-respond-token`, **on loopback too** |
| `POST /api/board/answer` | **UNSTABLE**: answers a board decision, unsigned (see The board) | LAN token |

Writes outside the loop exist, `POST /api/send` (a queued message to a session) among them. They are UNSTABLE in
API.md, and a surface does not need them to be complete.

## Tokens

Each token is a file under `$CC_COCKPIT_STATE`, mode 0600, sent as `Authorization: Bearer <value>`. A **narrow**
token's file may hold `sha256:<hex>` of the value, so the value is born where the client runs and only its hash
reaches stemd's host; for a client on stemd's own host, `stemd --mint-narrow-token NAME` writes one and prints its
path, never the value. A narrow token is read on every request, so minting, rotating or deleting it takes effect on
the next one.

| token | opens | notes |
|---|---|---|
| `lan-token` | every route off loopback, **except** `/respond` and `/snooze` | also traded for a browser session cookie by `POST /api/unlock`; it can type into sessions, so a surface that only reads should hold the narrow tokens instead |
| `board-read-token` | `GET /api/board`, `GET /api/asks` | narrow: one family, 60 requests a minute |
| `requests-read-token` | `GET /api/requests` | narrow |
| `decided-read-token` | `GET /api/decided` | narrow |
| `requests-respond-token` | `POST /api/requests/<x>/respond`, `POST /api/requests/<x>/snooze` | narrow, and required **from every caller, loopback included** |

A loopback caller needs no token for anything else. `secret-inventory-read-token` also exists; it is not part of
this interface.

**The trust root is the operator's configuration, not the caller.** `/respond` accepts only a body signed with an
ed25519 key listed in `answer-keys.json`, for the identity in `operator.json`
([API.md, Config files](API.md#config-files-operatorjson-and-answer-keysjson)). The respond token gets a request to
the route; only the signature makes it an answer. A key held in a file proves the account that holds it, not a
person. The signature's domain prefix is v1 today (API.md, answering from your own client, step 4); a neutral v2
prefix is planned (D-03), not built.

**Every answer is the same answer.** An answer given in any client is the same signed answer on the same route.
Accepted, not built (D-12, CK-01a): each key in `answer-keys.json` carries `assurance: click` or `typed`, and an
entry with none is read as `click`. `class` is read as an alias for one release, and an entry with both is
refused. `stem-grant` reports SIGNED only for a `typed` key's free-text answer that carries the grant's words. A
`click` key's answer, and a `typed` key's choice answer, count as clicks and never satisfy a typed-words gate.
Accepted, not built (EC-14): an answer key signs only after a presence prompt drawn by the operating system, on
every use, and a device that cannot prompt does not answer. Today `stem-grant` does not consult a key's class.

## Example clients

- **The cockpit** ([COCKPIT.md](COCKPIT.md)), stemd's own page: L1, L2 and L5, and it answers board decisions. It
  cannot answer an ask; each open ask's card shows the `stem-answer-sign` command that does. Answering an ask in
  the cockpit itself, signed with a key the operator's device holds, is planned (CK-01), not built.
- **The operator console** ([CONSOLE.md](CONSOLE.md)): L1 and L2, read-only.
- **The example programs** ([examples/client](../examples/client/README.md)): a reader, a live feed, and
  `answer_ask.py`, which answers an ask over the signed route.
- **`stem-answer-sign`**: L3 from a terminal, with no surface at all.
- **eye** (the Mind's Eye workspace): L1 and L4 today. Its picker reads each session's state, `dialog` included,
  from `stem-sessions --json`, and a session's own pane is moved into the workspace, so a dialog is answered by typing
  there. Listing asks, and answering them with a key held on the operator's device, is planned (SC-11), not built.
- **A hosted surface outside this repository**: one deployment of this interface. It reads these routes with the
  narrow tokens and answers with its own enrolled key.
