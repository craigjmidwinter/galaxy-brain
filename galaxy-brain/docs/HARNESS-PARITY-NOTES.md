# Harness-parity notes (mixed Claude + Codex fleets)

> Commit ids cited on this page are from the private development history. The public repository starts from
> a single snapshot commit and does not contain them; they stay as references to when a thing was measured
> or fixed.

Constraints recorded ahead of the mixed-harness parity work (a portfolio review + a Codex leak-audit,
2026-08-21), and the record of how each was spent.

**This was "a reference note, not an implementation" until 2026-08-25. It is now both.** The
`harness` field is merged on `main`; the traps below are no longer warnings about work to come
but the reasons the shipped design has the shape it does. Read them that way — a future change
to session specs has to keep them true, and the tests named against each are what say so.

The line about the work arriving "as a branch + request" is also spent, and worth recording
rather than deleting: the branch sat unmerged for several cycles waiting for a second reader
who was never coming, drifting 25 commits behind `main` twice. The owning session merged it
after reviewing each branch against its own load-bearing claim (`READINESS-REPORT.md` has the
table). A branch nobody merges is not caution.

## THREE different parity claims, which this file kept collapsing into one

Read the sentence above narrowly. It is one claim of three, and they have three different
answers. Conflating them is why an audit read this file as stale when it is not.

1. **Agent-kind parity — BUILT and TESTED.** A prompt job names its `agent:`, and `codex` is a
   real registry entry in `galaxybrain/agents.py`: non-interactive invoke (`codex exec
   --skip-git-repo-check`), an auth probe on `~/.codex/auth.json`, and a placement judge that
   refuses a runner where the agent is absent or unauthed, naming the fix.
   `tests/test_agents.py` covers invoke form, both auth states, and the placement refusals —
   **for codex**. Corrected 2026-08-25: every test in its `Judge` class passed `"codex"`, and
   `_claude_judge` was never entered by the suite at all. The agent this project runs BY
   DEFAULT was the untested half, while this line cited the file as evidence for both. The
   asymmetry ran the opposite way to the one a reader would assume.

   Closed by `tests/test_agents_claude_judge.py`, which also pins two things the gap hid:

   - **The two kinds do not share an auth vocabulary.** `{"state": "present"}` is how codex
     reports health and is approved for codex; claude's auth flows through
     `creds.auth_ok_from_health`, which knows `verified-ok`/`verified-expired`/`unverifiable`/
     `absent`/`malformed` and refuses anything else rather than guessing. A claude test written
     by copying the codex one passes while proving the opposite of its name.
   - **The mirror must not drift.** `_claude_judge`'s own comment promises it "reuses the ONE
     pure verdict (CONTRACT §16.14) … no second auth rule to drift", and nothing enforced that.
     A test now asserts its verdict equals `creds.auth_ok_from_health`'s, reason included, for
     every state creds knows plus three it does not. Verified by doctoring a second rule in:
     detected.

   README's "agent-agnostic by construction" is backed.

   **Raised from unit-level to MEASURED on 2026-08-25** — `docs/PARITY.md` and
   `tests/parity_check.py`. The registry's facts are now checked against the real CLIs
   (`codex-cli 0.149.0`, `claude 2.1.245`) rather than against stubs: the binaries resolve, the
   recorded invoke flags exist in each CLI's own `--help`, each probe answers, and each kind's
   health payload is approved by that kind's own judge. **14 passed, 0 broken, 0 unmeasured**,
   and every probe was verified capable of failing by doctoring the source.

   *Still not claimed, and still correctly:* that a Codex agent job has been run end-to-end on
   real hardware. The probes measure the registry's claims, not a dispatched job — nothing here
   builds a worktree, runs `codex exec`, and collects an artifact. That remains the gap.
2. **Onboarding parity — NOW TESTED, and it failed the first time.** Can a Codex user reach
   first success from the published docs alone? Result below.
3. **Session/event `harness` field — MERGED on `main` (2026-08-25).** This read "unbuilt"
   until that morning, then "built on a branch, not merged" for part of a day.
   `dispatch.SESSION_SPEC_KEYS` carries `harness` as a sixth, **optional** member,
   `SessionRequest`/`request_session` thread it, and both validators — conductor
   (`dispatch.session_spec_problems`) and runner (`sessions._spec_problems`) — refuse an
   unknown value rather than coercing it. See "How the three traps were spent" below.

   **The property that made merging safe, verified rather than asserted:** an unspecified
   request, and an explicit `harness="claude"`, both serialize to the same five keys and the
   same `spec_sha256` as before the field existed. Only a codex session grows a sixth key, and
   every codex session is new. So an old runner — which refuses unknown spec keys — is never
   handed one, and the field can sit in a mixed fleet with **zero effect** until somebody
   actually asks for codex. That is the difference between a coordinated rollout and a flag
   day, and it is why "absent means claude" is the ruling rather than a default value.

A reader who takes (3) as the whole picture will think Codex is unsupported here; a reader who
takes (1) as the whole picture will think parity is finished. Neither is right.

## Recorded acceptance: Codex-from-published-docs, 2026-08-25

**The first actual Codex acceptance run for this repo.** Run by the portfolio reviewer, not by
this session — a disposable Codex session given the repo path and the published docs, **forbidden
to read source** to work out what a command should have been, and confined to `--prefix`/`--state`
with `--no-service` so it could not touch the live fleet. Recorded here because an acceptance run
nobody writes down is indistinguishable from one that never happened, and this file was previously
cited as evidence that no such run existed.

**Result: FAILED at this repo's own definition of first success.** On a clean sandbox
`gb selftest` — which `README.md` calls a "guaranteed local success" — exited **1** with three
failures (`dispatch.queued -> None`, `spec.roundtrip`, `bus.isolated`).

**Cause, and why it is a parity finding rather than a plain bug:** `cmd_selftest` redirected only
the legacy `FABRIC_STATE`/`FABRIC_BUS`, but every resolver reads `GB_*` first. A reader who
exported the current names — as the README instructs — silently defeated the sandbox. It survived
because the suite's own `setUp` set only the legacy pair too, so no test ever ran with `GB_*` in
scope. Nothing about it was Codex-specific; what was harness-specific was **who noticed**. A fresh
session following only published instructions hit it immediately, and the sessions that had been
working in this tree for weeks never did, because their shells were already shaped by habit. That
is the argument for this kind of run existing at all.

Fixed in `c5f8908` (`redirect_state()`/`restore_env()`, plus a regression test that fails against
the old code). Four documentation defects the same run surfaced — a dead `cd` path in
`docs/INSTALL.md`, the installer's `--no-service` summary contradicting its own step, PATH advice
naming a directory it had not installed to, and a superseded SSH-tunnel footer — were fixed in the
same commit.

**Re-verified by the portfolio reviewer**, not self-reported: fresh install of the fixed HEAD into a clean
sandbox prefix, `gb selftest` prints `selftest passed`, exit **0**.

**And the reader still could not have it, for one more day.** The acceptance above closed against
a *local* HEAD. `origin/main` was **44 commits behind**, so a stranger cloning from GitHub got
none of `c5f8908` or anything after it, and the same acceptance failed again on 2026-08-25 for a
reason that had nothing to do with the code. Reproduced from a fresh clone of the published
repo before anything was changed: bare `gb selftest` passed, but with `GB_STATE`/`GB_BUS`
exported **as `README.md` instructs**, three of five checks failed, `/tmp/gb-scratch/bus.jsonl`
was written, and the run printed *"nothing was written outside the temporary directory"* while
doing it.

That last part matters more than the exit code. A first run that fails loudly is recoverable; a
first run that fails while asserting its own isolation promise teaches a new reader that this
project's claims are not to be trusted — which is the precise thing an acceptance run exists to
prevent.

Pushed and re-run as an acceptance rather than declared closed: fresh clone of the published
head, both paths, `GB_STATE` inspected afterwards — exit **0** bare, exit **0** with the
README's exports, and the canary directory never created.

**Consequence for this file.** An acceptance is a claim about what a stranger receives, so it is
only closed once the fix is *published*. Any future entry here names the commit a reader can
clone and records that the run was made against a fresh clone of the remote — not against the
tree the fix was written in. "Verified on the fixed HEAD" is the sentence that hid this for a
day.

**What this run does NOT establish.** It tested claim (2) only. It says nothing about (3) —
no Codex session has been labelled on the bus here, and none can be until the `harness-field`
branch merges and a fleet redeploys — and it did not exercise (1) either: the run was forbidden
to place jobs, so the `codex` agent kind was never invoked. Treat it as exactly "a Codex user can install this repo and reach first
success", and nothing wider.

## Settled upstream (build against these)
- **Harness identity is its own top-level field**, values `claude` | `codex`, and **absent means
  `claude`** — so every event already on the bus is retroactively labeled `claude` with zero
  migration. Brainstem ruled it (as `sett`, before that repo's rename); the audit reached the
  same conclusion independently.
- **`source` keeps its current meaning** — *what wrote the line* (`runner/<name>`, `cockpitd`,
  etc.) — and must **never** carry harness. (Consistent with this repo's role-not-brand rule.)
- **Boundary with Brainstem:** Galaxy Brain owns **launch, metadata, and events**; Brainstem owns
  **pane classification and submission**. This follows the existing contract — `sessions.py` is
  **output-only** (`FABRIC_SPEC_SHA` correlation, no submit path), so a single physical adapter
  spanning both was rejected. Galaxy has no submit path by contract.

## How the three traps were spent (branch `harness-field`, 2026-08-25)

Each trap below was a real constraint, and the resolution to the first one is what made the
other two cheap. Recorded here rather than only in the commit, because this file is what the
next person reads before touching the field.

1. **The hash trap, closed rather than mitigated.** `spec_dict()` omits `harness` entirely
   whenever it is the default. Since the ruling is already *absent means `claude`*, omitting
   the key **is** that ruling written on the wire — not a workaround for it. An unspecified or
   explicitly-`claude` session therefore serializes byte-identically to before the field
   existed, so its `spec_sha256` is unchanged and there is no legacy shape to preserve
   separately and no migration to get wrong. Only a codex spec grows a sixth key, and every
   codex spec is new. Pinned by a test that hardcodes the pre-field spec **and its hash**
   rather than computing them from `spec_dict()` — a test that derived them would agree with
   whatever the code does, which is the one thing it must not do.
2. **Unknown-key rejection, shipped in one piece.** Conductor validation, runner validation,
   hashing, record writing and the event payload are one commit, per this section's own
   instruction. The two `HARNESSES` copies are pinned equal by a test, following the existing
   `SESSION_KINDS` convention and for the same stated reason: a conductor install may have no
   `sessions.py` to import, and two validators that disagree let one side accept a spec the
   other refuses.
3. **`events.BASE_KEYS` untouched.** `harness` rides inside the `sess` payload, which
   `session_event` already passes through verbatim, so the base keys were unchanged (nine then;
   ten since `last_msg` joined them, `galaxybrain/events.py` `BASE_KEYS`) and the exact-shape event
   tests never had to be renegotiated.

**The rollout property this bought, which is the part worth knowing:** an old runner refuses
unknown spec keys, so it *would* reject a spec carrying `harness`. Because claude specs never
carry one, this change can be deployed across a mixed fleet with **zero effect** until someone
actually requests a codex session. That is the difference between a coordinated rollout and a
flag day, and it is a consequence of decision (1), not a separate feature.

**Still not done on this branch, deliberately:** no CLI surface (`gb session request` has no
`--harness` flag yet), and nothing emits `harness` for *jobs* — this is the session spec only.
Both are additive and neither changes a hash.

## Traps for the `harness` field (make the change atomic, not a sequence)
1. **`spec_sha256` is a hash trap.** `dispatch.SessionRequest.spec_dict()` is exactly five keys and
   `sessions.create()` hashes it into `spec_sha256`. Adding `harness` to *reconstructed legacy*
   specs changes the hash and silently breaks `FABRIC_SPEC_SHA` correlation for every existing
   session. → Preserve the old wire/hash shape for legacy records (or version the schema
   explicitly); include `harness` only in **newly authored** specs.
2. **`SESSION_SPEC_KEYS` rejects unknown fields** — conductor validation, runner validation, spec
   hashing, record writing, and event payloads must ship **together**. A partial cross-machine
   rollout means one side rejects a spec the other accepts. Plan it as one coordinated change.
3. **Carry `harness` in `sess`, not `events.BASE_KEYS`.** The exact-shape event tests assert a
   fixed base (ten keys today, `events.BASE_KEYS`; nine when this was written) and will fail
   deliberately if `harness` is added globally. Put it in the `sess`
   payload for Galaxy session-lifecycle events unless every exact-schema consumer is coordinated
   first. Make it a decision, not a surprise.

## Ordering hazard (bears on the bus, NOT on generation-id)
Codex has a real hook system (`~/.codex/hooks.json`, 11 lifecycle events), so the Codex emitter is
**hooks, not a tailer** — and each hooked process is another short-lived external writer of the
locked append path (already covered: the cross-process lock is proven under a burst). BUT **Codex
hooks fire concurrently and out of order when `async = true`.** The bus lock makes concurrent
writes **atomic and durable; it does not make them ordered.** So:

- **Byte position on the bus = ARRIVAL order, never CAUSAL order.** Nothing downstream may infer a
  session's causal sequence from bus position under concurrent async emitters; use event
  timestamps / a sequence field for that. (Federation's exactly-once rests on *monotone offset*,
  which is about not duplicating, not about causal order — unaffected.)
- **Generation-id (durability P0 item 5) is orthogonal to ordering.** It classifies bus
  recreation/shrink (new-generation ⇒ deliberate replay; same-generation shrink ⇒ integrity
  error); it says nothing about event sequence. So the async-ordering hazard does not change its
  design. The bus's durability contract (atomic + durable append, arrival-order positions) is what
  item 6's scope statement will state explicitly.

## The Codex emitter's hooks file (G2): decided, it MERGES
The emitter installs into a **global `~/.codex/hooks.json`** — a user-level file outside any repo tree.
This was open here; Brainstem's `stem-codex-hook --install` (run by `install.sh` when `codex` is on the PATH)
**merges** into it: it adds its lifecycle hooks, keeps the user's own, and backs up each file it changes
(`brainstem/README.md`, the Codex paragraph).
