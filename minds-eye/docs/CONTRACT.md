# Mind's Eye — the contract

The invariants. Everything here is a rule a change must not break, and every one of them exists
because breaking it cost something measurable. Where a rule has a scar, the scar is recorded.

---

## §1 Ownership and direction

**§1.1 eye depends on Galaxy Brain; Galaxy Brain never depends on eye.** One-way, always.
The entire
dependency surface is `mindseye/skein.py` — three symbols — and nothing else in `mindseye`
imports from Galaxy Brain directly. A new import goes through that file or it does not go in.

**§1.2 `fab` knows nothing about eye.** No verb, no import, no compatibility alias. The operator's
ruling: *"i don't think that should be a function of fab? fab is fabric related."* An alias like
`fab work` shelling out to `eye` is expressly forbidden — it keeps the coupling alive under a
politer name and guarantees the boundary erodes the first time somebody finds it convenient.
This is checkable: `bin/fab` in Galaxy Brain must never mention the composer.

**§1.3 eye owns ARRANGEMENT-scoped tmux; Galaxy Brain owns SESSION-scoped tmux.** The test
is whether
an operation concerns more than one session's arrangement at once. Enumerating sessions, entering
one, listing its windows — Galaxy Brain. Composing a layout, moving a pane between sessions,
binding
keys, persisting an arrangement, retargeting a panel — eye.

**§1.4 eye runs without Galaxy Brain.** Layout load/save/render and command slots must work on a
machine with no fabric installed; only session-aware slots go quiet. Refusing to start would be a
self-inflicted coupling.

## §2 Borrowing — the dangerous part

**§2.1 A borrowed pane IS the conversation.** It is MOVED, not copied and not re-attached. There
is exactly one of it. Everything in this section follows from that sentence.

**§2.2 Release before any teardown eye performs.** Measured: `kill-session` on a workspace
holding a borrowed pane left the source session alive and the `claude` process DEAD. That is a
destroyed conversation, not a lost layout. `eye --reset` releases first; so must anything else
that ends a workspace.

**§2.3 A pane that cannot be borrowed safely is not borrowed.** `join_would_destroy` refuses a
session whose only window holds only that pane — measured: the session was gone, name and all,
and no `break-pane` brings a NAME back. Losing the name loses the row in `fab agents` and every
other way of finding that conversation. Such a session is ATTACHED instead: the panel runs
`tmux attach -t =<name>` (`local_attach_argv`), a second client that shows the session and leaves
it where it is. Hopping away kills that client and never the session. (Until 2026-09-30 this
refused, silently and after the layout was saved. On Windows, where every local psmux session has
one pane, that meant no local pick ever took.)

**§2.4 Provenance is authoritative and travels with the pane.** `@mindseye-home-{session,window,
index}` (and, while the namespace migrates, the same under `@perch-`) are set BEFORE the move. Nothing may identify a pane by `pane_current_command` — the operator's
cc-cockpit notes record that mechanism breaking twice, and it is the reason pane options are used
instead.

**§2.5 Release restores name and index, not just the pane.** Verified: `1:agent 2:server` before
borrowing and identical after releasing.

**§2.6 KNOWN RESIDUAL RISK, unfixed.** A bare `tmux kill-session` on the workspace while it holds
a borrowed pane kills that agent. tmux offers no hook that can intercept it. `eye release`
exists for exactly this and the warning is in `eye --help`. **This is the open design question
that has never been settled** (see ARCHITECTURE.md §4): the alternative mechanism — a nested
`tmux attach` per panel — cannot lose a conversation, at the cost of three fragilities. eye is
built on borrowing because the borrow is what makes parity structural. If that trade is ever
judged wrong, this is the section that changes.

## §3 Keys and the terminal

**§3.1 Never bind into a server-global key table.** Not `root` (`bind-key -n`), not `prefix`.
Measured: a `bind-key -n` for the hop key rebound two keys inside every session on the machine —
fifteen live Claude conversations — for about a minute before it was caught. eye binds only
into key tables it owns: `eye`, which one session's `key-table` points at, and `eye-prefix`,
which only `eye`'s own prefix binding leads to. eye may *reach* the global prefix table —
`eye-prefix` re-dispatches every key it does not claim into it, which is how the operator's own
bindings still work inside the workspace — but it never writes to it. See KEYS.md.

**§3.2 Never address a numbered pane or window.** `pane-base-index 1` is a real configuration and
`session:0.0` silently addresses nothing. This cost two separate defects in one afternoon: every
split failing (a one-pane "workspace") and a resize doing nothing (a 150-column navigator beside
a 49-column agent). Split the SESSION; address panes by ID.

A third: a slot's PANE was still being inferred, from its position in the layout plus one for the
navigator — right only while the pane count and the slot count agree. A workspace whose navigator
had been closed had two panes for two slots, so `pinned` resolved to the hop panel and `hop` to
nothing, and `eye hop` wrote the layout, printed success and moved no pane. A slot's pane is
now found by the `@mindseye-slot-id` option (legacy `@perch-slot-id`) the pane carries (§2.4's discipline, one layer out).

**§3.2a A borrowed pane is replaced before it is released, never after.** `break-pane` removes
the pane, so every command after it — the join, the kill, the respawn — addresses a pane id that
no longer exists and silently does nothing. The new occupant arrives first; only then is the old
one retired. This is also what gives a refusal somewhere to stand: a target that will not lend
leaves the panel exactly as it was, never blank.

**§3.3 The operator's prefix KEY is not changed unless something is genuinely nested.** A local
layout is one tmux layer, so there is nothing to protect against, and moving the prefix to a
different key would break the muscle memory parity exists to protect. Only a REMOTE slot nests,
and only then does the derived prefix apply.

The workspace session's `prefix` and `prefix2` *options* are set to `None` in both cases, and the
operative key is bound in eye's own table instead. That is not the key moving — measured on
tmux 3.6a, the option preempts the session's `key-table`, so it is the only way `<prefix> j` can
mean something inside the workspace without writing to the server-global `prefix` table (§3.1).
Every other prefix key still reaches the operator's own binding, unchanged.

**§3.4 The navigator gets a fixed width; the conversations get the rest.** A percentage split
gave the table 150 columns and the work 49. At 19 columns Claude Code cannot draw its paste
indicator or its ctrl+r overlay — which reads as lost functionality when it is lost space.

**§3.5 A repoint restores the arrangement it disturbed.** `join-pane -h` takes its space from the
pane it lands beside, so a panel that is never put back drifts a little narrower with every hop.
A plain row is re-evened; a stacked one cannot be (`even-horizontal` flattens the column) and has
its widths recomputed from the layout instead. Either way the panels are the same width after a
hop as before it.

## §4 Layout and persistence

**§4.1 A malformed layout costs the offending slot, never the workspace.** It is hand-editable
config; a typo must not be fatal.

**§4.2 Writes are temp-and-rename.** An interrupted write leaves the previous arrangement intact.

**§4.3 A pane outlives what it runs.** When a slot's command exits, the pane says so and waits.
A pane that dies takes the layout's geometry with it, which is the one thing a persistent
workspace must not do.

**§4.4 eye does not know what a note is.** A slot hosts a command. The moment eye grows a
"notes" feature it stops being a composer and starts being someone's opinion about stationery.

## §5 Acceptance

**§5.1 Parity with a direct attach is the bar.** The operator: *"what needs to be proven is that I am
able to hop into a Claude code or codex session via fab and have the same level of functionality
that I do currently."* See PARITY.md.

**§5.2 A probe that fails identically on a direct attach is not a parity failure.** Three of the
first probes written did exactly that. Every probe runs both ways; only a DISAGREEMENT counts.

**§5.3 The parity suite runs against a real agent session, never a shell**, and never against a
conversation someone is using.
