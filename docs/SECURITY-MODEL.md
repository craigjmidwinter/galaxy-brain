# Security model

Who can reach what, with which credential, from where. This page collects facts that are stated in more detail
in each layer's own reference, and cites the file and line for each one. When this page and a cited file disagree,
the cited file is right and this page is stale.

- gbd, the Galaxy Brain runner daemon: [`galaxy-brain/docs/API.md`](../galaxy-brain/docs/API.md) §1 and §3.
- stemd, the Brainstem daemon: [`brainstem/docs/API.md`](../brainstem/docs/API.md) and
  [`brainstem/SECURITY.md`](../brainstem/SECURITY.md).
- Cloud runners (`gb cloud`): [`galaxy-brain/docs/CLOUD.md`](../galaxy-brain/docs/CLOUD.md).
- What each rule is enforced by, code or charter: [`brainstem/docs/ENFORCEMENT.md`](../brainstem/docs/ENFORCEMENT.md).
- Reporting a vulnerability: [`SECURITY.md`](../SECURITY.md).

## The two daemons at a glance

| | gbd (runner) | stemd (Brainstem) |
|---|---|---|
| What it can do | runs jobs it **pulls**; every HTTP route is `GET` and changes nothing | reads panes and **types into them** as the user |
| Default bind | loopback; a LAN address only inside a `trusted-networks` CIDR; never wildcard or public | `127.0.0.1` until a LAN token exists |
| Loopback caller | anonymous, except `GET /api/health` | treated as the user |
| Off-box credential | a per-node bearer (role `conductor` or `runner`) | the LAN token, a session cookie, or a narrow token |
| TLS | none in phase 1 | its own https listener, or a listed trusted proxy |

## gbd

### Bind

- **gbd binds loopback by default, and a LAN address only when the operator lists its CIDR.** With no address
  given, `transport.resolve_bind` returns `127.0.0.1` (`galaxy-brain/galaxybrain/transport.py:296-305`). An
  address given with `--bind` is allowed by `is_allowed_bind` when it is loopback, or inside a CIDR in the
  operator's `trusted-networks` file (`galaxy-brain/galaxybrain/transport.py:266-293`). That is how a LAN runner
  is set up.
- **Some addresses are refused even if listed.** `0.0.0.0`, `::` and every globally routable address are refused
  before `trusted-networks` is read, so a file that lists `0.0.0.0/0` or a public CIDR still cannot expose gbd
  publicly. No flag overrides this (`galaxy-brain/galaxybrain/transport.py:273-277`, `:287-289`). A missing
  `trusted-networks` means loopback only (`galaxy-brain/galaxybrain/transport.py:226-232`).
- **It refuses to start if its route table has grown a mutating method** (`galaxy-brain/docs/API.md:104-105`).
- **Plain HTTP, no TLS in phase 1.** A bearer is replayable by anyone on the path
  (`galaxy-brain/docs/API.md:87-91`).

### Authentication

- **Every route needs a bearer. A loopback socket peer confers no identity**, because a proxy, a tunnel or
  `ssh -L` delivers remote traffic from `127.0.0.1` (`galaxy-brain/docs/API.md:189-197`).
- **The one exception is `GET /api/health` from loopback**, which answers only `ok`, `version`, `methods` and
  `routes` (`api.ANONYMOUS_HEALTH_KEYS`, `galaxy-brain/galaxybrain/api.py:288`; `galaxy-brain/docs/API.md:195-200`).
- **The peer is the socket peer, never a header.** `X-Forwarded-For` grants nothing, so a proxy in front of a
  runner must present a bearer like any client (`galaxy-brain/docs/API.md:229-233`).
- **Per-node credentials.** The bearer is the caller's own secret for this machine. gbd stores only its `sha256:`
  in `peer-tokens` and accepts it only when the same fingerprint is in `admitted-peers`. Both files are read on
  every request (`galaxy-brain/docs/API.md:216-221`).
- **Roles decide routes.** `conductor` reaches every route. `runner` reaches `/api/health`, `/api/bus` and
  `/api/job-bodies/<digest>`, and gets `403` elsewhere (`galaxy-brain/galaxybrain/api.py:275`, `:1027-1029`).
- **The shared legacy token** is honoured only while `state_home()/legacy-token-ok` exists, only on the eight routes
  that predate per-node credentials, and with a `legacy-auth` event at most once an hour per source
  (`galaxy-brain/galaxybrain/api.py:265`; `galaxy-brain/docs/API.md:224-227`). It is compared with
  `hmac.compare_digest` (`galaxy-brain/galaxybrain/transport.py:823`, `:832`).
- **Every refusal looks the same.** A missing, wrong or header-spoofed credential gets the same `401`, which never
  says which case happened and never echoes what was presented (`galaxy-brain/docs/API.md:266-269`).
- **The loopback opt-in is off by default.** A `state_home()/loopback-trusted` file restores "loopback is the
  conductor". It counts only as a regular file owned by gbd's uid with no group or world write bit, and it is
  read on every request (`galaxy-brain/galaxybrain/transport.py:1074-1107`; `galaxy-brain/docs/API.md:202-210`).

### Rotation and revocation

- **`gb revoke` takes effect on the next request**, because `peer-tokens` and `admitted-peers` are read on every
  request (`galaxy-brain/docs/API.md:216-219`).
- **The legacy token file is read on every request**, so rotating or deleting it takes effect without a restart
  (`galaxy-brain/docs/API.md:236-238`).

## stemd

### Bind and LAN exposure

- **The bind address comes from a credential, and there is no flag for it.** With no `lan-token` file stemd binds
  `127.0.0.1` only. `stemd --grant-lan` mints the token, and the next start binds `0.0.0.0`
  (`brainstem/bin/stemd:192`, `:1563`; `brainstem/SECURITY.md:32-38`).
- **The one bind flag only narrows.** `stemd --loopback-only` binds `127.0.0.1` even when a token exists and leaves
  the token untouched; without a token it changes nothing. The Windows stack supervisor passes it unless `-Bind lan`
  is given, and refuses to adopt a running stemd that listens off loopback (`brainstem/SECURITY.md:40-46`).
- **The token** is 256 bits from `secrets.token_urlsafe`, stored at `$CC_COCKPIT_STATE/lan-token` mode `0600`,
  compared in constant time, and checked before a request body is read (`brainstem/bin/stemd:407`;
  `brainstem/SECURITY.md:48-52`).
- **RFC1918-only deployment is a property of your network, not of this code** (`brainstem/SECURITY.md:54-56`).

### The gates on every request, in order

A `GET` meets the Host gate, then auth. A `POST` meets the Host gate, then the write checks that need no body, then
auth, then the body checks: a write is refused for its headers before it is asked who it is (`do_POST`,
`brainstem/bin/stemd:9172-9247`; measured on a scratch stemd, 2026-12-01: a POST with no token and no `X-Stem-Client`
is `403`, not `401`).

1. **Host.** The `Host` header must be an IP literal, `localhost`, this machine's name, or a listed name, or the
   request gets `421` (`brainstem/bin/stemd:8837-8838`).
2. **Writes, before auth:** a cross-site `Origin` or `Sec-Fetch-Site` is `403`; with no `X-Stem-Client` header and no
   verified bearer the request is `403`, even on loopback (`brainstem/bin/stemd:8843-8854`). Any `Transfer-Encoding`
   is `400`, and a `Content-Type` other than `application/json` is `415` (`brainstem/bin/stemd:9190-9196`). With TLS
   on, plain http to the answer routes from off this machine is `403` (`brainstem/bin/stemd:9212-9216`).
3. **Auth** (`brainstem/bin/stemd:9217-9221`). A loopback caller passes, except on `POST /api/requests/<x>/respond`
   and `/snooze`, which need `requests-respond-token` from every caller. Off loopback a caller needs one of:
   - the **LAN token** as a bearer, which opens every route except those two;
   - a **session cookie**, which opens the same routes as the LAN token;
   - a **narrow token**, which opens exactly one route family at 60 requests a minute: `board-read-token`,
     `requests-read-token`, `decided-read-token`, `secret-inventory-read-token` or `requests-respond-token`
     (`brainstem/bin/stemd:221`, `:232`).
4. **Writes, after auth:** a `Content-Length` that is not a number is `400`, a body over 64 KiB is `413`, both before
   the body is read, and a body that is not a JSON object is `400` (`brainstem/bin/stemd:9232-9247`).

### Per-route auth

The route index with its auth column is [`brainstem/docs/API.md:20-62`](../brainstem/docs/API.md#route-index).
`stemd --selftest` compares that table with the routes the handler actually serves. Two rows matter most:

- **`POST /api/press` and `POST /api/type` are loopback-only**, whatever the credential
  (`brainstem/docs/API.md:57-58`; `brainstem/SECURITY.md:57-58`).
- **The routes that act as the user are UNSTABLE**: typing into a session, reading a pane or transcript, the
  secret inventory, unlock and logout, upload, board answers and autonomy grants. Off loopback, the LAN token or a
  session cookie opens all of them at once, and there is no narrower credential for them
  (`brainstem/SECURITY.md:50-72`).

### The session cookie

From `brainstem/SECURITY.md:171-228` and `brainstem/docs/API.md:374-399`:

- **`POST /api/unlock` trades the LAN token for a cookie that never contains the token.** The cookie holds a random
  256-bit session id. stemd keeps only `sha256(id)`, in memory and in `$CC_COCKPIT_STATE/stemd-sessions.json`
  (mode `0600`, loaded only if it is a regular file owned by the daemon's user with no group or other bits).
- **Unlock is throttled.** A wrong token gets `401` after a one-second delay, and past 10 wrong tokens a minute across
  all clients the answer is `429` with no comparison (`brainstem/bin/stemd:257`). Unlock is `404` when stemd is
  not serving the LAN.
- **Lifetime:** 7 days from unlock and 24 hours idle, at most 32 live sessions, least recently used dropped first
  (`brainstem/bin/stemd:245-246`).
- **Bound to the LAN token.** Rotating the token (`stemd --grant-lan` and a restart) ends every session.
  `--grant-lan` and `--revoke-lan` also delete the session file. `stemd --revoke-sessions` ends all sessions,
  including in a running daemon (`brainstem/bin/stemd:8459`).
- **Attributes:** `HttpOnly; SameSite=Strict; Path=/`, never a `Domain`. Over TLS it is named
  `__Host-stem_session` with `Secure`, and only that name is read on a TLS request. Over plain http it is
  `stem_session`.
- **"TLS"** means stemd's own https listener, or a socket peer listed as an exact IP in
  `$CC_COCKPIT_STATE/stemd-trusted-proxies` that sends `X-Forwarded-Proto: https`. That file is absent by default.
- **The old `cockpit_lan` cookie**, which held the token itself, is never accepted and is cleared on sight. The LAN
  token must be rotated once after that upgrade.
- **What it does not stop:** script running on the UI's own origin.

### Rotation, summarised

| credential | rotate | revoke |
|---|---|---|
| stemd LAN token | `stemd --grant-lan`, then restart; ends every session | `stemd --revoke-lan`; the next start is loopback-only |
| session cookies | follow the LAN token | `POST /api/logout` (one), `stemd --revoke-sessions` (all) |
| narrow tokens | replace the `0600` file under `$CC_COCKPIT_STATE` | delete the file |
| gbd per-node credential | re-issue | `gb revoke`; takes effect on the next request |
| gbd legacy token | replace `state_home()/token`; no restart | delete `state_home()/legacy-token-ok` |

## The operator's trust files, and which way each fails

Each of these is a file the operator edits. **Every file in this tree fails closed**: a missing or malformed file
grants less, never more.

| file | daemon | grants | missing or unsafe means |
|---|---|---|---|
| `peer-tokens` + `admitted-peers` | gbd | a per-node credential, only when its fingerprint is in both | no peers (`galaxy-brain/docs/API.md:216-221`, `:236-238`) |
| `trusted-networks` | gbd | binding inside a listed CIDR | loopback only; a malformed line is skipped (`galaxy-brain/galaxybrain/transport.py:226-232`) |
| `loopback-trusted` | gbd | loopback as the conductor on every route | ignored unless a regular file owned by gbd's uid, with no group or world write bit (`galaxy-brain/docs/API.md:202-210`) |
| `legacy-token-ok` | gbd | the shared legacy token, on the eight old routes | the legacy token is refused (`galaxy-brain/docs/API.md:224-227`) |
| `lan-token` | stemd | the LAN bind, and every route off loopback | loopback bind only (`brainstem/SECURITY.md:32-38`) |
| narrow tokens (`*-read-token`, `requests-respond-token`) | stemd | one route family each | that family is closed off loopback (`brainstem/docs/API.md:87-91`) |
| `stemd-allowed-hosts` | stemd | extra names in the `Host` gate | only IP literals, `localhost` and this machine's name (`brainstem/docs/API.md:70-72`) |
| `stemd-trusted-proxies` | stemd | a proxy's `X-Forwarded-Proto: https` | the header is ignored; a CIDR or hostname line is refused (`brainstem/SECURITY.md:214-222`) |
| `runners` | stemd, runners | a bearer to a listed peer, by its `bearer=` label | no bearer; a file that is not owner-only grants nothing (`brainstem/SECURITY.md:99`, `:122`) |
| `operator.json` | stemd and the CLIs | who the operator is: the only `granted_by` that may grant, and the one resolver `/respond` accepts (`board:<board_login>`) | grants refused (`granted-by-not-operator`) and `/respond` answers `503 operator_not_configured`; display falls back to neutral names (`brainstem/docs/API.md`) |
| `answer-keys.json` | stemd | the ed25519 keys an answer must be signed with, and `keys_url` for the daily comparison | `/respond` answers `503 answering_not_configured`; a bad key entry is dropped; no `keys_url` = no comparison, said once a day in the sweep log (`brainstem/docs/API.md`) |
| `lease-relays` | stemd, stem-task | which lease boxes are trusted, and the host that relays each | no box trusted: every lease line is rejected `unknown-box` (`brainstem/docs/concepts/ledger.md`) |
| `send-hosts` | stemd | which other machines may type into this one (`stem-send --host`), by the `origin` the mirror stamps | no remote typing at all: every request is refused or ignored (`brainstem/docs/REMOTE-SEND.md`) |
| `charter-local.md` | stem-install | text in the Conductor's charter, after the shipped part: whoever can write it can steer that agent | absent: the shipped charter alone; unsafe: the install refuses and writes nothing (`brainstem/docs/INSTALL.md`) |

`operator.json`, `answer-keys.json`, `lease-relays` and `send-hosts`, and `runners` above, are read the same way: a regular file (opened without following a symlink) owned by the
daemon's user, with no group or other write bit, at most 64 KiB (`operator.json`, `answer-keys.json` and `runners` refuse a larger file;
`lease-relays` and `send-hosts` read its first 64 KiB and ignore the rest, as `infra-members` does); `operator.json` and `answer-keys.json` also carry
`"version": 1`. An unsafe file trusts nothing, and the reason is said on stderr. Only `operator.json` and
`answer-keys.json` also report it in `/api/health` (`operator`, `answer_keys`); a bad `runners` file fails
`stem-install --check`, and `lease-relays` and `send-hosts` are reported on stderr only.

**One file fails OPEN: `infra-members`** (stemd's `stem-project`). It is a protection list: the sessions whose
projects need `stem-project snooze --infra` before anyone may snooze them. Missing or unsafe means **nothing is
infrastructure, so `--infra` guards nothing**; a snooze then says so on stderr. Write it before relying on that guard
(`brainstem/examples/our-fleet/README.md`).

## Federation: who is sent a bearer

From `brainstem/SECURITY.md:76-169`:

- **Two paths send a bearer to another machine.** stemd asks each runner's gbd for its sessions, using the token in
  `$CC_COCKPIT_STATE/token` (`brainstem/bin/stemd:851`). A runner pulls the conductor's bus, using the token in
  `conductor.json`.
- **Nothing is sent unless the peer's line in the operator-edited `runners` file grants it**, with one label.
  Listing a machine for job placement grants it nothing.

| label | transport | what it allows |
|---|---|---|
| none | none | no bearer and no connection |
| `bearer=lan-http` | plain HTTP | the bearer in **cleartext**, only to an IP literal in 10/8, 172.16/12, 192.168/16, 127/8, `::1` or fd00::/8 |
| `bearer=tailnet-http` | HTTP inside WireGuard, not TLS | only to an IP literal in 100.64.0.0/10 or fd7a:115c:a1e0::/48, **and** only when the local socket address is in those ranges too |
| `bearer=pin:<sha256>` | https | only to a peer whose leaf certificate matches the pin; the pin replaces CA validation |

- **No redirects, no proxies and no DNS** for the IP-literal labels. A 3xx is refused, proxy variables are never
  read, and the socket connects to the literal (`brainstem/SECURITY.md:112-118`).
- **The `runners` file must be owner-only** with no group or other write bit, or it grants nothing. On Windows the
  ACL is not checked, and preflight says so (`brainstem/SECURITY.md:122-126`).
- **`tailnet-http` is not proof of a tailnet.** 100.64/10 is also ISP carrier-grade NAT. The local-address check
  catches a home router behind CGNAT. It does not catch a machine whose own interface is on 100.64/10 without
  Tailscale. Confirm the address with `tailscale ip` (`brainstem/SECURITY.md:131-147`).
- **Refusals are visible:** `/api/health`'s `federation` field, `stem-install --check`, and a rate-limited
  `fed-bearer-withheld` bus line. None of them shows a token, a URL path or a response body
  (`brainstem/SECURITY.md:148-159`).
- **Not done:** the stemd-to-gbd path still sends that shared token, `$CC_COCKPIT_STATE/token`, with full conductor
  rights. Moving it to
  per-node credentials is a separate item (`brainstem/SECURITY.md:84-91`).

## The answer path and its keys

- **`POST /api/requests/<x>/respond` needs `requests-respond-token`, even on loopback**, plus an
  `Idempotency-Key`, and https off this machine when TLS is on (`brainstem/docs/API.md:264-268`).
- **The keys and the resolver are operator configuration**, not constants: `answer-keys.json` holds the ed25519
  public keys an answer must be signed with (a kid is the first 16 hex of sha256 over the raw key; a mismatched,
  revoked or malformed entry is dropped), and `operator.json`'s `board_login` names the one resolver accepted
  (`board:<board_login>`). With either file missing or unsafe, `/respond` is closed with a 503, checked after the
  Host gate and the token and before the body is read, so an unauthenticated caller learns nothing about the
  configuration (`brainstem/docs/API.md`).
- **A changed key file takes effect without a restart**: the file is re-read when its stat key changes, so a key
  set to `revoked` stops verifying at the next request, when the file is replaced by an atomic rename (write a
  new file, then `mv` it over the old one).
- **The example (`brainstem/examples/our-fleet/answer-keys.json`) carries a placeholder key on purpose.** Copying
  it as is leaves the route closed; nobody's real key ships as a trust root.
- **A daily key check** compares the configured keys with the list at `keys_url` over https, with no token and no
  redirect. A difference is an `answer-keys-mismatch` finding, and a key learned from the URL is never
  trusted (`brainstem/docs/INTERACTION-REQUESTS.md:137-143`).

## Cloud runners (`gb cloud`)

`gb cloud` starts short-lived machines on the operator's own AWS account, with the operator's own credentials and
spending cap. Nothing is hosted and no account but the operator's is involved
([`galaxy-brain/docs/CLOUD.md`](../galaxy-brain/docs/CLOUD.md)).

### Off until a file says otherwise

- **Every subcommand refuses, exit 2, before a provider is built or a credential is read, unless
  `<state>/cloud.json` exists and is safe.** Safe means a regular file, not a symlink, owned by the user running `gb`,
  with no group or other write bit (`galaxy-brain/galaxybrain/cloud/config.py:43-56`). Every field is required, and
  none has a built-in value (`galaxy-brain/galaxybrain/cloud/config.py:74-96`). The real `aws` runner is imported only
  after those checks pass (`galaxy-brain/galaxybrain/cloud/cli.py:32-34`).

### Credentials: from the environment, and nowhere else

- **A credential reaches the `aws` CLI only in its environment, never in its argv.** An argv is visible to every
  process on the machine and lands in logs (`galaxy-brain/galaxybrain/cloud/aws.py:7-12`). Only the names in
  `ENV_PASS` are passed on, so the caller's whole environment is not (`galaxy-brain/galaxybrain/cloud/aws.py:25-28`).
- **Every message is scrubbed.** The value of each credential variable, and anything shaped like an access key, is
  removed from what the adapter raises or returns (`scrub`, `galaxy-brain/galaxybrain/cloud/aws.py:56`). The provider's
  `repr` never shows the environment (`galaxy-brain/galaxybrain/cloud/aws.py:88`).
- **No credential is stored in `cloud.json` or the ledger** (`galaxy-brain/galaxybrain/cloud/config.py:23`).
- **The machine's user-data carries no secret and admits nothing** (`galaxy-brain/galaxybrain/cloud/cloudinit.py:8-10`).
  An image build installs the agent CLI as a pinned package, and nothing logs it in or holds a credential
  (`galaxy-brain/tests/test_cloud_buildinit.py:41`).
- **The sentinel tests.** A recognisable fake secret is planted in every credential variable. It must reach the CLI's
  environment, and must appear in no argv, `repr` or log, including a runner error that quotes it
  (`galaxy-brain/tests/test_cloud_aws.py:2`, `:211-273`). A planted-sentinel run of the whole CLI (list, price, create, reap,
  kill, reset) against a fake `aws` that echoes its environment checks every line it prints, every argv the fake
  received, and the ledger, the one file `gb cloud` writes (`galaxy-brain/tests/test_cloud_cli.py:401-415`).
  `test_the_sentinel_check_can_fail` proves the check is not vacuous (`galaxy-brain/tests/test_cloud_aws.py:273`).

### The ownership tag on every destructive call

- **Every machine carries the operator's `owner_tag` from the call that creates it**, together with its `gb-expires`
  deadline, so it is never untagged (`galaxy-brain/galaxybrain/cloud/budget.py:157`).
- **The adapter reads the tag before every destructive call, and refuses one without it** (`NotOwned`):
  - `destroy` describes the machine first and terminates only a tagged one
    (`galaxy-brain/galaxybrain/cloud/aws.py:146-169`);
  - `stop`, through `_describe_owned` (`galaxy-brain/galaxybrain/cloud/aws.py:321-345`);
  - `create_image` (`galaxy-brain/galaxybrain/cloud/aws.py:226-245`);
  - `deregister_image`, whose snapshots are deleted only after that check
    (`galaxy-brain/galaxybrain/cloud/aws.py:287-305`).
- **The Governor checks too.** It refuses an id that is neither in its ledger nor listed under the tag, before the
  adapter is asked: two checks, so a bug in one is not a terminated stranger
  (`galaxy-brain/galaxybrain/cloud/budget.py:168-176`). The operator's IAM policy should allow destructive calls only
  on resources carrying the tag, so even a bug in `gb` cannot touch the rest of the account
  ([`galaxy-brain/docs/CLOUD.md`](../galaxy-brain/docs/CLOUD.md)).

### The cap, the deadline, reap and kill

- **The Governor is the only way a machine is created.** It refuses, before the provider is called, a create that
  would pass the cap, the TTL ceiling, the instance limit or the allowed types, or that comes after the kill switch.
  It counts what the provider lists under the tag as well as its own ledger, and reserves a month of storage for each
  image (`galaxy-brain/galaxybrain/cloud/budget.py:109-166`).
- **The machine ends itself at an absolute deadline.** The user-data's first command schedules `shutdown -h` for the
  `gb-expires` instant on every boot, re-arming for the time that is left, so a reboot cannot extend it
  (`galaxy-brain/galaxybrain/cloud/cloudinit.py:30-36`). The machine is started with shutdown-means-terminate
  (`galaxy-brain/galaxybrain/cloud/aws.py:123`), so it deletes itself even with `gb` gone.
- **`reap`** destroys every machine past its TTL: the ledger's, and any listed under the tag whose `gb-expires` has
  passed (`galaxy-brain/galaxybrain/cloud/budget.py:178-189`). **`kill`** destroys everything the provider lists
  under the tag, not what the ledger remembers, then refuses new creates until reset
  (`galaxy-brain/galaxybrain/cloud/budget.py:191-205`).
- **The cap is not a billing control.** It counts instance-hours from a hand-refreshed price table; AWS's bill is
  the authority ([`galaxy-brain/docs/CLOUD.md`](../galaxy-brain/docs/CLOUD.md)).

### Images: private, scrubbed, checked

- **An image is made only after the build machine scrubs itself and its own check finds nothing left**, reported on
  its console with that build's nonce. A failure, a timeout or silence makes no image, and the build machine is
  destroyed (`galaxy-brain/galaxybrain/cloud/images.py:83-112`). The scrub list covers SSH host keys and
  `authorized_keys`, machine-id, cloud-init state, login records and logs, shell histories, and the agent CLI's,
  cloud and fleet state directories (`galaxy-brain/galaxybrain/cloud/imagescrub.py:21-32`, `:97-117`).
- **Never public.** Nothing in `galaxybrain/cloud/` changes who may launch an image (no `modify-image-attribute`
  call). `gb` refuses, loudly, to list, launch from or keep an image that is public or shared with another account
  (`galaxy-brain/galaxybrain/cloud/images.py:49-53`; `galaxy-brain/galaxybrain/cloud/aws.py:260-271`).
- **What an image can still hold:** what a stopping machine writes after the check (a shutdown record, the
  journal's last lines, a random seed). Times and service names, not credentials
  ([`galaxy-brain/docs/CLOUD.md`](../galaxy-brain/docs/CLOUD.md)).

### Joining the fleet: built, off by default, held for security review

- **By default a cloud machine joins nothing.** It is up and idle until the operator runs `gb admit` by hand, like any
  runner (`galaxy-brain/galaxybrain/cloud/cloudinit.py:8-10`).
- **`gb cloud create --join` is on main and refused unless the operator turns it on:** `cloud.json` needs a `join`
  object with `enabled: true`, and the command needs `--join`, `--name` and `--yes`
  (`galaxy-brain/galaxybrain/cloud/config.py:151-169`). It checks the machine's gb fingerprint over ssh pinned to the
  host keys from the machine's console, refuses a fingerprint the fleet already knows and a firewall that opens the gb
  port, exchanges per-node credentials by hash only, and reaches the machine through a loopback ssh tunnel; any failure
  destroys the machine. `destroy`, `reap` and `kill` revoke the credentials, the `runners` line and the admission before
  the machine is destroyed (`galaxy-brain/galaxybrain/cloud/join.py:1-13`;
  [`galaxy-brain/docs/CLOUD.md`](../galaxy-brain/docs/CLOUD.md), "First-class nodes").
- **It is held for security review and not yet measured against a real machine** (`docs/ROADMAP.md:33-34`). Until
  both are done, treat it as unproven: the gbd rules above (fingerprint admission, per-node credentials, `gb revoke`)
  are what protect a cloud machine the operator admits by hand.

### stemd's cloud panel holds no credential

- **`GET /api/cloud` reads one file, `$CC_COCKPIT_STATE/cloud-status.json`, written by the operator's own tooling.**
  stemd holds no cloud credential and starts nothing. The module imports no cloud client or subprocess
  (`brainstem/bin/_stem_cloud.py:1-37`).
- **The file is read like a trust file**, without following a symlink, owner-only, at most 64 KiB, and **only a fixed
  set of fields is served**. An error's text is replaced by the fixed phrase `AWS read failed`, because the file's own
  string may carry account details (`brainstem/bin/_stem_cloud.py:1-27`, `:47`;
  [`brainstem/docs/API.md`](../brainstem/docs/API.md#get-apicloud)).

## What is not claimed

- **No sandbox.** A machine running stemd is one where an agent session's output can influence what is typed into
  another session (`brainstem/SECURITY.md:15-22`).
- **The bus is append-only by convention, not by permission.** A rewrite is detected after the fact
  (`brainstem/SECURITY.md:245-246`).
- **A gbd bearer is not identity.** It is a symmetric secret. Nothing authenticates the runner to the caller, so
  another device on the trusted LAN could use a stolen token (`galaxy-brain/docs/API.md:242-248`).
- **The unlock throttle is global, so one LAN peer can lock out the right token.** Past 10 wrong tokens a minute,
  counted over every client, `POST /api/unlock` answers `429` without comparing anything, the correct token
  included (`brainstem/bin/stemd:257`; `brainstem/docs/API.md:280`). A per-client budget is the planned fix.
- **Machine-to-machine fetches send the bearer before they authenticate the server (known issue, 2026-12-08; still
  open).** galaxy-brain's own fetches (a runner's poll of its conductor, the conductor's mirror of each runner, job
  and log fetches) use plain HTTP whatever a peer's `bearer=` label says. The only check made before sending is that
  the address is loopback or in `trusted-networks`. So a device that can read that network, or answer at a peer's
  address, can capture the credential. Two checks limit what else such a device can do:
  - **Fingerprint checking fails closed:** a reply with no fingerprint header, or the wrong one, is refused. It is
    made on the reply, after the bearer has gone, and the header is a claim, not a proof: a server that knows the
    fingerprint can state it.
  - **Exec lines are signed and verified:** the conductor signs `job-queued`, `job-cancel-requested` and
    `session-requested`, and a runner verifies each against the conductor key it pinned, and that it was signed
    recently, before it runs or cancels anything.

  What remains open is that the bearer leaves before the responder is authenticated, until pinned TLS is built and
  switched on. It is designed
  ([DESIGN-link-auth](../galaxy-brain/docs/notes/DESIGN-link-auth-2026-12-22.md)) and not built. brainstem's
  `bearer=lan-http` likewise sends the bearer in cleartext (`brainstem/SECURITY.md:106`); `bearer=pin:<sha256>` is
  the only mode that verifies the server first. Carry links over an SSH tunnel (`gb link`), or a WireGuard or
  Tailscale link you set up; plain LAN HTTP is not recommended. See [SECURITY.md](../SECURITY.md).
- **About a third of Brainstem's rules are charter-only**, prose that nothing enforces
  (`brainstem/SECURITY.md:229-238`; [`ENFORCEMENT.md`](../brainstem/docs/ENFORCEMENT.md)).
