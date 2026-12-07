# Working papers

Design deliberation, plans, and proposals. **These are not documentation** — they are the
record of how decisions were reached, kept because the reasoning behind the strangest guards in
this codebase is often only written down here.

Read `../CONTRACT.md` for the interface, `../CONCEPTS.md` for the model, and `../../README.md`
for what the project is. If one of these papers disagrees with the contract or with the code,
**the paper is out of date** — it records what was proposed, not necessarily what shipped. They
are not revised to match later decisions, because a proposal edited after the fact stops being
evidence of anything.

Nothing here is published: GitHub Pages serves `site/`, not `docs/`.

## What is in here

| file | what it records |
|---|---|
| `PLAN.md` | the original build plan. **D-numbers cited throughout the codebase and docs point here.** |
| `PLAN-RENAME-GALAXY-BRAIN.md` | the `skein`→`agent-fabric`→Galaxy Brain rename, and the live identifiers deliberately left on old names |
| `PLAN-STANDARDS-PASS.md` | the pass against `PROJECT-STANDARDS.md` |
| `OPEN-QUESTIONS.md` | OQ-numbered questions, answered and open |
| `ARCHITECTURE-RATIFIED.md` | the ratified architecture, as agreed |
| `COCKPIT-REBUILD-INPUTS.md` | inputs handed to the cockpit rebuild |
| `PROPOSALS-OQ1-3.md` | **measured facts about the real machines are cited from here** (§0), not just proposals |
| `PROPOSALS-*.md` (12 more) | one paper per design question: admission envelope, cold start, conductor, fab-up, fabric TUI, onboarding, pilot migration, project conductors, project manifest, sleep failover, transport rendezvous, UX |

Two of these are load-bearing for citations rather than history — `PLAN.md` (every D-number)
and `PROPOSALS-OQ1-3.md` (every measured hardware fact). Moving or renaming either means
rewriting citations across `docs/`, `galaxybrain/`, and `install/`.
