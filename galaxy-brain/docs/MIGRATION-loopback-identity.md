# Migration: a loopback caller is no longer the conductor (2026-11-27)

Before this release `gbd` treated every connection from `127.0.0.1`, `::1` or
`::ffff:127.0.0.1` as the conductor on every route, with no bearer. Anything that forwards to
loopback, such as an `ssh -L`, a local proxy or a tunnel, therefore gave a remote caller the bus,
every job's spec and log, and live session output. Now a bare loopback caller is **anonymous**.
API.md §3 and CONTRACT §10.1 are the normative text. This page covers what to check before you
install, and what to change.

## What changes

| caller over loopback | before | after |
|---|---|---|
| no `Authorization` header, `/api/health` | 200, full payload, `X-Fabric-Fingerprint` header | 200, **only** `ok`, `version`, `methods`, `routes`, and no fingerprint header |
| no `Authorization` header, any other route | 200 (conductor) | **401** `WWW-Authenticate: Bearer`, the same body an unauthenticated LAN peer gets |
| a per-node bearer | ignored (loopback won) | **judged by the bearer**: role `runner` means health, bus and job bodies only, everything else 403; the address-report check applies |
| the shared token | ignored (loopback won) | judged as **legacy**: accepted only while `legacy-token-ok` exists and only on the nine legacy routes (`api.LEGACY_PATHS`), counted toward the sunset, with a `legacy-auth` line at most once an hour |

Authenticated `/api/health` is unchanged, and it gains `loopback_trusted` (a boolean).

## The opt-in, and when it must not be used

`<state home>/loopback-trusted` restores the old rule: loopback is the conductor on every route,
whether or not a bearer is presented. It is **off by default** and read on every request.
It is honoured only when `lstat` shows a **regular file** (not a symlink, live or dangling), owned
by the uid gbd runs as, with neither the group nor the world write bit set:

```sh
install -m 600 /dev/null ~/.fabric/loopback-trusted     # turn on
rm ~/.fabric/loopback-trusted                           # turn off; it bites on the next request
```

If the file is there but fails any of those tests, gbd ignores it and leaves a
`loopback-trust-ignored` event (once an hour per reason). When gbd sees the opt-in come on,
including at startup, it prints a stderr warning and writes one `loopback-trusted` event. That
event is not quiet information. `gb preflight` reports it as a NOTE on a loopback-bound node and as
a **FAIL** when the installed unit binds a LAN address (`--bind lan` or a LAN IP).

**Never set it on a node that is forwarded, proxied or tunnelled.** On such a node, remote
traffic arrives as loopback and becomes the conductor with no credential. That is exactly the
hole this release closes. The opt-in is meant only for a single-user machine where nothing but
you can open a socket to loopback.

## What breaks, and how to fix each case

**An SSH tunnel to `127.0.0.1:8787`** (`ssh -L 8787:127.0.0.1:8787 node`, or an `-R` rendezvous)
that did not send a bearer now gets 401. Fix: give the caller a per-node credential on the far
end **before** you install. On the caller run `gb peer-token create --for <node>`. On the node run
the `gb peer-token accept <caller> sha256:… --role <runner|conductor>` line that it prints. The
caller's fingerprint must already be in the node's `admitted-peers`. `transport.outbound_token`
then presents the credential through the tunnel, and the node judges it like any LAN bearer.
Check: `gb peer-token list` on the node shows the caller, and a fetch through the tunnel answers
200 rather than 401.

**A bare local script** (`curl http://127.0.0.1:8787/api/jobs`, a cron probe, a dashboard) gets
401 everywhere except health, and health now carries only the four keys. Fix, in order of
preference:
1. If it only needs liveness, keep it on `/api/health` and read `ok` (or `routes`) alone.
2. If it needs data, make it send `Authorization: Bearer …` with a credential this node accepts:
   - a per-node secret, where the script runs as an admitted node with its own state home;
   - or the shared `token`, while the legacy switch is on. That stops working at the legacy
     sunset, so plan the per-node credential.
3. Use the opt-in only on a single-user, non-forwarded machine.

Check: `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8787/api/jobs` with no header
returns 401, and the script's own request returns 200.

**A browser `EventSource` on `/events` or `/api/sessions/<name>/stream`** cannot set an
`Authorization` header, so a page that opened the stream from loopback with no credential now
gets 401. Fix: serve the page from a small local proxy that adds the bearer server-side (never
put the secret in page JavaScript). Alternatively, on a single-user machine only, use the opt-in.
Check: the proxy's stream answers 200 and a direct bare `EventSource` answers 401.

Already-open streams: `/events` and the session streams are authorized when they open. Deleting
the opt-in or running `gb revoke` does not cut a stream that is already open. Restart gbd to cut
them.

## Local callers on this fleet: tick each one before installing

These are read from the code and docs in this tree, from the standalone brainstem repo, and from
the infrastructure owner's fleet scripts, by name only. "Shared token" means the legacy path. It keeps working over
loopback after this change while `legacy-token-ok` exists, but no longer because the caller is on
loopback.

| caller | where it runs | how it reaches gbd | after this change | before install |
|---|---|---|---|---|
| `gbd --selftest` | any node | bare `GET /api/health` on 127.0.0.1 | still 200 (anonymous health keeps `routes` and `methods`, which the selftest checks) | nothing |
| a service manager's or local liveness probe | any node | bare `GET /api/health` | still 200, four keys | check that it reads nothing beyond `ok`, `version`, `methods`, `routes` |
| the runner loop (`runner.Runner.fetch`, `transport.fetch_since`, `fetch_job_body`) | every runner, including one co-located with its conductor | always presents `outbound_token(conductor record)`: the per-node secret in `peer-creds/<fp>`, else the shared token while legacy is on | judged by that bearer (a `runner` credential reads health, bus and job bodies) | each runner holds a credential for its conductor (`gb peer-token list` on the conductor) |
| `gb` CLI HTTP reads (`transport.fetch_health` for placement) | operator shell | `outbound_token(peer)`, as above | judged by the bearer | same as the runner loop |
| `gb sessions`, `fab sessions` | operator shell, and over ssh from minds-eye | **no HTTP**: reads this machine's session records | unaffected | nothing |
| minds-eye (`eye`) | fabric, laptop, host-b | `stem-sessions --json` locally, else `fab sessions --json` locally or over ssh. **No HTTP to gbd** (`mindseye/cli.py`) | unaffected | nothing |
| brainstem `stem-sessions` (`_stem_sessions.conductor_record`) | runners (fabric is the conductor, so returns None there) | the conductor record's **private LAN** host, sends `outbound_token`: the per-node credential for the conductor, else the record's token or the shared `token` only while gb's legacy switch is on | unaffected by this change; it is a LAN bearer | none for this change |
| brainstem `stemd` federation (`fed_runners`, `fed_fetch`) | fabric | each **other** runner's private LAN host from `runners`, skips this machine, sends `outbound_token`: the per-node credential for that runner, the shared `token` only for a `runners` line carrying the `legacy-token=1` opt-in | unaffected by this change (LAN bearer, never loopback) | confirm no `runners` line names a loopback `host=` |
| the infrastructure owner's fleet-bridge (its `bridge/fleet-bridge` script) | fabric, cron | host-b's and host-e's LAN addresses, shared `token` | unaffected (LAN bearer) | nothing |
| the infrastructure owner's `cc-shorts-run.sh`, `fleet-vault-sync` | fabric | the runner at its LAN address, with the token | unaffected | nothing |
| the federation mirror (`federation.mirror_all`) | the conductor | peers' LAN addresses with `outbound_token` (per-node, else shared while legacy is on) | unaffected | nothing |

**Nothing found talks to gbd over bare loopback without a credential for anything beyond
health.** If you find one, it is a **must-fix before install**: give it a credential as described
above, or, on a single-user non-forwarded node only, set the opt-in first.

What this table could not see: processes on the laptop, host-b and host-e were not
inspected live. Before installing on each of those nodes, run this there:

```sh
ss -tnp state established '( dport = :8787 or sport = :8787 )'      # linux
lsof -nP -iTCP:8787 -sTCP:ESTABLISHED                               # macOS
```

Each client listed from `127.0.0.1` must be one of the rows above, or it must have a credential.
Also check that no `ssh -L`/`-R` targets `127.0.0.1:8787` on that node. The security review
(2026-11-27, §e and §f) measured fabric: no bare loopback caller and no live tunnel.

## Known limits of the opt-in (accepted by the security review)

- **A bearer sent over loopback is ignored while `loopback-trusted` is on.** With the opt-in set, the old rule comes
  back exactly: a loopback caller is the conductor, decided before any bearer is read. A co-located runner that
  presents its own per-node credential is then treated as the conductor too. The opt-in is explicit and off by
  default, so this is accepted; leave it off unless you need it.
- **On Windows the owner and write tests come from the file's ACL**, not its mode (`transport.loopback_trust_status`,
  `winacl.owner_only_problem`): Windows reports every writable file as mode 0o666 and has no uid, so a mode test would
  refuse every opt-in. The file must still be a regular file and not a symlink. An earlier version of this page said
  Windows could not use the opt-in at all; that was true before the ACL check.
