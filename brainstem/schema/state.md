# `~/.cockpit` — the state conventions

`$CC_COCKPIT_STATE` overrides the location. Everything below is read by code
somewhere, so an undocumented shape is one that breaks silently.

| path | owner | mode | shape |
|---|---|---|---|
| `events.jsonl` | hooks, daemon, fabric | **append-only** | one JSON object per line, ten base keys |
| `events.cursor` | **the Director alone** | read-write | a byte offset |
| `plans/<session>.yml` | Director | read-write | `plan.schema.json` |
| `briefs/<session>.md` | Director | rewrite | markdown; where a session left off |
| `rotating/conductor.json` | stemd | rewrite (atomic) | `{session, set_at, ask_at}`, ints; the rotate marker, set when the Conductor's rotate brief lands, removed after the `/clear` or an abandon; every reader treats it as lapsed 600 s after `set_at`, so a stale file never mutes a wake. Read only by `stem-events --wait`, and honoured only when stemd's own `rotate-asked` / first `rotate-marker-set` lines carry its `ask_at` / `set_at` (schema/events.md); stemd's nudge uses its in-memory copy |
| `ledger.md` | Director | append | prose. **Legacy** — superseded by the inbox |
| `lan-token` | stemd | `0600` | opaque; its presence widens the bind (unless stemd runs `--loopback-only`) |
| `sweep.json` | daemon + sweep | read-write | transition record, shared |
| `dialog-asks.json` | daemon | `0600` | `{ask_id: {digest, window, ts}}`: which dialog each open dialog-held ask is for, so a restart does not ask again. Never on the bus |
| `bus-integrity.json` | daemon | read-write | bus fingerprint baseline |
| `panes/<wid>.log` | tmux `pipe-pane` | rolling | raw bytes; **not an archive** |
| `uploads/<session>/` | stemd | append | files pasted from the GUI |
| `board.jsonl` | `stem-board` | **append-only** | pins, decisions and the operator's clicks; the open set is a fold, exactly as the inbox is |
| `groom.json` | sweep | read-write | once-per-finding memory for the groomer, pruned to what is still open |
| `unowned-exempt` | `stem-place --exempt` | rewrite | `host:session` per line, `#` comments; a session-unowned for a listed session (a host this machine does not serve) is drain noise here. Read by `_stem.read_unowned_exempt` |
| `focus` | `stem-focus` | rewrite | which session the mirror pane is pointed at |
| `sends/<wid>.ts` | stemd | rewrite | last write to that pane, for send spacing |
| `installed.json` | `stem-install` | rewrite | what was rendered and its checksums, so `--drift` is computable |
| `director/CLAUDE.md` | `stem-install` | rendered | the charter, from `charters/`. **Hand edits are preserved and reported, never overwritten** |
| `charter-local.md` | The operator | read | optional; the fleet's own rules, added after the shipped text of `director/CLAUDE.md`. Owner-only write (its directory too), a regular file, UTF-8, at most 64 KiB, no `@` import, else the install refuses. Spec: `docs/INSTALL.md` |
| `stemd.sock` | stemd | socket | the daemon's control socket (`cockpitd.sock` symlinks to it) |
| `memory.db` | `stem-memory` | **append-only rows** (SQLite) | scoped memories — project, agent, node — with an FTS5 index; a retraction is a new row, never an update. Created by the first write; absent means nothing was ever written. Spec: `docs/SKILLS-AND-MEMORY.md` |
| `memory.json` | The operator | read | optional; names the memory backend. Absent means `local-fts5`, and a name not built here is refused, never imported |
| `skills/staging/<scope>/<key>/<name>/` | `stem-skill stage` | rewrite | authored skills awaiting admission. **No harness reads this** |
| `skills/store/<hash>/<name>/` | `stem-skill admit` | write-once | admitted bytes, content-addressed; what `materialise` copies from |
| `skills/materialised.json` | `stem-skill materialise` | rewrite | every copy Brainstem wrote into a harness dir, with its hash. Kept outside the skill dirs so it never alters the bytes it describes |
| `skills/detected.json` | `stem-sweep`, `stem-skill check` | rewrite | findings already reported, so each reaches the bus once |
| `skills/INDEX.md`, `skills/INDEX.json` | `stem-skill index` | generated | the skills index; `--check` fails on any difference from the generator |

> **This table was ten rows out of eighteen until 2026-08-25**, missing
> `board.jsonl` — the surface the operator actually reads — along with the groomer's
> memory, the focus target, the send clock and the install record. The file's
> opening claim is that everything below is read by code somewhere; what was
> false was the converse. `bin/stemd --selftest` now derives the state paths
> from `_stem`'s own `*_path()` helpers and fails when one has no row here.

## The three rules that are not negotiable

**1. `events.jsonl` is append-only.** Not "should be". The drain nudge is
defined as bus-size-minus-cursor, so any rewrite silently resets cursors to
zero and replays history as if it were new — which happened on 2026-08-17 and
cost twelve days of false replay. stemd now fingerprints the file (inode,
size, head sha256) and emits `bus-rewritten` when the contract breaks.

**2. `events.cursor` belongs to the Director and to nothing else.** A process
that advances it is marking mail read on behalf of the one reader. The fabric's
own docs state this in capitals; it applies to every Brainstem component too.

**3. The absence of a file is a meaning, not a gap.** No plan means `watch`. No
envelope means `watch`. Nothing in Brainstem may treat a missing authority file
as permission, and nothing may write one on a user's behalf.

## The one that surprises people

`panes/*.log` is a **rolling buffer, not an archive** — stemd truncates and
regrows it past a cap. One file was measured going 4,138,180 → 3,938 → 22,216
bytes across three consecutive reads. Freeze a copy before measuring anything
from it.
