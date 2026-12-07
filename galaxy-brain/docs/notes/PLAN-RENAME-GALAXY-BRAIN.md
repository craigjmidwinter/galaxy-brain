# PLAN: rename to Galaxy Brain

**Status (2026-08-21): CUTOVER COMPLETE (Phase B).** In-repo rename (`dbe198e`/`5b46281`) +
fleet cutover all done: GitHub repo → `craigjmidwinter/galaxy-brain` (origin HTTPS), local dir →
`~/workspace/galaxy-brain` (old path a compat symlink; `git worktree repair` run), all three
runners redeployed on `gbd` and healthy+federating (host-e old `fabricd` task unregistered first —
the double-bind gotcha handled), repo/Pages URLs swept. 1486 tests green.
**DEFERRED-LIVE by design** (§2): `~/.fabric`, `~/.cockpit`, launchd/systemd/Windows names,
`fabricd.log`, the daemon's `fabricd:` log-prefix, cockpit brief/plan filenames (sett+the operator's call),
old `~/.local/lib/agentfabric` trees (later cleanup). `bin/fab` = tui session's call.

## 1. The name map (the operator confirms or edits this table)

| Identity | Today | Proposed | Executes when |
|---|---|---|---|
| Product name (prose, docs, brand) | skein / "the fabric" | **Galaxy Brain** (title case) | on confirmation |
| Slug (repo, URLs, paths) | `skein` | `galaxy-brain` | on confirmation |
| GitHub repo | `craigjmidwinter/galaxy-brain` | `craigjmidwinter/galaxy-brain` | on confirmation |
| Python package | `agentfabric` | `galaxybrain` (hyphens illegal in imports) | on confirmation |
| CLI | `fabric` | `gb` | on confirmation |
| Runner daemon | `fabricd` | `gbd` | on confirmation |
| MCP binary / server name | `fabric-mcp` | `gb-mcp` | on confirmation |
| TUI binary | `fab` | this repo's tui session's call (see §3 correction) | with §4 or after |
| Role vocabulary | conductor / runner / job / bus | **unchanged** — roles, not brand | n/a |
| Local checkout dir | `~/workspace/agent-fabric` | `~/workspace/galaxy-brain` | on confirmation |

Naming rationale, so the decision survives the session: `galaxy` alone collides with Ansible
Galaxy; `brain` is ungooglable; `gb` is two keystrokes, currently unclaimed in this fleet's
PATH, and the dead Go build tool of the same name has been archived for years. "Galaxy Brain"
as prose name is distinctive, memorable, and self-deprecating in exactly the fleet's house
voice — the brand work (PHASE 2, BRAND.md) will decide how far to lean into the meme
provenance; that is a creative decision, not a naming one.

## 2. What deliberately does NOT rename at execution (live identifiers, deferred)

Same discipline as the agent-fabric→skein rename: a rename must never break a running fleet.

* **State dirs** `~/.fabric` on laptop/host-f/host-e — the daemons run out of them now.
  Code gains `GB_STATE` (falling back to `FABRIC_STATE`, then `~/.gb`, then `~/.fabric`);
  physical migration is a separate, per-machine, stop-the-daemon act, not part of the rename.
* **Env vars** `FABRIC_*` — new `GB_*` names win, `FABRIC_*` accepted with a deprecation note
  in docs. Removal is a post-1.0 breaking change, CHANGELOG material.
* **Bus wire vocabulary** (`fab` event key, `runner/<name>` sources, event state names) — the
  bus is append-only and replayed forever; history keeps the old shapes no matter what we do,
  so readers keep accepting them permanently. New events keep the current wire vocab at v1;
  a wire-vocab rename would fork the fold for zero user value.
* **Windows live bits** — `ProgramData\agent-fabric`, the `fabricd` scheduled task + launcher,
  the firewall rule display name, `C:\ProgramData\fabric-repos\` convention. Renamed only by a
  deliberate re-run of the (renamed) install scripts on the box, after the fleet is on renamed
  binaries.
* **Bearer token, fingerprints, admitted-peers, runner names** (`host-e`, `host-f`,
  `laptop`) — machine identity, untouched.

## 3. Cross-repo coordination (ANSWERED by sett-80, 2026-08-21)

The trio map, one anatomy across three repos — **Galaxy Brain** (the mind that thinks),
**Brainstem** (sett/cockpit — the involuntary system that keeps the body running; slug
`brainstem`, CLI `cockpit-*` → `stem-*`, daemon `stemd`), **Mind's Eye** (perch — what the
mind sees; slug `minds-eye`, package `mindseye`, CLI `eye`). Shared NAMING metaphor is
deliberate; shared VISUAL identity is forbidden (PROJECT-STANDARDS template-sameness rule) —
each session picks palette/face independently and we compare side by side before shipping.

**Ownership correction (sett-80 checked both their repos):** `bin/fab` and `agentfabric/tui/`
are THIS repo's, owned by this repo's own tui-branch session — the deploy-stamp interlock is
internal, not with sett. Before executing §4, confirm the tui branch has no unmerged work
(it had none on 2026-08-21) or coordinate with that session if it is live.

**The one real cross-repo coupling:** `sett.yaml:20` declares `fabric: ">=0.1.0-phase1"`.
Agreed: the key renames to **`galaxy-brain`**, version string shape unchanged
(`>=0.1.0-phase1` until the version itself changes). sett-80 lands that in the same window
as my §4 step 5.

**Sequencing agreed both sides:** rename FIRST, then the brand/docs legs write the new name
once; both sessions run rename-independent legs (hygiene, sweep, ergonomics) meanwhile.
Whoever hears the operator's confirmation first relays to the other rather than assuming.

## 4. Execution sequence (after confirmation; est. one focused session)

1. Freeze: confirm sett's tui branch is merged to main or explicitly deferred; run full suite.
2. Mechanical rename in one commit: `git mv agentfabric galaxybrain`; `bin/fabric`→`bin/gb`,
   `bin/fabricd`→`bin/gbd`, `bin/fabric-mcp`→`bin/gb-mcp` (shims for old names kept for one
   release, printing the new name); imports + entrypoints swept; install.sh/install.ps1
   `--only` vocab and stamps updated; `GB_*` env fallbacks added.
3. Tests green (852+ tests), `tests/install_guard.sh` green with the new binary names.
4. Docs identity sweep: README, docs/, PLAN/PROPOSALS headers — prose name Galaxy Brain,
   command examples `gb ...`. (Full README/doc rewrite is PHASE 2's job; this step only makes
   the rename coherent, not beautiful.)
5. GitHub repo rename (`gh repo rename galaxy-brain`) — **then immediately reset `origin` to
   `https://github.com/craigjmidwinter/galaxy-brain.git`**: `gh repo rename` rewrites origin
   to the SSH URL, which fails in headless sessions (measured; recorded in memory). The old
   `skein` and `agent-fabric` URLs both keep redirecting.
6. Local dir rename `~/workspace/agent-fabric` → `~/workspace/galaxy-brain` — LAST, in a
   session-coordinated window (this session's cwd, the tui session's worktree, cockpit briefs
   and plans key off the path). May be deferred separately if the tui session is mid-flight.
7. Redeploy: laptop (`--only gb,gbd,gb-mcp`), host-f, host-e (task 14 procedure); verify
   three fresh `runner-health` events; update memory files + cockpit brief.

## 6. HELD steps (fleet-cutover — do as ONE deliberate coordinated act)

Done in-repo; these remain, all fleet-affecting or hard-to-reverse, best batched after the
Phase-2 doc rewrite so the repo isn't renamed then immediately re-documented:

* **Push + GitHub repo rename.** Push `main`, then `gh repo rename galaxy-brain`, then
  IMMEDIATELY reset origin to HTTPS (`gh repo rename` rewrites it to SSH, which fails headless
  — recorded in memory). Redirects from `skein`/`agent-fabric` persist.
* **`sett.yaml` key** `fabric:` → `galaxy-brain:` — sett-80 lands this on my ping (agreed).
* **Local dir** `~/workspace/agent-fabric` → `~/workspace/galaxy-brain` — LAST, coordinated:
  the `.git` is SHARED with the tui session's sibling worktree `~/workspace/agent-fabric-tui`,
  and `tests/install_guard.sh:7` hardcodes that sibling path. Rename needs both sessions quiet.
* **Fleet redeploy** (laptop, host-f, host-e) onto `gb`/`gbd`/`gb-mcp`. **GOTCHA — host-e:**
  the deployed box has a scheduled task literally named `fabricd` running the OLD binary. The
  renamed `install-service.ps1` now registers a task named `gbd`; running it does NOT remove the
  old `fabricd` task, so both would run and double-bind :8787. The redeploy MUST first
  `Unregister-ScheduledTask fabricd` (and remove the old `~/.local/lib/agentfabric` tree + old
  `~/.local/bin` shims) before/at the `gbd` registration. Same on the laptop: the live nohup
  `fabricd` (PID 88318) keeps running until deliberately stopped and relaunched as `gbd`.
* **Deferred-live-identifiers still on old names by design** (see §2): launchd Label
  `com.midwinter.fabricd`, systemd unit `fabricd.service`, Windows firewall rule
  `agent-fabric fabricd (LAN)`, MCP tool names (`fabric_health` etc. — external clients bind
  these strings), `~/.fabric`/`~/.cockpit` state dirs, `ProgramData\agent-fabric`. Rename these
  only as separate, individually-justified acts post-cutover.
* **Cockpit briefs/plans + memory** reference `fabric`/`agent-fabric` — update in the cutover.

## 5. Blast radius honestly stated

`fabric`/`fab` appear in: this repo (code, 14 docs, install scripts), three machines' deployed
trees + shims, the cockpit's plans/briefs (`agent-fabric.yml`, briefs/agent-fabric.md), the
MCP server registration name, memory files, and muscle memory. The map above renames the
repo-owned set completely, migrates the deployed set by redeploy, and leaves the append-only
history untouched. Anything not in §1/§2 that turns up mid-execution gets added to §2's
deferred list rather than improvised.
