# Proposal — the Fabric TUI: k9s for the agent fabric (design + build spec)

The operator's scope ruling, near-verbatim: the cockpit/workflow structure is one thing; *"the command line
k9s style tool is something that is more tightly coupled to the agent fabric."* So the TUI is to the fabric what **k9s is to Kubernetes**: a *third-party-style*, generic client of
the platform's API — coupled to the fabric, but knowing **nothing** about the specific things running
on it (no directors, managers, projects, or cockpit concepts). k9s is **not** shipped with k8s, and
that is the point: the coupling is to the *API*, not the packaging. The fabric TUI **may well live in
this repo anyway** — that is incidental, not the basis of the analogy. The cockpit is just one thing that runs *on* the fabric and
happens to pin a session called "director"; the tool only ever knows *pins*, *runners*, *sessions*,
*jobs*, *peers*.

**This supersedes `PROPOSALS-UX.md` §2 by the operator's explicit ruling.** That (Codex-reviewed) proposal
argued the TUI should *not* be built — "the split-of-ssh-attaches IS nested tmux", so ship a thin
`fabric attach` launcher and put the rest in the web UI. The operator has reversed that: the TUI **is**
built, it is the fabric's own, and the nesting objection is answered by their own requirement —
**the panes are TUI-owned embedded PTYs, and the TUI is not tmux**, so a pane attached to one remote
tmux over ssh is a single tmux, not a nested one. `PROPOSALS-UX.md`'s **web UI** half is unchanged and
complementary; only its "no terminal TUI" conclusion is overruled.

> **BUILD IS GATED — read before dispatching teams.** cc-cockpit is pausing its own TUI and writing a
> **HANDOFF note** in its repo (bus-fold views, `--once`/`--json` plumbing, lessons). As of writing
> **that note is not yet in `~/workspace/cc-cockpit`** (checked). The operator said *read it before
> building*, so this document is the design; the Opus-team build starts once (a) the handoff lands and
> is folded in, and (b) the operator has seen this design. The two things the handoff most affects are §6
> (the read plumbing) and §4's bus-fold view — both are flagged `[RECONCILE-WITH-HANDOFF]`.

## 0. What it is, and what it deliberately is not

- **Is:** a full-screen, interactive terminal app — k9s-grade live tables, a breadcrumb header, a
  command palette, drill-in, logs, and **embedded terminal panes** — that observes and drives *any*
  fabric, over the fabric's own GET API. One binary; it may live in this repo's `bin/`, but that
packaging is incidental — it is a generic client of the fabric's API, nothing more.
- **Is not:** aware of the cockpit's concepts. There is no `director`, `manager`, `project`, `ask`,
  or `brief` anywhere in this tool. Those are cockpit words. The tool's vocabulary is exactly the
  fabric's: **runner, session, job, peer, bus**. If the cockpit wants a "director" always in reach,
  it pins the session named `director` (§5); the tool just stores an opaque pin.

## 1. The defining constraint: stdlib-only curses + pty (CONTRACT §0.1)

The fabric is **Python 3.8, standard library only, no pip ever.** So this is k9s-grade UX with **none
of k9s's stack** — no Go, no tview/tcell, no textual, no rich. The whole TUI is built from:

- **`curses`** — the full-screen UI: windows, tables, colour, key handling, resize. (stdlib)
- **`pty` + `os` + `select`/`selectors`** — the embedded terminal panes: the TUI spawns a child in a
  pseudo-terminal, pumps bytes between the child's PTY and a curses region, and multiplexes several
  at once. This is how the panes exist **without tmux** — the TUI *is* the multiplexer. (stdlib)
- **`urllib` + `json`** — the read client against the fabric's GET API; **`http.client`/SSE** for the
  live streams. (stdlib)
- **`subprocess`** — for the local write acts (`fabric post`, `session request`, …), which are
  never network-exposed (§10.2), reused rather than reimplemented.

That constraint is not a handicap to apologise for — it is the reason the tool ships *inside* the
fabric with zero install friction, on the exact 3.8 floor host-a/any runner already has.

## 2. The generic resource model (what k9s "resources" are here)

k9s is resource-centric: pick a resource, get a live table, drill in, act. The fabric's resources,
each backed by a GET route that already exists (`agentfabric/api.py`) or by a local read:

| resource | alias | live table columns | source |
|---|---|---|---|
| **runners** | `ru` | name · os/labels · bind · agent-auth state · last-health age | inventory + each peer's `/api/health` |
| **sessions** | `se` | name · runner · kind · state (live/ended) · age · pinned? | `/api/sessions` per runner |
| **jobs** | `jo` | job-id · assignee · state · artifact · age · duration | `/api/jobs` per runner |
| **peers** | `pe` | fingerprint · name · admitted? | `admitted-peers` / `/api/peers` (local) |
| **bus** | `bu` | ts · state · origin · msg (a live fold of the event bus) | `/api/bus` + `/events` (SSE) `[RECONCILE-WITH-HANDOFF]` |

Tables **refresh live** (SSE where the route offers it — `/events`, the session stream — polling
`/api/*` otherwise), sort, filter (`/` like k9s), and drill in (Enter). Every value is read over the
fabric's GET-only surface, so the TUI is a pure observer that can never, by construction, cause
execution — the same invariant the whole fabric rests on.

## 3. k9s patterns adopted (and adapted)

- **Breadcrumb header** — `‹fabric› › runners › host-f › jobs` — showing where you are and how you
  got there; Esc pops one crumb.
- **Command palette** — `:` opens it; `:sessions`, `:jobs os=linux`, `:ru`, `:pin`, `:q`. Aliases as
  above. Fuzzy, with the resource list and recent commands.
- **Live tables** — refresh, sort (Shift-col), filter (`/regex`), select, and a context action bar
  showing the hotkeys valid *here* (k9s's genius is that the footer always tells you what you can do).
- **Drill-in + describe + logs** — Enter drills (runner → its sessions/jobs); `d` describes (the full
  record, pretty-printed JSON); `l` opens logs/stream in a pane (§4).
- **A "pulse" overview** — the landing view: counts and health across the fleet (runners up, sessions
  live, jobs running/failed, bus rate), the one screen that answers "is the fabric OK right now".
- **Skinnable, keyboard-first, mouse-optional** — colour via a small theme table; every action has a
  key; resize-safe.

## 4. Embedded PTY panes — the tmux-style panes, TUI-owned, NO tmux nesting

The panes are the headline, and the nesting objection is answered by *owning the PTY*:

- **The TUI is the multiplexer.** It draws pane regions with curses and backs each with a PTY it
  spawned (`pty.fork`/`os.openpty`), pumping bytes with `select`. There is **no local tmux** — the
  TUI replaces tmux's paning role. So none of the tmux-in-tmux problems (prefix collision, stacked
  status bars) can occur; they only arise tmux-inside-tmux, and the outer thing here is the TUI.
- **Read-only attach** (any session): a pane tails `GET /api/sessions/<name>/stream?from=<n>` over the
  fabric — no ssh, no remote tmux, just the ring-buffer bytes. This is the safe default and works for
  any admitted runner. (Verified working end-to-end 2026-08-17.)
- **Interactive attach, where allowed**: a pane runs `ssh -t <runner> tmux attach -t =<name>` in a
  TUI-owned PTY. The remote foreground *is* the runner's one tmux — a **single** tmux, attached from a
  non-tmux local pane, so **not nested**. Uses validated argv arrays (never shell-built strings),
  host-key pinning, and never `tmux attach -d` (which would evict a human already attached) — the
  hardening `PROPOSALS-UX.md` §2.1 specified, kept.
- **Open a shell in a project dir**: a pane runs a shell in a PTY — `ssh -t <runner>` + `cd <dir>` for
  a remote runner, or a local shell for the local one. Generic: the tool takes a runner + a dir, it
  has no idea what a "project" is.
- **Layout**: k9s-style single main view **plus** a togglable split — a side/bottom pane for a pinned
  session or a drill-in stream — so you can watch a session while navigating tables. Panes are
  focus-cycled (Tab), resizable, and closeable; a pane's child dying is shown, not hidden.

## 5. Pinned / favorite sessions — the new generic feature (the operator's design)

The always-available-director problem, solved generically:

- **Pin any session** (`p` on a session row, or `:pin <name>`). A pin is an opaque
  `{runner, name}` stored in a small local **pins file** (`state_home()/tui/pins`, human-editable like
  `admitted-peers`) — the tool has **no concept of what is special about it.**
- **A hotkey opens a pin in a side panel at any point** — from any table, any drill-in, `F1..F9` (or
  a `pins` bar) opens pin *n* in the side pane as a live read-only stream, one keystroke to interactive
  if allowed. So a pinned session is always one key away without losing your place.
- **The cockpit pins the director; the tool just knows pins.** The cockpit ships a pins file (or a
  first-run default) that pins the `director` session. The TUI treats it like any other pin. If
  someone else pins their build session, identical behaviour. **Zero cockpit knowledge in the tool.**

## 6. Data flow — reads over the fabric, writes as local acts `[RECONCILE-WITH-HANDOFF]`

- **Reads**: the GET API (`/api/health`, `/api/jobs`, `/api/sessions`, `/api/bus`) + the two live
  streams (`/events` SSE, `/api/sessions/<name>/stream`). The client is authenticated with the shared
  token, and every peer address goes through the same bind-guard boundary the daemon uses (never send
  the token to a routable host). A runner the TUI cannot reach is shown **stale**, never blank —
  absence is a state, not an error (the fabric's standing rule).
- **Writes**: posting a job, requesting/ending a session, cancelling — these are **local acts, never
  network-exposed** (§10.2). The TUI shells out to the same `fabric` CLI verbs (`--json`) rather than
  reimplementing them, so there is exactly one definition of each act.
- **`--once`/`--json` plumbing**: the CLI's machine-readable output is what the TUI consumes for the
  non-streaming tables; the cockpit's handoff reportedly has hard-won lessons on this plumbing and on
  **bus-fold views** (collapsing the event stream into a readable live table) — **fold those in before
  building §2's bus table and §6's read loop.**

## 7. Watchable target (the ASCII the build aims at)

```
 ‹fabric› › sessions                                    fabric-tui  ·  3 runners · 12:41:07
 ┌ pins ─────────────┐ NAME             RUNNER     KIND    STATE   AGE   ⭑
 │ F1 director  ●live │ director         laptop     pinned  live    4h    ⭑
 │ F2 orchard ●live │ orchard        laptop     pinned  live    2h    ⭑
 └────────────────────┘ render-8837      host-f   job     live    3m
                        pilot-probe2     host-f   pinned  ended   1m
 ┌ F1 · director (read-only) ─────────────────────────────────────────────┐
 │ manager: dispatched the tumble-gate cross-check to host-f …           │
 │ waiting on ask #41 (the operator) …                                     │
 └─────────────────────────────────────────────────────────────────────────┘
 /filter  :cmd  ‹enter›drill  d‹escribe›  l‹ogs›  a‹ttach›  p‹in›  s‹hell›  q‹uit›
```

## 8. Module plan (for the Opus teams, stdlib-only, 3.8)

- `agentfabric/tui/app.py` — the curses run-loop, layout, resize, key routing, theme.
- `agentfabric/tui/resources.py` — the generic resource registry (table schema + fetcher per
  resource); adding a resource is one entry.
- `agentfabric/tui/client.py` — the authenticated GET reader + SSE/stream consumers; staleness model.
- `agentfabric/tui/panes.py` — the PTY pane manager (`pty`, `select`), focus, resize, teardown; the
  read-only stream pane and the interactive-ssh pane are two pane types on one manager.
- `agentfabric/tui/pins.py` — the pins file read/write, generic.
- `agentfabric/tui/palette.py` — the command palette + aliases.
- `bin/fabric-tui` (or `fabric top`) — the entry point; resolves the package like the other bins.

Naming for the operator to pick: a standalone **`fab`** (k9s-style short binary), or **`fabric top`** (a
subcommand, kubectl-adjacent). Either resolves the same package.

## 9. Sequencing (my judgment, per the operator's delegation)

Three live threads: the **pilot migration**, the **lease/failover design**, and this TUI. My call:

1. **Lease design** stays a paper design (no build) — it does not block anything and wants a ruling,
   not code, right now.
2. **The pilot's step 1.5 (laptop-as-runner) and this TUI share a dependency**: both want the session
   layer solid, which step 1 just proved. The TUI is *the* instrument for watching the pilot — a k9s
   view of runners/sessions/jobs is exactly how the operator would watch orchard move onto the fabric. So
   the TUI **precedes or parallels** the pilot's later steps and makes them watchable.
3. **The TUI build itself waits on the cc-cockpit handoff** (the explicit gate). Until it lands, this
   design + a read-only prototype of §2's tables (the lowest-risk, highest-signal slice) is the most I
   should build — and even that only after the operator has seen this design, because it reverses a
   Codex-reviewed proposal and burns Opus teams.

**Recommended first wave once unblocked:** the read-only core — the resource tables (§2), breadcrumb +
palette (§3), and the read-only stream pane (§4) — i.e. a *watchable* fabric monitor — before the
interactive-attach pane and pins. That is the shortest path to "show the operator when watchable."

## 10. Open questions for the operator

1. Name: **`fab`** or **`fabric top`**?
2. The interactive-attach pane is the one real hardening surface (ssh in a PTY). Ship the read-only
   monitor first and add interactive attach as a deliberate second wave — agreed?
3. Anything in the cockpit's TUI you want *carried* vs *left behind*, beyond what the handoff says?

---

## 11. Handoff findings — folded in 2026-08-18 (cc-cockpit `conductor/HANDOFF-TUI.md`)

cc-cockpit paused its TUI and handed over hard-won, *measured* findings. These **override** the
first draft above where they conflict; the reference code is at cc-cockpit
`conductor/bin/{cockpit,_cockpit_tui.py,_cockpit_screen.py,_cockpit_paint.py}` @ `e9135a0` — **read,
not depended on** (it reads the cockpit's bus; ours reads the fabric's).

### 11.1 Tables are BUS-FOLDS, not API calls (corrects §2, §6)

The list views need **no network, no token, no CORS**: runners/sessions/jobs are **folds over the
local `events.jsonl`**, which the fabric appends to directly and into which federation mirrors remote
runners. Two gaps this routes around, confirmed:

- **There is no `/api/runners` route** — fleet enumeration is per-runner `/api/health` + the local
  `runners` inventory file. The fold is the enumeration.
- **There is no conductor-side HTTP server** — CONTRACT §10.2's POST routes **do not exist**
  (`API.md` §11). Do not build a UI against them; writes are local CLI acts only.

Fold rules to copy verbatim:
- **A runner is up if it is speaking** — `runner-health` proves liveness as surely as
  `runner-online`; trusting only the transition leaves an early runner reading `?` forever.
- **In the inventory but never on the bus → `never-seen`, not absent.** Offline said goodbye; this
  never said hello. Omitting it looks complete and is not.

The per-runner GET API and SSE stream are still used for the **live pane** and **freshness**, not for
the tables.

### 11.2 `--once`/`--json` before the screen (corrects §6, sets build order)

Build the non-interactive path first; the live table renders **from the same function**. `fab jobs
--once` and the watched table are one computation, so pipe and screen cannot drift — and it is the
only way to test a TUI in CI. **This is wave 1.**

### 11.3 The pane verdict — a HYBRID forced by OWNERSHIP (corrects §4, load-bearing)

You **cannot attach a second PTY to a process you did not fork**. Existing fabric sessions already run
under tmux's PTYs, so:

- **Existing sessions (agent panes) → `tmux capture-pane -peN`, 4–10 Hz (~60 lines).** tmux has
  *already* emulated them: of 136 escapes in a real capture, **all 136 are SGR** — zero cursor/erase/
  modes. Rendering is an **SGR parser and nothing else**. `-N` preserves trailing-space background.
  An alt-screen pane keeps **no history**, so the visible screen *is* the complete state. `erase()`
  never `clear()`, batch with `doupdate()` (curses emits only deltas: 8-line delta ≈ 0.20 ms).
- **Shells the TUI forks (e.g. a project-dir shell) → stdlib `pty` + a small VT emulator
  (~600–750 lines total).** Verified cell-exact against tmux over 8.5 MB of real logs. Needed scope
  only: 26 CSI finals, 7 ESC finals, 4 DEC private modes, OSC 0/2/8, 4 C0, ~30 SGR — **not** a
  general emulator (no DEC charsets, DA, sixel, IME). The two bugs to skip: **`1049` ordering** (save
  cursor→switch→clear, restore on exit) and **wide-char continuation cells** (zero-width placeholder
  beside a double-width glyph; naive `ch[0]` also eats combining marks). **Skip resize reflow** —
  tmux itself destroys content on shrink; truncate-on-resize is correct. PTY gotchas (macOS-confirmed):
  a dead pty selects readable forever (empty read = EOF, drop the fd or spin a core); `EAGAIN`(35) is
  normal; child exit is EOF on Darwin / `EIO` on Linux; resize needs `TIOCSWINSZ` **and** an explicit
  `SIGWINCH` to the child's pgroup; `TIOCSCTTY` needs `setsid()` first, in the child, before the
  `dup2`s.

So §4's "interactive attach = ssh -t tmux attach in a TUI-owned PTY" is the **human-initiated**
interactive path to an *existing* session (the operator's own hands, one real tmux, no nesting); the
**default read** of an existing session is `capture-pane`, and the TUI's **own** VT emulator is for
shells it forks. Upgrade path if 250 ms ever feels slow: seed the emulator grid from one `capture-pane
-peN`, then apply the live `pipe-pane -O` stream on top, resyncing periodically.

### 11.4 The k9s grammar to copy — and the three domain additions (extends §3)

Copy: **one colour per ROW** (the eye tracks rows; no zebra striping); **the cursor inverts using the
row's own status colour as background** (black-on-red for a failed row, black-on-green for a healthy
one — "the single most alive detail"); **error is sticky** (healthy never overwrites a known fault);
warm=attention/cool=fine/grey=inert, **cap at 8 colours**; **column widths recomputed from the data
every frame**, one space of gutter; **`:` navigates** (pushes a crumb, rehydrates hints) while **`/`
filters** (no crumb, no hint change, only a count + a reverse-video chip — the **only** reverse-video
thing on screen); **`esc` is layered** (filter first, then the view stack). **One stack drives four
things — crumbs, title, hints, and what `esc` does — build that first**, or it drifts.

Do **not** copy: selection restored by row *index* (use the row **id**); a change-marker inside cell
text (reserve a fixed gutter); **emoji in load-bearing UI** (width-2 glyphs break column arithmetic —
offer a `noIcons` mode; this also revises §7's mockup, which must not rely on `●`/`⭑` for layout).

**Three things k9s lacks that this domain needs:** (a) **real reflow** — k9s annihilates its hint
block at 80 columns; do it properly; (b) **a freshness readout** — a stalled watch and a
legitimately-quiet fleet look identical, and an agent session can be silent for an hour, so show
freshness explicitly; (c) **`ctrl-c` as a no-op** — in a terminal full of agent sessions it is muscle
memory for *interrupt that agent*; quitting on it trains the wrong reflex.

### 11.5 The line not to cross (adds to §6)

**No raw keystroke passthrough into a session the TUI does not own.** Read and write are
opposite-polarity questions (*is this composer clear enough to type into* vs *is there a dialog for
this keypress to answer*); an unguarded write once answered a permission dialog and cut the operator off
mid-sentence. If a write path is ever added, it is **two channels, not one flag**. Carry the
cockpit's guard: **the selftest scans its own source for mutation verbs and fails if one appears.**

### 11.6 Build order (revised by the handoff)

1. **Wave 1 — the bus-fold model + `--once`/`--json`** (runners/sessions/jobs/peers as folds over
   `events.jsonl`; the same functions the screen will call). Testable in CI, no screen yet.
2. **Wave 2 — the curses screen**: the one-stack (crumbs/title/hints/esc), live tables with the §11.4
   grammar, filter, freshness, reflow, `ctrl-c` no-op. **This is "watchable" — show the operator here.**
3. **Wave 3 — panes**: the `capture-pane` SGR renderer (read existing sessions) + the `pty`/VT
   emulator (forked shells), on one pane manager; read-only default, human-initiated interactive.
4. **Wave 4 — pins + side panel + polish**, and the mutation-verb selftest.
