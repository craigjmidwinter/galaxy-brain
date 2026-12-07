# `cockpit.example.com`

The cockpit GUI on a hostname, by the same pattern as `jobs.example.com`.
The operator asked for that pattern by name; this is it with the ports changed and one
block added for SSE.

## The request chain, end to end

```
browser
  │  https://cockpit.example.com/
  ▼
Cloudflare DNS — *.example.com already resolves to 192.0.2.30.
  │              Nothing was added for this hostname. That address is RFC1918,
  │              so the Let's Encrypt cert is issued over DNS-01: HTTP-01
  ▼              cannot reach a private address. Per-host, not wildcard.
Traefik on 192.0.2.30 (Coolify's own proxy) — terminates TLS, routes the
  │              hostname to the app's container port 8080.
  ▼
nginx:1.30.4-alpine, this directory's image. Holds no cockpit state and cannot:
  │              the fleet is a dict in the daemon's memory. Upstream: both
  ▼              MAC_WIRED and MAC_WIFI are 192.0.2.20:7431 — fabric.
stemd on FABRIC, port 7431. Binds 0.0.0.0 only because a LAN token exists,
                 and requires that token from every peer that is not 127.0.0.1.
                 The proxy is not 127.0.0.1, so it is gated like anything else.
```

**Moved to fabric on 2026-10-06.** Until then the upstream was the Mac's wired
and Wi-Fi addresses, because stemd ran on a laptop that moved between
interfaces and slept on battery; that is what the variable names still say. The
cockpit 502'd from the day stemd moved to fabric until the two values were
changed. fabric has one address and does not sleep, so the backup upstream is
the same server — kept, so the template needs no edit to go back.

**One flat network, not three.** `192.0.2.x`, `198.51.100.x` and
`203.0.113.x` read like separate subnets and are not: every interface carries a
`/16`, `route -n get` returns `en0` with no gateway hop, and ARP resolves
directly. There is no routing problem here and never was — the failover exists
because a laptop moves between interfaces, not because packets need help.

## Turning it on

On fabric, once (done 2026-10-06):

```sh
CC_COCKPIT_STATE=~/.fabric stemd --grant-lan >/dev/null   # mints lan-token, 0600; do not print it into a log
tmux respawn-pane -k -t <stemd's pane>                   # stemd runs in the `stemd` tmux session
CC_COCKPIT_STATE=~/.fabric stemd --status                # must say: serving 0.0.0.0:7431
```

The browser's unlock page asks for the token once per browser and trades it
for a session cookie (7 days absolute, 24 h idle). The token itself is never
stored in the browser. See [SECURITY.md](../SECURITY.md#what-a-browser-session-can-reach). Read it on the serving machine with `stemd --lan-token`. Off again
is `stemd --revoke-lan` plus the same respawn. There is no bind flag in either
direction — the address follows from the file.

The Coolify application as it actually stands (read from Coolify's database,
2026-10-06 — app `cockpit`):

| Field | Value |
|---|---|
| Repository | the operator's own repository, branch `main` |
| Build pack | Dockerfile |
| Dockerfile location | `/conductor/deploy/Dockerfile` |
| Base directory | `/` |
| Ports Exposes | `8080` |
| Port Mappings | `8082:8080` — **not 8081**, which is job-search's |
| Domains | `https://cockpit.example.com` |
| Env: `MAC_WIRED` | **required, no default**: where stemd listens, `host:port` (here `192.0.2.20:7431`, fabric) |
| Env: `MAC_WIFI` | **required, no default**: the same, `host:port` (here `192.0.2.20:7431`, fabric) |

`MAC_WIRED` and `MAC_WIFI` have no default, so an image deployed without them cannot proxy to some
other fleet's address by accident. `deploy/10-require-upstream.sh` runs before the template is
rendered and the container refuses to start, naming the variable, when one is unset, empty or not
`host:port`. A deploy that used to rely on the old built-in value must now set both.

> **THE BUILD SOURCE IS `cc-cockpit`, NOT THIS REPO — which is why the old
> `conductor/` paths were never broken in production.** That repo stopped at
> its split commit (c71ed03, 2026-08-18) and still has `conductor/deploy/`, so
> Coolify builds from it fine. The copy here had its `COPY` lines corrected on
> 2026-10-06 to `brainstem/deploy/…` (repo-relative from the monorepo root) and
> is **not yet what Coolify builds**: repointing the app at the monorepo is a
> separate step, and it has not been run because no machine that can reach
> Coolify has docker to check the build first. Until it is, an nginx change
> made here does not reach production. The upstream addresses do not need a
> build at all — they are env vars, changed in Coolify and applied by a restart.

The two env vars are substituted into the config at *container start* by the
nginx image's own entrypoint, so a DHCP move is an env var edit and a restart —
never a rebuild. Keep them IPs: `proxy_pass` resolves an upstream's names once
at config load, so a name that does not answer at that instant fails the whole
config rather than one request, and mDNS does not resolve in the container.

fabric's address (192.0.2.20) needs to stay put — a DHCP reservation or a
static address. That is the one piece of this that lives outside the repo.

## What the token protects, and what it does not

Every non-loopback request needs it, as `Authorization: Bearer <token>` or via
the unlock page a browser gets on its first visit. The unlock page trades it
for an `HttpOnly; SameSite=Strict` session cookie holding a random id, never
the token, because `EventSource` cannot send headers and `/events` would
otherwise be unreachable from the page. The **lock** button in the GUI ends
the session; `stemd --revoke-sessions` ends all of them.

Stated plainly, because the honest version is short: **a bearer token over
cleartext HTTP on the LAN is the whole of what stands between this network and a
POST that types into a session running with bypass-permissions.** TLS ends at
Traefik; the hop from there to fabric is unencrypted. That is the accepted cost
of the pattern, and the reason there is no WAN forward and no tunnel.

It is not in this image, not in the launchd plist, and not in any environment
variable — `~/.cockpit/lan-token` at `0600`, read once at start. That is a
deliberate improvement on `act_server`, whose `ACT_TOKEN` is inline in a
world-readable LaunchAgents plist.

## Reading a failure correctly

- **The offline page.** The upstream refused or timed out (2s each, so ~4s).
  fabric does not sleep, so this now means stemd is down (`stemd --status` on
  fabric) or its bind went back to loopback (no `lan-token`). The page itself
  still blames a sleeping Mac — it is the copy baked into the cc-cockpit image.
- **The offline page when stemd is up.** Same page, different cause — the
  Coolify box cannot reach fabric. Tell them apart from
  the Coolify host: `curl -m 5 -o /dev/null -w '%{http_code}\n'
  http://192.0.2.20:7431/`. A code means the network is fine; a timeout
  means it is not. **`401` is the healthy answer there** — the daemon is up and
  the guard is working. A `200` from the LAN would mean the guard is off.
- **A 401 in the browser.** Expected on a first visit; the unlock page says so.
  `401` is deliberately *not* in the `error_page` list, or "paste your token"
  would render as "the Mac is asleep".
- **Events arriving in batches instead of live.** The `/events` location lost
  `proxy_buffering off`. It looks exactly like a daemon that stopped surveying,
  which is the one failure this project exists to make impossible — check the
  proxy before the daemon.

## Migration: the session cookie (OSS blocker 5)

Before this change the unlock page set `cockpit_lan`, a 30-day cookie whose
value **was the LAN token**. It now sets a session cookie holding a random id.
Operator steps, once per machine that serves the LAN:

1. **Install the new pin and restart stemd.** Every browser shows the unlock
   page once. The old `cockpit_lan` cookie is refused and cleared from the
   browser on that visit; it is never turned into a session.
2. **Behind this proxy, list the proxy's address in
   `$CC_COCKPIT_STATE/stemd-trusted-proxies`**: one exact IP per line, the
   address stemd sees as the socket peer for requests from this nginx
   (measure it, for example from stemd's request table). CIDRs and hostnames
   are refused. Without the entry the cookie over cockpit.example.com is set
   without `Secure` and without the `__Host-` prefix. That still works, but it
   is weaker. With it, `/api/health` should show `xfp_ignored` staying flat.
3. **Rotate the LAN token. This is REQUIRED, not optional** (security
   review Q4). The old cookie held the raw token for up to 30 days, in browsers on
   devices nobody has inventoried. First list which clients hold the
   lan-token as a bearer (names and hashes only). Then run `stemd --grant-lan`
   plus a restart, and give those clients the new value by file or stdin,
   never argv. Rotation also ends every session (they are bound to the
   token's fingerprint).

The nginx template sets `X-Forwarded-Proto` from Traefik's value only when
the request came from Traefik (`TRAEFIK_FROM`, below). A client hitting :8082
directly gets `$scheme`, so it cannot claim https.
