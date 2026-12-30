# Keys and access

Every key and credential the stack uses: where it lives, who holds it, how it is made, rotated and
revoked, and which command lists it. Nothing here grants anything: each tool that opens a capability
is off by default and refuses until the operator action it names is done.

`<S>` is the Galaxy Brain state home (`GB_STATE`, default `~/.fabric`). `<C>` is the cockpit state
home (`CC_COCKPIT_STATE`, default `~/.cockpit`). `gb keys inventory [--json]` lists this node's keys
by name: no token, credential or private key is printed.

**Built and planned.** The secret store, drift scan, mirror, key ledger, `gb keys`, the ruleset
verifier and `stem-grant check` are built. The key-admin door, lane accounts, the lane helper and
per-lane deploy keys are **planned, not built**: they wait for the roadmap owner to agree their design.
`gb link` and TLS come with the inter-node work and may be absent from a given build.

## Keys and credentials

| what it is | where it lives | held by | create | rotate | revoke | listed by (`inventory` kind) |
|---|---|---|---|---|---|---|
| Node identity (ssh ed25519) | `<S>/peer/key`, `pub`, `fingerprint` | the node's user | first use | `gb identity --rotate --confirm` | `gb revoke PEER` on each peer | `gb identity`; `identity` |
| Shared bearer token (legacy) | `<S>/token`; after the switch-off, its hash in `<S>/token.retired` | every node that copied it | first use | `gb token --rotate --confirm` | `gb peer-token legacy off` | `gb token`; `legacy-token` |
| Per-node credential, outbound | `<S>/peer-creds/<fingerprint>` | the sending node | `gb peer-token create --for PEER` | the same with `--rotate` | `gb revoke PEER` | `peer-cred` |
| Per-node credential, inbound (hash only) | `<S>/peer-tokens` | the receiving node | `gb peer-token accept NAME HASH` | accept the new hash | `gb revoke PEER` | `gb peer-token list`; `peer-token` |
| TLS private key and certificate | `<S>/tls/key.pem`, `cert.pem` (stemd's own: `<C>/tls/stemd.key`) | the serving node | inter-node tooling; stemd `--tls-csr` | new key and certificate, then re-pin every peer | remove its pin on every peer | `tls-cert` (`<S>` only) |
| TLS pin (public) | `<S>/tls/pins` | the dialling node | written from the peer's certificate | replace the line | delete the line | `tls-pin` |
| Link key (tunnel ssh key) | `<S>/links/<peer>.key` | the node that holds the tunnel | `gb link keygen PEER` | see below | delete its `authorized_keys` line on the far side, then `gb link rm PEER` | `link-key` |
| Invite (single-use join secret) | `<S>/invites/` (a hash) on the conductor | conductor; the joiner holds the secret | `gb invite` | make a new one | expiry, or delete the record | not listed |
| Secret | `<S>/secrets/<name>`, 0600 in a 0700 directory | that node's user | `gb secret put NAME` (stdin) | `put --replace` | `gb secret rm NAME`, and revoke it at its issuer | `gb secret list`; `secret` |
| Third-party tokens | `<S>/runner.env`, 0600 | the runner's user | the operator edits it | edit it | at the issuer | not listed (`gb secret drift` flags it) |
| Deploy key, one per repo and lane (**planned**) | `~/.ssh/deploy-<repo>` in the lane account | the lane user | helper `keygen`, then `gb keys request` and `add` | new key, then revoke the old | `gb keys revoke` | `gb keys list`; `deploy-key` (live ledger keys) |
| Forge admin token (**planned**) | `/etc/gb/keyadmin.token`, 0600 | user `gb-keyadmin` | the operator installs it (KA-A1) | the operator installs a new one | at the forge | not listed |
| stemd LAN token | `<C>/lan-token`, 0600 | the stemd user | `stemd --grant-lan` | the same, then restart | `stemd --revoke-lan`, restart | not listed |
| stemd narrow read tokens | `<C>/*-read-token`, 0600 | the stemd user | `stemd --mint-narrow-token NAME` | the same | delete the file | not listed |
| Harness login | the harness's own credential file | each unix user | that harness's login | log in again | at the provider | not listed |

- A grant is a record, not a key; see the grant model below.
- The secret store is **mirror-only today** (review H13). `gb secret expose` records which projects
  may receive a secret, but jobs carry no project label, so a job's `needs:` never consults the store.
  Wiring it is a follow-up; `runner.env` is what jobs get.
- `gb secret drift` looks for credential-shaped files that nothing accounts for. `<S>/runner.env`
  shows as `drift` by design (it holds the operator's third-party tokens); accept it with a line
  `<glob>  # reason` in `<S>/secret-known`. Limits: files over 70000 bytes are skipped; symlinked
  roots (for example a symlinked `~/.ssh`) are not scanned; the bearer token inside `conductor.json`
  matches no name pattern.

## The grant model

1. **Record:** `stem-grant record` writes the operator's typed words. A record mints nothing.
2. **Check:** `stem-grant check ACTOR CAPABILITY [TARGET]` prints `SIGNED <id>`, `ATTESTED <id>` or `NONE`, plus ` ADVISORY`.
3. **Clearance:** `--emit-clearance` writes a single-use bus line, at most 1 hour (default 900 s), only for a concrete TARGET, never with `--at`.
4. **Signed or attested:** a clearance needs `SIGNED`; only `project-wake` also accepts `ATTESTED` (anyone can record one).
   For `eye-act` (write access for an eye device) it also needs `--digest`, the sha256 the device printed; a grant for
   exactly that capability and that one device, whose `enforced_at` is a time between its recording and now; and a card
   whose question is exactly `Grant eye-act to device <NAME> with token digest <64hex>?`. The
   spender, `gb peer-token accept-device --scope eye-act`, checks the digest, the actor, the grant id and the lifetime again.
5. **Advisory or enforced:** `ADVISORY` means the grant names no `enforced_at`, so nothing enforces it.

## Preconditions S1, S2, S3

**Status: design, not enforced.** Nothing in this tree enforces S1, S2 or S3 today: the key-admin door (KA-05),
the lane accounts and their helper (KA-07) and the lane deploy key (KA-08) are not built, and the rulesets are
not applied. None of the three is closed until the roadmap owner records it closed (KA-A4).

S1 is one isolation principal per lane, S2 a ruleset on `main` that no deploy key can bypass, S3 a
separate key-admin principal with a key ledger.

> **What S1 to S3 can and cannot claim (written into `docs/KEYS.md` by KA-10 and into gate G1):** until the
> conductor's authority tools run under their own unix user, S1 to S3 protect against a lane and against a
> worker, and **cannot be closed against a compromised agent running as the conductor's user**. The redesign
> narrows what such an agent can do (it can no longer mint a key for a lane the roadmap owner did not instantiate, nor run an
> arbitrary command inside a lane account), it does not remove the exposure.

S1 alone is also not sufficient: **S1b**, a lane account must be able to report turn ends (it cannot
write the runner user's bus), and **S1c**, each lane account needs its own harness login, a new
credential copy that needs the operator's named yes. Neither is designed yet.

### Operator actions, in order

1. **KA-A1 (S3): the key-admin door.** The roadmap owner creates `gb-keyadmin`, installs the door and its
   sudoers line, installs a forge token scoped to the template repos (with the operator's typed yes),
   and writes root-owned `/etc/gb/keyadmin-repos`. **The door is not built**, so this cannot be done
   yet; `gb keys add` and `audit` exit 2 naming it.
   `gb keys` first probes with `sudo -n -l`. That can report an installed door as **missing** if
   sudoers requires a password for `-l` (`listpw`), so KA-A1 must set `Defaults!<door> listpw=never`
   or equivalent (*unverified* against a live sudo).
   *Drill:* as the conductor's user, reading `/etc/gb/keyadmin.token` fails; the door's `list` works
   on a listed repo and refuses an unlisted one; `add` for a lane with no line in
   `/etc/gb/keyadmin-lanes` is refused; `gb keys audit` exits 0.
2. **KA-A2 (S1): lane accounts.** The roadmap owner, as root on each worker, creates one `lane-<name>` user per
   lane (home mode 0700), runs gbd as `gb-runner`, and installs the helper and its sudoers line.
   No lane runs as `gb-runner`. **The tooling is not built.**
   *Drill:* for two lanes, each as the other must fail to list its home, read its ssh keys, write its
   work tree, read the runner's `<S>/peer/key`, read the admin token, and `sudo` into the other.
3. **KA-A3 (S2): rulesets.** The operator gives a typed yes in the roadmap owner's session and applies them to
   each template repo: `gb keys ruleset-plan OWNER/REPO` prints each document and its `gh api` command
   (save each document under the file name shown). It applies nothing.
   Also check that no workflow on a template repo triggers on `push` or `pull_request` for
   `lane/**` (or that Actions is disabled); see "Checking S2".
   *Drill:* the verifier and the live push drill below.
4. **KA-A4: the roadmap owner reads S1, S2 and S3 as built** and records each as closed, after running the drills.
   For S2 the checklist includes: **no workflow on a template repo triggers on `push`/`pull_request`
   for `lane/**` (or Actions is disabled)**.
   Until then no lane holds a key.
5. **KA-A5: lane grant templates.** The operator types each once in the roadmap owner's session; the roadmap owner records it
   with `stem-grant record`.
   *Drill:* `stem-grant check` for the lane's actor, capability and target prints `SIGNED <id>`; for
   another target it prints `NONE`.

### Checking S2

The rulesets have empty bypass lists: `gb-lane-main` (pull request, no force push or deletion on the
default branch), `gb-lane-branches` (no other branch outside `lane/**`), `gb-lane-tags`,
`gb-lane-history` (no force push or deletion under `lane/**`) and `gb-lane-workflows` (no push to
`.github/**`; the verifier accepts it missing only when Actions is disabled). They bind humans too:
`main` moves only by pull request, and other work goes on `lane/**` branches. Lane A's key can still
push commits to `lane/B/*` in the same repo; one key per lane and the orphan audit limit that.

**What `gb-lane-workflows` does not stop.** It blocks new or changed `.github/**` files. It does
**not** stop a lane key from pushing code to `lane/**` that an **existing** workflow, triggered on
`push` or `pull_request` for `lane/**`, then checks out and runs with the repository's secrets and
token (build scripts, test runners, package scripts). `ruleset-check` does not read workflow files,
so `S2 PASS` says nothing about this.

*Unverified against live GitHub:* with its empty bypass list the push ruleset likely freezes
`.github/**` for humans too; changing a workflow would then need the operator to disable the ruleset
temporarily.

With no door, build the two inputs under an admin login (it must see `bypass_actors`). The list
endpoint has no rules, so fetch each ruleset by id:

```sh
R=OWNER/REPO
gh api --paginate "repos/$R/rulesets" --jq '.[].id' |
  while read -r id; do gh api "repos/$R/rulesets/$id"; done | jq -s . > rulesets.json
{ gh api "repos/$R/actions/permissions"
  gh api "repos/$R/actions/permissions/workflow"
  gh api "repos/$R/actions/runners"; } | jq -s '{enabled: .[0].enabled,
    default_workflow_permissions: .[1].default_workflow_permissions,
    can_approve_pull_request_reviews: .[1].can_approve_pull_request_reviews,
    self_hosted_runners: .[2].total_count}' > actions.json
gb keys ruleset-check "$R" --from-files rulesets.json actions.json
```

`S2 PASS` needs both files. [`rulesets.py`](../galaxy-brain/galaxybrain/rulesets.py) lists the
problems it reports. Know what it cannot see:

- The runner count is **repository-level only. Organization runners are not detected**, so in KA-A4
  check them by hand (`gh api orgs/ORG/actions/runners`).
- A private repo needs a GitHub plan that enforces rulesets; a plan that does not still passes.
- `galaxy-brain-private` is not a valid template repo while today's self-hosted runners are registered.

**Live drill (KA-A4):** with a temporary write deploy key on the template repo, a push to `main` must
be rejected and a push to `lane/x/y` must succeed. Remove the key afterwards. The drill branch stays
unless an admin disables `gb-lane-history` to delete it.

When the door is built (KA-05), its `actions` verb must return `enabled` and the three fields above,
and its `rulesets` verb must page through the list endpoint.

## Rotation runbooks

**Node identity.** Rotation **invalidates every pin and signature check against the old key**, and by
itself revokes no API access.

1. On the node: `gb identity --rotate --confirm`. Note the old and new fingerprints.
2. On each peer: `gb revoke <old fingerprint>`, then `gb admit <new fingerprint> <name>`.
3. Update what pinned the old fingerprint (the `runners` line, a runner's `conductor.json`), and make
   the per-node credentials again in both directions.

**Per-node credential.** On the sender: `gb peer-token create --for PEER --rotate`. It is locked out
of PEER until you run the printed `gb peer-token accept` command on PEER.

**stemd LAN token.** In your own terminal, never in a job or agent session: `--grant-lan` prints the
token.

1. Keep a private copy of the old one, then `stemd --grant-lan` and restart stemd.
2. From another host (loopback needs no token), check that the old token gets 401 and the new one
   200. Send the header from a 0600 file (`curl -H @file`), not on the command line.
3. `gb secret put stemd-lan-token-<host>-<date> < ~/.cockpit/lan-token`, then delete the copies.

**Deploy key.**

1. `gb keys revoke KEY_ID` (or `--lane P/L`, or `--template T`, which prints the lanes to hold).
   `gb keys retry-revokes` repeats any that failed.
2. In the lane account: helper `drop-key REPO`, then `keygen REPO` (**planned**, KA-08).
3. `gb keys request ...`, `gb keys add KEY_ID --pubkey-file F`, then `gb keys in-use KEY_ID`.

Without the door, `request` works but `add` cannot. Remove a hand-added key in the repo's settings.

`hold-push` (**planned**, KA-08) is **advisory**: it lives in the lane's `.git/config`, which the
lane's own agent can edit. Revoking the key at the forge is the stop that holds.

**Link key.** On the node that holds the tunnel: `gb link down PEER`, move `<S>/links/<peer>.key` and
`.key.pub` aside, `gb link keygen PEER`. On the far side, replace the old `authorized_keys` line with
the printed one. Then `gb link up PEER` and delete the old files.

## The mirror (optional)

Nothing requires it, and the files remain the store. `gb secret mirror` is **off** until
`<S>/secret-mirror.json` (0600) exists:

```json
{"adapter": "exec", "recipient": "age1...", "command": ["your-sink"], "list_command": null, "exclude": []}
```

It is a dry run unless `--apply` (`--only NAME` narrows it). Each value is age-encrypted to
`recipient` on this node; only ciphertext reaches `command NAME`, on stdin. Names the sink already
lists are not sent again, so after `put --replace` check that the sink's copy is current. Nothing is
read back or deleted. Exit codes: 0 done, 1 a failure, 2 not configured, 6 failed closed (no `age`).

For a Bitwarden-backed vault, `command` is a program on your side that takes the name and the
ciphertext to a drop on the vault machine (the home fleet's `fleet-vault-sync` shape). Keep the age
identity off this node. Configuring it is operator action KA-A6.

**Not covered by the mirror:** link keys, TLS keys, lane deploy keys and invites. Private halves
never leave the account that made them, so the operator's "all keys to Bitwarden" rule is **unmet**
for those four kinds. Escrow is an open follow-up, not a solved problem. The mirror sends only what
is in the secret store; no other row of the table above goes to it.

## See also

[Security model](SECURITY-MODEL.md) and [the boundary map](BOUNDARIES.md).
