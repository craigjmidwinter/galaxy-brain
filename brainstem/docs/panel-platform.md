# Panel Platform — design spec (v0, 2026-10-18)

## Vision
me.example.com (the "overview" home) becomes a **federated platform of per-project panels**, each
**authored and owned by that project's agent**. Agents share a standard capability layer; each panel's
content is specific to its job. Substantive deliverables ("artifacts") stop dying in panes/repos/chat —
they persist with their project and surface on the home.

## Core model: FEDERATED, not centralized
- **Artifacts are project-owned.** They live in the project's own space; the home never holds them.
- Each panel exposes a **standard manifest** the home can read.
- The home **aggregates**: reads every panel's manifest, rolls new artifacts + open asks + blocked items
  into a **daily digest** and a cross-project view. Same shape as the event bus (emit locally, federate up)
  and the existing jobs→overview JSON island.
- The standardization is the **contract** (publish / index / expose / render), NOT a central database.

## The artifact primitive (brainstem, Phase 1 — BUILD FIRST)
A `stem-artifact` CLI, consistent with the other `stem-*` tools in `bin/`:
- `stem-artifact publish <file> --title T --kind KIND [--summary S] [--project P]`
  - KIND ∈ {report, analysis, dashboard, snapshot, decision, doc} (extensible).
  - Copies/records the file into the project's artifact store and appends a manifest entry.
  - Prints `[artifact:<id>]` (id = date + slug), like `stem-ask` prints `[ask:...]`.
  - `--in-place` indexes the file where it lives (inside the project) instead of copying it. The entry
    records `source` (root-relative), `source_commit` (last commit touching it, `""` if untracked) and
    `sha256` at publish, so "changed since published" is computable from the manifest. Publishing the
    same source again UPDATES its entry: same id, `version` + 1. The bus event is unchanged (the five keys).
- `stem-artifact list [--project P]` — the manifest as a table.
- `stem-artifact show <id>` — metadata + path.
- **Store location:** the project's own space. Default `<project-root>/artifacts/` with the file + an
  `index.json`; for an agent whose durable store is katra, allow `--store katra` so katra entries ARE the
  artifacts (minimal new infra — operator-b already writes there). Resolve the project from cwd/session, like plans.
  *As built (noted 2026-11-30):* `--store` takes a directory, absolute or relative to the project root
  (default `artifacts/`), so a katra-backed project passes e.g. `--store katra/articles`; there is no special
  `katra` value (`bin/stem-artifact`, its selftest uses exactly that path).
- **Manifest schema** (`artifacts/index.json`, grow-only, git-backed = versioned + reversible; copy mode appends, an `--in-place` republish updates that one entry, nothing is removed):
  ```json
  { "artifacts": [ {
    "id": "20261018-willow-exec-assessment",
    "title": "Willow Toolbox — executive assessment",
    "kind": "report",
    "project": "willow-toolbox",
    "author_session": "my-project",
    "created": "2026-10-18T15:40:00Z",
    "updated": "2026-10-18T15:40:00Z",
    "summary": "one line",
    "path": "artifacts/20261018-willow-exec-assessment.md",
    "version": 1
  } ] }
  ```
- Publishing emits a `artifact-published` event on the bus (so the Conductor + sweep see it), carrying the
  derived fields only (id, title, kind, project, summary) — never the body.
- **Then it pushes** (2026-11-10, the infrastructure owner's design answers): a project listed in the fleet's push config
  (`~/.config/fleet/artifact-push.json`, the infrastructure owner's, read on every publish) has its complete index pushed to
  Overview by the pinned `artifact-push` client, with the token from a 0600 file in the child's env only. Only
  from that project's configured root, never under half the last pushed count, never failing the publish; a
  failure appends `artifact-push-failed` (project, artifact id, fixed reason). `--no-push` or
  `STEM_ARTIFACT_PUSH=0` skips it. Details: `stem-artifact`'s docstring.

## Home aggregation (overview / me.example.com, Phase 2 — after Phase 1)
- Overview discovers each panel's manifest (a registry of panel → manifest path/endpoint; start with a
  config list, same spirit as the runner list).
- **Daily digest**: the sweep (or an overview cron) rolls up, once a day: artifacts published in the last
  24h, open asks, blocked-on-the-operator items — into a "Daily Report" card on me.example.com, newest first,
  grouped by project. Optional one morning notification via stem-notify.
- Cross-project "Reports" view: the full artifact index across panels, filterable by project/kind/date.
- Only DERIVED manifest fields cross to the home; the artifact body is fetched from the project on click.

## Panels, rich components, self-improvement (Phase 3 — design now, build later)
- Each panel is an agent-authored page/component set rendered by the home **in isolation** (sandboxed
  iframe + CSP + a declared data interface — the model claude.ai artifacts already use). One panel's
  component cannot break another or the home.
- Agents author arbitrary visualizations (not fixed widgets) for their domain.
- **Self-improvement guardrails:** panel/component edits are git-backed, **versioned and reversible**; a
  panel renders its last-known-good version, a bad revision rolls back; the host validates a panel against
  the contract before promoting a new version.

## Phasing
1. **Phase 1 (this build):** `stem-artifact` primitive + manifest schema + `artifact-published` event, in
   brainstem, with tests (`./run-tests.sh` stays green). Make operator-b's forthcoming exec assessment the first
   real artifact.
2. **Phase 2:** overview aggregation — manifest discovery, the daily digest, the Reports view on
   me.example.com.
3. **Phase 3:** agent-authored rich components + the sandbox/render host + self-improvement/versioning.

## Build rules
- Match brainstem conventions; keep `./run-tests.sh` green; work on a branch; do NOT deploy.
- Report the spec + the Phase-1 plan to the Conductor BEFORE large changes; hold anything that touches the
  live fleet or overview for the operator. Phase boundaries are review checkpoints.
