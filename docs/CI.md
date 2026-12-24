# CI: every cell, what blocks, and why

One workflow, `.github/workflows/ci.yml`, runs the test cells. It runs on GitHub-hosted runners on every push to
`main`, on every pull request, and when `release.yml` calls it. Every layer runs in every cell and there are **no path filters on tests**: a change passes only
if the layers it could break were built. This page lists the cells, the steps in each, the steps that do not
block, why, and what would make each one block. It describes the workflow as it is; it does not change it.

**Every hosted job is gated.** Each job in `ci.yml` and `pages.yml` carries a job-level `if:` that lets it run only in a
public repository or on a manual run (`workflow_dispatch`), so a private copy of this tree creates skipped jobs, never
billed ones. `tools/workflow_gate_test.py` (the `docs` job) fails on a job without the gate.

**What "blocking" means here.** A step is blocking when its failure turns its job red, which turns the workflow
run red. A step with `continue-on-error: true` can fail without that. Whether a red run also stops a merge is a
repository setting (branch protection) that is not in this tree, so this page cannot say; it says only what the
workflow itself does. Steps marked `if: !cancelled()` are still blocking: that condition only makes them run even
after an earlier step failed, so one red layer cannot hide whether the others are green.

## The cells

| cell (job) | runs on | what it is | blocking? |
|---|---|---|---|
| `suite`, ubuntu 3.12 | `ubuntu-latest`, Python 3.12 | all three layers, plus every check below | **yes** |
| `suite`, ubuntu 3.14 | `ubuntu-latest`, Python 3.14 | the same, minus the 3.12-only steps | **yes** |
| `suite-py38` | `python:3.8-bookworm` container | the 3.8 floor: the three layers and the boundary gate. In a container because `setup-python` no longer installs 3.8 on `ubuntu-latest` | **yes** |
| `lint` | `ubuntu-latest`, Python 3.13 | `ruff` over galaxy-brain and minds-eye | **yes** |
| `docs` | `ubuntu-latest` | every relative link in the current docs resolves (and the checker is proven to fire first) | **yes** |
| `surface` | `ubuntu-latest`, 3.12 | `docs/SURFACE.json` matches the code; and the release rules against the last tag | **yes** |
| `f3` | `ubuntu-latest`, 3.12 | no private infrastructure ships: nothing beyond `tools/f3-baseline.json`; the release-candidate check's own fault test | **yes** |
| `minds-eye-brand` | `ubuntu-latest`, 3.13 | the brand contrast ratios and the derived rasters | **yes** |

**No hosted macOS or Windows cell (2026-12-03, a cost ruling).** macOS runs from `mac.yml` (below, maintainers only). The one
Windows job in Actions is none: Windows is covered by the Windows job scripts, run as galaxy-brain jobs on a real Windows host, and its
record is [WINDOWS.md](WINDOWS.md).

**`mac.yml`, the macOS suite on a maintainer's Mac (development repository only).** It and
`tools/mac-ephemeral-runner.sh` are left out of the public tree (`.gitattributes` export-ignore): a public
repository carries no self-hosted job. Its only trigger is `workflow_dispatch`, so nothing, not even
`release.yml`, can start it. One job, on `runs-on: [self-hosted, macOS, gb-mac]`, runs the three layers and the
boundary gate with `contents: read`, no secrets, a scratch `HOME` and tmux socket dir under `$RUNNER_TEMP`, and a
last `if: always()` step that empties `$GITHUB_WORKSPACE` and `$RUNNER_TEMP`. The runner is started by hand with
`tools/mac-ephemeral-runner.sh`: it refuses below 20 GiB free, reads the registration token from stdin, registers a
one-job (`--ephemeral`) runner with only those three labels, runs it in the foreground, and deletes its folder.

Three more workflows are not test cells. `pages.yml` publishes `site/` when its paths change and skips (it does not
fail) when Pages is not enabled for the repository. `release.yml` runs on a `v*` tag: it checks the tag against
`VERSION` and `CHANGELOG.md`, then runs this whole workflow (`needs: ci`), and publishes only if every job above
passed.

## Which steps run in which `suite` cell

All of these are blocking. There are two cells, both ubuntu; "3.12" is one of them.

| runs in | steps |
|---|---|
| both | galaxy-brain tests; brainstem `run-tests.sh`; minds-eye tests; the example client answers an ask over HTTP; install then uninstall byte-identical; no fleet jargon in install and preflight output; prerequisite hints name the distro's package manager; route drift, stemd against `API.md`; peer-creds file name parity, stemd against gbd; the operator console stays read only; the console accessibility check; boundary gate, proven to fire; boundary gate, the real tree |
| both (Linux-only steps) | the brainstem example client; the local key holder answers an ask (`stem-answer-sign`); the README quickstart runs as written; the I1 systemd check's own selftest; the eye probe on a private tmux server; the console's node model and demo render; the console against a throwaway stemd |
| 3.12 only | brainstem over the tcp control transport (the Windows control path, guarded without a Windows runner; one cell is enough) |
| 3.12 only | the Windows ratchet's own selftest |

`suite-py38` runs a shorter list on purpose: the three layers and the two boundary-gate steps.

## What does not block, and why

Nothing in `ci.yml` is `continue-on-error` now. The non-blocking steps were all in `suite-windows`, removed on
2026-12-03.

## The Windows ratchet

`tools/windows_ratchet.py` and `tools/windows-baseline.json` stay: the ratchet's rule (fail only on new breakage,
the baseline only shrinks) is how the Windows job scripts' results are read, and its own selftest still runs in
the 3.12 cell. The baseline lists brainstem `boundaries`, `capture`, `check_manifest`, `fixtures`, `gen-cli`,
`stem-steward` (6 suites); galaxy-brain at most 0 failures; minds-eye at most 0; the boundary gate may fail
(`boundary.may_fail` is true). The open work is the katra task `windows-portability-of-brainstem`.

## The Windows gate

One command runs every layer on a Windows host and applies the ratchet. Run it from a checkout root, by hand:

```
powershell -NoProfile -ExecutionPolicy Bypass -File tools\windows_gate.ps1 [-Sha <sha>] [-Baseline <json>]
```

It runs the galaxy-brain suite (`tools/check_windows_gb_suite.ps1`), brainstem's `run-tests.sh` under Git Bash,
the minds-eye tests and the boundary gate, with scratch state. Logs go to `%TEMP%\gb-windows-gate\<sha>\`.
The last line is `WINDOWS-GATE PASS <sha>` (exit 0) or `WINDOWS-GATE FAIL <sha>` (exit 1). A galaxy-brain run
that is deferred (exit 3) is a failure, not a pass. `-Sha` must name the checked-out commit.

A fresh box is prepared once, as a standard user, with `tools/ec2_windows_bootstrap.ps1` (Python 3.12 from
python.org's NuGet package, so no MSI, and psmux 3.3.8, both pinned by sha256; Git must already be there).

The epic branches also ran it as a self-hosted Actions job (`windows-gate`); that job is not on `main`, because a
public repository carries no self-hosted job. The direct run on the Windows box is the gate of record.

## When a cell is red

A failing cell gets the layer fixed. A cell is never dropped, and never made non-blocking, because it fails:
cells are trimmed only for cost, by a ruling that names the cost (the rule written at the top of the `suite` job).
