# The Conductor board feed

`stemd` builds the overview's Conductor page (`snapshot/1`) from the bus and puts it to
`PUT /api/boards/<board>`. Before this, an agent (the clerk) assembled the page by reading
status text and briefs. The operator, 2026-10-23: "i think your overview should definitely be powered
by hooks as much as possible instead of agent managed".

Code: `bin/_stem_boardfeed.py`, wired in `bin/stemd` (`board_feed`, `board_feed_loop`).
CLI: `stem-board-feed --dry-run | --status | --mint-token [--rotate]` (`--rotate` replaces an existing token).


**An alert is somebody's job, with a deadline.** A `stem-board` alert or todo names the lane that fixes it
(`--owner`) and how long it may stand (`--max-age`, default 48 h for an alert, 7 d for a todo); past it, it shows as
`stale · owner X · N d` in the owner's lane, the sweep writes one `board-stale` line to the owner, and
`stem-board --check` fails. A finding a lane can fix never goes on the operator's decision list.

## It ships off

The feed sends nothing until all three of these hold. Each one is re-checked on every cycle,
so removing any of them stops the feed with no restart.

- `<state>/board-feed.json` says `{"enabled": true, "url": "https://<overview>/api/boards/conductor"}`.
  - The url must be exactly `https://<host>[:port]/api/boards/<board>`. Plain `http` is allowed
    only to loopback, so the bearer never crosses a LAN in the clear.
  - The PUT ignores `HTTP(S)_PROXY` and never follows a redirect.
  - It may carry no userinfo, no query and no fragment.
  - `board` defaults to `conductor`.
  - `expected_every_minutes` defaults to 15 and may be 2 to 1440.
  - `alert_after_hours` defaults to 6 and may be 1 to 168 (see "Down alert" below).
  - **It is a trust file:** it decides where the bearer goes, so only its owner may write it. On POSIX it
    must be owned by this user with no group or other write (`chmod 644`; a umask of 002 creates it
    group-writable, which turns the feed off), and on Windows no principal but the owner, SYSTEM and
    Administrators may hold a write right. A link or a non-regular file is refused too. The token is never
    read while the config fails this, and `stem-board-feed --status` names the reason.
- `<state>/board-feed-token` exists. It must be a regular file this user owns, mode 0600.
  Anything looser is refused.
- `STEM_BOARD_FEED` is not `off` (`0`, `false` and `no` also turn it off).

**The token (review item F1).** `stem-board-feed --mint-token` writes the token 0600 and prints
only `sha256:<hex>`. That hash is the only thing that crosses to the overview's env. The
value is never printed, logged or put in the state file. The PUT reads it from the file,
in-process, and never passes it in argv.

## What it reads, and what it never reads

| Input | Used for |
|---|---|
| bus `ask-opened`, `ask-acked`, `ask-resolved` (stemd's shared AskIndex) | the open asks, their text as the ONLY excerpt, and waiting_on_owner |
| bus `state`, `session`, `origin`, `ts`, `cwd` of activity and health events | last activity (that name on any runner), `blocked`, idle dust; `cwd` only to find the repo, never emitted |
| `git log -1 --branches` in a local session's cwd (cached 5 min) | last activity: commits |
| `plans/*.yml` (`read_plan`) | one initiative each: the goal as its title (quoted spans removed), autonomy, the on_deck count |
| `briefs/*.md` | which initiatives exist; neither the text nor the file time is used |
| `briefs/conductor-holds.yml` | dust (kind, ref, since), `held`, and ask-project aliases. A hold's `note` is never carried |
| stemd's survey (this machine) | tmux last-output time and footer class; idle dust for local sessions (`prompt-idle` for 12 h) |
| sessions index (`_stem_sessions`) | which sessions exist, and on which host |

**What it never reads (B5, F2):**

- An event is cut down to four fields on the line that parsed it, so `last_msg` and `msg`
  are never read.
- Panes, transcripts, and the text of briefs and notes are never read.
- The selftest seeds a marker string into every one of those places and asserts it never
  reaches the snapshot or a log.

## Lanes: one per real project

Lanes are canonical PROJECTS from the Conductor's registry, the `projects:` section of
`briefs/conductor-holds.yml`:

```yaml
projects:
  willow-toolbox:
    owner: product-owner
    members: [willow-toolbox, willow, willow-dev, product-owner]
```

Mapping:
- **Listed names.** Every plan, session and ask-project name is mapped through the registry:
  `project` is the canonical id, and `owner` is the registry's owner.
- **Unlisted names.** A name the registry doesn't list keeps its own lane, with itself as owner.
  It is reported in the state file's `counts.unlisted`, and logged once whenever that list
  changes, so the Conductor can add it. Nothing is guessed.

Why: one live board showed about 40 lanes when session and owner names were used as
projects.

## Project lifecycle (`projects[]`)

Overview's snooze shelf, sleeping asks and the snooze and wake buttons read `projects[]`
(board-schema.js, unchanged). The feed sends one entry per project in the Conductor's
registry, plus any project the bus has a `project-snoozed` or `project-woken` line for, sorted
by id:

```
{"id": "willow-toolbox", "state": "snoozed", "snoozable": true, "since": "2026-11-11T20:00:00Z"}
```

- **`id`** is lowercase. A registry "Product" and a bus "product" are one entry, and an id
  with a trailing newline (or anything else outside the server's pattern) is never sent.
- **`state`** is the direction of the latest lifecycle line in file order (`active` or
  `snoozed`), as `stem-project` folds it, and `active` when there is none. A skewed clock
  cannot make an earlier snooze beat a later wake.
- **`snoozable`** is the registry's flag: true unless the Conductor wrote `snoozable: false`.
- **`since`** is that line's ts, through the same future clamp as every other stamp. It is
  left out when the project never changed state.
- **Nothing else is copied**: no reason, no `by` and no text. A lifecycle line is a trigger,
  so a snooze or a wake republishes within the debounce.
- With no registry and no lifecycle line, the key is left out.
- More than 200 entries: the first 200 by id are sent, and `counts.projects_dropped` in the
  state file says how many were not.

## Project notes (`steward_notes[]`)

These implement the overview's notes contract, live at overview 77a7d3c, with four review additions. Each
project's owner writes one file, `<state>/notes/<project>.md`:

```
---
steward: product-owner
project: willow-toolbox
---
take: one paragraph of plain text
recommendation: one line of plain text
```

How the feed handles them:
- **What is copied.** The feed copies one note per lane into `steward_notes[]`.
- **Filtering.** `take` (at most 500 characters) and `recommendation` (at most 300) go through
  the same filters as titles: invisible characters stripped, URLs become `[link]`, secrets
  `[redacted]`, device ids `[device-id]`.
- **`written_at`** is the file's own mtime, so a note that stops being updated ages on the board.
- **The `steward` field is self-asserted**, and the page labels it as such.
- **The recommendation is text only**, never an action.
- **Dropped and counted:**
  - a note whose project has no lane is an orphan;
  - a note with neither take nor recommendation is empty;
  - a file with no frontmatter or no `steward` field is malformed, and so is anything in `notes/`
    that is not a regular file (a FIFO, a device or a symlink). These are opened
    non-blocking, so they can never hang the feed.
- **Two notes for one lane.** The newest wins, whichever source it came from; the server
  refuses a duplicate, so the feed never sends one.
- **Republishing.** An edited note triggers a republish.
- **Owners on another machine** use `stem-note --project P --take ... --recommendation ...`.
  It appends one `steward-note` event to that machine's own bus, and fabric's peer mirror
  carries it here (with `origin` attached). Nobody writes a fabric file and no agent relays
  the text. A bus note's `written_at` is the event's own ts. Per lane, the NEWEST of the file
  and the bus note wins. The note is read from its own `note` payload, never from `last_msg`
  or `msg`.
- **A bus note is not proof of authorship.** The bus has no authenticated sender, so ANY
  agent on any machine can `stem-note` ANY project, under any `steward` name. The board labels
  the `steward` field self-asserted for exactly this reason. `origin` says which machine the event
  came from, not who wrote it.
- **What this reader cannot check.** Owners never paste text the operator typed. That is a charter rule,
  and this reader has no way to enforce it.

## Status, by rule

Applied in this order:

1. **held**: a hold's `ref` equals the initiative id.
2. **waiting_on_owner** (canonical; the overview also accepts an older alias that named the operator, `S_STATUS_ALIASES` in the code, which the feed never emits): an open ask's project equals the initiative id, after `aliases`.
   `blocked_by` lists those ask ids.
3. **blocked**: the initiative's own session's last health event is `dead` or
   `never-started`. `stalled` is not used, because viewers stall and recover all day.
4. **stale**: no activity for 5 days. Activity is evidence of work: bus activity, this
   machine's survey, or a commit. It is NEVER a file time (a review finding: plan mtimes made
   23 of 31 cards look stale). With no evidence, `last_activity_at` is null, the notes say "no activity
   evidence", and the card is never stale. A date is never faked (a review ruling). Every
   card's notes name their evidence.

   **Server support.** The overview accepts null since 16:16Z on 2026-10-23
   (`SERVER_NULL_ACTIVITY = True`). Board v1 required a timestamp. Against an overview that
   predates the change, set it False, and the feed then refuses such a snapshot itself rather
   than sending a 400.
   A bus timestamp more than 5 minutes in the future is dropped when it is folded, so it
   cannot pin a session's activity.
5. **moving**: anything else.

**Not emitted:**

- `done`: no structured source says an initiative is done.
- katra status: no plan names its epic, and joining by title would be a guess.

## Timing (review items F3, F4)

- **When it publishes:**
  - A trigger event (activity, health, ask, `job-*`) or an edited plan, brief or holds
    file marks the board dirty.
  - A dirty board is sent at most once per 60 s.
  - A quiet board is still sent every `expected_every_minutes`.
- **Where it runs:** in its own stemd thread, so an overview that is down holds that thread
  and nothing else.
- **When a send fails:**
  - It backs off at 60, 120, 240 s and so on, up to 900 s.
  - Nothing is queued. Every attempt rebuilds from the current state, so the latest
    snapshot wins.
- **Version:** `max(previous + 1, now)`, persisted before the PUT. It keeps climbing
  across restarts and clock steps.

## Refusals (B3, B6, B9)

**Cleaning.**

- Every string is plain text, with code-point caps.
- Controls, bidi characters and zero-width characters are stripped.
- URLs become `[link]`, and anything secret-shaped becomes `[redacted]`. Anything
  still holding `://` after that is a link too, so no field can trip validate's URL scan.
- Contact details become `[contact]`: `mailto:`/`tel:`/`sms:`/`callto:` links, e-mail
  addresses with a dotted domain, and numbers written as phone numbers (3-3-4 groups, or
  `+` with 10 to 15 digits). A bare run of digits is not a phone number, because an epoch
  is ten digits. This is a scrub in `plain()` only: `validate()` does not refuse on it, so
  it cannot block the board (privacy review, 2026-11-04).
- Every one of these patterns runs on untrusted, uncapped text, so each is linear: a match
  starts only where a run starts, and every repeat is bounded (a DNS label at most 63, an
  address local part at most 64). The selftest times them on 20 KB hostile inputs.
  Before 2026-11-04 the domain branch took over 5 s on 5 KB, and the secret `assignment`
  rule 62 s on 20 KB.
- As a backstop, `plain()` cuts its input to 8 times its cap before any pattern runs. It
  drops the token the cut splits, so no partial address survives. With quotes being dropped,
  it also drops a quote the cut left open, together with its words. `validate()` scans uncut.
- Device identifiers become `[device-id]`: serial numbers (`SN 09UZ...`), MAC addresses, IPv4 and
  IPv6 addresses, UUIDs, runs of 12 or more digits, and runs of 10 or more characters that mix
  letters and digits.

**Timestamps.**

- A future timestamp is clamped to now and counted as `clock_skew`.
- A timestamp that is not a number is dropped and counted.

**The server's rules.** `server_problems()` mirrors the overview's `ingest()` rule for rule:
- required fields, including `sessions[].since`;
- no empty strings, so an empty `text_excerpt` is omitted;
- the `project` pattern;
- `owner` at most 60 characters;
- ISO timestamps with a zone.

The selftest runs every one of the overview's own test vectors (`schema/board-v1-vectors/`)
through it.

**Validation, after the build.**

- `validate()` re-checks everything: ids, uniqueness, dangling refs, caps, size, limits,
  and secret, device-id, URL, invisible-character and future-time scans.
- A failure refuses the whole snapshot. **An ask's excerpt cannot be that failure:** the
  build runs the same string scans on each excerpt and omits one that would trip them,
  counted as `excerpt_dropped`. Any `scheme://` is a link and becomes `[link]`, not only
  the named schemes: from 2026-10-26 to 11-04 one ask quoting a browser-internal address
  refused every snapshot and the board sat stale for 8.5 days.
- The log and `board-feed-state.json` name the rule and the field path only, never the text.

## Operating it

- `stem-board-feed --dry-run`: builds from this machine's state and prints the snapshot.
  It sends nothing.
- `stem-board-feed --status`: shows whether the feed is on or off and why, whether the
  token is present (its mode only), the last result, and `last ok:` as an age ("8d 12h
  ago, NOT PUBLISHING since").
- **Down alert:** once the board has gone `alert_after_hours` (config, 1 to 168, default
  6) without a good publish, for any reason (refused, no token, a failed PUT), the feed
  puts `board-feed-refused` on the bus, and again once a day while it stays down. It
  escalates in the router, so the Conductor's digest shows it.
- **Dropped sessions:** a session whose name or host trips a privacy rule is left off the
  snapshot and counted (`counts.session_dropped` in the state file), so one bad name never
  refuses the whole board. When the per-runner counts appear or change, the feed puts one
  `board-feed-dropped` line on the bus, at most one an hour, naming the count and the runner
  and never the session (`board-feed: 1 session dropped by privacy filter on worker-1`);
  a runner whose own name trips a rule is written `an unnamed runner`.
  A steady count does not repeat; a count back at zero is forgotten silently.
  The line is quiet information for the Conductor (from source `board-feed` only); the
  `board-feed-refused` alert still wakes it.
- **Off:** set `"enabled": false`, or `STEM_BOARD_FEED=off` in stemd's environment.
