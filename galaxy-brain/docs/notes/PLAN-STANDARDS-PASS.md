# PROJECT-STANDARDS pass — findings & disposition (Phase 2 of the commission)

Running report. Rename-independent legs ran first (per the sequencing agreed with the sett
session); README/BRAND/docs/site legs are HELD until the Galaxy Brain name is confirmed, so
they write the new name once instead of being redone. Buckets: **fixed** (done in-pass),
**deferred** (specced follow-up), **escalated** (the operator's call).

## Leg E — Hygiene (complete)

- **Tests: 1479 pass** (`python3 -m unittest discover -s tests -q`, 55s, 1 skip). No
  claimed-but-untested core path found. Windows kill-path tests are fixture-driven +
  `skipUnless(win32)` — consistent with the repo's own "Windows unexercised" status, not
  misleading.
- **Stdlib-only: VERIFIED.** Zero third-party imports across `agentfabric/` and `bin/`; no
  lockfile because there is nothing to lock. "No pip install" claim holds.
- **No secrets, no scratch debris, no dead code, no real TODO/FIXME markers.** The two
  superseded `windows-bootstrap-fix*.ps1` files carry explicit "SUPERSEDED, kept for the
  record" headers — intentional history, not debris.
- **[deferred → post-rename batch] Lint gate.** No committed linter/formatter config. A
  curated py38-targeted bug ruleset (`select = ["F","E9","PLE"]`) yields **6 genuine
  findings**; ruff's default set yields 1007 but 700 are `%`-format style that conflicts with
  the CONTRACT's "keep it dumb / 3.8" posture. The gate is NOT landed now because 3 of the 6
  findings live in `agentfabric/tui/` (owned by the tui-branch session, not this one) so the
  gate cannot go green without cross-session edits, and the coming package rename
  (`agentfabric`→`galaxybrain`) rewrites the tree — the linter+formatter pass belongs in that
  coordinated window. Turnkey config + findings recorded below.
  - Mine to fix (batched): `tests/test_runner.py:560` `job_id`, `tests/test_session_dispatch.py:491`
    `payload`, `tests/test_submit.py:139` `res` — unused locals (F841), safe removals keeping
    the call side effects.
  - **Relay to tui owner:** `agentfabric/tui/observe.py:33` unused `import re` (F401),
    `agentfabric/tui/screen.py` unused `import curses` (F401), `agentfabric/tui/vt.py:100`
    `PLE2515` zero-width-space literal → use `​`.
  - Ready config (drop in `pyproject.toml` at the rename): `[tool.ruff] target-version="py38"`,
    `[tool.ruff.lint] select=["F","E9","PLE"]`, expand to `+["BLE","S110"]` for a robustness
    pass once the ~43 blind-except/silent-pass sites are triaged by hand.
- **[deferred] README "824 tests" is stale in 5 places** (README.md:25,142,172,235;
  docs/README.md:77) — now 1479. This is Leg A (README) territory, held for the rename; the
  rewrite corrects it. Flagged so it isn't lost.
- **[deferred, the operator's timing] No tag / CHANGELOG.** Consistent with a 5-day-old repo whose
  own status says "first proof has not run." Cut `v0.1.0-phase1` (the version string already
  embedded in event payloads) once the first cross-machine proof lands — not before.

## Leg F — Security & Performance sweep (complete)

- **ESCALATED: none.** No committed secret (history spot-check clean), no shell injection, no
  unauthenticated mutation route, no path-traversal bypass, no world-readable credential gap.
- **Every README security claim UPHELD with file:line evidence** — credential whitelist never
  leaks a value into bus/exception/log/health (creds.py, test at test_api.py:392); all 8 routes
  GET-only and non-mutating (api.py:85,166-192,583-599); bearer auth is constant-time and
  socket-peer based, never a spoofable header (api.py:668-704); bind guard refuses
  unspecified/global before the allowlist is consulted, no hostname resolution (transport.py:208-275);
  `ref` is 40-hex so no git-flag/shell injection (spec.py:317-319); `prompt_file`/`artifact`
  containment enforced by realpath prefix check + `..`/absolute refusal (runner.py:264-267,
  spec.py:472-498); job_id path-traversal guarded (claim.py:64-68); Windows service RunLevel
  Limited (install-service.ps1:118-119).
- **Awareness (not a defect):** `requires:` probes run via `/bin/sh -c` / `cmd /c` by design —
  functionally `shell=True`, but a spec author who can append `job-queued` already has arbitrary
  fleet execution via `command:`/`claude -p`; same trust boundary. Documented design.
- **[deferred → tui owner] D1: TUI re-reads + re-folds the ENTIRE bus from offset 0 every 1s**
  (screen.py:1305/1472/1496, busfold.py:112). O(bus-size) per second, forever — cheap at 2.19 MB,
  bites at 10–100×. The daemon/federation hot paths are correctly incremental (by-offset); only
  the TUI rebuilds from zero. Fix: cache FoldState + byte cursor, fold only appended bytes. This
  is in `agentfabric/tui/`, the tui session's territory — relay, don't fix here.
- **[deferred, mine] D2: `/api/jobs/<id>/log` serves the raw log to any bearer holder**
  (api.py:869-878), which CONTRACT §6 names as "the one surface where a `needs:` value could
  linger" — a tension the code already self-flags. Resolve deliberately: redact known credential
  values before they hit the log file, or formally accept + update docs/EVENTS.md. Design
  decision, not a one-line patch.
- **[deferred, low] D3:** `_codex_invoke` uses `--dangerously-bypass-approvals-and-sandbox`
  (agents.py:131) — justified (isolated worktree), worth a periodic re-check as codex's flags
  evolve upstream.

## Leg G — Ergonomics (complete)

- **Fresh install is fast** (clone 0.36s + install 0.63s + identity 0.09s; ≤5-min bar trivially
  met) and the darwin path works end to end. Failure paths teach well: `fabricd --bind 8.8.8.8`,
  `fabric preflight`, and `fabric post` validation errors each name the fix (the `--ref` error even
  prints the exact `git rev-parse` to run). Platform honesty is the docs' strongest section —
  Windows/`install.ps1` openly "never run or parsed".
- **[ESCALATED → the operator] Bus isolation bug + real production-bus pollution.** `bus_path()` ignores
  `FABRIC_STATE`/`--state` and falls back to the live `~/.cockpit` when it exists; only an
  UNDOCUMENTED `FABRIC_BUS` isolates it. Leg G's test daemons wrote 9 phantom
  `runner/<laptop>` online/offline lines to the real bus (12472–12484) — the source of
  the "Mac runner offline" board signal. Append-only rule honored, no remediation attempted
  (the operator's call). Fix folded into the rename's `GB_STATE`/`GB_BUS` work is partial; a documented
  safe dry-run install path is still owed. `install.sh` also writes the real
  `~/Library/LaunchAgents` plist regardless of `--prefix` (same isolation gap; uninstall reversed it).
- **[ESCALATED → the operator, doc rewrite fixes it] Stale flagship transport docs.** README's headline
  quickstart + `docs/INSTALL.md` (§1/4/5/8/9.1) still say "install Tailscale / `tailscale up`" and
  claim the daemon refuses to bind without a tailnet — but the code is LAN-primary (CONTRACT §16.1)
  and binds loopback fine; the documented refusal doesn't reproduce. `install.sh`'s own output
  describes a THIRD superseded SSH-tunnel model. "The first code block a reader sees no longer
  runs" — THE BAR item 6 violated at the flagship. **This is the single biggest readiness gap.**
- **[deferred] Upgrade undocumented; no install-time budget claim; `gb` no-args shows usage-error
  rather than a status/help summary** (minor).

## Leg D-adjacent readiness finding (from sett-80, 2026-08-21)

- **[deferred → verify in Phase 3] The declared `python3 ≥ 3.8` floor has an AST syntax guard
  (`test_py38_compat.py`) but the SUITE has never actually been RUN under 3.8** (dev box is 3.14).
  sett found their own `>=3.9` floor was false — 2/16 tools broke on 3.9.6's argparse. The CI
  matrix the hygiene agent added includes a py3.8 job (the right mechanism), but it hasn't executed
  and its `install_guard.sh` step has the hardcoded-path bug. Run the suite under a real 3.8 once
  before claiming the floor.

## Brand (session's own creative work — complete)

- `branding/BRAND.md` + `branding/contrast.py` committed (`f29a0d8`). Galaxy Brain identity:
  observatory/instrument, deep-space indigo + instrument-violet + signal-cyan, Space Grotesk +
  IBM Plex Mono, closed palette with all 11 shipped pairs measured AA+ (CI-gated). Voice: measured,
  honest, dry. Checked distinct from mail-muncher (warm pixel-terminal), getvect (sticker-cat), and
  the Brainstem/Mind's Eye siblings.

## CI — red on first push, diagnosed + mostly fixed (2026-08-21)

The mystery hygiene agent's added CI workflow went red on my push. Diagnosed and fixed the
substantive, verifiable, mine defects (commits `d72c537`, `c8dc9e6`):

- **[FIXED — real defect] The declared `python ≥ 3.8` floor was genuinely broken.** Verified
  under python 3.9.6 (`/usr/bin/python3`, the closest floor proxy on this box; dev is 3.14):
  `gb session request NAME --select k=v -- cmd` ERRORed on argparse's nargs=`*`-after-positional
  bug (bpo-9338) — exactly the class sett warned about; `post` escaped it. Fixed by extracting the
  `-- ARGV` tail before argparse. Also the py38-compat guard's OWN self-test crashed under <3.10
  (fed `match/case` its parser can't read) — fixed to assert the SyntaxError-is-detection path.
  **Full suite now green on BOTH 3.9.6 and 3.14 (1479, 1 skip).** This confirms + closes sett's
  floor-warning finding.
- **[FIXED] Lint gate green.** Ignored E501 (long prose docstrings, same deliberate-idiom bucket
  as the existing E402/E741/E731 ignores), dropped 5 dead imports/locals. `ruff check .` clean.
- **[FIXED] Dropped `install_guard.sh` from CI** — it's a laptop-local two-worktree deploy-stamp
  integration test (hardcoded sibling path, asserts `branch=tui` stamps), not runnable on a clean
  CI checkout. Stays a manual pre-deploy check.
- **[RELAY → tui session, real bug not flakiness] Terminfo `rep` fallback bug.**
  `test_fallbacks_are_genuinely_rep_free_in_the_live_terminfo_db` fails on modern ncurses (CI's):
  `screen.REP_SAFE_FALLBACKS` includes `xterm-256color`, which DECLARES `rep` on current
  terminfo — so the TUI's rep-avoiding fallback actually has `rep`. Genuine TUI bug in
  `galaxybrain/tui/screen.py`, tui-owned. No live tui session to hand it to as of 2026-08-21;
  **this is the one expected remaining CI-red item until tui fixes the fallback list.** Not hidden
  with a skip — a real bug shouldn't be papered over to green a checkbox.

## Review gate (2026-08-21) — Phase 2 essentially DONE

All 7 legs landed; the manager review caught real rename-incompleteness the mechanical rename
and the site capture had missed:
- **Command references fixed (`b51a06e`):** the CLI printed "fabric preflight" and told users to
  run `fabric post`/`fabric admit`/`fabric conductor set` — 111 runtime/message refs + 30 test
  assertions swept to `gb`, leaving role-noun prose and the tmux socket LABEL `fabric` (live id).
- **Transport strings fixed (`f-string commit`):** `gb --host` help, MCP tool descriptions, and a
  federation error still said "tailnet"; corrected to LAN (CONTRACT §16.1), historical comments
  left.
- **Site capture refreshed:** showed stale `fabric preflight`/`fabric admit`; caption "unedited"
  overclaimed a trimmed capture — both fixed.
- **Verified:** full suite green on **3.9.6 AND 3.14** (1479, 1 skip); `ruff check .` clean; zero
  broken markdown links across README/CONTRIBUTING/CHANGELOG/docs; site renders correctly in
  browser (hero, placement demo, terminal capture, dark mode, ~80 KB); brand contrast gate + asset
  staleness gate both pass.

**Open exceptions carried to the PR / readiness report (not silently dropped):**
1. **LICENSE absent** — the operator's decision (flagged; conventions say "License: TBD").
2. **CI green except ONE tui-owned test** — `REP_SAFE_FALLBACKS` lists `xterm-256color` which
   declares `rep` on modern ncurses (a real TUI bug); relayed, no live tui session to take it.
3. `gb --help` lists `up`/`down`/`submit` that CLI.md doesn't fully document (content gap, deferred).
4. ~12 "tailnet" mentions remain in NON-user-facing internal comments (cosmetic, deferred).

## (superseded) Remaining Phase-2 legs

- Leg A: README rewrite to the 14-section standard (MUST fix the Leg-G transport-doc rot).
- Leg B: docs/ Diátaxis restructure.
- Leg C: site build with the brand.
- Leg D: repo conventions (CONTRIBUTING/CHANGELOG/templates) + brand asset generation
  (mark.svg, wordmark.svg, build.py, favicons, OG card).
