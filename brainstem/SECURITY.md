# Security

## Reporting a vulnerability

Report privately through GitHub's **private vulnerability reporting** on this repository (the **Security** tab, then
**Report a vulnerability**), as the stack's [SECURITY.md](../SECURITY.md) says. There is no email address for reports.
There is no bug bounty and no SLA; this is one person's project. You will get an acknowledgement, and if the issue is
real you will be told when it is fixed.

Please do not open a public issue for anything that would let someone else
reach a running fleet before it is fixed.

## What this software is, in security terms

Brainstem drives a tmux fleet: it **reads terminal panes and types into them**.
Anything it can be persuaded to type, it types as the user running it, into a
session that may be holding credentials. That is the whole risk surface, and it
is why the write path is one gate with three answers rather than a convenience.

There is no sandbox here and none is claimed. A machine running Brainstem is a
machine where an agent session's output can influence what gets typed into
another agent session.

## The trust boundary

**Loopback is ungated, on purpose.** A request from `127.0.0.1` is treated as
the user, because anything on loopback already runs as the user and a token
there would guard nothing. This is decided on the **socket peer** —
`X-Forwarded-For` is never consulted, so a reverse proxy in front of the daemon
is just another LAN client and is gated like one.

**The bind address is derived from a credential, and there is no flag for it.**
With no token file the daemon binds `127.0.0.1` and nothing else. `stemd
--grant-lan` mints a token and the daemon then binds `0.0.0.0`, and every
non-loopback request must carry that token. The two cannot be separated: there
is no host flag, no host environment variable, and no way to widen the bind
that does not also mint the thing guarding it. `stemd --revoke-lan` deletes the
token and the next start is loopback again.

**One bind flag exists, and it can only narrow.** `stemd --loopback-only` binds
`127.0.0.1` even when a token exists, leaves the token file untouched, and says
once on stderr that the LAN is suppressed (`health` reports `lan_suppressed`).
Without a token it changes nothing, so no value of it opens anything: the rule
above, that nothing widens the bind without minting its guard, still holds. The
Windows stack supervisor passes it unless it is started with `-Bind lan`, so a
LAN bind there is asked for by name, as it already is for gbd.

The token is 256 bits from `secrets.token_urlsafe`, stored at
`$CC_COCKPIT_STATE/lan-token` mode `0600` — a file, deliberately not a plist
entry and not an environment variable, so it appears in neither `ps` output nor
a world-readable `~/Library/LaunchAgents`. It is compared constant-time and
checked before a request body is read.

**RFC1918 only** is a property of the network this is deployed on, not of any
code in this repo. It is listed as charter-only in
[`docs/ENFORCEMENT.md`](docs/ENFORCEMENT.md) for exactly that reason.

## The read-only eye door

**Off unless asked for.** `stemd --eye-door` opens a second HTTP listener for a
read-only viewer on another machine, reached through an ssh tunnel whose key may
forward to that one port (`permitopen="127.0.0.1:7441"`) and nothing else. A
tunnel to 7431 would not be read-only: every loopback caller there is the user,
and 7431 has the write routes. Installing a build with the door changes nothing
until the flag is given.

- **Loopback only, always.** It binds the constant `127.0.0.1`, port 7441
  (`--eye-door-port`: 0 is off, else 1..65535; anything else is refused before
  stemd starts). No flag, file, token or environment variable
  names a host for it, and `--grant-lan` does not widen it. If the port cannot
  be bound, stemd runs on without the door, writes one waking `eye-door-down`
  line, and retries every minute.
- **GET only, on an allowlist.** It answers `GET` on exactly these routes, as
  7431 answers them from loopback: `/api/health`, `/api/fleet`,
  `/api/federation`, `/api/asks`, `/api/board`, `/api/requests`,
  `/api/decided`, `/api/queue`, `/api/bus`, `/api/dialog/<x>` and
  `/api/screen/<x>`. `<x>` is one path segment which, decoded, is a session
  name or a `name@runner` key (`[A-Za-z0-9._~@:+-]`): an encoded slash or
  backslash, a NUL, `%25` (double encoding), non-ASCII or a dot segment is
  refused. Nothing else: no write route, **no stream of any kind** (not
  `/events`, not `/api/screen/<x>/stream`), no `/api/pane/`, no
  `/api/transcript/`, no `/api/secret-inventory`, no `/api/unlock`, and no `/`
  or static file. A `GET` that carries a body is refused. Every `do_*` method the
  door answers to is defined on the door itself, and only `GET` reaches the
  shared handler.
- **Trimmed to the live view.** Query keys are dropped except a screen's `lines`
  (clamped to 1..100: the visible screen, never deep scrollback) and decided's
  `limit`. `cwd` is kept because the eye's detail view shows it; `last_msg`,
  `brief` and queued text are removed: every `last_msg` and `brief` key in any
  body, a federation session's `msg` and `recent` too, and a queued message's
  `text` (its length is kept) and gate reason `why`. The door's `/api/health`
  says `writes: false` and `door: "eye-read-only"` (or `writes: true` and
  `door: "eye"` while the signed writes below are served), carries `pid` and `build`,
  and drops every key naming a stream or an event feed (today `streams`), so a
  viewer polls.
- **Bounded.** At most 4 screen or dialog captures at once (a request that waits
  5 s for one is a 503), at most 120 screens of remote (`name@runner`) sessions
  a minute (then 429 with `Retry-After`), 16 connections at once (the next gets
  a bare 503 and is closed unread), and a connection silent for 15 s is dropped.
  A request's line and headers must arrive within 20 s in all, so a client
  trickling a byte at a time is dropped too, with a refusal line (reason
  `deadline`).
- **No credential layer.** It reads no token and no cookie and sets no cookie;
  the tunnel's `permitopen` is the boundary.
- **Signed writes, and only those.** While `$STEM_EYE_PROTECTED_SESSIONS` is set (empty for
  none), the door also serves `POST` on the four signed routes of
  [docs/EYE-WRITES.md](docs/EYE-WRITES.md) (answer, unlock, send, read), each
  authenticated by an enrolled device's signature alone. The loopback,
  `Host` and browser rules come first; any other `POST` is refused as below. While
  the list is unset the door serves no write at all. No `POST` on the door reaches
  the shared handler's own `POST` path.
- **A chat is text only, and signed for.** `GET /api/chat/<session>` serves a session's current conversation
  without tool output, thinking or system text, to a device whose key signed a read request in the
  last 10 minutes. Anyone else gets a 401 that is the same for every session. A paired device can
  therefore read your sessions' current conversations (text only).
- **No browser.** A request with any `Origin` header, or a `Sec-Fetch-Site` of
  `cross-site` or `same-site`, is refused; the native viewer sends neither.
- **Every refusal is on the bus.** Any other method, any other path, a `Host` that is
  not this machine's, a browser's request, and anything http.server rejects on
  its own (a malformed or over-long request, too many headers, an unknown
  method) is **404** `{"error":"not found"}` and puts an `eye-door-refused`
  line on the bus, which wakes the coordinating agent. The `Host` is checked
  before the route, so a foreign `Host` (DNS rebinding) is always reason
  `host`, whatever its path. A refused segment on an allowed shape (`..`,
  `%00`, `%25`, an encoded slash, non-ASCII) is reason `segment`. The one
  exception to waking is INTERIM, until the SC-05 routes are on the pin or
  the eye stops polling unserved routes: a GET refused for `route` on exactly
  `/api/sessions-index` or `/api/focus` (`EYE_DOOR_POLL_SHAPES`; each is its
  own route shape, with no trailing slash, case folding or extra segment) wakes
  once an hour per path, and stemd marks that path's later lines inside the
  hour `repeat: true` unless a line counts more than 120 refusals; only such
  a line, from source `stemd` with no `origin` (never a mirrored copy), is
  quiet. Every other `/api/` miss (the `/api/*` bucket), stemd's own routes,
  write routes included, and the `/`, `/*` and `*` buckets always wake. The
  line carries the method (one of a fixed list, else `other`), the route **shape** (`/api/send`, `/api/pane/<x>`, `/api/*`, `/*`,
  `*`), a reason word and a count: never the raw path, a header, a query
  value or a body.
  Coalescing: the first refusal for a new method, shape and reason always
  writes; repeats are counted for a minute and written by the next line for
  that key or by the flush, oldest held key first either way, at most 12 a minute; past that a
  minute writes ONE `overflow` line saying how many keys and refusals are held,
  so a flood of repeats wakes once a minute.
- `/api/screen/<x>` for a `name@runner` key is the same remote proxy 7431
  serves from loopback (see "Federation" below): the door reads through it,
  rate-limited as above.

`health` on 7431 reports `eye_door`: the door's port, or 0 when it is off or not
bound.

## Unstable HTTP routes

[`docs/API.md`](docs/API.md) lists every route stemd serves. These are listed
there as **UNSTABLE** and documented only here, by what they can do, because
they are the routes that act as the user:

- **Type into a session:** `POST /api/send` (and its alias `/api/enqueue`)
  queues text behind the write gate; `POST /api/press` and `POST /api/type`
  put raw keys into a pane and are **loopback-only** (403 off this machine);
  `POST /api/upload` writes a file a session can be pointed at (25 MB cap).
- **Ask for a cloud machine to be stopped:** `POST /api/cloud/stop` writes one request file,
  `cloud-stop/<instance-id>`, for the operator's own reaper to act on. It never calls a cloud API (stemd holds no
  cloud credential), takes only a box named in `cloud-status.json` and its exact typed phrase, and is behind the
  token, `X-Stem-Client` and the Origin gate like every write. A caller who holds the LAN token can request a stop
  of any box in that file; the reaper's own rules are what bound the damage.
- **Read what a session shows or said:** `GET /api/screen/<session>`,
  `GET /api/pane/<session>`, `GET /api/transcript/<session>`; and
  `GET /api/sessions-index` and `GET /api/focus`, which show every session
  stemd knows, with its records, and which session the operator last pointed
  the mirror at. A session's row and records hold its name, host, project,
  harness, state and pane class, and timestamps: no pane text and no message
  text. Those two write nothing and return no secret value, and no narrow
  token opens them.
- **Credentials and grants:** `POST /api/unlock` trades the LAN token for a
  browser session cookie (below; 404 when not on the LAN, a one-second delay on
  a wrong token, 429 past 10 wrong tokens a minute across all clients);
  `POST /api/logout` ends that session; `GET /api/secret-inventory` serves the inventory of secret names (no
  values) behind its own narrow token; `POST /api/plan/<session>` changes a
  session's autonomy grant; `POST /api/board/answer` records the owner's
  decision on a board pin.

Off loopback every one of them needs the LAN token or a session cookie, each
of which opens all of them at once (except the loopback-only two); there is
no narrower credential for them. A third-party client
should not call them, and their request and response shapes may change without
notice.

## Federation: who is sent a bearer

Two paths send a bearer token to another machine:

- **A.** stemd asks each other runner's gbd for its sessions (`/api/federation`, the session reconcile and a remote
  screen).
- **B.** A runner pulls the conductor's bus (`/api/health`, then `/api/bus`) into its session index.

**Which bearer is presented (#4b).** On both paths it is this machine's **per-node credential** for that peer: the
secret `gb peer-token create --for <peer>` generated into Galaxy Brain's state (`$GB_STATE/peer-creds/`), picked by
the fingerprint on the peer's `runners` line (path A) or in `conductor.json` (path B). It is the same secret gbd
presents when it mirrors, and the peer keeps only its sha256. The file is read with one `O_NOFOLLOW` open, checked
on that descriptor (`O_NOFOLLOW | O_NONBLOCK`; a regular file, this user's, no group or other access, at most
4 KiB); an unsafe one is a refusal, never a fallback. **By default the shared token is never sent.** A peer with no
per-node credential is shown withheld `no-credential`, with the `gb peer-token` steps that fix it, and nothing is
connected; a fresh install is always in that state until credentials are made.

**The rollout bridge (explicit, per runner, dated).** An operator moving an existing fleet may add the label
`legacy-token=1` to one peer's `runners` line. Only then, and only while that peer has no per-node credential, the
shared token is presented to it. The opt-in is listed in `/api/health` (`federation.legacy`), each use writes a
rate-limited `fed-bearer-legacy` bus line, and the label is ignored after **2026-12-31** (`LEGACY_TOKEN_SUNSET`),
after which that peer is withheld like any other without a credential.

**Nothing is sent unless the peer's line in `runners` grants it.** The grant is one label on the line that already
lists the machine (`<fingerprint> <name> <k=v,...>`, gb's operator-edited inventory). Listing a machine for job
placement grants it nothing.

| Label | Transport | What it means |
|---|---|---|
| (none) | none | **No bearer, and no connection at all.** The peer's row says `bearer not granted`. |
| `bearer=lan-http` | plain HTTP | **The bearer is sent in CLEARTEXT.** Use it only on a trusted LAN where you would accept anyone on that network reading the token. The `host=` must be an IP literal in 10/8, 172.16/12, 192.168/16, 127/8, `::1` or fd00::/8. `ipaddress.is_private` is NOT used, because it also admits 198.18/15, 192.0.0/24 and the documentation networks. IPv4-mapped IPv6 is normalised first. 0.0.0.0, `::`, hostnames, link-local, CGNAT (100.64/10) and public addresses are refused. |
| `bearer=tailnet-http` | plain HTTP inside WireGuard | For two nodes of **your own** Tailscale or Headscale tailnet. Traffic between tailnet nodes is WireGuard-encrypted end to end, so the bearer is not cleartext on the wire, but it is **not TLS** either. The `host=` must be an IP literal in 100.64.0.0/10 or fd7a:115c:a1e0::/48 (IPv4-mapped IPv6 is normalised first). Hostnames, including MagicDNS names, are refused, and nothing is resolved. 0.0.0.0, `::` and every other address are refused (`not-tailnet`). After the socket connects and before any byte is sent, the **local** address (`getsockname`) must also be in those ranges, or the connection is closed unused with reason `not-tailnet`. See "Using tailnet-http safely" below. |
| `bearer=pin:<sha256>` | https | The sha256 of the peer's **leaf certificate DER**, as 64 lower-case hex digits. It is what `openssl x509 -noout -fingerprint -sha256 -in cert.pem` prints, lower-cased with the colons removed. The pin replaces CA validation. Nothing is sent until the presented certificate matches it. **Renewing the certificate changes the pin, so edit the label when you renew.** |

These rules apply on every bearer path:

- **No redirects and no proxies.** Requests go through `http.client` on a socket stemd connected itself, never
  through urllib's default opener. A 3xx is refused (`redirect`) and the bearer is not re-sent anywhere.
  `HTTP_PROXY`, `http_proxy` and the other proxy variables are never read.
- **No DNS.** For `lan-http`, `tailnet-http`, and `pin:` with an IP literal, the socket connects to the literal itself, so
  nothing calls `getaddrinfo`. The selftests replace `socket.getaddrinfo` with a function that raises to prove
  it. For `pin:` with a hostname, the name is resolved once, the socket connects to that address, and no request
  byte is written until the pin matches. The pin decides who gets the bearer, not the DNS answer. The address
  that was used appears as `addr` in the `/api/federation` row, so drift shows.
- **First key wins.** gb's label parser keeps the first value, so appending a second `bearer=` changes nothing.
  To change a grant, edit the existing label.
- **The `runners` file must be owner-only.** It has to be a regular file, owned by the user stemd runs as, with no
  group or other write bit, and at most 64 KiB. It is opened once without following a symbolic link (a link is
  refused, even to a safe file) and checked on that open descriptor. Otherwise it grants nothing and
  `stem-install --check` fails. **On Windows the ACL is
  not checked.** Preflight says so as a named `SKIPPED on Windows` instead of passing silently.
- **Path B looks up the conductor's line by its `host=`.** The `runners` file it reads is the one next to
  `conductor.json` (`$GB_STATE`, default `~/.fabric`). With no matching line, B stays local-only and reports
  `not-listed`.

**Using `tailnet-http` safely.** 100.64.0.0/10 is also the range ISPs use for carrier-grade NAT (CGNAT), where
strangers share the address space. That is why `lan-http` refuses it and why `tailnet-http` is a separate label.

- **Both ends must be nodes of a tailnet you control.** Someone else's tailnet, or a shared node, is not a trusted
  network for this token.
- **Limit the gbd port in your tailnet ACL policy** to the machines that federate, so other nodes on the tailnet
  cannot reach it.
- **Never use it for ISP CGNAT addresses.** A 100.64 address is not proof of a tailnet.
- **What the local-address check catches:** a machine behind a home router whose WAN side is on ISP CGNAT. Its
  own local address is then a private LAN address, not a 100.64 one, so the check refuses with `not-tailnet` and
  no token is sent toward a 100.64 neighbour.
- **What it does NOT catch:** a machine whose own network interface is on 100.64/10 without Tailscale, for example
  a phone hotspot, a cloud VPC, or a CGNAT modem in bridge mode. The local address is then in range and the check
  passes.
- **So confirm the address is Tailscale's before you write the label.** Run `tailscale ip` on both machines and
  use exactly the address it prints for `host=`.

**Where a refusal shows up:**

- **`/api/health`** has a `federation` field: `{pinned, downgraded, tailnet, withheld:[{name, reason}]}`.
  `tailnet` peers are their own list (WireGuard (tailnet), not TLS): they are neither pinned nor downgraded. On a
  runner it also has `conductor` (`pinned`, `downgraded`, `tailnet` or `withheld:<reason>`).
- **`stem-install --check`** has a `federation bearer` line. It names each downgrade (`DOWNGRADE plain-http: …`)
  as a warning, not a failure, and lists tailnet peers separately (`tailnet (WireGuard, not TLS): …`).
- **The bus** gets a rate-limited `fed-bearer-withheld` line, session `runner/<name>`. The `reason` is one of
  `not-listed`, `not-granted`, `paused` (the line carries `paused=<why>`, which wins over any `bearer=`),
  `bad-label`, `not-private`, `runners-unsafe`, `tls-failed`, `pin-mismatch`,
  `redirect` or `not-tailnet`. The line repeats at most once every 6 hours per peer, and again when the reason changes. Only the
  daemon writes it, and it does not write one at startup.
- **What is never shown:** a token, a URL path or a response body. A pin appears only as a 16-hex prefix, and only
  as the `got` field of a `pin-mismatch` line.

**Not done yet:**

- **An ssh transport (`bearer=ssh`).** This is a planned follow-up. Until it exists, `lan-http` and
  `tailnet-http` are the only transports for a peer whose gbd does not serve TLS.
- **A rule for gb's join/bootstrap.** It must never write or change a `bearer=` label, because a joining node
  cannot grant itself a bearer. Nothing in brainstem writes `runners`, and a selftest fails if a writer appears.

To move an existing fleet onto these labels, see [docs/MIGRATION-federation-bearer.md](docs/MIGRATION-federation-bearer.md).

## What a browser session can reach

A browser that pastes the LAN token into the unlock page gets a **session
cookie**, not the token. What that cookie is, and is not:

- **It carries a random 256-bit session id, never the LAN token.** The id is
  not derived from the token. stemd keeps only `sha256(id)`, in memory and in
  `$CC_COCKPIT_STATE/stemd-sessions.json` (mode 0600, written atomically), so
  neither memory nor the file yields a usable cookie. stemd refuses to load
  that file unless it is a regular file owned by the daemon's user with no
  group or other permission bits. A refused file means starting with no
  sessions, and stemd says so once on stderr and the bus.
- **It opens everything the LAN token opens, except four routes.** It opens
  every GET route (the GUI, `/events`, `/api/pane/<x>`, `/api/screen/<x>`,
  `/api/transcript/<x>`, `/api/bus` and the rest) and the POSTs `/api/send`,
  `/api/enqueue`, `/api/upload`, `/api/board/answer` and `/api/plan/<x>`. It
  **never** opens `POST /api/requests/<x>/respond` or `/snooze` (only
  `requests-respond-token` does), and **never** `POST /api/press` or
  `/api/type` (loopback only, whatever the credential). A session never
  counts as a verified bearer, so every session write also needs the
  `X-Stem-Client` header, and it passes the Host/Origin gate.
- **Only the LAN token mints one.** A narrow token or the respond token sent
  to `/api/unlock` is a wrong token. The only scope is `lan`. The `scope`
  field is reserved for a later read-only split.
- **Lifetime: 7 days from unlock, and 24 hours idle** (`SESSION_MAX_AGE`,
  `SESSION_IDLE` in `bin/stemd`). The cookie's `Max-Age` is what is left of
  the 7 days. Every unlock mints a new id and deletes the one the browser
  held. At most 32 sessions are live; past that, the least recently used is
  dropped.
- **Bound to the LAN token.** Each session records the token's fingerprint.
  Rotating the token (`stemd --grant-lan` plus a restart) ends every session,
  and `--grant-lan` and `--revoke-lan` delete the session file as well.
- **Ending it:** `POST /api/logout` (the GUI's **lock** button) ends that
  session. `stemd --revoke-sessions` ends all of them: it deletes the file and
  tells the running daemon over its control socket to clear memory. If the
  daemon cannot be reached, it says so and that a restart is needed. A
  daemon that finds its session file deleted also drops every session at its
  next request. An open `/events` stream is closed within 30 s of its session
  ending.
- **Cookie attributes:** always `HttpOnly; SameSite=Strict; Path=/`, never a
  `Domain`. Over TLS it is `__Host-stem_session` with `Secure`, and **only
  that name is accepted on a TLS request**, so a sibling host cannot toss a
  cookie under it. Over plain http it is `stem_session`. "TLS" means stemd's
  own https listener, or a socket peer listed as an exact IP in
  `$CC_COCKPIT_STATE/stemd-trusted-proxies` that sends
  `X-Forwarded-Proto: https`. That file ships empty (absent). A CIDR or
  hostname line in it is refused, and stemd reports how many lines it refused
  in `/api/health`. An `X-Forwarded-Proto` from any other peer is ignored and
  counted (`xfp_ignored` in `/api/health`).
- **The old `cockpit_lan` cookie**, which held the LAN token itself for 30
  days, is never accepted and never upgraded to a session. Any response that
  refuses a request carrying it, and every unlock and logout, clears it. See
  the migration note in [`deploy/README.md`](deploy/README.md): the LAN token
  must be rotated once after this upgrade.
- **What it does not stop:** script running on the GUI's own origin (XSS).
  `HttpOnly` keeps the id from being read out, and the lifetime bounds a stolen
  one.

### The cockpit's Content-Security-Policy

Every response stemd's HTTP handler sends carries one policy (`COCKPIT_CSP` in
`bin/stemd`, added in `Handler.end_headers`, so no page, route or error page
can be sent without it):

```
default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; img-src 'self' https:
```

It is the security review's literal policy (condition C2 of the review of
cockpit asks Part B, required before any signing key may exist in this
origin) plus **one** extension, and the extension is reasoned here so a
reader can check it:

- **`img-src 'self' https:`**: an ask may carry an image and option images,
  and those are `https` URLs on other hosts (`stem-ask` admits `https` only,
  the page fetches them with no referrer). Without this they would not load.
  An image cannot run script, and `script-src` stays `'self'`. The cost is
  that a page fetch can reveal to that image host that the cockpit was open;
  dropping remote images would remove it, and is the alternative if the
  review prefers it.

Nothing else is widened. `script-src` is `'self'` with no `'unsafe-inline'`
and no `'unsafe-eval'`, so there is no inline script, no `eval` and no string
timer. `style-src` falls back to `'self'`: no page carries a `style=` attribute
or a `<style>` block, and the page sets a terminal colour through the CSSOM
(`el.style.color`), which the policy allows. `fetch` and `/events` are
same-origin under `default-src 'self'`. The unlock page, which must be served
without a token, has its script and style as two more constants in the
daemon, served at `/unlock.js` and `/unlock.css` before the guard; they hold
no secret. A local screen is drawn from the `text` field of
`GET /api/screen/<x>` (SGR kept) as DOM nodes; its `html` field, whose runs
carry `style=` attributes, is no longer drawn.

The same condition: `innerHTML`, `outerHTML` and `insertAdjacentHTML` are at
**0** in the cockpit, and ask, pane, transcript and session text reaches the
page by `textContent` only. `tools/console_check.py` enforces all of it: the
exact policy string, the `end_headers` override, that no `text/html` response
is built outside the handler, that no page or script carries what the policy
refuses, an innerHTML ceiling of 0 plus a named list of ask-card, Inbox,
thread and session-view functions where it is refused whatever the ceiling,
and (prepared before any key exists) that `crypto.subtle` is named only in
`web/ui/askkey.js`, that its `signAnswer` signs exactly once, and that
`signAnswer` is called exactly once, from one `confirm*` function reached
from one click handler. Each rule has planted faults in its `--selftest`.

## What is enforced by code and what is not

[`docs/ENFORCEMENT.md`](docs/ENFORCEMENT.md) is the honest map: which rules a
program refuses, which are detected after the fact, and which are prose that an
agent can simply ignore with nothing noticing. It is deliberately unflattering,
because an operator who believes a charter rule is enforced will make a decision
assuming a refusal that never comes.

Read it before deciding this is safe for something. In particular, roughly a
third of the rules in it are charter-only.

## Known accepted risks

- **The conductor runs with permission prompts off, by default.** `cccond_ensure`
  in `install.sh` (and `prefix` + `g`, which calls it) starts Claude Code with
  `--dangerously-skip-permissions`; the `yolo` alias and the `ccpy` shell
  function do the same.
  The conductor can run commands, edit files and use the network on this machine
  without asking first. That is what lets it work unattended, and it means
  anything that can put text in front of it can act as you. Run it only under
  your own user, on a machine you'd let it change, and never point it at
  untrusted repos, pages or messages. Until the federation fix in
  [../SECURITY.md](../SECURITY.md) ships, a forged job or line that reaches a
  session with prompts off does more harm than one that reaches a prompted
  session. Sessions started with `ccp` keep Claude Code's normal prompts.
- **On a standalone install the eye device store is read through a vendored copy.** The eye's
  device-labelled answer keys and signed writes are accepted only while Galaxy Brain's device store says
  the device holds eye-act; every other answer refuses, "unknown" included (no store file, a corrupt
  store, a device not in it), so a missing store never lets a revoked key pass. stemd reads that store
  through `galaxybrain.eyedevices` where the package imports, and otherwise through `bin/_stem_vendor_eyedevices.py`, a copy kept byte-identical to it but for
  `state_home()` (see [docs/EYE-WRITES.md](docs/EYE-WRITES.md)); with neither, every labelled key is
  refused. Read-only: Brainstem never writes the store, and its selftest checks that no Brainstem code
  calls the copy's write functions. Two limits: the copy reads the store from the directory the
  environment names (`GB_STATE`, else `FABRIC_STATE`, else `~/.fabric`), so stemd must run with the same
  setting as the Galaxy Brain that writes it: pointed elsewhere it reads an empty store, where every
  device reads "unknown" and every device-labelled key is refused; and on Windows the copy's owner-only
  check needs a Galaxy Brain helper it cannot import there, so on a standalone Windows install a
  store that exists cannot be read and every device-labelled key is refused.
- **A paired eye device sends with no prompt by default.** Once this machine is paired, any program running as you on it can send text to your sessions with no prompt. Treat such a send as an ordinary message, never as your approval of grants, keys, access, spending or deploys. To be asked every time, set this device to presence on the stemd host.
  The command is `stem-keys policy LABEL presence`. Such a send is marked `via: "device"` on its `eye-act` line; operators and
  agents must not take it for approval. An answer it signs is input only (`grant: no`), and
  `stem-ask --verify` never passes on it. See [docs/EYE-WRITES.md](docs/EYE-WRITES.md).
- **A stamp is a claim about the past and nothing retracts it.** A pane that
  once ran Codex keeps saying so for the rest of its life. Documented at
  `_stem.py`'s `pane_harness()`, with the measurement.
- **The event bus is append-only by convention, not by permission.** A rewrite
  is detected and announced (`bus-rewritten`) after the fact, not prevented.
  `chflags uappnd` would prevent it and is not applied by default; the tradeoff
  is that a deliberate purge then needs an explicit `nouappnd` first.
- **`install.sh` edits files it did not author** — your rc file, `~/.tmux.conf`,
  `~/.claude/settings.json` — and installs launchd agents. It backs up every
  file it edits and refuses rather than half-installing, but read it before
  running it. Nothing in the README's first-success path requires it.
- **Whoever can write `charter-local.md` can steer the Conductor.** `stem-install` adds that file from the state home to the
  charter. It refuses a link, a file or directory another user can write, and an `@` import, but any program running as you can write one that passes. See
  [docs/INSTALL.md](docs/INSTALL.md#your-own-rules-the-local-charter).

## Supported versions

The tip of `main`. There are no release branches and no backports.
