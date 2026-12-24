# Mind's Eye — the layout

The layout is `mindseye-layout.json` in Galaxy Brain's state directory: `$GB_STATE`, else `$FABRIC_STATE`,
else `~/.fabric`. It is hand-editable; a typo costs the offending slot, never
the workspace (CONTRACT §4.1).

**A pre-migration `perch-layout.json` is still read**, when no `mindseye-layout.json` is there —
the project's former name, migrating on the same three-release rule as everything else that
carries it. Writes only ever go to the live name, so the first save after an upgrade leaves the
old file untouched beside the new one. A file that exists and is *malformed* is NOT reached
past: that costs the arrangement and says so, rather than silently restoring one from an unknown
date.

```json
{
  "session": "eye",
  "prefix": "C-a",
  "slots": [
    {"id": "pinned", "kind": "session", "target": "conductor", "node": "laptop", "size": 0},
    {"id": "hop",    "kind": "session", "target": "orchard",
     "cycle": ["orchard", "getvect", "wayfinder"]},
    {"id": "notes",  "kind": "command", "command": ["vim", "~/notes.md"], "size": 25}
  ]
}
```

| field | meaning |
|---|---|
| `session` | the tmux session eye composes. Named, not generated, so a second `eye` re-enters the workspace already running instead of building a rival beside it. |
| `prefix` | only applied when a slot is REMOTE (CONTRACT §3.3). Derived, never assumed — see `choose_prefix`. |
| `navigator` | whether the workspace gets a navigator pane. Default `true`; see below. |
| `id` | the slot's name. Position in the list IS the pane order; duplicate ids are dropped. |
| `kind` | `session` or `command`. |
| `target` | for a session slot, the tmux session name. |
| `node` | which node it lives on. Decides `join-pane` (local) vs `ssh -t` (remote). A **command** slot on another node runs there over the same `ssh -t` (`eye slot <id> --node <node>`), which is how a board shows the node that holds the asks. |
| `socket` | the tmux server it lives on (`-L`). Filled in from Galaxy Brain's observer. |
| `command` | for a command slot, an argv list. Never a shell string — see below. |
| `cycle` | what `eye hop` moves through. Wraps. |
| `size` | percentage for the split, or 0 for even. The navigator's width is fixed separately. |
| `stack` | `{"over": "<slot id>", "size": <percent>}` — put this slot in the TOP part of that slot's column instead of beside it. See below. |

A `session` slot whose `node` is not this machine is the **remote** case: its pane cannot be
moved here, so it runs `ssh -t -- <target> tmux attach -t =<name>` instead. `<target>` is the
`ssh=` label on the node's line in the runner inventory (`ssh=alias` or `ssh=user@host`), or the
node's name when the line has none, so a node name that is an ssh alias needs no label. It is
never the `host=` label: that is where the node's API answers, and behind a tunnel it is
`127.0.0.1`. A loopback target, or one that is not a plain `[user@]host`, is refused and eye
says which node needs an `ssh=` label. This is the one place a nested attach still applies, and it
is safe there because the two tmux servers share neither a prefix nor a client.

**A command is an argv list, not a string.** It is composed into a shell command for tmux, and
every element is quoted; a string would make quoting the caller's problem and the injection
surface real. Verified by round-tripping through a shell parser in the test suite.

**A bare command name is resolved on PATH at build time.** tmux's server environment is whatever
it was started with and regularly not the login shell's PATH, so a panel running a bare name
fails on exactly the machines where the workspace matters most. A name with a `/` in it is your
explicit path and is left alone. A name that resolves to nothing costs that PANEL and never the
build: the pane shows one line saying which command is missing, instead of a shell loop
reprinting `command not found`.

The resolved path is **not** written back to the layout — an absolute path in saved config is a
path that goes stale the first time an install moves. To pin one, say so: `eye slot notes --cmd
/path/to/it`.

## Stacking — a slot above another

    ┌──────────────┬─────────────────┬──────────────┐
    │ fab agents   │  notes          │  hop         │
    │ (navigator)  ├─────────────────┤              │
    │              │  pinned         │              │
    └──────────────┴─────────────────┴──────────────┘

`{"stack": {"over": "pinned", "size": 50}}` puts the slot in the top 50% of the `pinned` column.
The field is generic: any slot may stack on any other. The default layout does not use it. Its
one use, Brainstem's board TUI above the Conductor, was retired on 2026-11-05: the operator, "we don't
need the board on any eye ... take it out of eye across the fleet". A saved slot running
`stem-board-tui` or `cockpit-board-tui` is dropped when the layout is read, so no eye builds it
again. The board's pins themselves are unaffected; the Wire reads them.

**Order in the list matters and eye fixes it for you.** Position in `slots` is the pane order,
and tmux inserts a `-b` split's pane *before* the pane it split — so a stacked slot occupies the
pane slot immediately ahead of its target. `normalise_layout` moves it there whatever order you
typed; listed anywhere else it would describe an arrangement tmux does not build, and every pane
lookup after it would be one off.

**How it is built.** The row is created first and evened with `select-layout even-horizontal`,
*then* each stacked slot is split off its target with `split-window -b -v`. Three constraints
forced that order:

* Splitting vertically at the moment the column's pane is created leaves the *next* `-h` split
  cutting the bottom half, so the panel after the stacked one comes out half height.
* `even-horizontal` puts every pane in one row by definition, so it has to run before anything is
  stacked — and everything else that re-evens (a `_repoint` after a join) asks `has_stack` first.
* The target pane is reached with `select-pane -L`, not a pane number. Pane numbering is user
  configuration (`pane-base-index`) and a numbered target silently addresses nothing; N presses
  left from the right-hand end of a row reaches the Nth pane from the right regardless.

Stacks are applied right to left, because moving `-L` across a column that has already been split
is ambiguous — tmux would have to choose which half.

**Refused rather than half-built:** stacking on a slot that is not there (the slot stays, as an
ordinary panel), stacking on itself, stacking on something already stacked, and a second stack
over the same target. A three-deep column is a different arrangement from "a slot above another".

**The navigator is not a slot.** When it is there it is pane 0 and runs Galaxy Brain's
`fab agents`; its
width is a share of the terminal, floored at fab's own minimum and capped where fab runs out of
columns worth adding, and the conversations get the rest — CONTRACT §3.4 records why that
direction matters.

**`"navigator": false` leaves it out.** The default is `true`, and that is compatibility rather
than a preference: every layout written before the field existed has a navigator and panels
arranged around it, so a default of `false` would delete a pane from all of them on the next
reset. Absent is therefore not the same as false — the key's *presence* decides, and only then its
value. Turned off, no pane runs `fab agents`, the first slot of the row becomes the session's own
pane, and the fixed-width sizing is skipped, because that width is applied to pane 0 and pane 0 is
now one of your panels. Stacking, the row, the key tables, the mouse and the borders are all
unchanged. Say it when the navigator is a third thing to look at in a row with room for two:
a panel you close by hand after every `eye --reset` is not a default that needs tuning.

## Repointing a panel — what happens live

`eye pin`, `eye hop`, `eye hop --prev`, `eye hop --set`, `eye slot` and `eye pick`
all do the same two things: write the layout, then **apply it to the running workspace**. With no
workspace running they stop after the write, which is not an error — arranging your panels before
you open them is normal.

**The pane is found by its own stamp.** `@mindseye-slot-id` is a pane option carrying the slot id (also
written as the legacy `@perch-slot-id` while the namespace migrates, README), and it is the same discipline
as `@mindseye-home-*`: a pane says what it *is* rather than being inferred
from its position. It replaced `pane_index + 1` — "position in the layout, plus one for the
navigator" — which is right only while the pane count and the slot count agree. A workspace whose
navigator had been closed had two panes for two slots, so `pinned` resolved to the *hop* pane and
`hop` resolved past the end of the list: `eye hop` wrote the layout, printed success and moved
nothing. The fallback, for a workspace built before the option existed, counts backwards from the
end instead, because slots always occupy the last panes of the window.

**The new occupant arrives before the old one leaves.** Always, for every slot kind:

| the slot becomes | the sequence |
|---|---|
| a local session | `set-option -p @mindseye-home-*` (and `@perch-home-*`) on the source pane → `join-pane -h -s <src> -t <pane>` → the old pane is retired → re-even, or restore the row's widths when stacked → re-size the navigator → re-title |
| a remote session | `respawn-pane -k` with `ssh -t <host> tmux attach -t =<name>` |
| a command | `respawn-pane -k` with the argv |
| a command, over a **borrowed** pane | `split-window -h` beside it → the borrowed pane is released home |

"Retired" means: a pane carrying eye's provenance is a **borrowed conversation** and is
`break-pane`d home; anything else is eye's own placeholder and is killed. Never the other way
round — `kill-pane` on a borrowed pane kills the agent (CONTRACT §2.1).

**Why not release first, which reads better.** `break-pane` *removes* the pane, so every command
after it targets a pane id that no longer exists — the join, the kill, the respawn, all silently
doing nothing to a live workspace that is now one panel short. Joining first also gives the
refusals somewhere to stand.

**Refusals leave the panel exactly as it was, never blank.** A target that is not running, a
session whose only window holds only its pane (§2.3), a remote node with no ssh target (not in the
runner inventory, or its `ssh=` label or name was refused): each says so on stderr and repoints nothing.

**A stacked layout survives an apply.** The re-even is skipped when anything is stacked, for the
same reason it runs before the stacks at build time: `even-horizontal` puts every pane in one row
by definition and would flatten the column into an extra panel.

**…and its widths are restored explicitly instead.** Skipping the re-even was only half an answer.
`join-pane -h` takes its space from the pane it lands beside, so on a stacked layout every hop and
every pick walked the border left with nothing to put it back — measured at 160 columns for the
left column and 54 for the hop panel. So the stacked branch computes what `even-horizontal` would
have said and applies it: each row slot's `size` (0 meaning an even share of what the sized ones
leave) scaled onto `#{window_width}`, less one column per pane border and less the navigator's
reserved width when there is one, with the last slot taking the remainder so the widths add up to
the window exactly. A stacked slot gets no width of its own — it rides its target's column. Panes
are resolved by their slot-id stamp and a slot that cannot be resolved is skipped, never
resized by position; an unknown window width resizes nothing at all. The plain row is untouched:
`even-horizontal` already restores those widths.

## The picker — `eye pick`

    eye pick [<slot>]        choose what a panel shows (default: the hop panel)
    eye pick --list-only     print the merged list as text; repoint nothing
    eye pick --all           list every session, not only the live agents (also with --switch)

Bound to `<prefix> j` inside the workspace and opened in a `display-popup`. See
[KEYS.md](KEYS.md) for why that key needs a second key table.

The list is **two sources merged**, because neither is a superset of the other:

* the local tmux server — every session on this machine, including the ones started by hand that
  the fabric has never heard of, with the agent and project Galaxy Brain's observer worked out;
* `fab sessions --json` — the fabric's own records, which is the only way sessions on *other*
  nodes appear at all.

Deduped by name; local facts win a collision and the fabric fills only what tmux left empty.
The workspace's own session is never offered — borrowing a pane out of the session eye is
composing would move a panel into itself. A session already borrowed **is** listed, and marked
with where it is: *"where is orchard?"* is the question the picker is open to answer.

    orchard              claude  orchard        laptop             · in pinned
    conductor              shell   -                laptop
    pilot-probe            -       -                host-b (remote)
    │                      │       │                │                    │
    name                   agent   project          node, marked remote  which panel holds it

**By default the list is the live agent sessions only**, so it is no longer than the fleet's
running conversations and holds the same rows on macOS, Linux and Windows. A row is shown when it
is *live* — this machine's tmux lists it, or `stem-sessions --json` says `live: confirmed` (a
runner's own listing had it) — and it is an *agent*: the observer saw `claude` or `codex`, or
nobody could classify it (every remote row, and every local row on Windows, whose observer has no
`ps`) and the index confirmed it. A row the observer saw as a `shell`, a bus record nothing
confirmed (`believed`, an activity-only row, a `fab sessions` row) and an `unconfirmed-gone` one
are left out; so are snoozed projects. `--all` lists them all. On Windows `stem-sessions.cmd` is
found on `PATH` like any other install, so the local index answers before the ssh fallback.

Choosing a **remote** row points the slot at that node, which is the `ssh -t` fork above — a pane
on another machine cannot be moved into a window on this one.

A row marked **(read-only)** is a session on a host eye has no address for (a fleet-worker VM that
is no runner). Choosing it says so and opens nothing, unless there is a **relay** for that node in
`mindseye-relays.json` under the state home, written by the operator:

    {"farm-b": {"via": "falcon",
                        "command": ["/home/you/bin/fleet-worker", "ssh", "farm-b", "-tt"]}}

`via` is a node eye has an address for; `command` is run there and must reach the target host and
run one more argument on it. The jump (`prefix j`) and a session panel pointed at that row then run
`ssh -t <via host> <command...> 'tmux attach -r -t =<name>'`: a **read-only** client, which tmux lets
watch and detach but never type.

**Typing is opt-in per entry, and only for the jump.** An entry with `"typing": true` (a JSON boolean;
any other value makes the entry unusable) makes `prefix j` attach without `-r`, in its own local
session `<name>@<node>-rw`, so a read-only jump session still open from before is never reused as
the typing one. A session panel stays read-only whatever the entry says. Typing through the via
host's key is an access grant: add the flag only where the operator has granted it.

The file names a route and holds no credential; the via host's own key does the far hop. A broken file or entry is
said out loud and the row is refused as before. A session name outside `A-Za-z0-9_@+-` (or a socket outside those and `.`) is
never put into a command for another host, relayed or direct (on Windows, PowerShell and ssh.exe parse the argv before any POSIX
shell does, and a Windows far end has no POSIX quoting at all): the slot or jump is refused and says so without repeating the name.
No such argv ever carries a double quote, so a **command** slot on another node whose argv holds one is refused too.
Names are printed only after every character a terminal would act on has been replaced with `?`, and a
refusal never repeats a name that is not plain.

**A remote slot assumes a POSIX shell at the far end.** The attach line is `PATH=$PATH:… tmux attach -t '=<name>'`.
A Windows node's sshd hands that to cmd.exe (or to PowerShell when `DefaultShell` is set), where it is not a
command: the slot fails to attach and its pane shows the ssh error and retries. Nothing is injected, and
nothing is guessed: to support a Windows far end, first measure on that node (1) which shell sshd runs
(`reg query HKLM\SOFTWARE\OpenSSH /v DefaultShell`), (2) which of `tmux attach -t =<name>`,
`tmux attach -t '=<name>'` and `psmux attach -t <name>` reaches the session when sent as the ssh command,
and (3) whether a session attached that way from another machine lands in the right pane. The file is executable argv: it has
exactly the trust of the state home it sits in, so keep that directory the operator's own. A
**command** slot on such a node is never relayed: a command run through a relay is not a lane
attach, and no entry grants it.

If `fab` is absent, erroring, or printing something this release does not recognise, the picker
opens with the local sessions only and says nothing about it. A broken enrichment never breaks
the base.

## Commands

    eye                      open (or re-enter)
    eye --reset              rebuild from the layout (releases borrowed panes first)
    eye slots                show it
    eye pin <session>        point the pinned panel
    eye cycle a,b,c          set what the hop panel cycles through
    eye hop [--prev]         move it
    eye hop --set <session>  send it somewhere specific
    eye pick [<id>] [--all]  pick what a panel shows, from the fabric's live agent sessions
    eye slot <id> --cmd ...  the general form
    eye add <id> / eye rm <id>
    eye focus <id>           focus one panel (what `<prefix> c` runs, for `pinned`)
    eye fill <slot>          what an empty panel runs: pick a session for it
    eye release              park every borrowed conversation back home
    eye --browser            Windows only: open the Brainstem web client instead

Everything above that changes a slot applies to the live workspace as well as the layout file.
