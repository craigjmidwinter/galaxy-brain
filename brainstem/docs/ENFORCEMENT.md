# The enforcement map

**Which rules refuse, and which merely ask.**

An operator who believes a charter rule is enforced will make a decision that
assumes a refusal that never comes. So this is written from tracing the source,
with the file:line, and it is deliberately unflattering.

**How to read a citation.** A rule cites `file` `symbol()` and then a fragment
of the line that enforces it — `` `_stem.py` `gate()` — `a dialog is on screen` ``.
Grep for the fragment inside that symbol and you are looking at the code.

Line numbers were tried first and were the wrong anchor: they are correct on the
day they are written and wrong after the next edit anywhere above them. Between
2026-08-25 and 08-26 every one of these moved five times, and the check that
caught it fired on all five — a check firing every time on the same class of
change is not a check doing its job, it is an anchor choice sending a bill. The
fragment moves with the code. `bin/stem-install --selftest` resolves each one
and fails if it is absent or ambiguous, which is a failure that MEANS something:
the branch was deleted or its message reworded.

Three categories:

- **code** — a program refuses, raises, or makes the bad state unrepresentable.
- **detector** — nothing stops it, but a violation lands on the bus after the
  fact. Weaker than a refusal, far stronger than a sentence.
- **charter** — prose in a markdown role-prompt. An agent may simply not follow
  it and **nothing will notice**.

---

## Code-enforced

| rule | where | what stops you |
|---|---|---|
| Never type into a `dialog` pane | `_stem.py` `gate()` — `a dialog is on screen` | returns `refuse`; `stem-send` exits 2 |
| Never type into a `never-started` pane | `_stem.py` `gate()` — `never-started: no Claude in that pane` | same — the text would be *run* by a shell |
| Never send into a `working` pane | `_stem.py` `gate()` — `a turn is running (%s)` | returns `hold`; queued, retried, never dropped |
| Never type over a line a human already typed | `_stem.py` `composer_state()` — `the operator is typing` | `gate()` returns `hold` on the queued path; `stem-send` exits 2 on the direct one (`there is already a line in`). **One test, two callers** — it lived only inside `gate()` until 2026-08-25, so `--no-daemon` had no composer check at all |
| An answer must DECIDE about dissent | `stem-answer` `file_answer()` — `refusing — say either --dissent` | refuses to file when neither `--dissent` nor `--no-dissent` is given. An omitted null and a considered one are the same bytes, and the field is worthless the day they are |
| Overruling a dissent carries a reason | `stem-answer` `override()` — `--reason is required` | refuses without one. Complying is free and dissenting is free; this is the one move that costs a sentence, and it sits on the side holding the authority |
| A held message is never force-delivered | `stemd` queue | past `STUCK_AFTER` it is *reported* stuck and keeps waiting |
| The human-key channel cannot carry text | `_stem.py` `HUMAN_KEYS` | a closed token whitelist; **no parameter exists** that becomes typed characters |
| …and refuses when there is no dialog | `key_gate()` | opposite polarity to `gate()`; a pane satisfying one fails the other |
| One writer types into panes | `stemd` selftest | the queue and `stem-send`'s direct path are the only callers of `send_keys`, `type_text` and `press_enter`, asserted by a scan of `bin/` — the doorbell and `stem-ring` were deleted, and until 2026-08-25 that deletion WAS the mechanism, which is a fact about history rather than a guard against the next one |
| The deterministic filter's deny-list | `_stem.event_noise` | unclassified kinds are **shown**; fails toward the human |
| The filter runs before the router | `_stem_router.route` | raises `ValueError` on any event the filter suppressed |
| The router cannot lower a verdict | `_stem_router.merge` | `max` over rank, exhaustive over every (rule, model) pair |
| …and an answer it cannot read ESCALATES | same | a second claim, and until 2026-08-25 an untested one: `got == rule` satisfies "never lowered" by construction, so a model returning a typo would have fallen back to the *rule* verdict — `noise` for anything routine — and a model malfunction would have made the fleet quieter |
| …and cannot be crashed by one | same | `model not in RANK` raised `TypeError` on an unhashable value. A crash in the component that decides whether the reader hears about an event is worse than an escalation: it takes down the routing pass instead of surfacing one uncertain line |
| The router has no verdict meaning "resolved" | `_stem_router.VERDICTS` | three members; the selftest fails if a fourth appears |
| The router has no path to an ask | `stem-router` selftest | `tokenize` scan of both modules, comments and strings dropped |
| Ask-shaped prose escalates regardless of model | `rule_verdict` | decided *before* the model runs, then merged |
| An ask cannot be minted without a question | `stem-ask` | exits non-zero on empty text |
| `resolved` is absorbing | `_stem.fold_asks` | rank-monotone fold; an ask cannot reopen |
| The viewer is read-only | `stem` selftest | scans its own source for mutation verbs — typing, POSTing, the filesystem, the network and tmux state, each token checked against the body before it was added |
| The daemon is on loopback unless a LAN token exists | `stemd` `bind_host()` — `LAN_HOST if token else LOCAL_HOST` | the one place the bind address is decided; `--revoke-lan` deletes the file and the next start is `127.0.0.1` again; `--loopback-only` can only narrow it, never widen |
| Local access is decided on the SOCKET PEER | `stemd` `_from_loopback()` — `self.client_address` | `X-Forwarded-For` is never consulted, so a header cannot buy local — the nginx in front is a LAN client and presents the token like any other |
| The bus is append-only | `stemd` `bus_guard` | **detector, not a refusal** — see below |
| Only the Director's cursor is written | `stem-events` selftest | no component but `stem-events --ack` calls `write_cursor`, asserted by a scan of `bin/`. This said "by construction" until 2026-08-25, which is an honest way of writing "nothing checks this" |
| Notifications are Conductor-only | `_stem.silent_notice` | pure function; every other session returns `None` |
| One notification per transition | `silent_findings` | shared state file; a flap cannot re-announce |
| A memory search never reports an unsearched scope as zero | `stem-memory` `exit_code()` — `return EXIT_UNSEARCHED` | exit `4`, not `2`, when any scope in view could not be searched; each scope carries its own status and reason (added 2026-09-27) |
| A memory is written only into a scope the writer can key | `stem-memory` `write()` — `cannot write %s scope here` | no repo → no project write; no `KATRA_AUTHOR` → no agent write. Nothing is guessed from a directory or session name |
| Fabric-scope memory is not writable while gated | `stem-memory` `write()` — `fabric scope is not writable` | refused until the roadmap's fabric gate clears |
| A memory backend not built here is never imported | `stem-memory` `provider()` — `is not built here (known` | a name in `memory.json` is enumerated in the refusal, never loaded |
| Only a memory's writer can retract it | `stem-memory` `retract()` — `only its writer can withdraw it` | the comparison is code; the identity it compares is `KATRA_AUTHOR`, which on one host is attestation (charter), as everywhere else here |
| Nothing reaches a harness skill dir except admitted bytes | `_stem_skill.py` `materialise()` — `admitted bytes missing or altered in the store` | materialise iterates the admitted fold only and re-hashes the content-addressed copy at the moment of writing; staging edits after admission never leak in (added 2026-09-27) |
| A staged skill has `name` and `description` | `_stem_skill.py` `validate()` — `frontmatter needs both` | `stem-skill stage` refuses; also a name that is not the directory, and any symlink inside (`content_hash()`) |
| An admission names who made it | `_stem_skill.py` `_actor()` — `an admission must name` | refused without `KATRA_AUTHOR`. The name itself is attestation — see Charter-only |
| A Brainstem skill cannot take a harness-managed name | `_stem_skill.py` `admit()` — `is the name of a harness-managed skill` | Claude Code will not load a claude.ai-synced skill when a local one shares its name, so this would silently displace one |
| Materialise never overwrites what it did not write, or its own edited copy | `_stem_skill.py` `materialise()` — `an entry Brainstem did not write is already there` | the ledger (`skills/materialised.json`) records every copy it wrote; anything else, and any of its copies that drifted, is reported and left |
| Fabric-scope skills are not stageable or admissible while gated | `_stem_skill.py` `_require_key()` — `fabric scope — ` | refused until the roadmap's fabric gate clears; when it does, the design needs the operator's line in `admitted-skills` per node |
| A project layer is declared by the repository, never inferred | `_stem_scope.py` `declared_layers()` — `is not a plain relative path` | `.stem/projects` lines that are absolute or contain `..` are refused and reported; a directory not declared keys the repository, whatever it is named (added 2026-09-27, monorepo M1) |
| Where there is no unix socket (Windows), only this user can reach stemd's control port | `stemd` `_serve_conn()` — `hmac.compare_digest` | loopback TCP carries a per-start random key from a 0600 file in the state home; a missing or wrong key gets `unauthorised` and nothing runs. On Windows the file's protection is the state home's ACL, not mode bits (added 2026-09-27) |
| An unsafe local charter is never rendered | `stem-install` `read_local()` — `a symbolic link (not followed)` | a link, a file or its directory that group or others can write or another user owns, a non-regular, oversized or non-UTF-8 file, or an `@` import in it, stops the install before it writes anything. Any program running as the operator can still write a file that passes |

## Detectors — violated freely, reported afterwards

| rule | detector | what you get |
|---|---|---|
| A Director must not rank a project's roadmap | `stem-metrics --ranking` | reports every `plans/*.yml` carrying `on_deck` and when it was last written. **DETECTOR, not code, until the nine files migrate** — the daemon's dispatch loop reads `on_deck`, so deleting its support today breaks dispatch for nine projects before one session has migrated. Deletion is the LAST step |
| Asks are minted, not written by hand | `stem-ask --audit` | `ask-audit-fail` on the bus for ask-shaped prose with no `[ask:` |
| The bus is append-only | `Watch.bus_guard` | `bus-rewritten`, with sizes, checksums and bytes lost |
| A charter is the one that was shipped | `stem-install --drift` | per-charter `DRIFTED` / `template moved upstream`; the operator's `charter-local.md` has a row of its own |
| A silent class stopped being true | `recovered` events | how long it held, so a blip reads as a blip |
| A harness skill nobody admitted | `stem-skill check`, and `stem-sweep` every run | `skill-unadmitted`, once per finding. **The escape hatch**: any process can write straight into `~/.claude/skills`, `~/.agents/skills`, `~/.codex/skills` or a repo's `.claude/skills` / `.agents/skills` / `.codex/skills` (all watched); nothing can intercept a harness's own loader. Runs only where the sweep is scheduled |
| A second event bus growing on this host | `stem-sweep`, every run, on a host whose sweep is scheduled | `bus-split`, once per growth episode. Candidates are compared by resolved path, so a symlinked alias is one bus. Built after galaxy-brain's `bus_path()` split fabric's bus for 12 days unseen |
| A materialised skill whose bytes changed | same | `skill-drifted`, once per finding; materialise refuses to overwrite it |
| The skills index matches its generator | `stem-skill index --check` | exits 1 on a hand edit, drift or an unadmitted skill. **Code** in `run-tests.sh` via the selftest, **detector** against live state |

---

## Charter-only — and this is the honest part

**None of the following is enforced. An agent that ignores them succeeds.**

| rule | what actually happens if ignored |
|---|---|
| **Never dispatch beyond the granted autonomy** | **Nothing.** Traced end to end: `read_plan()` and `session_autonomy` are read only by the daemon's `plan`, `plans` and `set_autonomy` ops — display and setting. **No send path consults them.** `stem-send` never opens the plan file. A director may dispatch into any session whose pane is idle, plan or no plan, `watch` or not. |
| "No plan means `watch`" | The default exists in `read_plan()` and is returned to *readers*. Nothing acts on it. |
| `--force` is the operator's flag, not the Director's | `--force` bypasses the daemon entirely and skips two of the refusals in `stem-send`: never-started (`has no Claude Code running in its agent window`) and a human's draft (`there is already a line in`). It names on stderr what it is typing past, including the draft itself, and types anyway. Any caller may pass it. It never skips a dialog it recognises (`has a dialog on screen and this never answers one`) or a pane that cannot be read, before typing or before Enter. |
| Never approve anything / never answer a permission prompt | The key channel refuses when no dialog is up — but when one *is* up, it is designed to answer it. Who may press is charter-only. |
| Never notify without a specific extracted ask | `silent_notice` restricts *which session*, never whether the message contains a real ask. `terminal-notifier` is a shell away regardless. |
| Never `--ack` before you have acted | The cursor moves when asked. Nothing checks that anything happened. |
| "LAN serving, RFC1918 only" | The daemon binds `0.0.0.0` once a token exists — **every interface the host has**, not a private range. RFC1918 is a property of the network and its DNS (a private address, no WAN forward, no tunnel), not of this code. A new interface — a VPN, a tethered uplink — puts the daemon on it, and what stands between that and a POST that types into a bypass-permissions session is one bearer token over cleartext HTTP. `stemd`'s own header says as much; it was simply not written down here. |
| Never touch a session's files or git state | Every session runs with the user's own permissions. This is a norm, not a boundary. |
| `/clear` hygiene — brief first, only on the nudge | `--clear-first` is available unconditionally. |
| Filing the answer through `stem-answer` at all | nothing checks it. The typed null is code AT THAT DOOR; choosing to use the door is not, and will not be until `envelope.schema.json` has a reader — it is designed-not-built in this same file |
| Managers carry ask_ids, never prose | Not implemented; there is no manager tier yet. |
| Envelope admission | **Designed, not built.** `envelope.schema.json` exists; no code reads it. |
| Agent-scope memory keeps one agent's memories from another | **Weaker than charter: a retrieval filter.** Every agent on a host is the same uid and can open `memory.db` directly or set `KATRA_AUTHOR` to another name. It stops accidental retrieval, not a process that wants the rows. Isolation needs separate OS users (`docs/SKILLS-AND-MEMORY.md`) |
| The shipped charter wins over the local one | The rendered text says so, and nothing checks it. An agent may follow the local line instead. |
| Who admitted a skill | The `actor` on `skill-admitted` is `KATRA_AUTHOR`, an environment variable any process can set, and every agent on a host is the same uid. At agent scope author and admitter are the same agent two commands apart: admission buys a hash-pinned record and a detector, not a second pair of eyes |
| What an admitted skill may do | **Nothing bounds it.** An admitted skill can instruct an agent to do anything that agent can already do. The envelope is read by nothing (above), and this design does not lean on it |

---

## Routing — designed, not built (`PROPOSALS-MESSAGING.md`)

Listed here so the map stays one document rather than two that disagree.
**None of these rows is built.** They are what the messaging design commits to,
and the split between them is the point: routable rules become code, judgement
stays charter.

| rule | category | note |
|---|---|---|
| Topology: who may address whom | code | admission at **delivery**, because an append-only bus has no write to hook |
| A refused directive is audited | code | `directive-refused` carrying from, to, and the rule |
| A directive is typed only through the local gate | code | no second typing path; the wire carries data, never keystrokes |
| Duplicate claims are refused | code | id plus claim record, same discipline as `reconcile_sends` |
| Cross-host `from` matches what that peer may speak for | code | `origin` is assigned by the RECEIVER's federation code |
| An unclaimed directive is reported | detector | `directive-unroutable`; with delivery decentralised nobody owns one by default |
| Same-host `from` is genuine | **charter** | any local process may assert it — the boundary is the machine |
| Whether a directive is a *good idea* | **charter** | admission checks the envelope, never the judgement |

## What follows from the map

**The single largest gap is autonomy.** It is the most consequential rule in the
charter — it decides whether an agent may act unprompted on the operator's fleet — and
it has no code behind it at all. Everything protecting a session today protects
it from being typed into *at the wrong moment*, never from being typed into *by
someone with no authority to*.

Three ways to close it, in increasing cost:

1. **A detector, today.** `stem-send` reads the plan and emits
   `dispatch-out-of-envelope` when it sends into a `watch` session. Cheap,
   changes no behaviour, makes violations visible. This is the same move the
   turn auditor made for asks.
2. **A refusal, behind a flag.** `stem-send --respect-autonomy` refuses,
   default off, so the fleet can be migrated without a flag day.
3. **A refusal by default**, with `--force` as the human override it already is.

**The general rule this map implies:** when a charter rule's violation would be
expensive, either move it into code or give it a detector. A rule with neither
is a preference, and it should be written down as one so nobody plans around a
guarantee that is not there.

**And a caution about this document.** It was written by tracing the source at
one commit. It is a snapshot, and the failure mode of an enforcement map is that
it keeps saying "code" after somebody deletes the check. Every row above that
says *code* names a file, and most name a selftest; the rows worth trusting are
the ones a test would fail without.
