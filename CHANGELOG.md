# Changelog

The galaxy-brain monorepo: **one version for all three layers**, tagged
`v<VERSION>`. `tools/release.py check` refuses a tag with no section here.
Each layer's history before the merge stays in its own changelog:
`galaxy-brain/CHANGELOG.md`, `brainstem/CHANGELOG.md` and
`minds-eye/CHANGELOG.md`.

## 0.2.0 (unreleased)

### Added

- **`stem-place --exempt`, `--list-exempt` and `--unexempt`.** These shipped in 0.1.0's code but were not recorded
  in its docs or in `docs/SURFACE.json`; this section and the regenerated surface file record them.

### Changed

- **On Python 3.8, brainstem needs `tzdata` and `backports.zoneinfo` for zone-named reset times.** The standard
  library's `zoneinfo` is 3.9+, so on 3.8 that one feature is not standard library only; without them the reset time
  reads as unstated (`brainstem/docs/INSTALL.md`, "Python 3.8").
- **CI runs on every push to `main` and every pull request on the public repository.** Every GitHub-hosted job is
  gated to a public repository or a manual run (`workflow_dispatch`), and `tools/workflow_gate_test.py` holds the
  gate on every job.
- **Fixes from the public repository's first CI run:** the tests' fake agent works where `sleep` is a coreutils
  multicall binary; ruff cleanups; the Python 3.8 container cell (`safe.directory`, `tzdata`,
  `backports.zoneinfo`, brainstem run as an unprivileged user).
- **`stem-pin plan` and `install` work with git 2.38 and 2.39** (Debian 12 ships 2.39). The dry-run pick used a
  `git merge-tree` flag that exists only from git 2.40, and the older git's refusal was reported as "does not apply
  cleanly". A `merge-tree` failure that is not a conflict is now refused as `git-error`.
- **brainstem's `pid_alive` answers False for a zombie on Linux.** An exited process that nothing has reaped is no
  longer "running": in a container whose PID 1 is not an init, an orphan stays a zombie until the container stops.
  Only a process with one thread left counts: one whose first thread has exited while others still run shows the
  same state Z, and it answers True. A zombie reaped between the signal and the read answers False (it could
  answer True, once in a few hundred times). Without `/proc` (macOS) the answer is unchanged.
- **Stale docs corrected:** `docs/SECURITY-MODEL.md` on `create --join` (on main, off unless enabled, held for
  security review); the galaxy-brain README's status (v0.1.0 released, the current CI cells); STABILITY.md's
  status line, which named the first public release as v0.2.0 (it was v0.1.0).

## 0.1.0 (2026-12-07)

The first public release of the stack. The branch names and short commit ids in parentheses point
into the private history from before the public snapshot, so they do not resolve in this repository
(see "History starts here" in the README); they are kept so each line stays traceable for the maintainers.

### Added

- **`gb-actions`: GitHub Actions jobs for private repos on your own machines.** A runner helper per host
  (`helper install|check|register|remove`), the laptop path (`laptop [--remove]`), one-job runners and registered
  runners whose job-completed hook wipes the work directory and the runner user's home. Private, allowlisted,
  fork-disabled repos only, each registered runner in its repo's own slot (own account, explicit uid, 0700 home
  and runner dir, a unit drop-in scoped to them; up to `helper.max_slots` per host, a Docker repo alone on its
  host); `galaxy-brain` and `katra` refused by name; a code only ever on
  stdin; units under `ProtectSystem=strict`, off the LAN, capped, and holding the host's heavy-job lock per job.
  Path A: `mint`, `queue` and `poll` on the one machine that holds the token (Windows or root-owned), one-job
  runners only, the token's file and the config refused unless private to the holder.
  Off by default, and needs a security review before first use (`galaxy-brain/docs/ACTIONS-RUNNERS.md`).
  (`feat/actions-runners`.)
- **`GET /api/jobs` pages, and finished jobs can be archived.** `?limit=` (default 100, max
  1000), a `?before=<job_id>` cursor and `next`; a page opens only its own rows (one listing, no
  per-job read for the rest). `gb jobs archive --older-than AGE [--dry-run]` moves finished jobs'
  records into `jobs-archive/` (a sibling of `jobs/`) with a manifest line each, and `gb jobs unarchive <id>|--all` puts
  them back; `/api/jobs/<id>` and its `/log` fall back to the archive. Off by default.
  (`fix/jobs-paging`.)
- **One repository.** galaxy-brain, brainstem and minds-eye are three layers of one repository,
  and this release is published as a single snapshot commit; one roadmap (`katra/`, every artifact tagged `layer:<name>`); one CI matrix (Python
  3.8, 3.12 and 3.14 on Ubuntu, every layer in every cell; the macOS cells were
  trimmed for cost); one release path (`VERSION`,
  this file, `tools/release.py`, a checksummed source tarball per tag).
- **The event schema marker.** Every bus line a stack component writes carries top-level `schema`,
  the version of that line's shape for its kind (the grant lines are 2, every other kind 1, missing
  means 1). It is added at the write point, and no generic reader refuses a number above 1.
  (`oss/c4-schema-marker` 7d5a3d0, `oss/c4-schema-per-kind` 14a6ece.)
- **The surface gate.** `tools/stability.py` generates `docs/SURFACE.json` from the code: entry
  points, argparse trees, the gbd and stemd routes, event states and keys, and input-document
  versions. CI fails on a stale file, and `compare` applies STABILITY.md's release rules against the
  last tag. (`oss/stability-surface` cfd6c8b and c132ef5, `oss/surface-events` 5586c00,
  `oss/surface-compare` 0e83ccb, `oss/stability-marks` e2d9b6d.)
- **Docs:** `docs/SECURITY-MODEL.md`, the auth for every gbd and stemd route with file:line
  citations (`oss/security-model` 1152b90); `docs/OPERATOR-KEYSTROKES.md`, measured steps and keys
  for the everyday tasks and the time until a permission prompt shows (`oss/b2-keystrokes` 1dd6f24,
  `oss/h3-dialog-latency` 0bc713e; on a fresh install with the legacy token off, on a two-address loopback rig
  (two simulated machines on one host, a painted prompt), the second machine shows a permission prompt as
  waiting in a median of 5.3 s on the bus and 6.1 s in the federation view, 10 of 10 runs, `oss/h3-fresh-install`
  8bcea1a; a real two-host number is not measured yet); brainstem concept pages for liveness, placement, the ledger and
  leases, and loops (`oss/concepts` a7b37f3); a worked client for stemd's stable routes,
  `brainstem/examples/client`, run in CI (f117ff4).
- **Checks a stranger can rerun:** the install and uninstall round trip
  (`tools/stack_install_check.sh`, `oss/a6-install-hygiene` 37bd718); no fleet terms in install,
  preflight and `--help` output (`tools/stack_output_check.sh`, `oss/a5-no-fleet-jargon` 4ebee08);
  package-manager hints per platform (`tools/pkg_hint_check.sh`, `oss/a4-prerequisites` cd0be7a);
  the README's one-machine commands run as written (`tools/readme_quickstart_check.sh`,
  `oss/a2-readme-runs` 8e9748c); the timed first-run kit (`tools/timed_a3a.sh`,
  `oss/w1-timed-kit` 082fbb3); the keystroke and dialog-latency rig (`tools/keystrokes.py`).
- **A test that gbd's `/api/health` reports the root `VERSION`** (`oss/c2-health-version` 761370e).

### Changed

- **Neutral defaults.** Media hosts are empty unless `STEM_MEDIA_HOSTS` sets them; launchd labels
  are `org.galaxybrain.*`, and an upgrade finds and unloads the old label; `MANIFEST.json` names
  the MIT licence (`oss/w1-live-defaults` 67c41b3). Preflight names a leftover legacy service unit
  (`oss/w1-preflight-legacy-unit` 479742b). The Windows supervisor takes its paths and runner name
  from the environment, or from the checkout and the computer name (`oss/w1-windows-defaults`
  3af02e8).
- **Install hygiene.** `install.sh` prints every file it changes outside the repository, with its
  backup path, and the documented uninstall puts them back as they were before the first install, so
  later edits to them are lost, with a few things left to remove by hand (`docs/INSTALL.md`, Uninstall)
  (`oss/a6-install-hygiene` 37bd718). Every prerequisite is documented or checked, with the distribution's package manager
  named on Linux (`oss/a4-prerequisites` cd0be7a).
- **One machine is a supported setup.** Preflight reports missing peer files as a NOTE when no LAN
  is declared (`oss/a2-readme-runs` 8e9748c).
- **`eye` enters its workspace from inside tmux on tmux 3.4.** It resolves the client's tty
  instead of the pane's (`oss/eye-enter-tmux34` c025fff). The hop list counts a pane whose own
  process is the agent (`oss/b1-hop-live-only` 0581aa3).
- **The boundary gate checks a repository-owned, hash-pinned `docs/BOUNDARIES.md`**, not a private
  snapshot, and every cross-layer edge is classified (a450b1e, 8d1b511).
- **Docs corrected against the code:** gbd's bind rule (loopback, or inside a CIDR declared in
  `trusted-networks`), the `version` field, and a removed installer (`oss/d2-stale-docs` cb2bfff).

### Security

- **No private infrastructure ships.** `tools/f3_gate.py` checks every tracked file in CI against
  a ratchet baseline that only goes down (78583be, 1a2104f, 70fd089, 58f6221). Names, hosts and
  home paths are scrubbed from code and docs (2d647a8, 4d7904c, 23cf1e8; `oss/tests-residue`
  ca89e99, `oss/tests-residue-2` 7a9b370, `oss/docs-residue-1` efac1d7, `oss/docs-residue-2`
  8f719fd, `oss/bs-docs-residue-1` d5b897a).
- **Recorded fixtures carry no real session content.** Bus samples are scrubbed, and transcripts and
  pane captures are synthetic, keeping the shapes the tests replay (`oss/fixture-scrub` a329a1a,
  `oss/synthetic-transcript` 1a964e0, `oss/fixtures-residue` 68499bf).
- **The security model is written down** (`docs/SECURITY-MODEL.md`, above), including what is not
  claimed: no sandbox, a global unlock throttle, cleartext `lan-http`.

### Removed

- **The four `windows-bootstrap*.ps1` scripts.** They carried a fixed bootstrap key and had been
  superseded (f430a1b).
- **The vendored boundary-map snapshot**, replaced by `docs/BOUNDARIES.md` (a450b1e).
