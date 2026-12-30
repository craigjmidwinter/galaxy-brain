# The event kinds Brainstem adds

Every one of these is written on the **same base keys** the fabric uses, so no
fabric reader needs a special case and `source` is what distinguishes them —
the compatibility promise the fabric's own docs make.

**`schema`, top level, outside the base keys:** the version of that line's shape
for its kind ([STABILITY.md](../../STABILITY.md#event-schema)). The grant lines,
`grant-recorded`, `grant-revoked` and `ruling-recorded`, are at **2**: that is
fleet-grant's schema, flat on the base keys, and the lines are written as they
always were (see Grants below). Every other kind here is at **1**. A line
without the key is 1. Only a reader that folds a kind may judge that kind's
number; no generic reader refuses a line whose number is above 1.

> **THE COMPLETENESS CHECK IS BOUNDED BY A FIXTURE'S AGE.** `stem-events
> --selftest` fails when a state in `fixtures/events/one-per-kind.jsonl` has no
> row here — and that fixture holds 21 kinds while the live bus carries 47
> (measured 2026-08-25). So the check is real and it is HALF-BLIND: the rows
> below were written from the code and the bus, but only 21 of them are
> mechanically held. The same bound applies to the router's rule-coverage
> check. Refreshing is `python3 fixtures/capture.py --events`, which captures
> real bus lines verbatim and therefore needs the privacy review the README
> promises before it is committed. The selftest prints the gap on every run so
> it cannot be forgotten quietly.
>
> **This file was six rows out of twenty-six until 2026-08-25.** It documented
> the ask fold, `bus-rewritten`, `recovered` and `router-*`, and omitted every
> state the write queue, the key channel, the turn hook, the silent-class
> reporter and the board emit — which is to say all the ones an operator
> actually meets. `bin/stem-events --selftest` now fails when a state in
> `fixtures/events/one-per-kind.jsonl` is missing here, so the omission cannot
> come back quietly.

## The turn hook

Written by `cc-flag.sh` on the session's own behalf, with no `source`. These are
the lifecycle, and `last_msg` is where the session's own prose lands.

| state | payload | means |
|---|---|---|
| `working` | — | a turn started |
| `done` | `waiting` (optional) | a turn ended. Prose in `last_msg` is the session reporting; a bare one is a turn whose last act was a tool call. `waiting` is one fixed token (`stem-codex-hook` `WAITING_TOKENS`: `watching`, `monitoring`, `waiting-on`, ...) when the TAIL of the whole message says it is waiting on a machine; a phrase followed within three words by a person is not a match. Never text |
| `idle` | — | the composer came back. `msg` here is the hook's boilerplate, never a human's words |
| `needs_me` | — | the session says it wants a human |

## The silent classes

The three states no hook can report, because a session that stops does not run
one. Written by `stemd`'s watch and by `stem-sweep`; see `_stem.SILENT`.

| state | payload | means |
|---|---|---|
| `dead` | — | the last thing the pane said was a fatal error, then it handed the composer back |
| `stalled` | `quiet_for` | the footer still says `working` and the render loop has stopped repainting. **Carries the silence as a NUMBER**, and is ranked by it: under `_stem.STALL_ESCALATE` it is a reading (informational), past it a decision owed (escalates). One line at onset, one more when it crosses, never a third. An ABSENT `quiet_for` escalates — it means a detector with no byte clock (`stem-sweep`) or an event from before the field existed, and absent is not small |
| `never-started` | — | a shell prompt: no agent is running in that window |
| `recovered` | — | a silent class ended, **and how long it held**. `stalled for 8s` is a blip; `stalled for 21m` was real |
| `lane-waiting-unwatched` | `unwatched: {token, idle_secs, turn_ts}` | `stem-sweep` only. The lane's last turn said it was waiting (its `waiting` token), it has been `prompt-idle` 20 min since, and its footer shows no live shell, monitor, agent or background task to wake it. Once per idle episode. Fixed template, never the lane's words. Wakes the Director |

**Why `stalled` alone is weighed rather than simply believed.** Every stall that
ends retracts itself with a `recovered`, so this bus scores the detector against
itself. Counted 2026-08-27: **205 `stalled`, 117 retracted — 57% false**, and the
longest self-retraction came after **47m32s**. The two causes of silence, a
render loop that stopped for good and one that stopped for now, overlap end to
end; no threshold separates them, so the alarm is ranked by age instead of
raised on sight. `_stem.STALL_ESCALATE` carries the numbers, and
`fixtures/induce_wedge_pane.py` is where the rule is checked against a wedge
somebody actually caused.

## The write queue

One writer types into panes, and every decision it makes is on the bus. Written
by `stemd` (historically `cockpitd` — the bus is append-only, so both names are
permanent).

| state | payload | means |
|---|---|---|
| `queued` | — | accepted, not yet typed |
| `sent` | — | typed into the pane and Enter pressed. Since 2026-10-23 the composer is read back first: the `msg` says "submitted, turn started" (the footer shows the turn), "accepted (composer cleared), turn not yet seen" (Claude Code took it but can hold it before the turn starts), or "submission unverified" with the reason |
| `send-superseded` | — | replaced by a later message for the same target before it went |
| `send-stuck` | — | held past `STUCK_AFTER` and still waiting. **Never force-delivered** |
| `send-unsubmitted` | — | typed, but after two Enters the text is **still in the target's composer**: not submitted. Left there, never retyped; the pane then reads as typed and holds further sends. Until 2026-10-23 this case was reported as `sent`. From source `stem-send` (its direct path): typed, and Enter withheld because the pane could not be read, a dialog came up, or the composer was not exactly the text; `enter_withheld: true`, `mid` is `direct.<hex>` (no queue holds it), and the same fixed-template ask is written first |
| `send-collision` | — | (2026-11-27) after typing and before Enter the composer held MORE than the text stemd typed: someone else was typing there (the Conductor's shared composer). Enter is NOT pressed and nothing is cleared. Ids only (`mid`), never pane text; a `send-unsubmitted` with `collision: true` follows. A typed line whose Enter was withheld for a dialog, or because no composer was on the screen, or a mid-turn note that did not render exactly, is `send-unsubmitted` with `enter_withheld: true` beside a fixed-template ask |
| `send-lost` | — | the daemon dropped it; the text is quoted so it can be re-sent by hand |
| `send-refused` | — | the gate refused: a dialog, a shell, or a composer holding a human's line |

`stem-notify` writes one more, about SMS (docs/NOTIFY.md):

| state | payload | means |
|---|---|---|
| `sms-abandoned` | `sms: {ask, parts, sent}` | an ask's text was given up after 2 sends that may have arrived (since 2026-12-03 a single-part transport failure, e.g. a timeout after 2 tries; older rows: a multi-part send that stopped part way); whether the operator got it is unknown. **Tell the operator in chat**; escalates like `send-lost` |

`stem-project` writes the project lifecycle (spec: shared-agent-docs/brainstem/DESIGN-2026-11-04-project-snooze.md), source `stem-project`, session = the project id:

| state | payload | means |
|---|---|---|
| `project-snoozed` | `project: {id, by, origin, reason, wire_action, sessions[], open_asks[], stale_at_snooze[]}` | the project is snoozed. The newest of this and `project-woken` per project is its state (`_stem_project.fold_projects`, which also folds galaxy-brain's `project-state-changed`: a quiet lifecycle state reads as snoozed). Ids only, no ask text |
| `project-woken` | `project: {id, by, origin, trigger, wire_action, slept, resurface[{kind, id, project, opened_at, age_s, why}]}` | woken. `resurface` is what went stale while it slept (`why`: `stale-at-snooze`, `aged-while-asleep`, or a sweep rule) |
| `project-lifecycle-refused` | `project: {id, origin, reason, wire_action}` | a snooze or wake was refused (exit 2). It is logged, because a refusal from the overview must leave a record too |

stemd's board feed writes two (docs/BOARD-FEED.md), source `board-feed`:

| state | payload | means |
|---|---|---|
| `board-feed-refused` | `board_feed: {result, since, hours, status, rules}` | the Conductor's board has not published for `alert_after_hours` (default 6), and again once a day while it stays down. `rules` are rule@field names, never text. Escalates |
| `board-feed-dropped` | `board_feed: {session_dropped, runners}` | sessions were left off the board because a name or host tripped a privacy rule; one line when the per-runner counts appear or change, at most one an hour. `runners` maps runner to count (a runner whose own name trips a rule is `an unnamed runner`); never a session name. Quiet information from source `board-feed` (`board-feed-dropped` in `--why`); `board-feed-refused` still wakes |

## The human-key channel

Separate from the write queue by construction: a closed token whitelist with no
parameter that can carry text. See `_stem.key_gate`.

`stopped` / `stop-refused` ride the same channel and are named apart from
`pressed` / `press-refused` on purpose: those are the operator at the keyboard
answering a dialog, and a stop is automation halting work in flight. Reading a
stop out of a `pressed` line would mean inferring intent from a key token, which
is the one thing a log of ACTIONS exists to stop anyone doing. Both carry
`actor` when anything can say who — absent, never defaulted.

| state | payload | means |
|---|---|---|
| `pressed` | — | a whitelisted key reached a pane |
| `press-refused` | — | no dialog to answer, an unreadable pane, or a key outside the whitelist |
| `keyboard` | — | The operator is typing into a pane directly; the daemon says so rather than guessing later |
| `stopped` | `actor` | `stem-stop` pressed `esc` into a running turn. **The press, not the turn ending** — `msg` carries the class the pane read a moment later, and the next `done`/`idle` is the confirmation |
| `stop-refused` | `actor` | a stop was refused and NOTHING was pressed: a dialog was on screen (`esc` would have answered it), or there was no turn to interrupt |

## The inbox and the board

| state | payload | means |
|---|---|---|
| `ask-opened` | `ask` | something needs the operator's hands. Carries the quoted question |
| `ask-acked` | `ask` | seen, not answered |
| `ask-resolved` | `ask` | answered. **Absorbing** — an ask never reopens. A signed answer adds `resolver`, `attest`, `answered_at`, `seq`, `ask_sha256`, `class`, `outcome` and one of `choice` + `option_key`, `verb` or `answer_text`. **A dismissal** (the card's reserved "Dismiss / not needed") has `outcome: "dismissed"`, `why: "dismissed"`, `verdict: "no"` and `text: "dismissed (not needed)"`, and none of `choice`, `option_key`, `verb` or `answer_text`: a no, never a yes. Only its signature makes it the operator's (`stem-ask --verify`). One with no `attest` is advisory: it closes nothing, and the ask stays open, labelled `dismissal: "unverified"`; see [INTERACTION-REQUESTS.md](../docs/INTERACTION-REQUESTS.md) |
| `ask-audit-fail` | — | a turn surfaced an ask without minting one |
| `ask-no-image` | `ask` | `stem-ask --no-image` minted a decision whose text points at pictures behind a link, with none on the card. `ask` is `{id}`; the reason given is never on the line. It wakes the Conductor |
| `ask-stale` | `groom` | the condition an open ask quotes is measurably gone. Also from `stemd`: a newer dialog replaced the one a dialog-held ask was for. **A flag, never a resolution** |
| `ask-aging` | `groom` | one line per day an open ask survives past the first |
| `pin-stale` | `groom` | the same for a board pin, plus the disk claim it can measure |
| `groom-memory-lost` | `groom_memory` | the sweep found `groom.json` present but unreadable, so every once-per-flag mark and session sighting is gone. Fixed template: the path and the exception class, never file or ask text. That pass runs session-gone without the seen gate. A missing file is a first run and says nothing. Wakes the Director |
| `board-answer` | — | The operator clicked an option on a decision. Their ruling, not a suggestion |

## Skills

Source `stem-skill`. Payload `skill`: `{scope, scope_key, name, hash, actor,
role, harness, host}`, plus `target`/`harness` on a materialisation and `path`
on a finding. Spec: `docs/SKILLS-AND-MEMORY.md`.

| state | wakes the Director | means |
|---|---|---|
| `skill-staged` | no — `skill-bookkeeping` | an authored skill was copied into staging. Nothing loads it from there |
| `skill-admitted` | yes | these exact bytes (by hash) were admitted in this scope, by this actor. **The admitted set is a fold** over admitted/retired, like the inbox |
| `skill-retired` | yes | an admission was withdrawn, or replaced — a re-admission writes `skill-retired` for the old hash first |
| `skill-materialised` | no — `skill-bookkeeping` | admitted bytes were copied into a harness directory |
| `skill-unadmitted` | yes | a harness skill directory holds an entry nobody admitted — the escape hatch, used. Once per finding |
| `skill-drifted` | yes | a copy Brainstem wrote no longer hashes to its admission. Once per finding |
| `skill-collision` | yes | one name is materialised in two directories the same harness reads; the harness decides which loads |

stem-memory writes nothing to the bus: a memory's store is `memory.db`.

## Grants (RFC-S3)

Source `fleet-grant`, written by `stem-grant record|revoke` (fleet-grant's own
writes will call it). **The schema is fleet-grant's schema 2, flat on the
base keys**, its top-level `schema` is that version (2), with `kind` equal to `state`, so `fleet-grant --bus` and
`_stem_grant` read the same line: `{kind, schema, source, id, granted_by,
words, source_ref, verified_by, verified, at, principal, capability, targets[],
scope, conditions, enforced_at, advisory, recorded_by, recorded_at, requires?,
expires_at?, record?}`. `msg` names the grant and never carries the words.
Spec: SPEC-RFC-S3 section 1C; the fold is `bin/_stem_grant.py`.

| state | means |
|---|---|
| `grant-recorded` | The operator's typed words, recorded as ONE capability for one principal on `targets` (`"*"` = untargeted). **A record, not a key.** The fold refuses a line, in this order, that is `mirrored` (it carries `origin`), `oversized` (the line is over 4000 bytes), fails the spec's validator (`no-words`, `granted-by-not-operator` (read also as its v0 spelling `granted-by-not-operator`: `granted_by` must be the `name` in a safe `operator.json`), `bad-source-ref`, `no-verifier`, `source-not-allowed`, `malformed`), has a field over its cap (`oversized`), or looks like a secret in words, scope, conditions, targets, record or requires (`secretish`). It counts the line by reason and id only, and the line never grants. `verified` on the line is ignored: the fold computes it, `signed` only when a `card:` ref's answer verifies with Overview's signature and its typed text is the words. **One card signs at most one grant**: the first valid grant in bus order that cites the card and verifies; a later one citing the same card folds `attested` |
| `grant-revoked` | `{grant_id, by, at, reason}`: the grant is revoked; the first such line wins. Also voids a refused line. Never removed: a revoke is a new line. It never creates or broadens a grant, whatever grant fields it carries. A revoke that is `mirrored`, `oversized` or `malformed` is refused, counted, and shown as a WARNING by `stem-grant list` and `validate`, because the grant it names may still be live |
| `ruling-recorded` | a delegate's ruling. Folded and counted; **never grants**. A `mirrored` or `oversized` ruling is refused and counted |

**Limits** (`_stem_grant.CAPS`, in code points, checked by the writer and again by the fold): words 1000;
scope and conditions 500 each; record 512; at most 16 targets of 200 each; at most 8 requires of 500 each;
id, verified_by, recorded_by, granted_by, enforced_at, expires_at, and a revoke's grant_id, by and reason,
200 each. A whole line is at most 4000 bytes of UTF-8. `stem-grant record|revoke` appends each line with
one `write(2)` on an `O_APPEND` descriptor. Grants are this machine's own authority: a line carrying
`origin`, mirrored from a peer, is never folded. Refusals are counted (`stem-grant list --why`), never
an event per refusal.

## Panel ops (the stem-ops broker)

Source `stem-ops`. Written by the broker to its one-way spool and copied onto
the bus by `stem-ops ingest`; derived fields only, never a body or a token.
Spec: `docs/STEM-OPS.md`.

| state | wakes the Director | means |
|---|---|---|
| `ops-requested` | no — `ops-traffic` | a caller's op is being forwarded: `op: {panel, capability, request_id, dry_run}` |
| `ops-result` | no — `ops-traffic` | its result: `op` plus `status`, and `reason` / `ids` when the result carries them. The caller already holds it |
| `panel-agent-reply` | yes | a panel's onboard agent answered a message: `reply: {panel, request_id, at}`, never the text |
| `ops-mismatch` | yes | reconciliation found the broker's audit and a panel's disagreeing: `mismatch: {panel, request_ids, kind}`, session `stem-ops` |

## Session and view lifecycle

| state | source | means |
|---|---|---|
| `open` | `stem-open` | a project session was created |
| `clear` | `compact` | a session was `/clear`ed or compacted |
| `delegate` | `hook` | a subagent was DISPATCHED — a `PreToolUse` matcher on `Task`, written at the moment it happens because nothing is recoverable afterwards. Carries `tool`, `agent` (subagent_type, ABSENT not guessed) and `what` |
| `focus` | `stem-focus` | the mirror pane was pointed at a session |
| `upload` | `stemd` | a file was handed to a session through the viewer |

## The Conductor's rotation

All from source `stemd`, under the Conductor's name except `rotate-marker-expired` and `rotate-marker-overheld` (session `""`, so stemd's own nudge gate, which skips the Conductor's lines of these kinds, wakes for them). `rotate` is `{ask_at, set_at}`, integers
only; it is what binds the marker file (`<state>/rotating/conductor.json`) to these lines, so
`stem-events --wait` honours a file only when the first `rotate-marker-set` for an `ask_at`
names its `set_at` and no ending line follows (`_stem.marker_verdict`).

| state | payload | means |
|---|---|---|
| `rotate-asked` | `rotate: {ask_at}` | past `ROTATE_AT` tokens, stemd asked the Conductor to write its brief. Info |
| `rotate-cleared` | — | the brief is in: `/clear` and `stem-event: resume` sent. Info |
| `rotate-abandoned` | — | the rotate was given up (no fresh brief, a later turn, a brief others can read, an empty one); asked again later. Escalates |
| `rotate-failed` | — | the `/clear` step exited non-zero: the rc and a fixed code, never stderr. Escalates |
| `rotate-marker-set` | `rotate: {ask_at, set_at}` | the brief is newer than the ask: drain wakes are held (stemd's nudge, `--wait`) until the `/clear` has run, at most 600 s, except for operator input and the never-hold set (`_stem.NEVER_HOLD_STATES`: key-revoke-failed, key-orphan, auth-refused, legacy-auth-refused, address-report-refused, join-refused, send-request-refused, rotate-marker-overheld, ask-opened, board-feed-refused, eye-act-refused, eye-auth-refused, answer-rate-exceeded; and an `eye-act`, except a send to a session that is not protected signed without a presence check, which waits, attached target or not). Quiet |
| `rotate-marker-cleared` | `rotate: {ask_at, set_at}` | the marker is gone: the `/clear` step ran, the rotate was given up, or an earlier daemon's file was removed. Quiet |
| `rotate-marker-expired` | `rotate: {ask_at, set_at}` | session `""`, not the Conductor's: the marker reached 600 s without the rotate finishing (a rotate that did not finish); wakes are back. Wakes (not quiet: security review condition 4) |
| `rotate-marker-overheld` | `rotate: {ask_at[, set_at]}` | session `""`, not the Conductor's: the markers held drain wakes 900 s of the last 3600 s (`_stem.ROTATE_HOLD_CAP`), so the marker is ignored by every reader (stemd from memory, `--wait` from these lines) and wakes are back. ONE per ask; also written when a new ask finds the cap spent, and then no marker is set. Wakes |
| `conductor-transcript` | `transcript`, `how` | which transcript the Conductor is in, once per change: the id and how it was located, never a path. Info |

## Integrity

| state | payload | means |
|---|---|---|
| `bus-rewritten` | `bus` | the append-only contract was broken. Everything before it may be a replay |
| `daemon-start` | `stemd` | which BUILD just started, with its content hash and commit. Anything committed before this line is live; anything after is not, until the next restart |
| `pipe-restored` | `stemd` | a pane log was not receiving output though tmux reported a pipe. Liveness read from that file before this line is not reliable |
| `wedge-suspected` | `stemd` | a session's token nudge vanished and STAYED vanished with an unreadable pane. Carries what it was last seen carrying, because a wedged session cannot write its own handoff |
| `sweep-tick` | `sweep` | the sweep ran, on its timer (cron on the fleet host), with counts of what its detectors found. **Not mail**: exempt in stemd's wake gate and classified `sweep-steady`, like `runner-health`. Its ABSENCE means the sweep stopped firing. It is withheld while the running stemd predates the exemption (`code_stale`) |
| `channel-projection` | `stemd` (a peer's, mirrored) | a channel projector's generation report, `gen N: P pending, S settled of O offered`, about every 2.5s. **Not mail while the counts repeat**: classified `projection-steady` and exempt in stemd's wake gate when (P, S, O) equal the previous line for the same `origin` and consumer (the look-behind reaches before the cursor). The first line, and any change, is mail. The generation is ignored. Measured 2026-09-29 off the laptop: 0.39/s, stuck at 10 pending / 0 settled for weeks |
| `bus-split` | `sweep` | a SECOND event bus on this host is growing, and events written there are never seen. It carries the path, the bytes added and our bus's path, never the other bus's content. Fires once per growth episode. Found 2026-09-28, after 2,856 events went unseen on the fleet host for 12 days |
| `wedge-cleared` | `stemd` | it became readable again — the retraction, matching `stalled`/`recovered` |
| `survey-failing` | `stemd` | the survey loop keeps raising. Nothing is reading the pane logs, so `stalled` reports are about stemd, not about the sessions |
| `router-*` | — | a verdict citing an event. **Annotation, never mutation** |

## Why an ask is a fold and not a record

An ask's state is a **fold** over `ask-opened` / `ask-acked` / `ask-resolved`,
never a mutable field. Append-only plus an order-dependent fold gives
compare-and-set for free, survives a daemon restart, keeps an audit trail
forever, and leaves exactly one store instead of two that disagree.

`ledger.md` becomes a *rendering* of the open set, which is what permanently
fixes the stale-entry bug: a resolved ask stops being shown because it stopped
being open, not because somebody edited a line.

## `actor` — who did it, and why it took 28,451 records to notice

Every record carries `session`, `window`, `state`, `msg`, `cwd`, `ntype`,
`source`. **`session` is the TARGET of the action; `source` is the emitting
COMPONENT** (`stemd`, `hook`, `runner`). `origin`, the only other candidate, is
a fabric NODE name (`host-e`, `host-d`).

**So until 2026-08-27 nothing recorded WHO ACTED.** Attribution was prose inside
a message body and nothing else, which means a name at the top of a message
carried exactly the authority of any other sentence the sender typed — and no
mechanism could separate a spoof from a relay, a paraphrase, or an honest mix-up
between two correspondents writing in the same register.

`actor` is now set on the send path. It is **present only when known**: an
absent key reads as "nothing could say", which is the truth, while an empty
string would read as a value. It is never inferred from the socket peer and
never defaulted to the session a process happens to be running in — the same
rule as the claim token, for the same reason.

**Its coverage today is thin and that is not a defect to hide.** The primary
source is `KATRA_AUTHOR`, exported by `stem-open` at session creation, so it is
ABSENT for every session created before that shipped — which is all of them —
and for the entire backlog. The fallback reads the pane's home label, which
`perch` stamps only when it MOVES a pane: measured 2026-08-27, **2 of 30 live
panes carry one**, so the fallback covers the borrowed case and is empty for the
native one, the inverse of the common case.

**THE COVERAGE IS ALSO ASYMMETRIC BETWEEN TIERS, WHICH IS A BIAS RATHER THAN A
GAP.** The fallback fires only for panes `perch` has moved — and the
conductor's is one of them, while a session that has always lived in its own
window is not. So today the field identifies the tier that was hardest to hold
accountable and NOT the tier that has been asking to be. That direction is luck,
not design, and it is the flattering-instrument problem pointed the other way,
which is still the flattering-instrument problem. It stops being one when every
tier carries the field; until then, any reading of this column must say which
tiers it can see.

**A column of empties therefore means "nothing could say", not "nobody is
acting"**, and anything that displays this field should print that beside it —
the same rule `stem-metrics --ranking` follows for its own blind spots.

**The general shape, which is the part worth keeping:** this was missed for the
same reason the delegation metric had no data. Both were hunted as a missing
EVENT TYPE when they were a missing FIELD. **A log of states is not a log of
actions.**

## The rule for anyone adding a kind

**Additive only, and never a state that means "handled".** A vocabulary that
can express resolution outside `stem-ask` is a vocabulary in which an ask can be
lost. `ask-stale` and `pin-stale` are the shape to copy: they *flag* a condition
for a human to judge, and nothing in the codebase can close an ask by pattern
match.

And add the row here in the same commit. The check named at the top of this file
compares this table against the states a real bus has carried, so a kind that
ships without a row fails the suite rather than being discovered later by
somebody reading the source to find out what their own log means.

## Remote send (H1, the target side)

A send into a session on ANOTHER host is a request the target pulls, never a push (a runner's routes stay GET-only). The
sender records `send-requested` on its own bus; the federation carries it to the target's, stamping `origin`; the target's
`stemd` (`_stem_remote_send`) answers it. Typing is the target's ordinary `enqueue` and queue, so the `queued`, `sent` and
`send-refused` lines of "The write queue" follow with the same message id (`mid`). **No `send-hosts` file, no remote typing.**
Identity is the `origin` the mirror stamped, never a claimed host in the body; a line with no `origin` is refused.

| state | payload | means |
|---|---|---|
| `send-requested` | `rid`, `to_host`, `session`, `text_sha256`, `text_bytes`, `sender` (a claim), `sig`, `sig_pub`, `signer`, `origin` (by the mirror) | the request. Written by the sender's `stem-send --host`. **The text is not on it** (`last_msg` is empty): it is kept owner-only in the sender's galaxy-brain state under `remote-send-texts/<rid>.json`, served by the conductor's `GET /api/remote-send-text/<rid>` only to the per-node-authenticated runner the request names, and kept the same way on that runner until its stemd types it. Signed (`sig`, an SSH signature in namespace `gb-remote-send@v1` over the request id, host, session, time, `text_sha256` and `signer`) with galaxy-brain's Ed25519 identity, whose public line is `sig_pub` and whose fingerprint is `signer`. A runner and a target accept it only when that key's fingerprint and `signer` are both the conductor they pinned |
| `send-request-accepted` | `rid`, `to_host` (the requester), `from_host` (the target), `mid` | the target's door queued it; `mid` is the queued message, whose `sent` or `send-refused` is the outcome. The target's answers are ADDRESSED to the requester (`to_host`) and carry no `origin` of their own: the carrier stamps it |
| `send-request-outcome` | `rid`, `to_host` (the requester), `from_host`, `mid`, `outcome`, `msg`, `verified` | the queue's first terminal verdict (`sent`, `send-refused`, `send-lost`, `send-superseded`, `send-unsubmitted`) on the accepted message, written once by the target so it can travel back (the queue's own line carries no address). `msg` names only the request id and that verdict: the queue's own words stay on the target. Held in memory: a target that restarts between accepting and the verdict never writes it, and the sender's `--wait` ends unconfirmed |
| `send-request-refused` | `rid`, `to_host` (the requester), `from_host` (the target), `reason`, `msg` | refused. `reason` is a fixed code, never text read off the target's screen: `malformed-request`, `malformed-session`, `no-text`, `leading-command-char`, `too-long`, `not-carried`, `host-not-allowed`, `session-not-allowed`, `protected-session`, `protected-list-unreadable`, `expired`, `future-dated`, `unsigned`, `bad-signature`, `not-the-conductor`, `no-pinned-conductor`, `no-ssh-keygen`, `switched-off`, `stopped-by-kill`, `text-unavailable`, `text-mismatch`, or the door's `no-such-session`, `ambiguous-target`, `door-refused`; `msg` repeats it. Nothing was typed |
| `send-lost` | `rid`, `to_host`, `session` (the target session), `sender`, `msg` (source remote-send; no message id) | the SENDER's stemd declares one of its own requests lost when nothing has answered it after 10 min (LOST_AFTER_S): the target never took it in (its intake off, a host name it does not answer to, its stemd down). Written once; an alert is queued to the sender's session. Wakes the Conductor like any send-lost. The write queue's own send-lost (above) carries a message id instead |

## Board

| state | payload | means |
|---|---|---|
| `ask-woke` | `ask: {id}`, `mid` | stemd queued the resolution of that ask to the session (`session`) that registered a wait on it with `stem-wait`; one per (ask, session), so a restart never wakes twice |
| `steward-note` | `note: {project, steward, take?, recommendation?}` | a project owner's note for the Conductor board, written by `stem-note`. The feed keeps the newest per project and filters it like a title. The `steward` field is self-asserted, and the recommendation is text only |

## The read-only eye door

Written by `stemd` only when it was started with `--eye-door` (see
[SECURITY.md](../SECURITY.md#the-read-only-eye-door)). Both kinds wake, but for one
`eye-door-refused` case: a GET refused for reason `route` on a shape the eye viewer polls
(INTERIM, until the SC-05 routes are on the pin or the eye stops polling unserved routes: exactly `/api/sessions-index` and `/api/focus`, each its own route shape; any other `/api/` miss is the `/api/*` bucket and always wakes) wakes once an hour per shape, and that shape's later lines inside the hour carry `repeat: true` and are quiet
(`eye-door-route-repeat` in `--why`) unless a line counts more than 120 refusals.

| state | payload | means |
|---|---|---|
| `eye-door-refused` | `door` `{method, route, reason, count, keys?, repeat?}`; `session` empty, `source` `stemd` | the read-only eye door on `127.0.0.1` refused `count` requests (404, or 503 for `busy`; nothing served). `method` is one of `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `CONNECT`, `TRACE`, else `other`. `route` is a route **shape**, never the request's own text: one of stemd's routes with `<x>` for the variable segment (`/api/send`, `/api/pane/<x>`, `/api/screen/<x>/stream`), one of the exact polled paths (`/api/sessions-index`, `/api/focus`; interim), else `/`, `/api/*`, `/*`, or `*` (not a path, or not parsed). `reason` is `method` (not GET, or a method http.server does not know; a POST while the signed writes are closed), `route` (a GET off the allowlist; while the signed writes are open, a POST off the three write routes or carrying a query), `segment` (a GET on an allowed shape whose variable segment is refused: `..`, `%00`, `%25`, an encoded slash, non-ASCII), `body` (a GET carrying a body), `peer` (not loopback), `host` (a Host that is not this machine's; checked before the route, so any path with a foreign Host is `host`), `origin` (an Origin header, or Sec-Fetch-Site cross-site or same-site), `malformed` (a request http.server rejected: bad syntax, over-long, too many headers), `deadline` (the request head did not arrive within its 20 s deadline and the connection was closed), `busy` (every connection slot taken) or `overflow`. No header, query value or body is on it. Coalesced: the first refusal for a new (method, route, reason) always writes; repeats are counted for a minute and written by the next refusal for that key or by the flush, oldest held key first either way, at most 12 a minute; past that, a minute writes ONE `overflow` line (`method` `other`, `route` `*`) whose `count` is the refusals held and `keys` how many keys hold them. `repeat` (always `true` when present) is set by stemd only on a GET `route` line whose route is exactly `/api/sessions-index` or `/api/focus` (interim), whose `count` is at most 120, and whose shape already had an unmarked, waking line in the last hour (rolling; a restart forgets it): that line alone is quiet, and only from source `stemd` with no `origin`, session empty, a polled shape, a `count` of 1 to 120 and no `keys`. The first line per shape per hour, a line over 120, every other shape (stemd's own read and write routes, `/api/*`, `/`, `/*`, `*`), every other method or reason (`host`, `segment` and `deadline` included), and the `overflow` line are never marked and wake |
| `eye-door-down` | `door` `{port, error}`; `session` empty, `source` `stemd` | the eye door could not bind `127.0.0.1:<port>` (`error` is the errno's name, e.g. `EADDRINUSE`). stemd runs on without the door and retries every minute; one line per outage. Wakes |

## TLS

| state | payload | means |
|---|---|---|
| `tls-expiring` | `days_left` | stemd's TLS certificate has fewer than 14 days left. It is emitted at most once a day and checked hourly. Renewal is a new chain written over `<state>/tls/stemd.crt`; stemd reloads it within a minute, with no restart |

## Liveness and placement (fleet RFC 4.1)

Written by every collector through one pure module, `bin/_stem_liveness.py`, so a session is judged the same way
whichever host watches it. A liveness line carries a `liveness` object of ids, enums and times (`STATE_KEYS`) and
never free text; a placement line carries `place`.

| state | payload | means |
|---|---|---|
| `session-state` | `liveness` | a session changed class (working, idle, dialog, dead, gone, unknown). Quiet information |
| `session-stuck` | `liveness` | a placed session is stuck by the one rule: a dialog past 15 min, a `loop` idle past 15 min, a `loop` dead or gone past 5 min, or working with no new output for 60 min (`working-stale`, owner only). Repeats at 30 min, 2 h and 8 h after the previous flag, then stops. Wakes, except `working-stale` |
| `session-unowned` | `liveness` | a live session with no placement. Wakes, once, except about a viewer (marked, or `eye`/`perch` by name) or a session on the receiving machine's `stem-place --exempt` list (a host it does not serve): those are drain noise `unowned-exempt` |
| `session-unobservable` | `liveness` | a placed `loop` has been attached by a person, so unreadable, for an hour. Quiet, to the owner only |
| `host-not-read` | `liveness` `{host, source, observed_at, fails, tries, records}` | the worker-panes adapter could not read a worker VM. ONE line for the host at the episode's first failed pass, in place of a `session-state ... -> unknown` per pane: its `records` pane records go unknown in the adapter's state, clocks frozen. Quiet, only from source `adapter:worker-panes` with no `origin` and a `liveness` naming the host with `fails` at least 1 (`host-not-read` in `--why`); any other copy wakes |
| `host-read-again` | `liveness` `{host, source, observed_at, fails, tries, age_s, records}` | the same VM read again: ONE line that closes a `host-not-read` episode. The `records` it froze take back their last class in the adapter's state with no line each; a pane whose class changed while the host was dark gets its own `session-state`. Quiet on the same terms (`host-read-again` in `--why`) |
| `host-unreachable` | `liveness` | a host's sessions could not be surveyed. Once per episode; wakes. For a worker VM: after 3 failed passes in a row, at least 2 of them real tries (`tries`); a pass the poller marked `backoff` (it did not try the host) is not a try |
| `watcher-down` | `liveness` | a Windows watcher gave no usable report for 15 min while its runner answered. Once per episode; wakes |
| `session-placed` | `place` `{host, session, logical, project, kind}` | who a session belongs to and which stuck rule applies (`kind`: `loop`, `interactive`, `job`, `personal`). Written by `stem-place`, a host's stemd, or the seeders. **Advisory routing, never authority:** it decides who is paged and grants nothing. The fold refuses, and counts, a malformed name, an unknown writer, a line for a host the writer does not serve, and `personal` off the operator's list |
| `session-unplaced` | `place` `{host, session, by}` | a deliberate stop: no placement, so no page |
| `session-placement-changed` | `place_change` `{host, session, from, to, source, by}` | an accepted placement changed an existing one's project or kind, or unplaced it. Quiet, so a re-kind of someone's loop is on the record with its writer |

## The work ledger and leases (fleet RFC S6)

The store is the bus: a task's state is a fold over these lines (`bin/_stem_task.py`), exactly as an ask's is. A
task line carries `task` and is written only by its home host (the host in its id); a line from anywhere else is
rejected and counted. A lease line carries `lease` and is written by the box that arbitrates it.

| state | payload | means |
|---|---|---|
| `task-opened` | `task` | a new task with an owner, a project and a `next` action. Refused for a sixth open task for one owner |
| `task-moved` | `task` `{id, to, ...}` | a state change among `todo`, `doing`, `waiting`, `done`, `dropped`, with its clock (`beat_every` or `due`). `done` and `dropped` are final |
| `task-beat` | `task` `{id, next, ...}` | the end of a lap: the clock resets and `next` says what comes after. At least 15 min apart |
| `task-blocked` | `task` `{id, blocker}` | blocked on `ask`, `gate`, `lease`, `handoff` or `external`. The first four stop the ladder until cleared |
| `task-unblocked` | `task` | the blocker cleared, by the owner or the enforcer |
| `task-handoff` | `task` `{id, to_host, to_owner}` | offered to another host and owner. The task moves only when they claim it |
| `task-claimed` | `task` | the receiver took the hand-off; the task's home moves |
| `task-nudged` | `task` | the enforcer sent the one fixed nudge before a rung |
| `task-late` | `task` `{id, rung, reason, to}` | the clock ran out: rung 1 the owner, 2 the reviewer named with `--steward`, 3 the coordinating agent |
| `task-rejected` | `task` `{id, reason, line_offset, kind}` | a task line the fold refused (a second writer, a malformed line), reported once with its byte offset |
| `lease-wanted` | `lease` `{box, task, ...}` | a task asked the box for a lease |
| `lease-taken` | `lease` `{box, task, mode, holder, until, id?, seq?}` | the box granted it, `exclusive` or `shared:N`. A renewal re-emits the same lease id and replaces the holder |
| `lease-released` | `lease` | the lease ended |
| `lease-overdue` | `lease` `{box, task, rung}` | the lease is past its `until`: rung 1 the holder, rung 2 the box's owner |

## Moving work in (fleet RFC S8)

Written by `stem-import --apply` and `stem-import cutover|withdraw` (source `stem-import`). The dry run writes
nothing.

| state | payload | means |
|---|---|---|
| `import-applied` | `import` `{host, build, as_of, counts, sources, ids_sha256, fold_digest_before, fold_digest_after}` | the receipt, written last, after every imported task line. Sources are named by store and sha256 only |
| `cutover-recorded` | `cutover` `{date, hosts, import_receipts, routed?}` | the date the old stores become read-only on this host |
| `cutover-withdrawn` | `cutover` | the cutover rolled back |

## Pins (stem-pin)

Written by `stem-pin install` and `revert` (source `stem-pin`), every field an id, a sha, a stamp or an enum, flat on
the base keys as the grant lines are.

| state | fields | means |
|---|---|---|
| `pin-installed` | `pin, from, build, commits, links, new_links, backup_stamp, smoke` | the live links moved to a new pin. `commits` are the reviewed commits picked onto `from`, or for an `--exact` install the pin's own commit. `smoke` says whether the smoke after the restart passed |
| `pin-reverted` | `pin, to, reason, backup_stamp, links, smoke` | the links moved back (`reason`: `manual`, `suite-regression` or `smoke`). A failed smoke leaves `pin-installed` then `pin-reverted` |
| `pin-install-refused` | `reason` | nothing moved |

## Fabric operations (2026-12-22)

The kinds Brainstem authors for fabric operations. Every other lane, project, key, link and session kind of the
same change is documented in [`galaxy-brain/docs/EVENTS.md`](../../galaxy-brain/docs/EVENTS.md).

"Quiet" means the line does not buy the coordinating agent a turn by itself (`_stem.QUIET_FABRIC_OPS`), unless
its prose reads as a question. "Wakes" means it does.

Key lines (`key-*`, payloads in `galaxy-brain/docs/EVENTS.md`) have their own rule (security review ruling L2 (2026-12-22);
`_stem.QUIET_KEY_LEDGER`). `key-added` and `key-revoked` are quiet ONLY when `source` is exactly `gb-keys` (the
keys-access ledger) and the line has no `origin` key: a mirrored line carries its peer's node name there, and the
key's presence at all, even empty, wakes. Every other `key-*` line wakes, including `key-requested`, `key-in-use`,
`key-revoke-pending`, `key-revoke-failed` and `key-orphan`.

`claude-version` lines have their own rule too (`_stem.CLAUDE_VERSION_STATE`). Nothing in this repository writes one yet.
The payload is `claude_version` `{node, session, running, installed, behind}`, where `behind` counts the releases between
the Claude Code a session runs and the newest one. The line is quiet only when `behind` is the integer 0 or 1. Two or more
behind, any other value, or no payload wakes.

The coordinating agent's own lines do not wake it: stemd's nudge skips every line whose `session` is that agent's own
session name. One set of kinds is never skipped there (security review ruling, 2026-12-24; `_stem.NEVER_SKIP_OWN_STATES`):
the ones that change who may write, send, answer or join. Any writer can put any name on a line, so under that name they
are mail and wake at once, whatever their `source` or `origin`, even a kind that is quiet under another name. They are
`grant-clearance`, `grant-recorded`, `grant-revoked`, `lane-grant-instantiated`, `answer-key-changed`,
`answer-key-removed`, `eye-device-changed`, `eye-device-store-unavailable`, `eye-protected-list`, `device-accepted`,
`device-rotated`, `device-scope-granted`, `device-revoked`, `key-added`, `key-revoked`, `key-revoke-failed`, `key-orphan`,
`peer-admitted`, `peer-revoked`, `peer-token-created`, `peer-token-accepted`, `legacy-switch`, `loopback-trusted`,
`join-invited` and `join-accepted`. While the rotate marker holds, only operator input and the never-hold set wake, so all
but `key-revoke-failed` and `key-orphan` wait until it is gone. Waiting is not losing: a held line stays unread, wakes when the
hold ends (`ROTATING_MAX`, 600 s, at the latest), and gets a line of its own in the digest, never a place in a count.

| state | payload | quiet or wakes | means |
|---|---|---|---|
| `grant-clearance` | `clearance` `{id, capability, target, actor, grant_id, verified, expires_at[, digest]}` | wakes | `stem-grant check --emit-clearance` cleared one actor for one capability and target until `expires_at`. `verified` is `signed` or `attested`. `digest` is there for `eye-act` only: the sha256 of the device's token (not a secret), which `gb peer-token accept-device --scope eye-act` compares with the one it is given. The line is an interlock, not proof: anyone who can append to this bus can write one, so each one wakes, whatever its `source`, `origin` or `session` (the coordinating agent's own name included). Never mirrored between machines |
| `lane-reap-candidate` | `lanereap` `{lane, node, idle_s, ttl_expired}` | wakes | a lane is a candidate for reaping: idle past its `idle_reap` window (a TTL past its end alone is flagged in `ttl_expired`, never a candidate) |
| `lane-grant-instantiated` | `lanegrant` `{lane, template, template_sha8, spec_sha8, grant_id, actor}` | quiet | a lane grant template was instantiated as a grant for one lane |
| `hooks-absent` | `hooks` `{missing, settings_index}` | wakes | expected hooks are missing |
| `hooks-present` | `hooks` `{missing, settings_index}` | quiet | the expected hooks are there |
| `tell-requested` | `tell` `{tid, from, to, bytes, sha256, grant_id, outcome, reason}` | quiet | a tell was asked for. The line carries the size and hash of the text, never the text |
| `tell-relayed` | `tell` | quiet | the tell was relayed |
| `tell-refused` | `tell`, with a closed-set `reason` | wakes | the tell was refused |

## Eye devices (eye plan SC-03)

The kinds Brainstem authors for the eye's device credentials. The device store (`eye-devices`, `eye-devices.tombstones`)
is Galaxy Brain's and only `gb peer-token accept-device` and `gb peer-token revoke` write it; their own lines,
`device-accepted`, `device-rotated`, `device-scope-granted` and `device-revoked`, are documented in
[`galaxy-brain/docs/EVENTS.md`](../../galaxy-brain/docs/EVENTS.md) (section 7c). `answer-keys.json` is Brainstem's:
`gb` never writes it.

Every kind here **wakes**: none is in any `_stem` quiet set, and `stem-keys --selftest` asserts it for these six and
for the four `device-*` kinds; `stemd --selftest-part eye-write` asserts it for the four eye-write kinds below. Each carries identifiers only: a device name, a digest id (`d-` and 12 hex, never the
digest), a key id, a label or a closed code. `session` is empty and `source` is `stemd`, except `answer-key-removed`
written by `stem-keys`, whose `via` says so.

| state | payload | means |
|---|---|---|
| `eye-device-changed` | `eyedev` `{device, change, via: "file"}` | stemd saw the device store change and no local `device-*` line (one with no `origin`) announced that change within 10 s: a hand edit, or a writer other than the CLI. A line covers a change only when its device AND its kind (`device-accepted` added, `device-rotated` rotated, `device-scope-granted` scope-added, `device-revoked` removed) both match it; any other change is reported. Any local line counts, because it wakes by itself: covering a change never makes it silent. `change` is `added`, `rotated`, `scope-added`, `scope-removed`, `removed`, `expiry-changed`, or `hash` (`device` empty: the store's bytes moved with no device change, found by the 5-minute hash below). Found by stat key (inode, size, mtime, ctime, mode, owner) and against the last view kept in `<state>/eye-devices.seen.json`, so a change made while stemd was down is reported when it starts. **Stated limit:** an edit in place (no rename) of exactly the same size inside one coarse ctime tick leaves the stat key equal; every 5 minutes stemd hashes the whole store (sha256 over both files), and a hash that moved while the stat key did not is re-read and reported, so such an edit is seen within 5 minutes rather than a second |
| `eye-device-store-unavailable` | `eyedev` `{device: "", reason}` | the device store cannot be consulted, so every answer key whose label names a device is refused at verify time (fail closed; unlabelled keys are unaffected). `reason` is a closed `<file>: <code>` (the store is untrusted: a symlink, group or other bits, another owner, too large, unreadable) or `import` (Galaxy Brain cannot be imported here; written only while answer-keys.json holds a device-labelled key, since nothing else depends on it). Once per state change: a new reason writes again, and the store coming back resets it |
| `answer-key-removed` | `answer_key` `{label, kids, via}` | the answer-keys.json entries whose `label` is a device's name were removed, atomically, by Brainstem as the file's owner. `via` is `stemd` (the device was revoked, rotated or lost eye-act in the store: never on a bus line alone) or `stem-keys` (by hand). Until it is removed such a key already reads as revoked when an answer is verified |
| `eye-device-first-use` | `eyedev` `{device, digest_id}` | the first request the eye door accepted for this digest. Once per digest, remembered across restarts |
| `answer-key-changed` | `answer_key` `{change: "added", label, kids, alg: "es256", assurance: "click" or "device", via: "stem-keys"}`, or `{change: "send-auth", label, send_auth: "device" or "presence", via}` | an eye device's ES256 key (`click`: WebAuthn; `device`: its silent key, which grants nothing) was enrolled in answer-keys.json by hand (`stem-keys add-device`), or how its sends must be signed was changed (`stem-keys policy`). The kid and the label only, never the key. Removal is `answer-key-removed` |
| `eye-act` | `eye` `{door, device, verb, protected, attached, session?, host?, mid?, request?, via?, kid?, delivery?, gated?}` | the eye door accepted a signed write: `verb` is `answer`, `send` or `unlock`; `via` (`presence`, `window` or `device`) and the signing `kid` on a send, where a `device` one is an ordinary message and never an approval; a `device` answer is input and grants nothing, with the ask's `gated` class; `delivery` on a send, `immediate` (it may be typed into a running turn) or `queued` (it waits for idle), the rule and not the outcome, which is on the `sent` line with the same `mid`; `mid` the queued send's id; `request` the answered ask. Never the text. Never quiet (`EYE_ACT_QUIET_ALLOWED` is False). See [docs/EYE-WRITES.md](../docs/EYE-WRITES.md) |
| `eye-act-refused` | `eye` `{device, verb, code, reason?, door, count, keys?, lost?, kid?}` | the eye door refused a signed write. `code` and `reason` are closed sets ([docs/EYE-WRITES.md](../docs/EYE-WRITES.md)); this line, not the HTTP answer, carries the cause of a refusal made before the signature verified (that answer is always `422 bad_attest`). `device` is empty unless the claimed name is well formed. A silent send refused with `presence-required` after its signature verified is written at once, one line each, with the `kid`. Otherwise at most one per device per minute and ten a minute in all; `count` is the refusals for that device since its last line (repeats are held and counted, written by its next line or the flush after its minute; due devices are written oldest first-held first, ties by arrival, never by name). Past ten lines a minute, ONE line a minute with `code` `overflow`, `verb` `other`, `device` empty, `count` the refusals held, `keys` the devices holding them and `lost` the refusals past the held-device bound |
| `eye-read` | `eye` `{device, verb, door, kid, session, change, until?, pages?}` | a paired device may read one session's chat on the eye door: `change` is `opened` (with `until`) or `ended` (with `pages`, how many were read). A device that opens more than 30 in an hour gets one `many` line an hour (with `count`). Never text, never the pass. `opened` and `ended` are quiet from this machine's stemd (`eye-read` in `--why`); `many` wakes. |
| `answer-rate-exceeded` | `eye` `{kid, device, verb, door, limit, scope}` | `scope` `verified`: one eye key's VERIFIED signatures passed `limit` (12) in a minute; every one past it is refused 429; one line per key per minute. `scope` `device-60s` or `device-3600s`: a silent send key passed `limit` (20 or 300) sends in that many seconds. `scope` `answers-600s`: a device passed 10 silent answers in ten minutes. `scope` `failures` (`kid` and `device` empty): failed verifications across every key passed `limit` (30) in a minute; further failures are refused 429; one line a minute. A failure never counts against a key |
| `eye-protected-list` | `eye` `{change, count?, reason?}` | the personal-sessions list the eye's protected set reads changed: `change` is `changed` or `absent` (with `count`, the number of names it now holds: never a name), or `unreadable` (with a closed `reason`: `missing` (`$STEM_PERSONAL_SESSIONS` names a file that is not there), `unstattable`, `untrusted`, `empty`, `not-json`, `too-deep`, `duplicate-key`, `no-sessions-list`, `bad-entry`). While it is unreadable every session is protected: an eye send needs a fresh presence assertion. The first read writes a line only when it is unreadable |
| `eye-auth-refused` | `eyedev` `{device, reason, door}` | the eye door refused a bearer of the known format. `reason` is `unknown`, `revoked`, `expired`, `wrong-device` or `store-unsafe`; `device` is the name the bearer claims. At most one per device per minute and ten a minute in all. A bearer not of the known format writes nothing |
