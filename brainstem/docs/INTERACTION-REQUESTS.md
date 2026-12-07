# Interaction requests — one typed request, and where a secret may travel

Status: **Phase 2 design, brainstem side.** Implemented: the kind set, `stem-request`
(`raise` / `list`), the host-only `respond`, and the `request-responded` event.
**Not built, held for the operator:** any endpoint, any rendering on me.example.com, and
every transport described under "The secret path".

The full list of stemd's HTTP routes, these included, is [API.md](API.md).

## The kind set

An agent needs the operator's hands in one of five ways. They are now one set, folded
over the stores that already exist — **no fourth inbox**.

| kind | store | The operator's response |
|---|---|---|
| `answer` | an ask (`ask-opened`) | free text |
| `choose` | a board decision (`decide` pin, 2–6 options) | index of one option |
| `approve` | an ask with `kind: approve` | `approve` \| `deny` |
| `live-control` | an ask with `kind: live-control`, `spec: {target, action}` | `grant` \| `deny` |
| `enter-secret` | an ask with `kind: enter-secret`, `spec: {name, sink}` | a delivery **receipt** — never the value |

`kind` and `spec` are extra keys inside the existing `ask` payload. `fold_asks`
ignores them, so `stem-ask --list` and every older reader show these as plain
asks. `stem-request list` is the typed view over asks and board decisions.

**Responses write back** through the owning store (resolve the ask / answer the
decision) and put one `request-responded` line on the bus, session = the
requesting project, so the agent's side can read it. `choose` also emits the
existing `board-answer`. Non-secret response content (text, decision, choice)
rides the bus; that is acceptable only because none of it is a secret.

**Trust, stated plainly.** `respond` is meant to be called by the host that
carries the operator's click (the overview), and is meant to be hidden from `--help` the way
`stem-board` has no `answer` verb (`help=argparse.SUPPRESS`). argparse still lists a
subcommand's name in the choices, and on Python 3.12 prints `==SUPPRESS==` as its
description, so it is not even hidden. Either way that is a convention, not an enforcement:
anything that can append to the bus or board can write these lines. Real
enforcement is the identity work the bus does not yet have (`actor`).

## The secret path — separate from the cloud read/control path

Two paths, with different threat models, that must not share a transport.

**Path A — read / control (cloud OK).** Showing requests, the Daily Report, and
non-secret responses (`answer`, `choose`, `approve`, `live-control`). May travel
the Cloudflare tunnel to me.example.com. The worst leak is a question or a
decision, and TLS terminates at the edge, which is accepted for this class.

**Path B — enter-secret (never the tunnel).** A secret's plaintext must never
transit infrastructure the operator does not control, be written to the bus, a log,
`board.jsonl`, an artifact, a report, or an agent's context. Therefore:

1. The cloud page shows only the *request* (`question`, and that a secret is
   wanted). It has **no input field** for the value. It deep-links the operator to a
   Path B origin.
2. **Option 1 — LAN-direct (recommended first):** a small write-only form served
   from a host on the operator's LAN, reachable only on the LAN/VPN,
   with its own TLS. The value is POSTed straight to that host, which writes it
   to the `sink` (a file with 0600, a vault entry) and returns only a receipt.
3. **Option 2 — e2e through the cloud:** the page encrypts in the browser to a
   public key whose private half lives only on the sink host; the tunnel carries
   ciphertext it cannot read. Heavier (key distribution, rotation, browser
   crypto); worth it only if LAN reach is unacceptable.
4. Either way the sink host calls `respond ID --delivered`. The receipt carries
   `name`, `sink`, `delivered: true` — never the value — and the ask resolves.
5. Write-only: nothing can read a delivered secret back through this system.
   The Lemon-Squeezy secure form is the existing instance of Path B and should be
   re-expressed as `enter-secret` rather than kept as a second mechanism.

What the code enforces today: `raise enter-secret` requires a `name` and a
`sink` and has no parameter that could carry a value; `respond` refuses text or
a decision for it and accepts only `--delivered`; `stem-report` lists such a
request by its question alone. What it cannot enforce: that a *person* does not
type a secret into an `answer` request, or that a future endpoint honours the
split. Those are the review checkpoints.

## Open for the operator

- Which Path B option, and which host serves it.
- Whether the Lemon-Squeezy form (outside this repo) is migrated onto `enter-secret`.
- Who is allowed to call `respond` once there is an identity to check.

## Answering from the board (2026-10-23, review items A1-A9 and R1)

`POST /api/requests/<id>/respond` is the board's answer route:
- **Token.** It is opened ONLY by `requests-respond-token`, ON LOOPBACK TOO (R1). Every other stemd
  route trusts a loopback caller, but this one answers the operator's asks, so an agent on stemd's own
  host must not reach it tokenless. The LAN token and a browser session cookie do not open it. The value is born in the
  overview's env, and stemd's host holds only `sha256:<hex>`.
- **Body.** It carries `resolver` (`board:<label>`, from the overview's config) or `login`
  (stamped as `board:<login>`); the label or login must match `^[a-z0-9._-]{1,40}$`. Anything
  else is a `400` with `code: "bad_resolver"`. Only this token-gated route can stamp
  `board:` (R1). The overview itself takes only a human login plus CSRF (A1). It also carries `version`, from
  `GET /api/requests` (A3: a short hash of id, kind, text, spec and options).
- **Config first (the infrastructure owner's C4).** After the token and before anything else, the route answers
  `503` with `code: "operator_not_configured"` when `$CC_COCKPIT_STATE/operator.json` is absent,
  unsafe or malformed, and `503` with `code: "answering_not_configured"` when
  `$CC_COCKPIT_STATE/answer-keys.json` holds no valid active key. `/api/health` reports both as
  `operator` and `answer_keys`. See [API.md, Config files](API.md#config-files-operatorjson-and-answer-keysjson).
- **Answers:**

  | Case | Status |
  |---|---|
  | A stale `version` | `409`, `code: "version_changed"`: tell the operator the ask changed, re-read it |
  | An exact replay (same version, login and answer) | `200 {"replay": true}`; a double submit is idempotent |
  | A different answer to a request answered on this route | `409`, `code: "different_answer"` |
  | A request resolved some other way (terminal, agent) | `409`, `code: "answered"` |
  | A free-text answer that looks like it carries a secret | `422`, never echoed and never recorded |
  | No `attest`, a signature that does not verify against the pin, a resolver other than `board:<board_login>` from `operator.json`, an `answered_at` more than 301 s before the ask opened, or more than 301 s ahead of stemd's clock | `422`, `code: "bad_attest"` (N5), with a fixed reason and nothing from the body |
  | An `ask_sha256` that is not the open ask's | `409`, `code: "version_changed"` |
- **Record.** The `ask-resolved` it writes carries `ask.resolver = "board:<login>"`, and the
  `request-responded` record carries `resolver` and `version` (A4). So the board, and a session
  woken by `stem-wait`, can tell the official answer path from anything else that wrote the bus.
  The bus itself has no authenticated sender; P3 closes that.
- **Signed answers (N5, 2026-11-26; operator config since 2026-11-28).** Overview signs every
  answer it accepts (`docs/wire/ANSWER-SIGNING.md` in the Overview repo, a8cc253), and this route
  takes no other kind. stemd rebuilds the signed object itself, from the open request's
  `public_item()` and its own `ask_sha256`, with `for` = operator.json's `name` and
  `resolver` = `board:<board_login>`, and checks it against the keys in the operator's
  `answer-keys.json` (re-read when it changes; an entry whose kid is not sha256(key)[:16] is
  dropped). Nothing about the trust root is in source any more. The `keys_url` document is for
  comparing, never for trust. An
  accepted answer's `attest`, `answered_at`, `seq`, `ask_sha256` and `class` are written
  verbatim on `ask-resolved` (with `outcome`, and `choice` + `option_key`, `verb`, or
  `answer_text`) and on `request-responded`. The text is stored byte for byte as signed (F4).
  `ask.text` stays the display summary, because the ask fold shows it as the record's text.
  `/api/decided` items carry `resolver` and `attest` from the first closing line (F7).
- **`stem-ask --verify ID`** is what a lane runs before it acts on a board answer. It exits 0
  only for the first `ask-resolved` whose signature verifies against the pin as it stands
  now, from `board:<board_login>` (operator.json; without a safe file nothing verifies), answered no earlier than 301 s before the ask opened, and less than 7 days ago
  (`VALID_S`, counted from `answered_at`). Earlier lines that do not verify, and every later
  line, are ignored and counted. That holds for this check only: an unsigned close written
  first still closes the ask, and the route then answers the operator `409 answered`. Only
  Overview's cross-check surfaces that. Until D8a, a superseded `seq` written first also
  verifies, so a non-routine GO must not rest on `--verify` alone. It covers asks (`stem-ask` ids), not board-store decisions.
  It is evidence of the answer, not a claim on it: the claim (`ask-consumed` and its journal,
  spec v1 C7) and the applied-signature check with Overview (D8a) are not built yet.
- **The daily key check (F6).** Once a day `stem-sweep` fetches `answer-keys.json`'s
  `keys_url` (https, no redirect, no token, 64 KiB at most, 15 s) and compares it with the
  keys in that file. With no `keys_url` nothing is compared, and the sweep logs one
  `answer-keys-unchecked: no keys_url` line a day (a log line, not a bus finding). Any difference is an `answer-keys-mismatch` finding, and a
  failed fetch is `answer-keys-unchecked` (retried the next day, not sooner, so it alerts once a day at most). Both wake the Conductor, for the infrastructure owner, and carry kids
  and fixed phrases only. A match is one `ANSWER-KEYS` log line. A key learned from the URL
  is never trusted. It runs only on the live fleet bus, never from a scratch state home.
- **Kill switch.** Answering from the board has none in stemd: it is off while
  `requests-respond-token` is absent, and the overview's `BOARD_ANSWERS_ENABLED` hides the
  controls (A7).

## Snoozing from the board (2026-11-12, CONTRACT-ask-snooze.md, accepted in review)

**The route.** `POST /api/requests/<id>/snooze` is the board's snooze route. It uses the same `requests-respond-token`, the same Idempotency-Key rule (the request id) and the same https rule as `/respond`.
- **Body:** `{"until": <epoch s>}`, with now < until <= now + 14 days. `until: 0` wakes the ask now.
- **Replies:**
  - `200 {ok, id, snoozed_until}`, or `replay: true` for the same until, with no second line;
  - `404` for an unknown ask;
  - `409 answered` for an ask already resolved;
  - `422` for anything out of range;
  - `503` when the bus cannot be written.

**What stemd writes.** It appends `ask-snoozed {id, until, by: <operator.json name>, via: overview}` with template text only.

**What a snooze changes:**
- The feed carries `snoozed_until` while the ask sleeps. It is not part of `version`, so a snooze never makes an open answer 409.
- `stem-ask --list` still lists the ask, marked "snoozed until …" in the reader's local time.
- The sweep's ask-stale and ask-aging skip the ask while it sleeps, and aging counts from the wake.
- An answer or resolve while it sleeps works as usual and clears the snooze.

**The Conductor's nudge.** It treats a snooze as quiet only if this stemd process wrote that exact line (id and until). A line with the same shape from anywhere else wakes it.
