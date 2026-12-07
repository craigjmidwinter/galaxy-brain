# Fabric side of the vault VM's pull (Part 4) — NOT INSTALLED BY ANYTHING IN THIS REPO

Two forced-command scripts and a template. Nothing here creates the account, edits
`authorized_keys`, or copies a script to `/usr/local/bin`: that is a deploy, and the operator's.

| file | role |
|---|---|
| `fleet-secret-fetch` | fetch key's `command=`. Accepts only `manifest` and `get NAME N`; read-only; exit 2, no output, on anything else |
| `fleet-secret-report` | report key's `command=`. One JSON document on stdin (<= 1 MiB), validated, atomically replaces `sync-state.json` |
| `authorized_keys.example` | the two restricted lines |

Both have `--selftest`. Both import nothing from the fleet except `fleet-secret-report`,
which uses `bin/_stem_secret.py` for the `sync-state` rules (found at `../../bin`, `$STEM_BIN`
or `/opt/brainstem/bin`). Install as symlinks into a checkout, or copy both together with
`bin/_stem.py` and `bin/_stem_secret.py`.

## Two things the spec asked for that cannot both hold as written (flagged to the store's owner)

1. **"member of group `fleet` … but not able to write `entries/`."** The format doc makes
   `entries/` and each `entries/<NAME>/` `2775` group `fleet`, so group membership IS write.
   Make the account's access read-only some other way: do **not** put `fleet-secret-sync` in
   group `fleet`; grant `setfacl -R -m u:fleet-secret-sync:rX /var/lib/fleet-secrets` (and a
   default ACL on `entries/`) instead. `recipients.txt` stays unread by the fetch script, but
   it is world-readable anyway (public keys).
2. **Replacing `sync-state.json` atomically needs write on its directory** — the store root,
   which would also let the account replace `inventory.json` or `recipients.txt`. So make
   `sync-state.json` a **symlink to `sync/sync-state.json`**, with `sync/` owned by
   `fleet-secret-sync` and nothing else writable by it. `fleet-secret-report` resolves the
   link and renames inside `sync/`. Readers (`stem-secret`, stemd) open the root path
   unchanged. If the store's owner prefers a different layout, only the `realpath` line in the script moves.

## The inventory timer (fabric)

`stem-secret-inventory.service` + `.timer` are TEMPLATES that run `stem-secret inventory` every minute, so a
report from the VM reaches `inventory.json`. Without them the inventory shows every secret as `pending` even
after the VM says it synced. Install as the user that is in group `fleet`; edit `User=` and the paths first.

## Token values

stemd has five narrow tokens, each a 0600 file under the state home (`$CC_COCKPIT_STATE`,
`~/.cockpit` by default), each opening only its own routes, bearer only:

| file | opens |
|---|---|
| `board-read-token` | `GET /api/board`, `GET /api/asks` |
| `secret-inventory-read-token` | `GET /api/secret-inventory` |
| `requests-read-token` | `GET /api/requests` |
| `requests-respond-token` | `POST /api/requests/:id/respond` |
| `decided-read-token` | `GET /api/decided` |

The last four can be minted with `stemd --mint-narrow-token NAME`, which prints the file's
PATH and never the value; `board-read-token` has no mint flag. **A consumer on another
machine (the overview) does not get a value moved to it.** It generates its own value where
it runs and hands over only `sha256:<hex>`, the sha256 of the exact bearer string with no
newline (`printf %s "$v" | sha256sum`), and that line is what the file on the fleet host holds.
stemd hashes the bearer and compares in constant time; a plain value still works; a file
that starts `sha256:` but is not 64 hex digits matches nothing. Any narrow token widens
stemd's bind on its next restart: keep it on the LAN, never beyond it.
`/api/requests/:id/respond` is the first network write into the fleet.
