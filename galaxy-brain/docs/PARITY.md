# Galaxy Brain — harness parity

> Commit ids cited on this page are from the private development history. The public repository starts from
> a single snapshot commit and does not contain them; they stay as references to when a thing was measured
> or fixed.

The operator: *"what needs to be proven is that I am able to hop into a Claude code or codex session
via fab and have the same level of functionality that I do currently."*

Run: `python3 tests/parity_check.py`. A parity verdict needs both agent CLIs installed: with one missing it
still runs (exit 0) and grades every per-kind probe `UNMEASURED`, claiming nothing from the other column. It is
**not** part of `unittest discover` — it reports a measurement, not a pass the suite owns.

## What parity means HERE, which is not what it means for the TUI

`minds-eye/docs/PARITY.md` answers that question for a pane: probes typed at a live session,
graded against a direct attach. Galaxy Brain has no pane. Its interchangeability claim is about
the **fabric treating the two agent kinds equivalently**, so the probes ask different questions:

* the registry's three asserted facts about a kind — binary, invoke form, auth probe — are true
  of the **real CLI**, not just of a stub;
* the kind's own health payload is accepted by the kind's own placement judge (the round trip a
  runner and a conductor actually perform on each other);
* the refusals are symmetric: an absent binary and unmeasured health are refused for either
  kind, each naming the fix, and neither refusal quotes a credential.

## The grading rule, borrowed deliberately

A probe is a parity failure only when the two kinds **disagree**. Taken from minds-eye
CONTRACT §5.2, because the alternative produces false alarms — three of its first probes
"failed" and failed identically without the workspace, so nothing had been lost.

| verdict | meaning |
|---|---|
| `PARITY` | both kinds agree, and it worked |
| `SAME` | both agree, and it failed — the probe or the environment is at fault, not harness support |
| `BROKEN` | the kinds disagree: one can do it, the other cannot |
| `UNMEASURED` | a precondition is missing (a CLI not installed), so no claim is made |

## codex installed on host-d — 2026-08-28, and a second false signal

**The operator authorised installing codex on `host-d`; authentication is his, and was not touched
here.** That split is deliberate and is the same one this harness's own probes enforce: an
absent binary and unmeasured health are refused separately, and neither refusal quotes a
credential. Nothing in this section read or wrote `~/.codex/auth.json`; the auth state below
comes from the runner's own `/api/health` payload.

```
npm install -g @openai/codex@0.149.0
where codex   -> C:\Program Files\nodejs\codex.cmd
codex --version -> codex-cli 0.149.0
```

Pinned to `0.149.0` rather than the current `0.150.1` **on purpose**: it is the version the
darwin run below was measured against, so a Windows disagreement is a platform finding rather
than a version difference. Version drift is a separate question and deserves its own run.

**State of that machine now — this is what the operator is being asked to act on:**

| | binary | auth |
|---|---|---|
| `claude` on host-d | present | present (`credentials-file`, subscription max) |
| `codex` on host-d | **present** | **absent** (`~/.codex/auth.json` does not exist) |

### The pre-auth run found a second defect, and it manufactured a BROKEN

Run before authenticating, precisely because a binary-present/auth-absent state is where a
*false* `BROKEN` would hide — the mirror of the false `PARITY` fixed earlier the same day. It
found one:

```
BROKEN  recorded invoke flags exist in the real CLI
        codex False checked codex exec: MISSING --skip-git-repo-check,
                    --dangerously-bypass-approvals-and-sandbox
```

**Both flags are present in that CLI**, at that version, on that box — `codex exec --help`
from a shell shows them. npm installs `codex` as `codex.cmd`, and `subprocess.run(["codex",…])`
on Windows goes through `CreateProcess`, which appends `.exe` and will not resolve a `.cmd`
shim; the call raised, a bare `except` swallowed it, and every flag read as absent. `claude`
was unaffected only because of how it happens to be installed there — so the harness was
measuring **installation method** and calling it parity.

Fixed in `51c80f8`: resolve through `shutil.which` first, and return `(text, why_not)` so the
caller records `COULD NOT READ … --help` instead of a flag list. Same habit as the grading
bug — a missing precondition falling through into a verdict — and the inverse outcome.

| host-d run | passed | broken | same | unmeasured |
|---|---|---|---|---|
| codex absent, before the grading fix | 14 | 0 | 0 | 0 |
| codex absent, after the grading fix | 5 | 0 | 0 | 9 |
| codex present + unauthed, before the `help_text` fix | 12 | 2 | 0 | 0 |
| codex present + unauthed, after the `help_text` fix | 13 | **1** | 0 | 0 |

### The one remaining BROKEN is the auth gap, and it is NOT softened

```
BROKEN  probe() output is approved by its OWN judge
        claude True  agent auth is present but its expiry is UNVERIFIABLE
        codex  False codex is present but not logged in on this runner
```

The kinds genuinely disagree, so `BROKEN` is the correct grade and it is left standing. But it
is **not** evidence of a fabric asymmetry: it says one CLI is logged in and the other is not,
which is a fact about the machine, not about how Galaxy Brain treats the two kinds. Recording
it as `SAME` to get a green line would be the same dishonesty as the two bugs above, in the
other direction.

**The first Windows parity verdict that means anything is the run after the operator authenticates.**
Until then this table is a pre-condition report, not an answer.

## The Windows run — 2026-08-28, and the false green it exposed

**A second row, not an edit.** The darwin section below is left exactly as measured.

The operator asked whether codex parity was done. On darwin, yes. On Windows it had **never been
measured**, so the harness was placed on `host-d` as a Galaxy Brain command job
(`20260828-175751-81f211`, `--select os=windows`, exit 0). The precondition that was expected
to hold did not: **codex is not installed on that machine.** `where codex` finds nothing,
`~/.codex` does not exist, and the daemon's own health payload reports
`codex: {present: false}` — three independent signals agreeing.

The harness ran anyway, and that turned out to be the valuable part. It printed:

```
Galaxy Brain - harness parity, measured claude=present, codex=ABSENT
...
14 parity checks passed, 0 broken, 0 same-as-each-other, 0 unmeasured
```

**Zero unmeasured, with codex absent — and numerically identical to the darwin row below.**
Nine of the fourteen carried a `claude` row and no `codex` row at all, and were graded
`PARITY`: a parity verdict on a comparison that never happened.

The cause was in the grading rule, which compared recorded kinds against *installed* kinds, so
a missing CLI lowered the bar to match itself and `UNMEASURED` became structurally unreachable
for the one case its own definition names. Fixed the same day (`73b4cdf`), guarded by
`tests/test_parity_grading.py`, and re-run on the same box:

| run | passed | broken | same | unmeasured |
|---|---|---|---|---|
| host-d, before the fix | 14 | 0 | 0 | **0** |
| host-d, after the fix (`20260828-180202-045ff7`) | 5 | 0 | 0 | **9** |

The five that still pass are the four standalone spec-hashing probes plus the session-spec
round trip, none of which needs a CLI. **That is the honest Windows result: nothing about
codex on Windows is measured, and the report now says so.**

Two things this did NOT find, stated so nobody reads more into it: no `BROKEN` verdict, so no
asymmetry in how the fabric treats the two kinds has been demonstrated on Windows — and none
has been ruled out either. The question the operator asked is still open; what changed is that the
report no longer answers it falsely.

The same run also rendered its own header as `Galaxy Brain ? harness parity` on the Windows
console — the mojibake `install/install.ps1`'s ASCII rule exists to prevent, in a Python tool
nobody had held to it. Fixed in `455983b`; printed output only, docstrings exempt.

## The run — 2026-08-25

Measured on darwin against `codex-cli 0.149.0` and `claude 2.1.245`, both resolved from PATH.
Nothing was inferred from the Claude column.

**14 parity checks passed, 0 broken, 0 same-as-each-other, 0 unmeasured.**

*(This line is true as measured on darwin with both CLIs installed, and re-verified after the
2026-08-28 grading fix. But note what the section above proves about it: until that fix, this
figure was also what a machine with **no codex at all** printed. The number was not evidence
of parity until the harness could tell the two situations apart.)*

| probe | claude | codex |
|---|---|---|
| kind is registered | ✓ | ✓ |
| binary resolves on PATH | ✓ | ✓ |
| recorded invoke flags exist in the real CLI | `--permission-mode` | `--skip-git-repo-check`, `--dangerously-bypass-approvals-and-sandbox` |
| `probe()` answers without raising | ✓ | ✓ |
| probe payload carries no credential value | ✓ | ✓ |
| probe output is approved by its OWN judge | ✓ | ✓ |
| an absent binary is refused, naming the fix | ✓ | ✓ |
| unmeasured health is refused, never approved | ✓ | ✓ |
| no refusal quotes a credential value | ✓ | ✓ |
| a session spec naming this harness validates on both sides | ✓ | ✓ |

Plus four checks on the `harness` field itself, which is not per-kind: an unspecified spec and
an explicit `harness="claude"` both hash as they did before the field existed, only a codex spec
grows the sixth key, and an unknown harness is refused rather than coerced.

### The probes can fail

A suite of guaranteed passes is worse than no suite — minds-eye shipped one such probe and
recorded the correction. Each of these was verified by doctoring the source and confirming the
score moved:

| doctored defect | result |
|---|---|
| invoke form gains a flag the real CLI does not have | 13 passed / **1 broken** |
| a probe leaks a credential-shaped key into the payload | 13 passed / **1 broken** |
| the codex judge stops accepting codex's own probe vocabulary | 13 passed / **1 broken** |
| an unspecified spec stops hashing as it did before the field | 11 passed / **3 broken** |
| an unknown harness is coerced instead of refused | 13 passed / **1 broken** |

## The Codex ONBOARDING run — 2026-08-25

**This is the run the portfolio reviewer routed for**, and it is a different question from the section
above. That one asks whether the FABRIC treats the two agent kinds equivalently. This one asks
whether a Codex **user** can follow the published docs and succeed — which is the half that was
genuinely unmeasured for this repo.

Method: a fresh `git clone` of published `main` (`152ab81`) into a `mktemp -d`, `GB_STATE`,
`FABRIC_STATE`, `GB_BUS` and `FABRIC_BUS` all redirected into a scratch directory inside it
(both spellings — CONTRACT §0 rule 2, because a child configured with only `FABRIC_*` inherits
the parent's `GB_*` and reads real state). A real `codex exec` session was given the repo and
told to read `AGENTS.md`, find its "Setup & commands" block, run each command **as written**,
report each exit code, and report anything it could not run as UNMEASURED rather than guessing.
It was told not to modify anything and not to fix what it found.

**Result: 4 of 4 commands exit 0. 0 unmeasured.** 100 seconds, `codex exec` itself exit 0.

| # | command, as AGENTS.md writes it | Codex | direct baseline |
|---|---|---|---|
| 1 | `python3 -m unittest discover -s tests -q` | exit 0 | exit 0 |
| 2 | `ruff check --config ruff.toml .` | exit 0 | exit 0 |
| 3 | `python3 bin/gbd --selftest` | exit 0 | exit 0 |
| 4 | `python3 bin/gb selftest` | exit 0 | exit 0 |

The baseline column was run first, from the same clean checkout with the same redirected state,
so a shared failure would have graded `SAME` rather than being blamed on Codex. Nothing
disagreed.

### What the Codex session found that no guard here had

Reporting these is the reason the run was worth doing — it read the file as a stranger and
checked what it was told against what it observed.

1. **`AGENTS.md` claimed `~1500 tests`; the suite ran 1,718.** A 15% understatement. Two
   surfaces state the suite's size and both were guarded — `site/index.html` and `README.md` —
   and this third one was not, so it drifted freely all day while the other two were kept
   exact. Now synced and guarded, to the nearest hundred rather than exactly: it says "~", so
   an approximation is allowed to be approximate and is not allowed to be wrong.
2. **Two `ResourceWarning`s the suite printed after saying `OK`.** An unclosed file in
   `tests/test_bus_durability.py`, and `subprocess N is still running` at interpreter exit.
   The second was the interesting one: `_reap_children` killed its children **by PID**, which
   ends the process but leaves the `Popen` unreaped in `proc._SPAWNED` — a module-level dict,
   so the object survived to shutdown with `returncode is None` and `Popen.__del__` complained
   about a process that had in fact been dead for a minute. Killing is not reaping. Neither was
   a product defect and nothing outlived the run; both were noise a first-time reader could not
   interpret, printed directly after the line that says the suite passed. Both fixed.

Neither would have been found by the fabric-side probes above, and neither would have been
found by anyone who already knew what the output was supposed to look like.

## A measured difference that is NOT a parity failure

**The two kinds report auth from different sources, by design.** Claude's credentials live in
the macOS Keychain on darwin, so its probe reports `state: unverifiable`, `source:
macos-keychain` — presence is provable without reading the secret, expiry is not, and CONTRACT
§16.13 says placement proceeds with that recorded rather than grounding a machine that is in
fact logged in. Codex's live in `~/.codex/auth.json`, so its probe reports `state: present`.

Each kind's judge accepts its **own** vocabulary and neither accepts the other's. That is
deliberate: `creds.auth_ok_from_health` knows
`verified-ok`/`verified-expired`/`unverifiable`/`absent`/`malformed` and refuses anything else
rather than guessing, so handing it codex's `present` is refused as an unknown state. A test
written for claude by copying the codex one passes while proving the opposite of its name — see
`tests/test_agents_claude_judge.py`, which exists because that gap left the DEFAULT agent's
judge untested while codex's was covered.

## What this run does NOT prove

Stated plainly, because the temptation is to let a clean score imply more than it measured.

* **A codex agent job has never been run end-to-end on real hardware.** The probes verify the
  registry's facts against the real CLI — the binary resolves, the recorded flags exist, the
  auth probe answers, the judge accepts it. They do **not** dispatch a job, build a worktree,
  invoke `codex exec` and collect an artifact. `docs/HARNESS-PARITY-NOTES.md` claim (1) still
  correctly declines to claim that, and this run does not change it.
* **Remote runners.** Everything here was measured on one machine. CONTRACT §0 rule 4 forbids
  this repo connecting to `host-a`, so a cross-machine run is a deployment step, not
  something this file can close.
* **Claude auth on a non-darwin host.** The `macos-keychain` source is what was measured. The
  file-backed path (`~/.claude/.credentials.json`, absent on this machine) is unit-tested but
  was not exercised here.
* **The onboarding half.** Whether a Codex *operator* can reach first success from the
  published docs is a different question, answered separately in
  `docs/HARNESS-PARITY-NOTES.md` — it failed on 2026-08-25, was fixed, and was re-verified from
  a clean clone of the published remote.
