# stemd over TLS

stemd's HTTP routes are reached over the LAN by the overview and by the laptop runners. Without
TLS, the read tokens cross the LAN in clear, and so would the board-answer token. The
reviewed recommendation (2026-10-23) is TLS on stemd itself, not a tunnel, because a tunnel would be new
cross-machine access. It keeps "secrets born where used".

## Steps

1. **On the machine that runs stemd**, run `stemd --tls-csr stem.<domain>`.
   - It writes `<state>/tls/stemd.key`, mode 0600 in a 0700 directory, made by openssl under
     umask 077. The key never leaves that machine and is never printed.
   - It also writes `<state>/tls/stemd.csr` and prints the CSR's path and sha256.
   - It refuses to replace an existing key unless given `--rotate-tls`.
2. **The infrastructure owner** gets the CSR signed by DNS-01 (`certbot certonly --csr ...`) for `stem.<domain>`,
   with that name resolving to that machine's LAN address. Only the CSR and the signed chain cross
   machines, and both are public.
3. **The signed chain** goes to `<state>/tls/stemd.crt`.
4. **On its next start, stemd serves the same routes over https on port 7432**, beside the
   plain port 7431.
   - 7431 stays for the readers that use it today, until they move.
   - The key must be a 0600 regular file owned by stemd's user, or TLS is not served and stemd
     says why on stderr.
5. **The overview** sets `REQUESTS_URL` and `REQUESTS_RESPOND_URL` to
   `https://stem.<domain>:7432`. Then rotate the read tokens that crossed in clear, with fresh
   values born where they are used.

## What changes once a certificate is served

- **Answers over https only.** `POST /api/requests/<id>/respond` over plain http from off this
  machine is a 403 ("answers are accepted over https only"). From loopback it still reaches the
  normal auth, where R1 requires the respond token.
- **Renewal, without a restart.** Let's Encrypt renews about every 60 days. Write the renewed chain over
  `<state>/tls/stemd.crt`. Within 60 s stemd loads it into the live TLS context, so new handshakes
  present it and open connections keep theirs. If the renewed chain does not load, the old one
  keeps serving, stderr says so, and the load is retried when the file changes again.
- **Expiry warning.** When fewer than 14 days remain, stemd puts a `tls-expiring` event on the bus
  (at most once a day, checked hourly), so an expiry never surprises anyone.
- **A new key** (`--rotate-tls`) needs a new CSR, a new chain and a restart.
