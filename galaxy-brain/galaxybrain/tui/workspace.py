"""Workspace mode — a persistent multi-panel layout of SLOTS, built out of tmux.

THE OPERATOR'S ASK, translated. "A panel where I've got the director running within fab... and a second
panel where I hop from one project's manager to another via fab... and additional panes for like
sticky notes or whatever." Director and manager are ONE COCKPIT'S WORDS; this module is generic
and knows only:

  * a PINNED slot — always shows the same thing, chosen once. The operator pins their director; the tool
    only ever knows that a slot has a pin.
  * a HOP slot — cycles through a list with one keystroke. The operator hops between project managers;
    the tool only knows a cycle.
  * a COMMAND slot — hosts any argv at all. The operator's sticky notes are an editor on a file. `fab`
    does not know what a note is, and must not: the moment it grows a "notes" feature it stops
    being a workspace and starts being someone's opinion about stationery.

WHY TMUX AND NOT CURSES PANES. The obvious build is a curses layout with an embedded terminal
emulator per pane, driving `vt.py`. Today's attach work settled that question the other way: a
real terminal handed to a real tmux gets typing, resize, colour, bracketed paste, mouse and every
key Claude Code binds, exactly right, for free — while an emulator gets each of them
approximately right and offers a new way to be subtly wrong in each. tmux is a better tmux than
we will write. So a workspace IS a tmux session that `fab` composes, and `fab` is the thing that
knows how to compose it, remember it, and drive it.

THE NESTING PROBLEM, AND WHY THE PREFIX IS PART OF THE LAYOUT. A session slot runs `tmux attach`
inside a tmux pane, which is nesting, which tmux permits but only with `$TMUX` cleared. Nested
tmux then has two servers competing for one prefix key, and every keystroke the operator aims at the
inner Claude session would be intercepted by the outer workspace. So the workspace session gets
its OWN prefix, recorded in the layout: outer `C-a` against the inner default `C-b` means their
muscle memory reaches the agent and the workspace keys stay reachable. This is not a detail to
leave to the user's `.tmux.conf` — a workspace whose keys fight the sessions inside it is
unusable, and the layout is the only place that knows both halves.

EVERYTHING HERE IS PURE except `read_layout`/`write_layout`. Slot definitions in, tmux argv out.
The caller runs them. That is what makes a layout testable without a terminal, a tmux, or a
fabric.
"""
from __future__ import annotations

import json
import os

from .. import ensure_dir
from .. import state_home

#: Layout file under `state_home()`. Part of fab's config, so a workspace survives a restart:
#: The operator arranges their panels once and `fab work` puts them back.
LAYOUT_FILENAME = "fab-workspace.json"

#: The tmux session `fab` composes. Named, not generated, so a second `fab work` re-attaches to
#: the workspace already running rather than building a rival one beside it.
DEFAULT_SESSION = "fab-workspace"

#: The workspace's own prefix — see the nesting note above. `C-a` against the inner default
#: `C-b`, which is also the pairing decades of screen-then-tmux users already have in their
#: fingers.
DEFAULT_PREFIX = "C-a"

#: The hop keys, bound without a prefix inside the workspace. See `build_commands`.
HOP_NEXT_KEY = "M-]"
HOP_PREV_KEY = "M-["

#: The workspace's private key table. Session-local, so the hop keys exist inside the
#: workspace and nowhere else on the tmux server. See `build_commands`.
KEY_TABLE = "fab-workspace"

#: Slot kinds. `session` attaches to a fabric/tmux session; `command` runs any argv.
SLOT_SESSION = "session"
SLOT_COMMAND = "command"
SLOT_KINDS = (SLOT_SESSION, SLOT_COMMAND)

#: The default layout, used the first time and by `fab work --reset`. Two slots, because that is
#: the shape the operator described: one thing always there, one thing they move through. The third
#: (notes, logs, a shell) is added by the operator, not assumed for them.
DEFAULT_LAYOUT = {
    "session": DEFAULT_SESSION,
    "prefix": DEFAULT_PREFIX,
    "slots": [
        {"id": "pinned", "kind": SLOT_SESSION, "target": "", "cycle": [], "size": 50},
        {"id": "hop", "kind": SLOT_SESSION, "target": "", "cycle": [], "size": 50},
    ],
}


# ----- the layout (pure) ----------------------------------------------------


def normalise_layout(raw):
    """A well-formed layout from whatever was on disk. Pure and total.

    Tolerant on purpose: this file is hand-editable config, and a typo in it must cost the
    offending slot rather than the workspace. A slot with no id or an unknown kind is dropped; a
    layout left with no slots falls back to the default, because an empty workspace is not a
    thing anyone meant to ask for.
    """
    raw = raw if isinstance(raw, dict) else {}
    slots = []
    seen = set()
    for entry in (raw.get("slots") or []):
        if not isinstance(entry, dict):
            continue
        sid = str(entry.get("id") or "").strip()
        kind = str(entry.get("kind") or SLOT_SESSION).strip()
        if not sid or sid in seen or kind not in SLOT_KINDS:
            continue
        seen.add(sid)
        command = entry.get("command")
        if not isinstance(command, list) or not all(isinstance(a, str) for a in command):
            command = []
        cycle = entry.get("cycle")
        if not isinstance(cycle, list) or not all(isinstance(a, str) for a in cycle):
            cycle = []
        try:
            size = int(entry.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        slots.append({
            "id": sid,
            "kind": kind,
            "target": str(entry.get("target") or ""),
            "socket": str(entry.get("socket") or ""),
            "command": command,
            "cycle": cycle,
            "size": size if 0 < size < 100 else 0,
        })
    if not slots:
        slots = [dict(s) for s in DEFAULT_LAYOUT["slots"]]
    return {
        "session": str(raw.get("session") or DEFAULT_SESSION),
        "prefix": str(raw.get("prefix") or DEFAULT_PREFIX),
        "slots": slots,
    }


def slot_by_id(layout, slot_id):
    for slot in layout.get("slots") or ():
        if slot.get("id") == slot_id:
            return slot
    return None


def slot_command(slot):
    """The argv a slot's pane runs, or None when the slot has nothing to show yet.

    A session slot nests `tmux attach`; a command slot runs its argv verbatim. None rather than a
    placeholder shell, so `pane_plan` can leave an unconfigured slot showing a legible message
    instead of dropping the operator into an anonymous prompt they did not ask for.
    """
    if slot.get("kind") == SLOT_COMMAND:
        return list(slot.get("command") or []) or None
    target = slot.get("target") or ""
    if not target:
        return None
    argv = ["tmux"]
    if slot.get("socket"):
        argv += ["-L", slot["socket"]]
    # `-t =<name>`: tmux's exact-match form. Without the `=`, `chess` attaches to `orchard`,
    # which is unnerving when the destination is a live agent conversation.
    argv += ["attach", "-t", "=%s" % target]
    return argv


def shell_for(argv, placeholder=""):
    """One shell string for tmux, which takes pane commands as a string, not an argv.

    `$TMUX` is cleared because a workspace pane IS inside tmux and a nested `tmux attach` is
    refused while it is set — the same refusal that would have broken Enter-to-attach on the operator's
    very first keypress. An empty slot runs a message and waits, rather than exiting: a pane that
    dies takes the layout's geometry with it, so an unconfigured slot must hold its ground.
    """
    if not argv:
        message = placeholder or "empty slot"
        return "printf '%%s\\n' %s; exec cat" % _q(message)
    return "unset TMUX; exec " + " ".join(_q(a) for a in argv)


def _q(s):
    """Single-quote for /bin/sh. Every pane command is composed here and some of it comes from
    config a human edited, so quoting is not optional."""
    return "'" + str(s).replace("'", "'\"'\"'") + "'"


def pane_plan(layout):
    """`[(slot_id, shell_command)]` in pane order. Pure — the layout's whole meaning."""
    plan = []
    for slot in layout.get("slots") or ():
        argv = slot_command(slot)
        placeholder = "slot '%s' has no target yet — set one with: fab slot %s <session>" % (
            slot.get("id"), slot.get("id"))
        plan.append((slot.get("id"), shell_for(argv, placeholder)))
    return plan


def build_commands(layout, width=None, height=None, fab_bin=""):
    """Every tmux command needed to CREATE the workspace, as a list of argv. Pure.

    Ordered: create the session with the first slot, split for each of the rest, set the
    workspace's own prefix, then select the first pane. Splits are vertical (side-by-side) which
    is what "a panel here and a panel there" means on a wide terminal; a slot's `size` is its
    percentage when it declares one.
    """
    plan = pane_plan(layout)
    if not plan:
        return []
    session = layout.get("session") or DEFAULT_SESSION
    out = []

    first_id, first_cmd = plan[0]
    new = ["tmux", "new-session", "-d", "-s", session]
    if width:
        new += ["-x", str(width)]
    if height:
        new += ["-y", str(height)]
    new += [first_cmd]
    out.append(new)
    out.append(["tmux", "set-option", "-t", session, "@fab-slot", first_id])

    # SPLIT THE ACTIVE PANE, never a numbered one. Window and pane numbering are user
    # configuration — the operator's tmux sets `pane-base-index 1` — so a hardcoded `session:0.0`
    # addresses a pane that does not exist and every split silently fails, leaving a
    # "workspace" of one pane. Targeting the session alone means the ACTIVE pane, and tmux makes
    # each new pane active, so successive splits chain across the row without anyone counting.
    for slot_id, command in plan[1:]:
        split = ["tmux", "split-window", "-h", "-t", session]
        slot = slot_by_id(layout, slot_id) or {}
        if slot.get("size"):
            split += ["-p", str(slot["size"])]
        split += [command]
        out.append(split)

    # THE WORKSPACE'S OWN PREFIX. Without this the outer workspace and the inner sessions fight
    # over one key and the operator's keystrokes never reach the agent they are looking at.
    prefix = layout.get("prefix") or DEFAULT_PREFIX
    out.append(["tmux", "set-option", "-t", session, "prefix", prefix])
    out.append(["tmux", "set-option", "-t", session, "prefix2", "None"])

    # THE FAST HOTKEY, and it MUST NOT LEAK. The operator asked to hop with one keystroke, so the
    # workspace binds one — no prefix, because a hop that costs a prefix press first is a menu,
    # not a hotkey.
    #
    # `bind-key -n` is the obvious way to do that and it is WRONG here: `-n` writes the server's
    # `root` table, which every session on the machine shares. Building a workspace would silently
    # rebind two keys inside all fifteen of the operator's live Claude sessions. (Done and undone during
    # development — the keys were global for about a minute.)
    #
    # The correct mechanism is a session-local KEY TABLE: bind into a private table, then point
    # only this session's `key-table` at it. A key absent from the table is passed straight to the
    # pane, so the workspace intercepts exactly two keystrokes and nothing else changes; the
    # prefix is re-bound inside the table because setting `key-table` replaces the root lookup,
    # and a workspace whose own prefix stopped working would be a poor trade.
    #
    # `fab` is invoked by ABSOLUTE PATH: the tmux server's environment is whatever it was started
    # with, regularly not the login shell's PATH, and a hotkey that silently does nothing is worse
    # than no hotkey at all.
    if fab_bin:
        out.append(["tmux", "bind-key", "-T", KEY_TABLE, HOP_NEXT_KEY, "run-shell",
                    "%s hop" % _q(fab_bin)])
        out.append(["tmux", "bind-key", "-T", KEY_TABLE, HOP_PREV_KEY, "run-shell",
                    "%s hop --prev" % _q(fab_bin)])
        out.append(["tmux", "bind-key", "-T", KEY_TABLE, prefix, "switch-client", "-T", "prefix"])
        out.append(["tmux", "set-option", "-t", session, "key-table", KEY_TABLE])
    return out


def respawn_command(pane_target, argv, placeholder=""):
    """The tmux command that repoints ONE pane at something else, without disturbing the rest.

    `respawn-pane -k` replaces what a pane runs IN PLACE, so the layout's geometry — the thing
    the operator arranged — survives a hop. Rebuilding the session would reset every pane to a default
    size and lose the arrangement, which is the one thing a persistent workspace must not do.

    `pane_target` is a tmux PANE ID (`%12`), resolved by the caller. Not an index: pane numbering
    is user configuration (`pane-base-index`) and a pane id is stable for the life of the pane,
    so a hop cannot land on the wrong panel because of someone's `.tmux.conf`.
    """
    if not pane_target:
        return None
    return ["tmux", "respawn-pane", "-k", "-t", pane_target, shell_for(argv, placeholder)]


def pane_index(layout, slot_id):
    """A slot's pane index, or None. Position in the layout IS the pane number, which is why
    `normalise_layout` preserves order and refuses duplicate ids."""
    for index, slot in enumerate(layout.get("slots") or ()):
        if slot.get("id") == slot_id:
            return index
    return None


def next_in_cycle(cycle, current, delta=1):
    """The next entry in a hop slot's cycle. Pure and total.

    Wraps, because a hop key that stops at the end is a hop key you have to think about. An
    unknown current entry starts from the beginning rather than erroring: the cycle is edited
    config and the thing it points at may have gone away.
    """
    entries = [c for c in (cycle or []) if c]
    if not entries:
        return ""
    try:
        index = entries.index(current)
    except ValueError:
        return entries[0]
    return entries[(index + delta) % len(entries)]


# ----- persistence ----------------------------------------------------------


def layout_path(path=None):
    return path or os.path.join(state_home(), LAYOUT_FILENAME)


def read_layout(path=None):
    """The saved layout, or the default. Never raises — a corrupt config costs the arrangement,
    never the ability to open a workspace."""
    try:
        with open(layout_path(path), "r", encoding="utf-8") as f:
            return normalise_layout(json.load(f))
    except (OSError, UnicodeDecodeError, ValueError):
        return normalise_layout(dict(DEFAULT_LAYOUT))


def write_layout(layout, path=None):
    """Persist the layout. True on success, False on any failure.

    Temp-and-rename, so an interrupted write leaves the previous arrangement intact rather than a
    half-file — the same discipline as the pins file, and for the same reason: losing config
    should never be worse than not having saved.
    """
    target = layout_path(path)
    try:
        ensure_dir(os.path.dirname(target) or ".")
    except OSError:
        pass
    tmp = target + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(normalise_layout(layout), f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
        return True
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


# ----- FUTURE: the pane-control API (design note, deliberately NOT built) ---
#
# The operator: "maybe hooks or MCP so our director is smart enough to switch what's in that second
# panel so it's contextually aware (future)".
#
# The shape is already here and that is the point of writing this down now rather than later:
# `respawn_command` repoints one slot without disturbing the others, and `fab slot <id> <target>`
# is that primitive on the command line. An agent-facing version is the SAME call reached through
# the fabric's MCP write surface — `workspace_set_slot(slot_id, target)` and
# `workspace_hop(slot_id, delta)` — and nothing new is needed underneath it.
#
# WHAT MUST BE TRUE BEFORE IT IS BUILT, recorded so it is not rediscovered under pressure:
#
#   * IT IS A WRITE, AND IT SHARES THE MCP WRITE GATE. Repointing a panel changes what a human is
#     looking at on a machine they are sitting at. That is at least as consequential as posting a
#     job, so it belongs behind the SAME admission envelope as the other MCP write tools, not
#     beside them ungated. An agent that can move the operator's screen without passing the gate that
#     governs posting work is a strictly larger authority than the fabric otherwise grants.
#   * IT IS PER-SLOT, NOT GLOBAL. An agent may repoint a slot the operator has designated
#     agent-controllable, and nothing else. The PINNED slot is the operator's; that is what
#     pinning means. Without this the first contextual-awareness bug moves the panel the operator is
#     reading rather than the one they are not.
#   * IT IS VISIBLE. A slot an agent moved should say so, because a panel that changes by itself
#     with no explanation is indistinguishable from a bug, and the operator will spend the afternoon
#     looking for the bug.
#
# None of that is built. It is recorded here beside the mechanism it would use, so whoever picks
# it up inherits the constraints rather than the surprise.
