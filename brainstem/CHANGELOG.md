# Changelog

Notable changes from before the three layers became one repository; releases since then are in the root
[CHANGELOG](../CHANGELOG.md). It is organised by date, and `git log` is the
fuller record. Commit messages here carry the measurement that produced the
change, deliberately.

## Unreleased

### 2026-09-27

**Added**

- **Declared layers** (monorepo M1; the OSS steward's ruling on `[ask:20260927-f1937c]`,
  option A):
  - A repo may commit `.stem/projects`. A cwd inside a declared path then
    keys `remote#path`, and its view holds both that key and the bare
    `remote`, narrowest first.
  - Skill precedence is layer project > root project > agent > node.
  - Root/layer collisions are materialised and reported for both harnesses.
  - Both tools gain `--root` for writing the repo-wide key, and `rekey
    --from/--to` for the monorepo's orphans. Rekey writes copies and keeps
    the old rows.
  - A repo with no `.stem/projects` keys exactly as before.
- `stem-memory`: searchable memory in project, agent and node scope, stored in
  local SQLite FTS5 with Porter stemming.
  - Every result is labelled with its scope, writer and age. Memories are
    unioned, never shadowed.
  - Memories that share a subject and disagree are reported as a conflict,
    with no winner picked.
  - Exit `2` means every scope was searched and nothing was found; exit `4`
    means at least one scope could not be searched.
  - No network access. A backend that is not named is never imported.
- `stem-skill`: agent-authored skills go through stage, then admit (pinned
  by hash, attributed, recorded on the bus), then materialise.
  - Node-scope skills are copied into `~/.claude/skills` and
    `~/.agents/skills`; project-scope skills into the repo's
    `.claude/skills` and `.agents/skills`. These are the locations each
    harness's published docs name, measured on codex-cli 0.154.0 with
    `codex debug prompt-input`.
  - Codex also loads `~/.codex/skills` and `<repo>/.codex/skills`. The
    detector watches those too.
  - Agent-scope skills are never copied into a harness directory.
  - A narrower scope wins in Brainstem's own surfaces, and the generated
    index is gated by `index --check`. Neither harness implements that
    rule: on a name collision Claude Code runs the personal copy, and Codex
    lists both. The collision report states which way each harness goes.
- A skill detector runs inside `stem-sweep` on every run, stand-down
  included. It reports `skill-unadmitted` and `skill-drifted` once per
  finding.
- `docs/SKILLS-AND-MEMORY.md` is the spec. `docs/ENFORCEMENT.md` gains 17
  rows: 11 code, 3 detector and 3 charter. Of those, memory adds 5 code and 1
  charter; skills add 6 code, 3 detector and 2 charter.

**Fixed**

- `stem-board pin --kind K "TEXT"` and `stem-ask SESSION --flag X "TEXT"`
  died with "unrecognized arguments" on Python 3.12. They now use
  `parse_intermixed_args`.
- `docs/gen-cli.py --check` now accepts argparse layout differences between
  Python versions. The file is generated on CI's Python 3.14; fabric runs
  3.12.3.
- `stem-notify`: the notification title and the `--once` ack now read the
  ask's `project` field. Before, every title read `cockpit: ?`.


### 2026-08-26

**Fixed**

- The home-label read now takes the current `@mindseye-home-session` first and
  falls back to `@perch-home-session`, in all three places that read it
  (`install.sh`, `PANE_FMT`, `stem-codex-hook`). A precondition for the
  migration's step 2: `install.sh` would not have failed, it would have fallen
  back to `#S` — exactly the value the 2026-08-19 nudge-gate fix exists to stop
  using. Measured first: one live pane still carries only the legacy name.

**Added**

- `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `READINESS-REPORT.md`,
  `branding/BRAND.md`.

### 2026-08-25

The long day. 76 commits; the branch `fix/pane-log-identity-collision` merged
as `a006594`.

**Fixed**

- **Pane-log identity collision.** `survey()` did not return a stable identity,
  and `_ID_SAFE` stripped the sigil, so a window id and a pane id sharing a
  number named the same log file. Two sessions wrote one file while a reader
  keyed on the other id saw a frozen log and reported a stall on a healthy
  session.
- **Pipe health is the artefact, not `#{pane_pipe}`** — a flag that says
  *something* is piping, never that our pipe is writing the file we tail. Three
  live panes reported healthy over logs eight days cold.
- **An idle pane is not a broken pipe.** The first version of the above read a
  gap between two ancient timestamps as a fault and repaired seven sessions on
  every cycle, indefinitely. A cold log is evidence about the pipe only while
  there is *recent* output it should have received.
- **A stopped reader no longer reads as a stalled session.** `survey_loop` had
  no exception handler and is the only reader of every pane log; one raise
  ended it silently and every working session then drifted towards `stalled`.
- **`stem-send` no longer swallows flags after the session name.** `stem-send
  devlog --file X` parsed cleanly and typed `--file X` at the session, exit 0,
  reporting success. Five messages were lost to it.
- **`install.sh`**: stopped deleting a skill link it could not replace; the
  hook merge is atomic; an unterminated marker block no longer eats the rest of
  the user's rc; file modes are preserved.
- **`classify()`** strips SGR at its own door — an undocumented precondition
  held only by luck.
- Six stale `file:line` references in `docs/ENFORCEMENT.md`, the document whose
  whole claim on the reader is that they resolve.
- CI on ubuntu: a launchd plist's absolute paths are a macOS fact.

**Added**

- `docs/PARITY.md` — a recorded Codex run against `codex-cli 0.149.0`. It
  disproved a standing report that every idle Codex pane was undeliverable.
- `docs/PROBES.md` — how to write a probe and an alarm here.
- A first success reachable from a clean clone with no install, and the README
  renamed from the dead `sett` name.
- `stemd` reports when it is running older code than is on disk.
- Suite grew from 16 to 30, including hermetic tests for `install.sh`,
  `fixtures/capture.py` and `fixtures/sample_cadence.py`, and three probes that
  induce a defect rather than observe health.

### 2026-08-21

Renamed to **Brainstem** (from `sett`, and `cc-cockpit` before that). The
marker strings written into installed rc files were deliberately NOT renamed —
they are an installed-file format, not a name.

### 2026-06-18

First commit.
