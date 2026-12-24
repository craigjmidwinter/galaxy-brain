# Design: link authentication (pinned TLS and join), 2026-12-22

**Status: designed, NOT built.** For the security reviewer's review (action IN-A1). Pinned TLS and join are not built
until that ruling. Sources: the inter-node epic's design decisions 1 to 7, its switch table, and the review's
changes to the join. Where this page and the code disagree, the code is what runs.

## The flaw

gb sends its bearer over plain HTTP after only a CIDR check, before it knows who answers. The peer fingerprint
check fails closed, but it reads the response, so the bearer has already left.

## The pin, and where it is checked

Each node has one self-signed certificate, made by the `openssl` program. The pin is the lowercase hex sha256
of the DER leaf certificate. The client:

1. looks up the pin for the peer; with no pin, an `https` request fails before connecting;
2. connects, and completes the TLS handshake (1.2 or later) with certificate validation off;
3. compares the sha256 of the certificate it was shown with the pin, in constant time;
4. **on a mismatch or no certificate, closes; no request byte, and so no bearer, has been written;**
5. on a match, writes the request on that same socket. Redirects are not followed.

The response fingerprint check stays, now inside an authenticated channel. A peer with a pin is always dialled
over TLS at the pinned host and port, which must pass the same trusted-network guard as any host. All
bearer-carrying fabric calls go through `transport._open_no_redirect`, the one place this is enforced.

## Files and modes

`<S>` is `GB_STATE`. A node with no `openssl` refuses the TLS features and changes nothing else.

| file | holds | mode |
|---|---|---|
| `<S>/tls/` | the directory | 0700 |
| `<S>/tls/key.pem` | private key | 0600 (Windows: restricted ACL) |
| `<S>/tls/cert.pem` | certificate (public) | not specified |
| `<S>/tls/pins` | `<peer> <host> <port> <sha256>` lines | 0600 and owned, else read as empty and logged |
| `<S>/tls/port` | listener port, default 8789 | not specified |
| `<S>/tls/serve`, `<S>/tls/require` | switches | regular file, owned |
| `<S>/invites/` | invite records, on the conductor | 0700 |
| `<S>/invites/<id>.json` | hash of the secret, `proof_key`, name, labels, expiry | 0600 |
| `<S>/invites/<id>.used` | the single-use claim, created with `O_CREAT\|O_EXCL` | not specified |

## Listener and `require` rollout order

The TLS listener is a second port beside the plain one, so a fleet moves one link at a time. A TLS start
failure is logged and leaves the plain surface running.

1. The security reviewer reviews this note, then the built sha.
2. On each node, create its certificate; then create `tls/serve` and restart gbd.
3. Carry each node's pin to its peers (`gb link pin`). Each link moves to TLS as its pin is written.
4. Last, only when every peer is pinned and scenario S1 is green with tunnels down, create `tls/require`. The
   node then sends no bearer over plain HTTP except to loopback (a tunnel end), and answers a bearer arriving
   on its plain listener from a non-loopback address with 401 and an `auth-refused` event, reason `plain-link`.

## What an attacker at a peer's address gets

"At a peer's address" means holding the address a node dials: a reused lease, spoofing, or a taken-over host.

| | gets |
|---|---|
| Today | The bearer, in the first request (the per-node credential, or the shared token while the legacy switch is on), and with it that credential's access at any node that accepts it, until revoked. It then fails the fingerprint check, too late. It can also read the plain traffic. |
| Pinned link, without the pinned node's private key | A TCP connection and a TLS handshake. No request byte, no bearer. It can still deny service. |
| Link with no pin, `require` off | The same as today. |
| Link with no pin, `require` on | No connection is opened to a non-loopback address. |

An attacker holding the peer's private key passes the pin. Exec lines remain conductor-signed and verified by
runners before any probe, today and after.

## The join exchange

Off unless `<S>/join-enabled` exists. The operator carries the invite code by hand. It holds a one-time
32-byte secret, the conductor's address, name, fingerprint and TLS pin and port, the runner's name, and the
expiry. The invite also carries `dial_host` and `dial_port`, the address the conductor will dial the runner
at; the `runners` line takes these, never the request's source address. Lifetime is 5 minutes to 2 hours (30
minutes by default), one use, runner role only; labels are limited to `os`, `arch`, `lane-class`, `docker`
and `gpu`.

Both sides derive `proof_key = HMAC-SHA256(secret, "gb-join-proof-key")`.

**The stored `proof_key` is sufficient to forge a join for that invite, so "the secret is never stored"
protects nothing by itself; the protection is the 0600 store, the single-use claim and the short lifetime.**

1. The joiner sends `GET /api/join`, over the pinned channel, or over plain HTTP only to loopback with
   `--http`. `X-GB-Join` is base64url JSON (invite id, name, fingerprint, public key, hash of the credential
   the conductor must present, port). **First HMAC:**
   `X-GB-Join-Proof = HMAC-SHA256(proof_key, raw X-GB-Join header bytes)`.
2. The conductor checks, in order: shape; private source address; invite known, unexpired, unused; the proof;
   name equals the invite's; fingerprint matches an ed25519 public key. Only then does it claim the invite, and
   only after the claim does it admit. A loopback request whose invite has no dial address is refused.
3. The conductor answers with its name, fingerprint and the hash of its credential for the runner. **Second
   HMAC:** `X-GB-Join-Proof = HMAC-SHA256(proof_key, response body bytes)`. The joiner also checks the
   fingerprint header against the invite, and rolls back its pin and credential on any failure.

Only credential hashes cross the wire. **Replay:** the claim is an exclusive file create, so a second use of
the same request gets 401 and `join-refused reason=used`.

Every refusal returns the same 401 as any unauthenticated request. Five bad proofs from one source address
within 60 s lock that address out of join for 60 s. `join-refused` is rate limited exactly as `auth-refused`
is. `join-accepted` is not quiet: it wakes the Conductor, which audits every join. `peer-admitted` is written
as for any admission.

## Deliberately not solved

- No mTLS. The client still authenticates with its per-node bearer, inside the pinned channel.
- No forward secrecy beyond TLS's own.
- A stolen invite within its lifetime admits a runner (if used before the intended one).

## Switches, and the test that proves each is inert when absent

Each is absent by default. The tests are planned with their stories; a row is proven only once its test
exists and passes.

| switch | test |
|---|---|
| `<GB_STATE>/tls/serve` | `galaxy-brain/tests/test_runner.py` (IN-03): no second listener; the two new health keys are `0` and `""` |
| `<GB_STATE>/tls/require` | `galaxy-brain/tests/test_transport.py`, `test_federation_auth.py` (IN-04): existing tests pass unchanged; IN-03's server-side class in `test_api.py` |
| `<GB_STATE>/join-enabled` | `galaxy-brain/tests/test_joininvite.py` (IN-08): exit 2, nothing written; `test_join_intake.py` (IN-09): `/api/join` byte-identical to an unauthenticated `/api/bus` |
| `<CC_COCKPIT_STATE>/door-callers.json` | `stem-door --selftest` (IN-11): door off without config |
| `<CC_COCKPIT_STATE>/tell-relay-on` | `stem-relay --selftest` (IN-19, not built): off by default |

## Questions for the reviewer

1. `dial_host` and `dial_port` are required in the invite, but the planned code and stored-record field lists
   do not include them. Are they in the stored record (which the conductor writes `runners` from), the code,
   or both?
2. Through a tunnel every join arrives from loopback, so the per-source lockout puts all tunnelled joiners in
   one bucket. Is that acceptable?
3. A pins file with the wrong mode or owner reads as empty, and a bad line is skipped. With `require` off, that
   link silently falls back to plain HTTP and sends the bearer. Should it fail instead?
4. The joiner never sends a plain non-loopback join, but the conductor's join branch runs before
   authentication. With `require` on, should it also refuse `/api/join` on a plain non-loopback connection?
5. No certificate rotation or key-compromise procedure is designed, and with validation off the 825-day expiry
   is not enforced. Is re-pinning by hand enough?
6. Modes are not specified for `cert.pem`, `tls/port` and `invites/<id>.used`. Should they be 0600?
7. The agent-to-agent design also has a per-node sender switch, `<CC_COCKPIT_STATE>/tell-on`, that the switch
   table does not list. Should it be in the table?
