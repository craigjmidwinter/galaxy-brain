# Contributing

**Read [`README.md`](README.md) first, then run the suite.** That is the whole
onboarding:

```
CC_COCKPIT_STATE=/tmp/brainstem-trial ./bin/stem-install --check   # exit 0
./run-tests.sh                                                     # ends "all green — N suites"
```

Neither needs a network, a tty, a live fleet, or `install.sh`.

**`AGENTS.md` is NOT a contributor guide.** It is the operating charter for one
long-lived session that drives a live fleet on the author's machine, and its
own header says so. If you are working *on* this repo rather than *as* the
Conductor, acting on it will send you to type into other people's terminal
sessions. Your brief is this file, `README.md` and `docs/`.

## What a change needs

- **A test that fails without it.** Every executable in `bin/` carries a hidden
  `--selftest`; `./run-tests.sh` discovers them by globbing rather than from a
  list, so a new tool is covered as soon as it has one.
- **Green on `./run-tests.sh`**, which is also what CI runs.
- **A commit message that says what was measured.** The convention here is that
  a message records the defect, the evidence, and what was ruled out — not just
  the change. `git log` is the design record for this project.

## What tends to get sent back

- **A check that cannot fail.** If your test passes when the code is mutated,
  it is not a test. See [`docs/PROBES.md`](docs/PROBES.md) — it is short, and
  every rule in it was found by breaking it.
- **Editing a fixture so it agrees with the code.** `fixtures/` is evidence.
  Re-capture with `fixtures/capture.py`, which records provenance and a hash;
  `fixtures/check_manifest.py` verifies them.
- **Widening a claim in the docs without widening what checks it.**
  `docs/CLI.md` is generated, `docs/ENFORCEMENT.md`'s file:line references are
  resolved against the source, and the README's suite count is compared to the
  run. All three fail loudly rather than drift.

## Style

Python 3 stdlib only — nothing is vendored, and a dependency needs an argument.
Match the surrounding code, including its comment density: comments here carry
the measurement that produced the line, and that is deliberate.

## Reporting a vulnerability

See [`SECURITY.md`](SECURITY.md) — not a public issue.
