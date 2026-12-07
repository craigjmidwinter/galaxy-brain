# Brainstem — readiness report

**2026-08-31, at the local candidate `e6d182a`** (this docs-only commit sits on
top of it and changes no measured number). Every number here is reproducible
FROM THIS WORKING TREE with the command beside it — NOT from a clean clone,
which is the ordinary promise of this document and is suspended until the
candidate is pushed: `git clone` fetches remote `7b9b9a5`, whose library holds
17 fixtures rather than the candidate's 19, so the reproduce block below
answers for the remote and not for the numbers in this report.

THE BASIS MOVED AND THE COUNTS MOVED WITH IT, said plainly because the previous
header dated every number to snapshot `9befbb5` — which predates the two Codex
first-run fixtures and their guards, so the 19-fixture and 38-suite rows below
were never true of it. THE CANDIDATE IS UNPUSHED AND CI HAS NEVER RUN ON IT:
the CI row names remote `7b9b9a5`, which is the newest commit CI actually
verified, and it will keep naming it until a candidate push is separately
authorised. That is the point of this document: it makes
the repo *checkable* rather than asserted, and a claim you cannot re-run is a
claim you should not take.

## Reproduce it

```
git clone https://github.com/craigjmidwinter/galaxy-brain.git
cd galaxy-brain/brainstem
CC_COCKPIT_STATE=/tmp/brainstem-trial ./bin/stem-install --check   # exit 0
./run-tests.sh                                                     # 38 suites
```

Neither touches anything on your machine. `install.sh` is a separate, later
decision and nothing above needs it.

## What is measured

| claim | value | how to check |
|---|---|---|
| suites green | 38 | `./run-tests.sh` |
| commands documented | 21 | `python3 docs/gen-cli.py --check` |
| fixtures verified against their hashes | 19 | `python3 fixtures/check_manifest.py` |
| CI | green, macOS + ubuntu, at remote `7b9b9a5` — NOT the candidate | `.github/workflows/tests.yml` |
| dependencies | none — Python 3 stdlib only | `grep -r import bin/` |
| licence | MIT | `LICENSE` |
| first success from a clean clone | exit 0, no install | the block above |

The suite needs no network, no tty and no live fleet. The one exception is
named in `run-tests.sh` itself: `stem-events --selftest` also replays
`~/.cockpit/events.jsonl` when it exists, read-only and cursor untouched,
because one assertion is only worth anything against a real distribution.

## What is enforced, and what merely asks

From [`docs/ENFORCEMENT.md`](docs/ENFORCEMENT.md), which is written from tracing
the source with file:line and is deliberately unflattering:

- **27 rules enforced by code** — a program refuses, raises, or makes the bad
  state unrepresentable.
- **5 detectors** — nothing stops it; a violation lands on the bus afterwards.
- **12 charter-only** — prose in a role prompt. An agent may simply not follow
  it and nothing will notice. This includes "RFC1918 only", which is a property
  of the network and not of any code here.

Those three numbers are checked against the document by
`bin/stem-install --selftest`, so this table cannot drift from it silently.

## Harness parity

[`docs/PARITY.md`](docs/PARITY.md) records a real run against `codex-cli
0.149.0`: **10 probes pass, 1 qualified, 2 unmeasured.** Unmeasured is never
scored as passed. The qualified one is stated in full because it carries a
condition on the interchangeability claim: harness detection is the
`@stem_harness` stamp, never the running command, so a Codex pane started by
hand reads as Claude and holds. It fails safe, not open.

## What is NOT proven

Stated because a readiness report that only lists strengths is an
advertisement.

- **The fleet loop has never been verified from a cold clone by anyone but its
  author.** `stem-status` printing a row per live session needs real tmux
  sessions with agents in them. Described in the README rather than promised.
- **Two Codex states are unmeasured** — working and dead in a live session
  rather than from a fixture. Dialog was measured on 2026-08-31 and is now
  PARITY.md rows 10 and 11. A Codex session *driving* the fleet is
  undescribed and unmeasured; `AGENTS.md` says so.
- **`stem-codex-hook` has unit coverage but has never been exercised by a real
  Codex session emitting real events.**
- **The ubuntu CI job checks strictly less than the macOS one.** A launchd
  plist's absolute program paths are a macOS fact, so that check is scoped to
  darwin — announced at runtime, and guarded so a glob matching nothing cannot
  read as a clean run. Green on both platforms means different things on each.
- **Two fixture families are stale**: `fixtures/events/one-per-kind.jsonl`
  holds 21 event kinds against 47 seen live. Refreshing needs a human privacy
  review first, because captures are verbatim.

## How defects get found here

Mostly by mutation: apply a one-line change to a guard, run the suites, and
record whether anything goes red. A survivor is an untested guard. Several
checks in this repo were found to be incapable of failing that way, including
one whose entire job was to stop coverage vanishing quietly and which had
silently stopped running.

[`docs/PROBES.md`](docs/PROBES.md) is the resulting operating rule for probes
and alarms — including that a probe advancing time in units larger than the
interval it guards can never test that interval, and that an alarm must be
proven silent before it is proven able to speak.

## History

179 commits since 2026-06-18. Renamed from `sett` (and `cc-cockpit` before
that) on 2026-08-21; the old names survive only in the rename note in
`README.md` and in fixture provenance strings, which are evidence and are not
edited.
