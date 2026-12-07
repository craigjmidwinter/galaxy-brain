# secretsync — runs on the vault VM only

`secretsync.py` is the whole syncer (Python 3 stdlib; needs `age`, `bw`, `ssh`). Copy that one file
to the VM; `secretsync_selftest.py` is test-only. `units/` are TEMPLATES for Part 6 — nothing in this
repo installs them. See the module docstring for the rules; `python3 secretsync.py --selftest` runs
the wrapper tests plus an end-to-end run against a fake `bw`/`ssh`, real `age` and the real
forced-command scripts (needs a full checkout and `age`).

Deviations from the spec, flagged: (1) `login --apikey` and `config server` exist only behind
`--setup`, never in the timer path; (2) `bw sync` runs on every NON-idle run rather than only after
login, because a stale cache is how a retry would duplicate; (3) the SSH host key must be pre-seeded in
`/var/lib/secretsync/known_hosts` (StrictHostKeyChecking=yes); (4) failed items back off 10 minutes.
Gate S0 (the real-`bw` spike: stdin acceptance, collection scoping) is NOT done — this code assumes
stdin works; if it does not, only `Wallet.put` changes (`bw serve`).

New required config: `BW_EXPECTED_EMAIL` — the account `bw` must be logged in as (`bw status` `userEmail`).
Unset or different fails closed with class `auth`; nothing beyond `bw status` is run.

If `--setup` fails with `secretsync: setup failed` after the login (for example the account is not
`BW_EXPECTED_EMAIL`), `bw` is left logged in as that account. Every later run still fails closed, but
`secretsync` cannot undo it (`logout` is in the wrapper's forbidden list), so run `bw logout` as the
secretsync user before retrying `--setup`.
