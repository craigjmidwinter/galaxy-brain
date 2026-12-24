# Migration: the federation bearer label (OSS blocker #4)

After this change, a peer in `runners` that has no `bearer=` label **gets no bearer and no connection**. The build
ships dark: every peer's `/api/federation` row says `bearer not granted`, and runners stop pulling the conductor's
bus, until the operator writes the labels. The rules and the reasons behind them are in
[SECURITY.md, "Federation"](../SECURITY.md#federation-who-is-sent-a-bearer).

## Order of operations

1. **Write the labels on every machine first, while each one still runs the old code.** gb and the old brainstem
   ignore unknown label keys, so the labels do nothing there.
2. **Then install the new code.**
3. On each machine, check that `stem-install --check` prints
   `federation bearer  ok  DOWNGRADE plain-http: …`, and that `/api/health` lists the expected names under
   `federation.downgraded`.

To change a grant, **edit the existing label** by appending `,bearer=…` to that line's label list. Never add a
second line or a second `bearer=` key, because the first key wins. Keep the file owner-only (`chmod 600`).

## Which labels to write

If no gbd in your fleet serves TLS, every peer starts on `lan-http`. That is **cleartext, for a trusted LAN only**.
Each `host=` must be a private IP literal (see SECURITY.md for the exact ranges).

| Machine whose `runners` you edit | Peer line | Add to its label list | What it re-enables |
|---|---|---|---|
| the conductor host | each runner's line | `,bearer=lan-http` | A: the conductor's `/api/federation` and the reconcile |
| the conductor host | its own line | nothing | skipped by name |
| each runner | the conductor's line | `,bearer=lan-http` | B: the runner's pull of the conductor `/api/bus` |
| each runner | another runner's line | `,bearer=lan-http`, only if that runner's own federation page is used | A on that runner |
| hosts reached another way (for example an ssh poller) | none | none | They are not in `runners` and are sent no bearer. |

On Windows the file's ACL is checked by SID, as for every trust file: no write right for anyone but you, SYSTEM
and Administrators (an unknown SID included); other accounts may read it.

**B depends on one condition:** each runner's `runners` file (the one next to its `conductor.json`) must contain a
line for the conductor whose `host=` equals the `host` in `conductor.json`. If that line is missing, B stays
local-only and logs `fed-bearer-withheld` with reason `not-listed`. The fix is to add the line.

## Pausing a peer

To stop this node connecting to a peer without deleting its line, add `,paused=<why>` (for example
`,paused=until-fix`) to its labels. A paused line is withheld with reason `paused` and never connected to, even
if it also carries `bearer=`; an empty `paused=` is no pause. Its 6-hourly `fed-bearer-withheld` line is quiet
for the Conductor (`runner-paused`).

A pause is outbound only: it does not stop the peer calling this node with a credential it already holds. To cut
a peer off, also revoke its credential. To resume, remove the `paused=` label.

## Peers on your own tailnet

If two machines are nodes of a Tailscale or Headscale tailnet **that you control**, the peer line can carry
`,bearer=tailnet-http` instead. The traffic is plain HTTP inside the tailnet's WireGuard tunnel: encrypted on the
wire, but not TLS. Health and preflight list these peers on their own (`tailnet`), not as downgrades.

- **Both ends must be on your tailnet.** The `host=` must be the peer's tailnet IP literal, in 100.64.0.0/10 or
  fd7a:115c:a1e0::/48. A MagicDNS name is refused.
- **Confirm the address first.** Run `tailscale ip` on the peer and copy exactly what it prints. A 100.64 address
  alone is not proof of a tailnet.
- **Limit the gbd port in your tailnet ACL policy** to the machines that federate.
- **Never use it for ISP CGNAT addresses.** 100.64.0.0/10 is also carrier-grade NAT space, shared with strangers.
- **What the local-address check catches:** before sending anything, the connection's own local address must also
  be a tailnet address, or it is refused with `not-tailnet`. That stops a machine behind a home router with a
  CGNAT WAN, because its local address is a private LAN address.
- **What it does NOT catch:** a machine whose own interface is on 100.64/10 without Tailscale (a phone hotspot,
  a cloud VPC, a CGNAT modem in bridge mode). Only the `tailscale ip` check above covers that.

A peer that later moves to TLS changes its value in place to `bearer=pin:<sha256 of its leaf certificate DER>`.
Renewing that certificate changes the pin.

## Pending

- **`bearer=ssh`:** a follow-up transport, not built yet.

## Per-node credentials (#4b) and the legacy-token bridge

stemd presents this machine's per-node credential for each peer (`gb peer-token create --for <peer>` here,
`gb peer-token accept` there). For an existing fleet, in this order:

1. Make the credentials both ways, still on the shared token.
2. While they are being made, a peer that has none yet can keep working only through the explicit opt-in
   `legacy-token=1` on its `runners` line: off unless written, listed in `/api/health` `federation.legacy`,
   announced by a rate-limited `fed-bearer-legacy` line, ignored after **2026-12-31**.
3. Once every peer is reachable on its per-node credential, remove the `legacy-token=1` labels, then switch
   each runner's legacy token off (`gb peer-token legacy off`).

**Two clocks, and only one of them is hard.** A runner upgraded to a gbd with per-node credentials gets Galaxy
Brain's own legacy switch (`legacy-token-ok`) from the upgrade, with a **14-day** step-4 deadline counted from that
upgrade (`gb peer-token legacy status` shows it). That deadline is **advisory**: after it, gbd's preflight `token`
check FAILs and says to finish per-node credentials, but the switch stays on and the shared token is still accepted
until someone runs `gb peer-token legacy off`. The **hard** date is brainstem's `LEGACY_TOKEN_SUNSET`,
**2026-12-31**: after it stemd ignores `legacy-token=1` and withholds a peer that has no per-node credential. Make
the credentials before the preflight deadline anyway, so no FAIL stands, and in any case before 2026-12-31.

**How to check a peer is on its per-node credential:** on the conductor, `/api/health` `federation` lists the
peer under `pinned`, `downgraded` or `tailnet` and NOT under `legacy`; on the runner, gbd's auth statistics
count per-node successes from the conductor and no legacy hits. A peer listed under `withheld` with
`no-credential` has no `peer-creds` file here yet: run `gb peer-token create --for <peer>` here and
`gb peer-token accept` there.
