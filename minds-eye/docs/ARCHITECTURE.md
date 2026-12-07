# Mind's Eye — architecture

## 1. What Mind's Eye is

A **workspace composer**. It arranges a tmux layout of SLOTS and drives tmux to realise it:

    ┌──────────────┬───────────────────────────────────────────────┐
    │ navigator    │  pinned: a session you always want visible    │
    │ (fab)        │  hop:    a session you cycle through          │
    │ 44 cols      │  any slot may instead run any command         │
    └──────────────┴───────────────────────────────────────────────┘

It is not a viewer (`cockpit` owns that word), not a fabric client (`fab` is), and not an
orchestrator (Brainstem is). It composes an arrangement. Everything it knows about which
sessions exist, it asks Galaxy Brain.

## 2. The inversion, and why it is the design

The operator: *"I think we actually reinvert it so that fab is running within tmux."*

An earlier design had the composer wrap sessions: each panel nested a `tmux attach`. It worked —
it passed a sixteen-point parity check against a live Claude Code session — but it passed by
MANAGING three fragilities the operator had already written down when they probed the same shape in
cc-cockpit (2026-08-06, *"this doesn't seem elegant and has a bit of a smell to it"*):

1. the outer client eats the prefix
2. two clients on one session clamp sizing
3. telling panes apart by `pane_current_command`, *"which is how it broke twice"*

Driving tmux removes all three at the root rather than working around them:

| fragility | why it is gone |
|---|---|
| prefix | one tmux layer. Local layouts do not touch the operator's prefix at all. |
| sizing clamp | a borrowed pane is MOVED, so there is never a second client. Verified: zero clients on the source session while it is displayed. |
| identifying panes | provenance lives in `@mindseye-home-*` pane options (dual-written as `@perch-home-*` during the migration) that travel with the pane. Nothing reads a command line. |

**Parity stops being a property to test and becomes the absence of anything to test.** The panel
holds the real pane; there is no translation layer to get subtly wrong.

## 3. Where each mechanism applies

| target | mechanism | why |
|---|---|---|
| local session | `join-pane` | the real pane, moved. Native, no nesting, no second client. |
| remote session | `ssh -t <host> tmux attach` | a pane on another machine cannot be moved. Still tmux-native at both ends, and the two tmux servers share neither prefix nor client, so fragilities (1) and (2) do not arise. |
| any command | run it | an editor, a log, a shell. |

The remote path is where the PTY/nested work continues to earn its place, and it is the only
path that needs the derived prefix and the private key table.

## 3a. Where the boundary between the three repos is written down

Mind's Eye is one layer of a three-repo stack, and which layer owns — or must
**refuse** — a given mechanism is not decided here. It is decided in one
document shared by all three: the boundary map, `docs/BOUNDARIES.md` at the
monorepo root. Its sha256 is pinned in `tools/boundaries.json`, and CI checks
every boundary citation against it.

One boundary map, three consumers, zero divergent mirrors: a maintained second
copy is how two repos come to believe different things about the same seam.

What it says about this layer, in short: **Mind's Eye owns presentation and
arrangement, and never decides or writes either bus.** Galaxy Brain owns jobs,
runners, sessions, federation and its own event domain; Brainstem owns local
orchestration, the session bus, cursors, classification, safe typing and
nudges. If a change here starts reaching for either bus, that is the signal to
read the map before writing the code.

**Its status is `candidate`, not settled** — it awaits dated sign-off from the
Brainstem and Galaxy Brain owners. Treat it as the best current description of
the seam rather than as ratified fact.

## 4. The open question this design rests on

Borrowing is what makes parity structural, and it is also the one thing that can lose work:
a bare `tmux kill-session` on the workspace takes a borrowed conversation with it (CONTRACT
§2.6). eye mitigates every path it controls and cannot intercept that one.

The alternative — a nested attach per panel — **cannot** lose a conversation, and reintroduces
the three fragilities above. That trade has never been formally settled; eye is built on
borrowing on the strength of the parity argument. If it is judged wrong, CONTRACT §2 and
`workspace.py`'s join/release path are what change, and PARITY.md is what re-proves it.

## 5. Shape of the code

    bin/eye               the grammar. Verb aliases onto the composer; nothing else.
    mindseye/workspace.py PURE. Layout in, tmux argv out. No subprocesses, no terminal.
    mindseye/cli.py       the executing layer. Every subprocess lives here.
    mindseye/skein.py     the entire dependency on Galaxy Brain, gathered so it can be
                          audited. The file keeps a former name of that project.

The purity of `workspace.py` is load-bearing, not stylistic: the layout, the prefix rule, the
quoting, the cycle and the join/release commands are all verified with no tmux, no terminal and
no fabric, which is why 44 unit tests run in two milliseconds and why every defect found in
tmux behaviour could be pinned by a test afterwards.
