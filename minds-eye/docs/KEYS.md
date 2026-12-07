# Mind's Eye — keys

**On tmux** (Linux, macOS):

| key | does |
|---|---|
| `M-]` | hop the cycling panel forward |
| `M-[` | hop it back |
| `<prefix> j` | open the picker: choose what the hop panel shows, from the live agent sessions on the fabric |
| `<prefix> c` | focus the pinned panel |
| any other `<prefix> <key>` | exactly what it does everywhere else on your machine |
| click a pane | focus it, and pass the click through to whatever runs there |
| wheel | scroll the application when it wants the mouse, otherwise tmux's history |
| drag a border | resize the panels |
| click the status line | select that window |
| drag in a pane | select text; releasing copies it (to your terminal's clipboard over OSC 52) |
| double / triple click | copy a word / a line |

**On psmux** (native Windows) eye binds **nothing**, and your chords come from your own
`~/.tmux.conf`, which psmux reads. Paste this:

```tmux
set -g prefix C-a
set -g prefix2 None
bind -T prefix a send-prefix

bind -T prefix j run-shell "eye pick hop --pane"
bind -T prefix h run-shell "eye hop"
bind -T prefix H run-shell "eye hop --prev"
bind -T prefix e run-shell "eye focus pinned"

set -g mouse on
set -g pane-border-status top
```

| key | does |
|---|---|
| `C-a j` | open the picker |
| `C-a h` / `C-a H` | hop the cycling panel forward / back |
| `C-a e` | focus the pinned panel |
| `C-a a` | send a literal `C-a` to the program in the pane |
| `C-b` | passes straight through to the remote tmux inside a panel |

`j`, `h`, `H` and `e` are all unbound in psmux's own prefix table, so none of this
overrides anything. `prefix2` is deliberately left unset: eye's remote panels `ssh -t` into
another host's tmux whose prefix is `C-b`, and claiming `C-b` out here would swallow every one
aimed in there — the collision `workspace.choose_prefix` exists to avoid.

**Why eye cannot do this for you.** psmux accepts every key mechanism eye is built from and
implements none of them. Measured on psmux 3.3.8, on a Windows machine, 2026-09-25 — the first four read
back out of psmux's own `list-keys`/`show-options`, the last with a real keystroke:

| what eye sends | what psmux does |
|---|---|
| `set-option prefix None` | accepts, **ignores** — still reports `C-b` after |
| `bind-key -T <t> Any …` | accepts, **drops** — absent from `list-keys` |
| `bind-key <k> a \; b` | accepts, **truncates** to the first command |
| `bind-key -n <key> …` | accepts, **drops** — `root` stays empty |
| `set-option key-table <t>` | accepts, stores, reports it back — and **never consults it** |
| `display-popup -E` | draws the frame, then **"Failed to start popup shell"** inside it |
| `display-menu` | accepts, **renders nothing** |
| `split-window <cmd>` | splits, and **silently drops the command** |

**The `key-table` row is the decisive one** — it was the last in this table until the three
presentation rows joined it, and it is the reason eye binds nothing rather than the reason the
picker is a pane. A plain `q` — no modifier to lose — bound in table `eye` with
`key-table eye` set on the session does not fire; the `q` goes through to the pane as text. So
there is no table eye is *allowed* to write that psmux will *dispatch*: its `prefix` table does
dispatch, but that table is server-global and CONTRACT §3.1 forbids eye from touching it, and
`root` cannot be written there at all.

eye therefore emits no bindings and no `key-table` on psmux. The alternative — five chords that
register, read back perfectly from `list-keys`, and silently do nothing — is worse, because you
cannot tell it from your own mistake. That is exactly how it survived the psmux cutover
unnoticed, and `M-]`/`M-[` were never verified to fire on Windows either, only to be registered.

A binding *you* put in your own prefix table is your act, not eye reaching into a global table,
which is why the config above is the right place for it and this file is where it lives.

Inside the picker: `↑`/`↓` or `k`/`j` move, `Enter` chooses, `q` or `Esc` cancels. Choosing
**repoints the panel**. It does not switch your client, which is the whole difference between it
and the picker `<prefix> j` opens everywhere else.

## The prefix path, and the second private table

`<prefix> j` outside eye opens the operator's `ccs` popup — a list of local tmux sessions that ends in
`switch-client`. That is right everywhere except inside the workspace, where switching the client
throws away the arrangement: the navigator and the pinned Conductor go, and the
way back is to type `eye` again. The operator, naming it: *"fab was supposed to handle this switching
by wrapping all the sessions on the fabric."*

eye may not rebind that key — the `prefix` table is server-global (§3.1 below) and the old
picker is still wanted everywhere else. So eye takes the key only inside its own session:

    <prefix>  ──▶  eye table  ──▶  switch-client -T eye-prefix
                                      │
                                      ├── j    ──▶ display-popup -E "eye pick hop"
                                      └── Any  ──▶ switch-client -T prefix ; send-keys -K
                                                      └─▶ your own binding, unchanged

**Two things had to be measured on tmux 3.6a to build that, and both are counter-intuitive.**

**A session's `prefix` OPTION preempts its `key-table`.** tmux asks "is this key the prefix?"
*before* it looks the key up at all, and on a match forces the client into the global `prefix`
table. So while the option says `C-a`, a `bind-key -T eye C-a …` never fires — which is what
eye's own binding quietly was, harmlessly, because it bound the key to the thing tmux was
already doing. eye therefore sets `prefix` and `prefix2` to `None` **on the workspace session
only** and binds the key in its own table instead. *The key does not move.* What moves is which
table catches it first, and that is the only lever tmux offers.

**tmux does not fall through from a private table to `prefix`.** An unmatched key falls back to
the session's *default* table and then to the pane — so a naive `eye-prefix` would have
silently eaten `C-a c`, `C-a d` and every other binding you have. The catch-all is what fixes it:
`Any` matches whatever the table does not claim, and `send-keys -K` sends a key **to the client**,
so it is looked up in the client's key table rather than typed into the pane. Per `tmux(1)`, *"if
no keys are given and the command is bound to a key, then that key is used"* — so it forwards the
key that was actually pressed. Preceded by `switch-client -T prefix`, that key is re-dispatched
through the server-global table and your own binding runs, from a table eye has not written a
byte into.

Verified end to end on an isolated socket with a real pty: `C-a j` opens eye's picker, `C-a c`
still makes a window, `C-a Left` still moves a pane **and still repeats**.

**What was rejected.** Cloning `list-keys -T prefix` into `eye-prefix` at build time: 92
bindings on this machine, re-parsed out of tmux's own output, stale the moment `~/.tmux.conf` is
edited, and wrong in a way nobody would notice for weeks. One `Any` binding is smaller and truer.

**The cost, stated.** A key pressed after the prefix inside eye takes one extra trip through
tmux's command queue. And `#{client_prefix}` does not light in the workspace's status line,
because as far as tmux is concerned that session has no prefix key.

## The mouse, and why it was dead

tmux's mouse support is not a mode. It is `set-option mouse on` plus a handful of ordinary key
bindings in the **root** table — buttons arrive as keys named `MouseDown1Pane`, `WheelUpPane`,
`MouseDrag1Border`, `MouseDrag1Pane`. Pointing a session's `key-table` at eye's private table replaces the root
lookup wholesale, so the hop keys work and **every default mouse binding stops existing**.

That is what happened: `mouse on` was turned on by hand, nothing responded, and it looked like a
broken tmux. It was a key table that had never been told what a click means. Key tables do not
inherit; anything the workspace wants, the workspace binds — so the bindings above live in the
`eye` table beside the hop keys, and `mouse on` is re-applied on every build so it survives a
`eye --reset`.

`mouse` is set **on this session only**, never `-g`. It is a session option, so `-g` would change
how selection and copy behave in every session on the machine — including fifteen live agent
conversations that did not ask for it. The cost is stated rather than hidden: a session opened
outside eye has no mouse unless you turn it on yourself.

Nothing is bound in `copy-mode`, which is server-global like `root`. It is also unnecessary — a
pane in copy mode is dispatched through its mode table by tmux, which already carries the mouse
defaults.

The drag binding was missed the first time, and it is the one you notice: with `mouse on`, tmux
owns every drag, so a drag that no binding handles selects nothing at all, and the terminal is not
allowed to select either. Copy kept working in every other session only because those have the
mouse off. Unlike tmux's default, eye does not hand a drag to an application that asked for
the mouse: every agent pane asks, so the default would leave them uncopyable. Clicks and the wheel
still reach the application. Holding Shift while dragging (Ghostty, iTerm2 uses Option) asks the terminal to select
natively, if you ever need it.

One trap, measured on tmux 3.6a and worth knowing if you edit `MOUSE_BINDINGS`: a bare `;`
argument is a command separator at tmux's *own* argv level, so
`bind-key … MouseDown1Pane select-pane -t = ; send-keys -M` binds `select-pane` alone and then
runs `send-keys -M` immediately. The binding looks right in `list-keys` and the second half is
gone. Use `\;`.

## The rule that matters

**Nothing is ever bound into a server-global key table** (CONTRACT §3.1). Not `root`, not
`prefix`. eye binds only into key tables it owns — `eye`, which one session's `key-table`
option points at, and `eye-prefix`, which only `eye`'s own prefix binding leads to. A key
absent from those tables passes straight through, so on tmux eye intercepts five keystrokes
(`M-]`, `M-[`, `<prefix> j`, `<prefix> c`) and changes nothing else on the machine.

**On psmux it intercepts none**, because it binds none — there is no private table psmux will
dispatch, and the one table that dispatches is not eye's to write. The rule is not bent to get
chords on Windows; the operator's own config supplies them instead. That is the honest reading of
§3.1 rather than a loophole in it: eye's restraint is the same, and what changed is only who
writes the binding.

eye *reaches* the global prefix table — `eye-prefix`'s catch-all re-dispatches every key it
does not claim into it — but it never *writes* to it. Reading somebody's table is not editing it.

### The scar

The obvious way to bind a no-prefix hotkey is `bind-key -n`. That writes the SERVER's `root`
table, which every session shares — so building a workspace silently rebound `M-]` and `M-[`
inside all fifteen of the operator's live Claude sessions. It did, for about a minute, before it
was caught and unbound. The same applies one table over: the `prefix` table is equally global,
which is why eye does NOT bind a `<prefix> <prefix>` send-prefix escape hatch even though that
is the usual nested-tmux convention.

The hatch is also unnecessary. `choose_prefix` guarantees eye's prefix differs from the inner
one when anything is nested, and for a local layout eye does not move the prefix to a different
key — so the operator's own prefix reaches tmux from inside the workspace, by way of the
catch-all above. Parity by forwarding the key through a table of our own beats rewriting a table
that is not ours.

## Why `M-]` and `M-[`

Not tmux defaults, not readline bindings, not bound by Claude Code — so they reach the workspace
rather than being swallowed by whatever is running in the panel. Unshifted, adjacent, and
directional.

`eye` is invoked from the binding by ABSOLUTE PATH: the tmux server's environment is whatever
it was started with, regularly not the login shell's PATH, and a hotkey that silently does
nothing is worse than no hotkey.
