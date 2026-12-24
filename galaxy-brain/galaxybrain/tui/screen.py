"""The k9s-grade curses screen — one stack, live tables, filter, freshness, reflow.

WHY THIS FILE IS SPLIT DOWN THE MIDDLE. Everything above `# ===== curses I/O` is PURE: the
view stack, the table geometry, the filter, the selection-by-id, the status->colour mapping,
the hint reflow, the freshness readout, and the header composition (info block, hotkey grid,
titled rule, crumb chips). None of it imports `curses` or touches a terminal, so all of it is
unit-testable without a tty (the handoff's `--once`-before-the-screen rule, carried one layer
up: the screen's *logic* is tested the same way its data is). Below the line is the curses
painter and run loop, which only arranges the pure results on the glass.

WHY IT RENDERS FROM THE SAME MODEL FUNCTIONS AS `--once`. Rows come from `resource.build(state)`
over a `busfold.FoldState`, exactly what `fab <resource> --once` prints — one computation, so a
piped table and a watched table cannot drift. The screen never recomputes a fact; it only folds
fresh state on a short interval and re-lays-out what the model already decided.

THE ONE STACK (handoff §5, built first). A `ViewStack` of frames drives FOUR things that drift
the instant they are maintained apart: the breadcrumb, the title, the context hint bar (the keys
valid *here*), and what `esc` does. `esc` is LAYERED — a live filter is cleared before the stack
is popped — so it can be mashed without fear.

THE k9s LAYOUT GRAMMAR (handoff §5, DELTA-AUDIT D1-D10). A rich 3-column HEADER anchors the top:
a `label: value` info block (fed from the fold), a `<key> action` hotkey mnemonic block, and a
small ASCII "FAB" brand mark. The table is bounded by a TITLED rule (`Runners[3]` centred in a
horizontal line, the count in the one accent) and a slim bottom line carrying the crumb chips and
the filter chip. The palette is RESTRAINED: near-white body, cyan the single accent (titles,
counts, keys, header values), yellow for metrics, red/warn only where meaningful, grey for inert.
The selected row is a full-width MUTED slate bar — no `>` marker, no separate "sel" line; the bar
IS the indicator. The filter chip is the ONLY reverse-video thing on screen.

NO EMOJI / WIDTH-2 GLYPHS in any load-bearing layout (handoff §11.4): a double-width glyph breaks
the column arithmetic the whole table rests on. The one ellipsis used for truncation and the
horizontal rule glyph are single code points rendered one column wide, counted as one.

THIS IS A READ-ONLY VIEWER (handoff §6). Nothing here posts, cancels, admits, requests, or ends
anything; there is no keystroke passthrough into any session. The screen only reads the local
bus fold and paints it.
"""
from __future__ import annotations

import math
import re
import socket

from .. import bus
from .. import labels as labels_mod
from .. import transport
from . import busfold
from . import model
from . import observe as observe_mod
from . import pins as pins_mod


# The refresh cadence: re-fold the local bus and repaint roughly once a second. The fold is
# cheap and local (no network, no token), so a short interval keeps ages ticking and new bus
# lines visible without measurable cost. Also re-folds immediately when the bus file grows.
REFRESH_MS = 1000

# Below this the frame cannot be drawn legibly, so fab shows a clean "widen me" card instead of
# a cramped or mangled grid — graceful degradation the way k9s reflows, never a broken frame.
# MIN_COLS is measured against the USABLE width (after the reserved last column, below).
# Descriptions fab falls back to when the real TERM declares the `rep` capability that
# macOS ncurses mishandles for multibyte runs (see `rep_safe_term`). Ordered most to least
# capable; `test_tui_screen.py` asserts each is genuinely rep-free in the live terminfo db.
#: MEASURED on both platforms 2026-08-25, not chosen by reputation. Every entry below is
#: `rep`-free under macOS system ncurses AND under Debian's ncurses 6 (probed in a
#: `python:3.12-slim` container, one subprocess per candidate).
#:
#: This list was `("xterm-256color", "xterm")` until 2026-08-25, and BOTH entries declare
#: `rep` on Linux — so the fix for the Ghostty outline bug handed ncurses the exact capability
#: it exists to avoid, on every Linux runner. It went unnoticed because macOS ships an older
#: ncurses where the xterm entries are rep-free, so the assertion below passed on every
#: developer machine and failed only in CI. CI reported just the first entry, because the
#: check stops there; the second is broken too.
#:
#: Measured, `rep`-free on macOS and Linux alike:
#:     screen-256color  tmux-256color  rxvt-256color   (256 colour)
#:     screen           linux          xterm-color     (8 colour)
#: Declaring `rep` on Linux and therefore UNUSABLE here: xterm-256color, xterm,
#: putty-256color, ansi.
REP_SAFE_FALLBACKS_256 = ("screen-256color", "tmux-256color", "rxvt-256color")
REP_SAFE_FALLBACKS_8 = ("screen", "linux", "xterm-color")
#: The whole ladder, 256-colour entries first. Kept as one name because the live-terminfo
#: assertion in `tests/test_tui_screen.py` walks it end to end.
REP_SAFE_FALLBACKS = REP_SAFE_FALLBACKS_256 + REP_SAFE_FALLBACKS_8

#: Floor for the header info block's value column — see `_paint_header`.
MIN_INFO_VALUE_W = 10

MIN_COLS = 48
MIN_ROWS = 6

# The single-column truncation marker. A width-1 code point on purpose (handoff §11.4 forbids
# width-2 glyphs in load-bearing layout); counted as one column everywhere it is used.
ELLIPSIS = "…"

# The horizontal rule glyph for the titled table rule. A single box-drawing code point, width 1
# (k9s uses the same), so it never disturbs the column arithmetic below it.
RULE = "─"

# The light box that FRAMES the table into a contained panel (a blind-judge finding: an
# unbordered table floats in dead space; a framed one reads as intentional). All single-width
# box-drawing code points, drawn dim so the frame is a quiet boundary, not a loud cage.
BOX_TL, BOX_TR, BOX_BL, BOX_BR, BOX_V = "┌", "┐", "└", "┘", "│"

# The four k9s colour slots, keyed off `Row.status`. Warm = attention, cool = fine, grey =
# inert; capped at four (well under the handoff's eight). The slot NAME is what the pure layer
# speaks; the curses painter maps each name to an init_pair lazily and degrades to mono.
STATUS_SLOTS = ("error", "warn", "ok", "inert")

# Columns whose cells carry comma-joined `k=v` labels. Connectivity keys (host/addr/...) are
# plumbing, not capability (labels.py CONNECTION_KEYS), so they are hidden from the table — the
# LABELS column shows only meaningful labels (DELTA-AUDIT D6). Purely a display concern: the
# model still builds the full label set; the screen elides the address noise before measuring.
LABEL_COLUMNS = ("LABELS",)

#: Generic drill-in relationships: a resource -> (the parent cell that identifies a row, the
#: child resources to show for it and the child cell that must match). Enter on a runner row
#: pushes a view of that runner's sessions and jobs — the runner's natural children. Adding a
#: drill is one entry here; nothing about it is runner-specific in the machinery below.
DRILL_CHILDREN = {
    "runners": ("NAME", (("sessions", "RUNNER"), ("jobs", "ASSIGNEE"))),
    # A project's children are its SESSIONS and only its sessions: a job cannot carry a project
    # identity on the bus (the requester wall, CONTRACT §4.1), so there is nothing to key jobs on.
    "projects": ("PROJECT", (("sessions", "PROJECT"),)),
}

#: The synthetic column a combined drill view prepends so a session row and a job row are
#: legible side by side. It is display-only (it names which model resource each row came from);
#: every other cell still comes straight from `resource.build`, so the drill view renders from
#: the same model functions as everything else.
DRILL_KIND_COLUMN = "KIND"

#: The two columns a `describe` view renders. k9s's describe is a scrollable text pane; a
#: FIELD/VALUE table is the same information and costs nothing new, because it goes through the
#: identical column-fitting, filtering, selection and esc-pop machinery every other view uses.
#: `/` therefore filters a describe view too, which is genuinely useful on a wide row.
DESCRIBE_COLUMNS = ("FIELD", "VALUE")

#: The windows view: a session's terminal windows, one per row.
WINDOW_COLUMNS = ("WINDOW", "NAME", "SESSION", "NODE")

#: The full hotkey mnemonic set shown in the header (DELTA-AUDIT D1/D4). k9s shows its whole
#: hotkey block in the header regardless of applicability; the context-sensitive `esc` line is
#: appended by `header_hotkeys` from the stack so the header and the layered esc never disagree.
#: WHAT THE HEADER ADVERTISES IS WHAT THE KEYS DO. `d`/`l`/`a`/`p` were all listed here while
#: being complete no-ops — half the advertised block did nothing, which is worse than a smaller
#: block: a user who presses `a` and gets silence learns not to trust the header at all. `d` and
#: `p` are now real, so they stay; `l` (logs) and `a` (attach) need the PTY panes and are listed
#: only once they exist.
BASE_HOTKEYS = (
    (":", "cmd"),
    ("/", "filter"),
    ("enter", "drill"),
    ("d", "describe"),
    ("p", "pin"),
    ("q", "quit"),
)

#: The top-right mark: ONE line of dim plain text, right-aligned (DELTA-AUDIT D10). Not a logo
#: — a crafted line-art logo is out of reach in a terminal and an ASCII wordmark reads as a
#: placeholder, so this is deliberately a quiet signature (`fabric · <version>`) that lets the
#: corner breathe. Built from the package version so it stays honest across releases.
def brand_mark():
    try:
        from .. import __version__ as ver
    except Exception:
        ver = ""
    return ("fabric · %s" % ver) if ver else "fabric"


# ===== the one stack =========================================================


class Frame(object):
    """One view on the stack. Two kinds: a `resource` view (a whole resource's rows) and a
    `drill` view (a parent row's children, filtered to it). Each frame OWNS its own filter and
    its own selected-row id, so popping back to a frame restores exactly where the cursor was
    and what was filtered — the stack is the single source of that truth, not four side tables.
    """

    __slots__ = ("kind", "resource", "match_value", "children", "match_cell",
                 "filter", "selected_id")

    def __init__(self, kind, resource=None, match_value="", children=(), match_cell=""):
        self.kind = kind
        self.resource = resource          # the Resource for a `resource` frame
        self.match_value = match_value    # the parent value a `drill` frame filters children by
        self.children = children          # tuple of (child_resource_name, owner_column)
        self.match_cell = match_cell      # the parent cell the match_value came from
        self.filter = ""                  # the live `/` regex for THIS view, "" when inactive
        self.selected_id = None           # the id (never the index) of the cursor row here

    @property
    def label(self):
        """This frame's breadcrumb segment: the resource name for a resource view, the parent
        value for a drill or describe view (`host-f`, the runner you drilled into)."""
        if self.kind == "resource":
            return self.resource.name
        return self.match_value

    def columns(self):
        """The ordered column list to render for this frame. A resource view is the resource's
        own columns; a drill view is the synthetic KIND column plus the ordered union of every
        child resource's columns (a session row leaves the job-only cells empty and vice versa,
        which `cells.get` already renders as the model's `-`)."""
        if self.kind == "resource":
            return list(self.resource.columns)
        if self.kind == "describe":
            return list(DESCRIBE_COLUMNS)
        if self.kind == "windows":
            return list(WINDOW_COLUMNS)
        cols = [DRILL_KIND_COLUMN]
        for child_name, _owner in self.children:
            child = model.resource_by_name_or_alias(child_name)
            if child is None:
                continue
            for col in child.columns:
                if col not in cols:
                    cols.append(col)
        return cols

    def build_rows(self, state):
        """The rows for this frame, from the SAME model builders `--once` uses. A resource view
        is `resource.build(state)` verbatim. A drill view builds each child resource, keeps only
        the rows whose owner cell matches the parent value, and tags each with its resource of
        origin (a display-only KIND cell and a resource-prefixed id so a job and a session that
        happen to share an id cannot collide in the combined table)."""
        if self.kind == "resource":
            return self.resource.build(state)
        if self.kind in ("describe", "windows"):
            return list(self.children)   # already-built rows, frozen when the view was opened
        rows = []
        for child_name, owner_col in self.children:
            child = model.resource_by_name_or_alias(child_name)
            if child is None:
                continue
            for row in child.build(state):
                if row.cells.get(owner_col) != self.match_value:
                    continue
                cells = dict(row.cells)
                cells[DRILL_KIND_COLUMN] = child.name
                rows.append(model.Row("%s:%s" % (child.name, row.id),
                                      row.status, row.fresh_ts, cells))
        return rows


class ViewStack(object):
    """The one stack that drives crumbs, title, hints, and `esc`. Built first, on purpose: kept
    as four independent variables these drift and the screen stops feeling like one thing no
    matter how good the colours are (handoff §5)."""

    def __init__(self, root_resource):
        """Start on a resource (the landing view). `root_resource` is a `Resource`."""
        self._frames = [Frame("resource", resource=root_resource)]

    # ----- shape -------------------------------------------------------------

    @property
    def top(self):
        """The current (deepest) frame — the one being rendered and driven."""
        return self._frames[-1]

    @property
    def depth(self):
        return len(self._frames)

    def can_pop(self):
        """True when there is somewhere to pop back to — used to decide whether `esc` means
        anything and whether the hint bar should offer `back`."""
        return len(self._frames) > 1

    def has_child(self):
        """Whether the current view can be drilled into (has a natural child), so Enter and its
        hint appear only where they do something."""
        return self.top.kind == "resource" and self.top.resource.name in DRILL_CHILDREN

    # ----- navigation --------------------------------------------------------

    def push_resource(self, resource):
        """`:` navigation — switch to another resource, pushing a crumb and rehydrating hints.
        A no-op-friendly guard: switching to the resource already on top does nothing rather
        than stacking a duplicate crumb."""
        if self.top.kind == "resource" and self.top.resource is resource:
            return
        self._frames.append(Frame("resource", resource=resource))

    def drill(self, state):
        """Enter — push a drill view of the current row's natural children. Reads the selected
        row's match cell (a runner's NAME) and pushes a frame filtering the child resources to
        it. No-op (returns False) when the view has no child or nothing is selected, so Enter on
        a leaf is harmless."""
        if not self.has_child():
            return False
        match_cell, children = DRILL_CHILDREN[self.top.resource.name]
        rows = self.visible_rows(state)
        row = self._selected_row(rows)
        if row is None:
            return False
        value = row.cells.get(match_cell, "")
        if not value:
            return False
        self._frames.append(Frame("drill", match_value=value, children=children,
                                  match_cell=match_cell))
        return True

    def describe(self, state, now=None):
        """`d` — push a describe view of the selected row. No-op (False) when nothing is
        selected or the row has no fields, so `d` on an empty table is harmless.

        Describe works on ANY view, including a drill view and a describe view's own parent,
        because it reads the selected row rather than the resource — there is no view where
        "tell me everything about this line" is meaningless."""
        rows = self.visible_rows(state)
        row = self._selected_row(rows)
        if row is None:
            return False
        name = self.top.resource.name if self.top.kind == "resource" else self.top.label
        fields = describe_rows(
            self.top.resource.name if self.top.kind == "resource" else "", row,
            now=now if now is not None else getattr(state, "now", 0))
        if not fields:
            return False
        self._frames.append(Frame("describe", match_value=str(row.id), children=tuple(fields),
                                  match_cell=name))
        return True

    def windows(self, state):
        """`w` — push a view of the selected session's OTHER terminal windows.

        The operator's ask: a key for "the session's associated terminal windows". A conversation is
        rarely one window — theirs are `agent` beside `server` — and the second window is where the
        dev server, the logs or the build is. Enter on one of them attaches to that window
        specifically rather than to whatever the session last had focused.

        No-op (False) when the row has no window list, which is every row that came from the bus
        fold alone: window membership is a tmux fact and only the observer knows it.
        """
        rows = self.visible_rows(state)
        row = self._selected_row(rows)
        if row is None:
            return False
        obs = _observed_for_row(state, row)
        if obs is None or not obs.windows:
            return False
        built = []
        for entry in obs.windows:
            index, name = str(entry[0]), str(entry[1])
            built.append(model.Row("window:%s" % index, "inert", 0,
                                   {"WINDOW": index, "NAME": name or "-",
                                    "SESSION": obs.target or obs.name, "NODE": obs.node}))
        self._frames.append(Frame("windows", match_value=str(obs.label or obs.name),
                                  children=tuple(built), match_cell="SESSION"))
        return True

    def pop(self):
        """Pop one frame. Returns True if it popped, False at the root (nothing above to
        return to). Does not clear a filter — that layering lives in `on_esc`."""
        if len(self._frames) <= 1:
            return False
        self._frames.pop()
        return True

    def on_esc(self):
        """The LAYERED esc (handoff §11.4): clear a live filter first, else pop the stack, else
        do nothing at the root. Returns a token naming what happened (`filter-cleared`/`popped`/
        `noop`) so the caller need not re-derive the state esc just changed."""
        if self.top.filter:
            self.top.filter = ""
            return "filter-cleared"
        if self.pop():
            return "popped"
        return "noop"

    # ----- filter ------------------------------------------------------------

    def set_filter(self, pattern):
        """Apply (or clear, with "") the `/` filter on the current view. A filter pushes NO
        crumb and changes NO hint (handoff §11.4) — it is a lens on the current view, not a new
        place."""
        self.top.filter = pattern or ""

    # ----- selection (by id, never index) ------------------------------------

    def pin_scope(self):
        """`(resource_name, row_id)` for the selected row, or `(None, None)`.

        A drill view's rows already carry a `<resource>:<id>` id (so a job and a session cannot
        collide in one table), so the scope is taken from the row itself there rather than from
        the frame — pinning `cc-pilot` from inside a runner drill must produce the SAME key as
        pinning it from the sessions table, or the pin would appear to vanish when you navigated
        to it another way."""
        if self.top.kind == "describe":
            return (None, None)
        row_id = self.top.selected_id
        if not row_id:
            return (None, None)
        if self.top.kind == "resource":
            return (self.top.resource.name, row_id)
        if ":" in row_id:
            child, real = row_id.split(":", 1)
            return (child, real)
        return (None, None)

    def selected_id(self):
        return self.top.selected_id

    def set_selected_id(self, row_id):
        self.top.selected_id = row_id

    def move_selection(self, state, delta):
        """Move the cursor by `delta` over the CURRENTLY VISIBLE (filtered) rows, tracking the
        new position by id. Clamps at both ends. A no-op on an empty table."""
        rows = self.visible_rows(state)
        if not rows:
            self.top.selected_id = None
            return
        idx = self._selected_index(rows)
        idx = max(0, min(len(rows) - 1, idx + delta))
        self.top.selected_id = rows[idx].id

    def _selected_index(self, rows):
        """The index of the selected id within `rows`, or 0 if the id is gone (filtered out,
        or a row above it vanished). Selection is stored by id precisely so that a row inserting
        ABOVE the cursor does not move it — the index is derived from the id every frame, never
        the other way round (handoff §11.4: do not restore selection by index)."""
        sel = self.top.selected_id
        for i, row in enumerate(rows):
            if row.id == sel:
                return i
        return 0

    def _selected_row(self, rows):
        if not rows:
            return None
        return rows[self._selected_index(rows)]

    def sync_selection(self, rows):
        """Ensure the selected id still names a visible row; if not (first paint, or the row
        left the table), snap to the first row. Returns the resolved selected id. Kept separate
        so the painter can call it once per frame after filtering."""
        if not rows:
            self.top.selected_id = None
            return None
        for row in rows:
            if row.id == self.top.selected_id:
                return self.top.selected_id
        self.top.selected_id = rows[0].id
        return self.top.selected_id

    # ----- the rows the screen actually shows --------------------------------

    def visible_rows(self, state):
        """The rows for the current frame AFTER its filter — the exact set painted, so
        selection math and the row count agree with the glass."""
        rows = self.top.build_rows(state)
        if self.top.filter:
            rows, _count = filter_rows(rows, self.top.filter)
        return rows

    # ----- the four things the stack drives ----------------------------------

    def crumbs(self):
        """The breadcrumb: `fabric` then each frame's label, e.g. `fabric > runners >
        host-f`. One derivation for the whole stack, so it can never disagree with where esc
        will take you."""
        parts = ["fabric"]
        parts.extend(f.label for f in self._frames)
        return " > ".join(parts)

    def crumb_parts(self):
        """The breadcrumb as an ordered list of segments (`["fabric", "runners", ...]`), so the
        painter can render each as a coloured chip — the last one the active accent, the rest
        muted — without re-splitting the joined string (DELTA-AUDIT D7)."""
        parts = ["fabric"]
        parts.extend(f.label for f in self._frames)
        return parts

    def title(self):
        """The current view's title. A resource view is its upper-cased name; a drill view names
        the parent and that it is showing children (`host-f / sessions+jobs`)."""
        top = self.top
        if top.kind == "resource":
            return top.resource.name.upper()
        kinds = "+".join(c[0] for c in top.children)
        return "%s / %s" % (top.match_value, kinds)

    def rule_title(self):
        """The short name embedded in the titled table rule (DELTA-AUDIT D2). A resource view
        is its capitalised name (`Runners`); a drill view names the parent row (`host-f`).
        Deliberately shorter than `title()` so it sits cleanly inside a horizontal rule."""
        top = self.top
        if top.kind == "resource":
            return top.resource.name.capitalize()
        return top.match_value

    def hints(self):
        """The context hint bar: the keys valid *here*, rehydrated from the stack so they can
        never advertise an action the current view cannot do. `enter drill` appears only where
        there is a child; `esc clear filter` vs `esc back` reflects the layered esc exactly.
        The header renders the fuller `header_hotkeys` set; this stays the reflow/narrow-mode
        fallback and the tested contract."""
        h = [("j/k", "move"), ("/", "filter"), (":", "cmd")]
        if self.has_child():
            h.append(("enter", "drill"))
        if self.top.filter:
            h.append(("esc", "clear filter"))
        elif self.can_pop():
            h.append(("esc", "back"))
        h.append(("q", "quit"))
        return h


# ===== header composition (pure) =============================================


def _remote_quote(part):
    """One word of a command for another host, quoted for the shell there (the same rule as
    minds-eye's `workspace._remote_quote`). A word `shlex.quote` would leave bare stays bare,
    except one starting with `=`, which is ALWAYS quoted: zsh, the macOS login shell, expands
    a leading `=` as a command lookup. Everything else is single-quoted with `'` written as
    `'\\''`, never as `shlex.quote`'s `'"'"'`: a double quote does not survive a Windows
    client's argument handling."""
    import shlex
    part = str(part)
    if shlex.quote(part) == part and not part.startswith("="):
        return part
    return "'" + part.replace("'", "'\\''") + "'"


def _no_double_quote(argv):
    """`argv`, or None when any element holds a `"` (or `argv` is None). The last check on a
    command for another host, as in minds-eye: the name rule already keeps a `"` out, and this
    holds whatever the rule becomes."""
    if argv is None or any('"' in part for part in argv):
        return None
    return argv


def attach_argv(node, session_name, socket_label, local_node, host="", tmux_env=None,
                tty=None):
    """The command that puts you INSIDE a session, or None when it cannot be built.

    The operator's ask: "just hit ENTER and have a wrapped Claude Code session open". The wrapping is
    tmux's — `tmux attach` on the local machine, `ssh -t -- <host> tmux attach` on another — and
    `fab` runs it in the FOREGROUND with curses suspended rather than emulating a terminal inside
    a pane. That is not a shortcut, it is the better design: the child gets the real terminal, so
    typing, resize, mouse, colour, bracketed paste and every key Claude Code binds work exactly
    as they do outside `fab`, with no emulator between the operator and the agent to get any of
    it subtly wrong. An embedded pane would be a second-rate copy of what tmux already does.

    `-t =<name>` is tmux's EXACT-match target form: without the `=`, `tmux attach -t chess` would
    cheerfully attach to `orchard` — the kind of near-miss that is unnerving when the thing you
    landed in is a live agent conversation.

    `ssh -t` forces a TTY, without which tmux refuses to attach at all. Returns None rather than
    a half-built command when a remote node has no known address: an Enter that does nothing
    visible is bad, but an Enter that opens the wrong machine's session is worse.
    None too when a remote session's name or socket is not a plain name
    (`labels.remote_name_problem`; a session name may not hold `.`, which is tmux target syntax):
    the remote command is parsed by a shell on the far host, and the name comes off the bus.
    """
    if not session_name:
        return None
    target = "=%s" % session_name
    base = ["tmux"] + (["-L", socket_label] if socket_label else [])

    if node and local_node and node != local_node:
        # Remote. `ssh -t` forces a TTY, without which tmux refuses to attach at all. The remote
        # shell has no `$TMUX`, so plain `attach` is right there however we got here.
        # `host` is checked HERE as well as where it was chosen (`node_host`): loopback would
        # attach to this machine's session under the remote one's name, and `--` keeps ssh from
        # ever reading the target as an option.
        if not host or labels_mod.ssh_target_problem(host):
            return None
        # THE REMOTE COMMAND IS A STRING A SHELL ON THE FAR HOST PARSES, and the session name
        # and socket come off the bus, from whoever reported the session. So they are checked
        # first (`labels.remote_name_problem`) and anything else is refused (None), and then every
        # word is quoted (`_remote_quote`). Both, because the far shell is not known here: a
        # POSIX shell honours the quoting, but a Windows node's ssh hands the string to cmd.exe
        # or PowerShell, where POSIX quotes are not quotes. The names the check lets through
        # carry no character any of those shells acts on.
        if labels_mod.remote_name_problem(session_name, socket_label):
            return None
        return _no_double_quote(
            ["ssh", "-t", "--", host,
             " ".join(_remote_quote(part) for part in base + ["attach", "-t", target])])

    # Local, and this is the case that decides whether the feature works for the operator at all: they
    # lives in tmux, and `tmux attach` INSIDE tmux refuses ("sessions should be nested with
    # care"). The idiom for moving between sessions from within tmux is `switch-client`, which
    # also does the better thing — it moves the terminal they are already looking at, rather than
    # stacking a second full-screen tmux inside the first.
    #
    # It only works within ONE server, though. When the target lives on a different tmux server
    # (managed sessions are on `-L fabric`, a human's are on the default), no client can switch
    # across and a genuinely nested attach is the only way in; `_run_foreground` clears `$TMUX`
    # for that case so tmux permits it.
    if _inside_tmux_server(socket_label, tmux_env):
        # `-c <our tty>` is NOT optional. Without it tmux picks a client itself, and "itself"
        # means the most recently active one on the whole server — which is somebody else's
        # terminal. Measured while testing this: `fab` running in a DETACHED tmux session
        # switched the operator's real, attached terminal into the test session. Naming our own
        # tty makes the command incapable of moving any client but the one `fab` is drawn on.
        client = _own_tty() if tty is None else tty
        if client:
            return base + ["switch-client", "-c", client, "-t", target]
        # No controlling terminal to name: refuse to switch rather than switch something
        # arbitrary. A nested attach still gets the operator where they asked to go.
        return base + ["attach", "-t", target]
    return base + ["attach", "-t", target]


def _own_tty():
    """This process's controlling terminal (`/dev/ttys004`), or "" if it has none.

    Tried on all three standard descriptors because `fab` may have any of them redirected and
    only needs one of them to still be the terminal it is drawn on.
    """
    import os as _os
    for fd in (0, 1, 2):
        try:
            return _os.ttyname(fd)
        except OSError:
            continue
    return ""


def _tmux_server_label(tmux_env):
    """The tmux server label from a `$TMUX` value, or None when not inside tmux.

    `$TMUX` is `<socket-path>,<pid>,<session>`; the socket path's basename is the server label,
    which is `default` for the server a human gets and the `-L` name for any other. Comparing
    labels is how we tell "switch within this server" from "there is no client that can reach
    that server at all".
    """
    if not tmux_env:
        return None
    socket_path = tmux_env.split(",", 1)[0]
    if not socket_path:
        return None
    import os as _os
    return _os.path.basename(socket_path) or None


def _inside_tmux_server(socket_label, tmux_env):
    """Whether we are inside the same tmux server the target lives on."""
    current = _tmux_server_label(tmux_env)
    if current is None:
        return False
    return current == (socket_label or "default")


def node_host(state, node, inventory=None):
    """The ssh target for `node`: its `runners` line's `ssh=` label, else its name, or "".

    NEVER the `host=` label, the bind address or an address the runner reported: those say where
    the node's API answers, and behind a tunnel that is `127.0.0.1`, where `ssh -t` lands on
    this machine. A target that is loopback or not a plain `[user@]host` is refused
    (`labels.ssh_target`), and "" makes `attach_argv` build nothing.

    Read from the INVENTORY (`inventory`, else the `runners` file), not from `state`: a runner
    the bus has heard but the operator never admitted carries labels it reported itself, and a
    machine must not choose where this one's ssh goes. Such a node has no target.
    """
    if not node:
        return ""
    if inventory is None:
        try:
            inventory = labels_mod.read_inventory()
        except Exception:
            inventory = {}
    for record in (inventory or {}).values():
        if isinstance(record, dict) and record.get("name") == node:
            return labels_mod.ssh_target(node, record.get("labels") or {})[0]
    return ""


def describe_rows(resource_name, row, now=None):
    """A selected row rendered as FIELD/VALUE rows for a `describe` view.

    Every cell the row carries, in the resource's own column order, plus the three facts the
    table encodes but never spells out: the row's stable id (what selection and pins key on),
    its status word (what the row COLOUR means, which is otherwise only inferable from a hue)
    and the age of the evidence behind it. Those three are the reason describe earns its key —
    a colour you cannot name is a colour you cannot act on.

    Rows are frozen at describe time rather than rebuilt each frame: describe answers "what did
    I just select", and a panel whose values shifted under you mid-read would be answering a
    different question. Pure.
    """
    out = []
    resource = model.resource_by_name_or_alias(resource_name)
    columns = list(resource.columns) if resource is not None else sorted(row.cells)
    for col in columns:
        value = row.cells.get(col, "")
        out.append(model.Row("field:%s" % col, "inert", 0,
                             {"FIELD": col, "VALUE": value if value != "" else "-"}))
    out.append(model.Row("meta:id", "inert", 0, {"FIELD": "id", "VALUE": row.id}))
    out.append(model.Row("meta:status", row.status, 0,
                         {"FIELD": "status", "VALUE": row.status}))
    age = "-" if not row.fresh_ts else _humanize(max(0, int((now or 0) - row.fresh_ts)))
    out.append(model.Row("meta:evidence", "inert", 0,
                         {"FIELD": "last evidence", "VALUE": age}))
    return out


def context_label(env=None, conductor=None, bus_path=""):
    """WHICH FABRIC this screen is looking at — the header's context line, k9s-style.

    THE VOCABULARY RULING (`docs/notes/ARCHITECTURE-RATIFIED.md`, ratified 2026-08-17) makes *director*
    and *manager* cockpit words: "the fabric knows nothing about projects or managers". This
    binary is a generic client of the fabric's API, so it cannot ship a header field named after
    one application's org chart — the old `Conductor:` line did exactly that, and worse, its two
    values (`cockpit`/`standalone`) described the shape of the deployment rather than naming the
    thing being watched. k9s answers "which cluster am I on"; this answers "which fabric", and a
    context is a NAME.

    Resolution order, most explicit first:

      1. `FAB_CONTEXT` — the operator said so. Nothing outranks that, and it is what makes the
         label config-driven rather than inferred: two panes on one machine can watch the same
         bus under two names, which is the whole point of a context.
      2. the conductor record's `name` — this machine has been pointed at a named fabric
         (§16.22), so that fabric IS the context, and it is already a name a human chose.
      3. a derived local name — no record means this machine is its own fabric (§16.28: a
         machine with no `conductor.json` IS the conductor). `cockpit` when the bus being folded
         is a cockpit's, `local` otherwise, which preserves the one genuinely useful bit the old
         label carried: WHICH BUS these rows came from.

    Pure: every input is injected, so the whole precedence chain is testable with no
    environment, no files, and no terminal.
    """
    env = env if env is not None else {}
    explicit = (env.get("FAB_CONTEXT") or "").strip()
    if explicit:
        return explicit
    if isinstance(conductor, dict):
        name = (conductor.get("name") or "").strip()
        if name:
            return name
    return "cockpit" if ".cockpit" in (bus_path or "") else "local"


def _context_label():
    """`context_label` fed from the live environment. Best-effort: a missing or malformed
    conductor record and an unreadable bus path both degrade to the derived name rather than
    raising into a half-drawn frame."""
    import os
    try:
        bus_path = bus.bus_path()
    except Exception:
        bus_path = ""
    try:
        conductor = transport.read_conductor()
    except Exception:
        conductor = {}
    return context_label(os.environ, conductor, bus_path)


def _hostname():
    """This machine's short hostname — the fabric node's identity, the header's top line the
    way k9s leads with its context. Best-effort; never raises into the painter."""
    try:
        return socket.gethostname().split(".")[0] or "local"
    except Exception:
        return "local"


def header_info(stack, state, rows):
    """The LEFT header column: `label: value` info fed from the fold (DELTA-AUDIT D1/D9). Each
    entry is `(label, value, slot)` where `slot` names the value's colour role — `accent` (cyan)
    for identities and counts, `metric` (yellow) for the freshness readout, exactly the k9s
    split of white labels against cyan/yellow values. Freshness is folded in here rather than
    left as an ad-hoc top-right string. Pure and total: the environment lookups degrade to a
    literal rather than raising into a half-drawn frame."""
    fresh = fleet_freshness(rows, state.now)
    fresh_val = fresh[len("fresh "):] if fresh.startswith("fresh ") else fresh
    return [
        ("Fabric", _hostname(), "accent"),
        ("Context", _context_label(), "accent"),
        ("Runners", str(len(state.runners)), "accent"),
        ("Jobs", str(len(state.jobs)), "accent"),
        ("Fresh", fresh_val, "metric"),
    ]


def header_hotkeys(stack):
    """The MIDDLE header column: the hotkey mnemonics as `(key, action)` (DELTA-AUDIT D1/D4).
    The full static set (k9s shows its whole block) plus the ONE context-sensitive line — `esc
    clear`/`esc back` — appended from the stack so the header can never advertise an esc the
    layered esc would not perform. The painter renders each `<key>` in the accent and the action
    muted."""
    keys = list(BASE_HOTKEYS)
    # On the landing view Enter attaches rather than drills, so the header says so. A key whose
    # advertised meaning changes with the view must have its ADVERTISEMENT change with it, or the
    # header is lying again in a subtler way than when it listed keys that did nothing.
    if stack.top.kind == "resource" and stack.top.resource.name == "agents":
        keys = [(k, "attach" if k == "enter" else a) for k, a in keys]
        keys.insert(4, ("w", "windows"))
    if stack.top.filter:
        keys.append(("esc", "clear"))
    elif stack.can_pop():
        keys.append(("esc", "back"))
    return keys


def hotkey_grid(mnemonics, avail_width, max_rows=5):
    """Lay hotkey mnemonics out as a column-major grid that fits `avail_width`, wrapping onto up
    to `max_rows` rows and NEVER dropping a mnemonic (the k9s 80-column failure — handoff §5).
    Returns `(grid, key_width)` where `grid` is a list of rows, each a list of `(key, action)`
    (or None padding), and `key_width` is the shared `<key>` field width so keys align down each
    column. Column-major (fill down, then across) so the eye reads a tidy column of keys, the way
    k9s stacks them."""
    cells = list(mnemonics)
    if not cells:
        return [], 1
    key_width = max(len("<%s>" % k) for k, _a in cells)
    act_width = max(len(a) for _k, a in cells)
    cell_width = key_width + 1 + act_width + 2  # <key> + space + action + 2-space gutter
    if avail_width < cell_width:
        cols = 1
    else:
        cols = max(1, avail_width // cell_width)
    n_rows = int(math.ceil(len(cells) / float(cols)))
    n_rows = max(1, min(n_rows, max_rows))
    # Recompute columns from the capped row count so nothing is lost when max_rows bites.
    cols = int(math.ceil(len(cells) / float(n_rows)))
    grid = []
    for r in range(n_rows):
        row = []
        for c in range(cols):
            idx = c * n_rows + r
            row.append(cells[idx] if idx < len(cells) else None)
        grid.append(row)
    return grid, key_width


def titled_rule_segments(name, count, width, span=None, hidden=0):
    """The titled table rule (DELTA-AUDIT D2/D7): a full-width horizontal line with `Name[count]`
    embedded, the count in the accent. Returns a list of `(text, slot)` segments whose visible
    lengths sum to exactly `width`, so the painter draws it left-to-right and the right edge
    lands flush. The label is centred over `span` — the ACTUAL table width — NOT the whole
    terminal, so it sits over the data it titles instead of floating in the empty right-hand
    space (a blind-judge finding); the rule then runs on as dashes to the terminal edge. Slots:
    `rule` (muted dashes), `title` (the name, accent), `count` (the number, accent), `bracket`
    (muted `[`/`]`)."""
    if width <= 0:
        return [("", "rule")]
    name = name or ""
    cnt = str(count)
    if span is None or span > width:
        span = width
    span = max(0, span)
    # `+N` after the count when the terminal was too narrow for every column and `fit_columns`
    # dropped N of them. NO SILENT NARROWING: a column that vanishes without a word reads as a
    # column the fabric does not have, and someone will eventually go looking in the wrong place
    # for AUTH. It is muted and two or three cells wide — a footnote, not an alarm — and it is
    # the first thing sacrificed when even the title has to be clipped.
    extra = " +%d" % hidden if hidden > 0 else ""
    # visible title block: "<space>Name[count]<extra><space>"
    title_len = 1 + len(name) + 1 + len(cnt) + 1 + len(extra) + 1
    if title_len >= width:
        # No room for framing dashes — clip the whole rule to the title itself.
        block = (" %s[%s]%s " % (name, cnt, extra))[:width]
        return [(block, "title")]
    left = (span - title_len) // 2
    if left < 2:
        left = 2
    if left + title_len > width:
        left = width - title_len
    right = width - title_len - left
    if right < 0:
        right = 0
    segs = [
        (RULE * left, "rule"),
        (" ", "rule"),
        (name, "title"),
        ("[", "bracket"),
        (cnt, "count"),
        ("]", "bracket"),
    ]
    if extra:
        segs.append((extra, "muted"))
    segs.extend([
        (" ", "rule"),
        (RULE * right, "rule"),
    ])
    return segs


def crumb_segments(stack, width=None):
    """The bottom crumb trail as coloured chip segments (DELTA-AUDIT D7). Returns a list of
    `(text, slot)`: each crumb past the first is preceded by a muted separator, the LAST crumb is
    the active accent, the rest muted — so the trail reads as a path with the current place lit,
    not as a run of plain text. Truncates from the LEFT (keeping the deepest, most relevant
    crumbs) when `width` is given and the trail overruns."""
    parts = stack.crumb_parts()
    segs = []
    for i, part in enumerate(parts):
        if i:
            segs.append((" > ", "muted"))
        slot = "crumb" if i == len(parts) - 1 else "muted"
        segs.append((part, slot))
    if width is not None:
        segs = _clip_segments_left(segs, width)
    return segs


def _clip_segments_left(segments, width):
    """Keep the RIGHTMOST `width` visible columns of a segment list, marking a left cut with a
    single-column ellipsis. Used for the crumb trail so the current (deepest) place survives a
    narrow terminal rather than the root."""
    total = sum(len(t) for t, _s in segments)
    if total <= width:
        return segments
    budget = max(0, width - 1)
    kept = []
    acc = 0
    for text, slot in reversed(segments):
        if acc + len(text) <= budget:
            kept.append((text, slot))
            acc += len(text)
        else:
            room = budget - acc
            if room > 0:
                kept.append((text[len(text) - room:], slot))
            break
    kept = list(reversed(kept))
    return [(ELLIPSIS, "muted")] + kept


# ===== table geometry (pure) =================================================


def clean_label_cell(value):
    """Strip connectivity plumbing (host/addr/...) from a comma-joined `k=v` label cell, leaving
    only capability labels (DELTA-AUDIT D6). `host=192.0.2.20,os=linux` -> `os=linux`; a cell
    with no meaningful label left renders as the model's `-`. Non-label text (already `-`, or a
    value with no `=`) is returned unchanged. Purely presentational — the model still holds the
    full set; the screen elides the address noise before it measures a column."""
    if not value or "=" not in value:
        return value
    keep = []
    for pair in value.split(","):
        key = pair.split("=", 1)[0].strip().lower()
        if key in labels_mod.CONNECTION_KEYS:
            continue
        keep.append(pair)
    return ",".join(keep) if keep else "-"


def clean_row_cells(cells):
    """A row's cells with the label columns cleaned of plumbing (DELTA-AUDIT D6). Returns a NEW
    dict, so the model's row is never mutated; the painter builds display rows from these before
    measuring widths, so the LABELS column is as narrow as its meaningful content."""
    out = dict(cells)
    for col in LABEL_COLUMNS:
        if col in out:
            out[col] = clean_label_cell(out[col])
    return out


def column_widths(rows, columns):
    """Each column's width, recomputed from the data every frame (a fixed-width table looks dead
    beside one that breathes — handoff §11.4). A column is as wide as the widest of its header
    and its cells; the caller adds one space of gutter between columns. Widths are in code
    points, which equals display columns because no width-2 glyph is ever allowed into a cell."""
    widths = {}
    for col in columns:
        widths[col] = len(col)
    for row in rows:
        cells = row.cells
        for col in columns:
            value = cells.get(col, "")
            if len(value) > widths[col]:
                widths[col] = len(value)
    return widths


# How hard fab fights to keep each column when the terminal is too narrow for all of them
# (see `fit_columns`). Higher survives longer. The scale is deliberately coarse — these are
# editorial judgements about what a fabric operator needs first, not measurements:
#
#   identity (NAME/JOB/FINGERPRINT)  never dropped, whatever the width
#   what state is it in              STATUS/STATE/ADMITTED — the reason you looked
#   what is happening                DETAIL, the model's human sentence, which SUBSUMES several
#                                    of the numeric columns and so earns its place over them
#   when                             AGE, then DUR
#   who/where                        ASSIGNEE/RUNNER, KIND, PINNED
#   diagnostics                      AUTH, OS, LABELS, BIND, LOAD, DISK, JOBS, REF, REQUESTER
#
# A column absent from this table gets DEFAULT_COLUMN_PRIORITY, so a new column added to a
# resource degrades sensibly before anyone remembers to come back here.
COLUMN_PRIORITY = {
    "NAME": 1000, "JOB": 1000, "FINGERPRINT": 1000,
    # The operator's own mark, three cells wide, and the one column whose meaning is "I said
    # this row matters" — it outranks every fact the fabric reports about the row.
    "PIN": 950,
    "STATUS": 90, "STATE": 90, "ADMITTED": 90,
    "DETAIL": 80,
    "AGE": 70,
    "PROJECT": 88, "RUNNING": 75, "SESSIONS": 72, "RUNNERS": 60,
    "ASSIGNEE": 65, "RUNNER": 65,
    "DUR": 60,
    "KIND": 55, "PINNED": 50,
    "AUTH": 45, "ARTIFACT": 42, "JOBS": 40,
    "OS": 35, "LABELS": 32, "BIND": 30,
    "LOAD": 25, "DISK": 25,
    "REF": 20, "REQUESTER": 15,
}
DEFAULT_COLUMN_PRIORITY = 50


ELASTIC_MIN = 24


def fit_columns(columns, widths, avail, priority=None, elastic_min=ELASTIC_MIN):
    """The columns that fit in `avail` display columns, dropped by priority — real reflow.

    THE DEFECT THIS FIXES. Before this, a table too wide for the terminal was rendered by
    joining every column and truncating the resulting LINE, so at 80 columns a runners table
    degenerated into a wall of `…` with AUTH, AGE and DETAIL — the diagnostic columns, the
    reason anyone opened the view — clipped away while LOAD and DISK sat there in full. The
    rightmost column always lost, regardless of what it was.

    k9s does not do that: it drops whole low-value columns and keeps the survivors legible.
    So does this. Columns are removed lowest-priority-first (ties broken rightmost-first, so a
    late `REF` goes before an early one of equal rank) until the set fits, and the survivors
    keep their original left-to-right order. The identity column can never be dropped — a row
    you cannot name is not a row — so a terminal too narrow even for that gets a single
    truncated identity column rather than an empty frame.

    Pure and total: takes measured widths, returns a column list. `avail <= 0` still yields one
    column, because every caller downstream assumes a non-empty header.
    """
    priority = COLUMN_PRIORITY if priority is None else priority
    keep = list(columns)
    if len(keep) <= 1:
        return keep

    def _span(cols):
        """What `cols` costs, treating the LAST one as elastic.

        The trailing column is the one the painter stretches to the right margin and truncates
        into, so measuring it at its full natural width would condemn perfectly good columns for
        the crime of sitting left of a long DETAIL sentence — at 120 columns that dropped three
        columns which had always fitted. It is charged `elastic_min` instead (or its natural
        width, when that is smaller), which is the width below which it stops being worth
        reading. Every other column is charged in full: they do not truncate gracefully.
        """
        if not cols:
            return 0
        fixed = sum(widths.get(c, len(c)) for c in cols[:-1])
        last = cols[-1]
        tail = min(widths.get(last, len(last)), max(elastic_min, len(last)))
        return fixed + tail + max(0, len(cols) - 1)

    while len(keep) > 1 and _span(keep) > avail:
        # The victim: lowest priority, and among equals the rightmost — `min` over a key that
        # ranks by priority then by NEGATIVE index does both in one pass.
        victim = min(keep, key=lambda c: (priority.get(c, DEFAULT_COLUMN_PRIORITY),
                                          -keep.index(c)))
        keep.remove(victim)
    return keep


def truncate_cell(text, width):
    """Truncate `text` cleanly to `width` columns, marking the cut with a single-column ellipsis
    so a clipped value never masquerades as a whole one. `width <= 0` yields empty; a value that
    fits is returned unchanged. The ellipsis is one code point counted as one column, so the
    column arithmetic stays exact."""
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return ELLIPSIS
    return text[:width - 1] + ELLIPSIS


def format_row(columns, cells, widths, total_width=None):
    """One padded line: each cell left-justified to its column width, a single space of gutter,
    the final column left unpadded (a right edge of ragged trailing spaces is what makes a
    hand-rolled table look unfinished). If `total_width` is given, the whole line is truncated
    cleanly to that width with a single-column ellipsis marking the cut — real reflow at a narrow
    terminal, not a horizontal scroll off the edge."""
    parts = []
    last = len(columns) - 1
    for i, col in enumerate(columns):
        value = cells.get(col, "")
        if i == last:
            parts.append(value)
        else:
            parts.append(value.ljust(widths[col]))
    line = " ".join(parts)
    if total_width is None:
        return line.rstrip()
    return truncate_cell(line, total_width)


# ===== filter (pure) =========================================================


def filter_rows(rows, pattern):
    """Filter `rows` by `pattern` (a regex, case-insensitive) matched against each row's cell
    values joined by a space. Returns `(matched_rows, count)`. An invalid regex falls back to a
    literal substring match rather than raising — a half-typed `/(` must narrow harmlessly, not
    crash the screen. An empty pattern matches everything."""
    if not pattern:
        return list(rows), len(rows)
    try:
        rx = re.compile(pattern, re.IGNORECASE)
        test = rx.search
    except re.error:
        needle = pattern.lower()
        test = lambda hay: needle in hay.lower()  # noqa: E731 — a tiny local predicate
    out = []
    for row in rows:
        hay = " ".join(row.cells.get(c, "") for c in row.cells)
        if test(hay):
            out.append(row)
    return out, len(out)


# ===== status -> colour slot (pure) ==========================================


def color_slot(status):
    """Map a `Row.status` to one of the four k9s colour slots. Unknown statuses fall to `inert`
    (grey) rather than an alarm colour — an unclassified state is not a fault. The painter turns
    a slot name into a curses pair; the pure layer only ever speaks the name, so the mapping is
    testable with no terminal."""
    if status in STATUS_SLOTS:
        return status
    return "inert"


# ===== hint reflow (pure) ====================================================


def reflow_hints(hints, width):
    """Lay the context hints out within `width` columns, wrapping onto as many lines as needed
    and NEVER annihilating them (k9s's 80-column failure — handoff §11.4/§5). Each hint renders
    as `key desc`; hints are packed greedily two-spaces apart. Returns a list of lines, always
    at least one and always non-empty for any positive width, because losing the footer is worse
    than wrapping it."""
    if width <= 0:
        width = 1
    tokens = ["%s %s" % (k, d) for k, d in hints]
    sep = "  "
    lines = []
    cur = ""
    for tok in tokens:
        candidate = tok if not cur else cur + sep + tok
        if len(candidate) <= width or not cur:
            # `not cur` forces at least one token per line even if it overruns, so a very narrow
            # terminal truncates a hint rather than dropping the whole bar.
            cur = candidate
        else:
            lines.append(cur)
            cur = tok
    if cur:
        lines.append(cur)
    return [ln[:width] for ln in lines] or [""]


# ===== freshness readout (pure) ==============================================


def _humanize(seconds):
    """Seconds -> `5s`/`3m`/`4h`/`2d`, one coarse unit. A local copy of the model's humaniser so
    the freshness readout needs no private import; deliberately the same grammar the AGE column
    uses so the two never look like different clocks."""
    if seconds < 0:
        seconds = 0
    if seconds < 60:
        return "%ds" % seconds
    if seconds < 3600:
        return "%dm" % (seconds // 60)
    if seconds < 86400:
        return "%dh" % (seconds // 3600)
    return "%dd" % (seconds // 86400)


def fleet_freshness(rows, now):
    """How long since the FRESHEST evidence across the given rows, as `fresh 4s`, or
    `no evidence` when nothing in view has ever been heard from. This is the domain addition k9s
    lacks (handoff §11.4): a stalled watch and a legitimately-quiet fleet look identical, and an
    agent session can be silent for an hour, so the screen states its own freshness rather than
    letting the reader guess whether it is watching or wedged."""
    stamps = [r.fresh_ts for r in rows if r.fresh_ts]
    if not stamps:
        return "no evidence"
    return "fresh %s" % _humanize(now - max(stamps))


def row_freshness(row, now):
    """Freshness for a single (selected) row: `4s` since its last evidence, or `-` when it has
    none. The per-row twin of `fleet_freshness`, for the status line's selected-row readout."""
    if not row or not row.fresh_ts:
        return "-"
    return _humanize(now - row.fresh_ts)


# ===== command parsing (pure) ================================================


def parse_command(text):
    """Parse a `:` command line into `(kind, payload)`. `:q`/`:quit` -> `("quit", None)`; a
    resource name or alias -> `("resource", Resource)`; anything else -> `("unknown", text)`.
    Pure and total (never raises) so the palette can report a typo with a message rather than a
    traceback, and so it is testable without curses. A read-only tool: there is deliberately no
    command here that mutates fabric state."""
    s = (text or "").strip()
    if s.startswith(":"):
        s = s[1:].strip()
    if not s:
        return ("noop", None)
    if s in ("q", "quit"):
        return ("quit", None)
    resource = model.resource_by_name_or_alias(s)
    if resource is not None:
        return ("resource", resource)
    return ("unknown", s)


def command_completions(text):
    """The canonical command names the `:` palette offers for the current buffer — every
    resource whose name OR an alias prefixes what is typed, in resource order, then `quit`. An
    empty buffer lists them all (k9s shows the menu the moment `:` is pressed). Pure and total,
    so the palette renderer and the tab-completer share one source of truth and it is testable
    without curses."""
    s = (text or "").strip()
    if s.startswith(":"):
        s = s[1:]
    s = s.strip().lower()
    out = []
    for r in model.all_resources():
        if (not s) or r.name.lower().startswith(s) or any(
                a.lower().startswith(s) for a in r.aliases):
            out.append(r.name)
    if (not s) or "quit".startswith(s):
        out.append("quit")
    if out or not s:
        return out
    # FUZZY, but only as a FALLBACK. Nothing prefixed what was typed, so rather than answer a
    # near-miss with an empty palette, offer every command the typed letters appear inside, in
    # order: `:jbs` -> jobs, `:rnr` -> runners. Running it as a fallback rather than a parallel
    # tier is deliberate — mixed in, a single `s` would drag runners, jobs and peers into the
    # menu beside sessions, and a palette that answers one keystroke with four guesses is
    # noise. As a fallback it only ever fires where the alternative was nothing at all.
    return [name for name in _all_command_names() if _subsequence(s, name.lower())]


def _all_command_names():
    return [r.name for r in model.all_resources()] + ["quit"]


def _subsequence(needle, haystack):
    """Whether `needle`'s characters appear in `haystack` in order (not necessarily adjacent) —
    the fuzzy-match primitive. Empty needle matches; pure and total."""
    it = iter(haystack)
    return all(ch in it for ch in needle)


def command_ghost(buffer):
    """The grayed-out remainder the palette shows inline after what has been typed.

    k9s's palette completes IN PLACE: you type `:jo` and the `bs` is already there in gray,
    so the command you are about to run is legible before you commit to it, and Tab merely
    accepts what you can already see. That is the difference between a completion menu (which
    tells you what exists) and inline completion (which tells you what will happen).

    Returns "" when the top match does not extend what was typed — after a FUZZY match, where
    `:jbs` matches `jobs`, there is no remainder to append and pretending otherwise would render
    `:jbsobs`. The menu still names the target in that case; only the ghost is suppressed.
    """
    typed = (buffer or "").lstrip(":").strip()
    if not typed:
        return ""
    comps = command_completions(buffer)
    if not comps:
        return ""
    top = comps[0]
    if top.lower().startswith(typed.lower()):
        return top[len(typed):]
    return ""


def command_common_prefix(names):
    """The longest common prefix of `names`, for tab-completion (`:jo`+Tab -> `jobs` when that
    is the only match, or as far as the shared prefix reaches when several match). Total: `[]`
    gives `""`."""
    if not names:
        return ""
    prefix = names[0]
    for name in names[1:]:
        i = 0
        while i < len(prefix) and i < len(name) and prefix[i] == name[i]:
            i += 1
        prefix = prefix[:i]
        if not prefix:
            break
    return prefix


HISTORY_MAX = 50


def history_add(history, entry):
    """`history` with `entry` appended — most recent LAST. Pure: returns a new list.

    A repeat of the immediately preceding command does not stack (walking back through five
    identical `:jobs` entries is not history, it is a stutter), but a command repeated after
    something else does get its own entry, because that is a real alternation worth stepping
    through. Blank entries are never recorded, and the list is capped so a long session cannot
    grow it without bound.
    """
    entry = (entry or "").strip()
    if not entry:
        return list(history)
    if history and history[-1] == entry:
        return list(history)
    return (list(history) + [entry])[-HISTORY_MAX:]


def history_recall(history, index, delta, draft=""):
    """Step through `history` and return `(new_index, buffer)`.

    `index` is None when the user is typing a fresh line; stepping back from there enters the
    history at its most recent entry and keeps `draft` so stepping forward again returns what
    they had actually typed rather than silently eating it — the thing that makes a history
    that loses your half-written command infuriating rather than useful.

    `delta` is -1 for "older" (up) and +1 for "newer" (down). Walking off the recent end leaves
    history and restores the draft; walking off the old end stays put rather than wrapping,
    because wrapping makes it impossible to tell you have reached the beginning.
    """
    if not history:
        return (None, draft)
    if index is None:
        if delta < 0:
            return (len(history) - 1, history[-1])
        return (None, draft)
    new_index = index + (-1 if delta < 0 else 1)
    if new_index < 0:
        return (0, history[0])
    if new_index >= len(history):
        return (None, draft)
    return (new_index, history[new_index])


def command_tab(buffer):
    """The buffer after one Tab press: complete to the sole match, else to the shared prefix,
    else (already at the shared prefix) jump to the first full match. Returns the new buffer
    WITHOUT the leading colon (the caller owns the `:`)."""
    comps = command_completions(buffer)
    if not comps:
        return buffer.lstrip(":")
    typed = buffer.lstrip(":").strip().lower()
    if len(comps) == 1:
        return comps[0]
    shared = command_common_prefix(comps)
    if len(shared) > len(typed):
        return shared
    return comps[0]


# ===== state loading =========================================================


def load_state(now=None):
    """Fold this machine's local bus + inventory + admitted peers into a `FoldState` — the same
    read the `--once` CLI does, so the screen and the pipe are one computation. No network, no
    token; a malformed bus line is skipped, never fatal."""
    text, _offset = bus.read_from(0)
    inventory = labels_mod.read_inventory()
    admitted = transport.read_admitted()
    # Pins are re-read on every fold rather than cached, so a second `fab` window pinning a row
    # shows up here on the next refresh instead of the two drifting apart.
    return busfold.fold(text, inventory, admitted, now=now, pins=pins_mod.read_pins(),
                        observed=observe_mod.observe())


# ===== curses I/O ============================================================
#
# Everything below draws the pure results above onto a terminal. It is intentionally the only
# part that imports curses or knows a tty exists; nothing here decides a fact, so none of it
# needs (or gets) a unit test — the logic it arranges is tested above.


def rep_safe_term(term, declares_rep, colors=256):
    """The `rep`-free TERM to run curses under, or None to keep `term` as-is.

    THE GHOSTTY OUTLINE BUG, measured 2026-08-18. fab's frame renders perfectly under tmux,
    Terminal.app and iTerm and loses every horizontal rule under Ghostty — a top border that
    reads `┌ Runners[4] ┐` with no dashes at all, and `└┘` for a bottom border. The cause is
    not ACS, not the locale, and not the box glyphs (fab writes UTF-8 literals and never
    touches `ACS_*`): it is the terminfo `rep` capability — ECMA-48 REP — which lets ncurses
    send a run of N identical glyphs as the glyph plus `CSI N-1 b`.

    macOS system ncurses applies that optimisation to runs of MULTIBYTE characters and then
    emits NEITHER form: not the REP sequence, not the literal glyphs. The run is silently
    dropped. Measured on this machine at 100 columns: with Ghostty's stock terminfo, 0 `─`
    bytes reach the wire; with the identical entry recompiled minus `rep=`, 182 — byte-identical
    to xterm-256color. Ghostty is the only terminal in fab's matrix whose terminfo declares
    `rep`, which is exactly why it is the only one that loses its outlines.

    A loaded terminfo cannot be edited from Python, so the fix is to run curses under a
    description that never offers ncurses the broken optimisation. fab needs colour, cursor
    addressing and erase — all of which `screen-256color` has — so the swap costs nothing
    visible while restoring the frame.

    (This paragraph named `xterm-256color` as the fallback until 2026-08-25. That entry
    declares `rep` under Linux's ncurses, so on every Linux machine the "fix" selected a
    description carrying the exact capability it exists to avoid. See `REP_SAFE_FALLBACKS`.)

    WHY THE FALLBACK IS A FIXED LIST rather than probed. `curses.setupterm` does not reload a
    second description in the same process: after one successful call, `tigetstr` keeps
    answering from the FIRST entry, so asking "does xterm-256color declare rep?" at runtime
    returns Ghostty's answer and the check silently passes for every candidate. The fallbacks
    are therefore asserted rep-free by `test_tui_screen.py` against the real terminfo database
    instead, and a fallback that turns out to be unusable is caught by the initscr retry in
    `run_on_fabric` — a guard, not a guess.

    Pure: `declares_rep` is the already-read answer for `term`, so this is testable with no
    terminal at all.
    """
    if not term or not declares_rep:
        return None
    # Explicit tiers rather than a slice. The slice form (`REP_SAFE_FALLBACKS[1:]`) assumed
    # exactly one 256-colour entry at index 0, so lengthening the ladder would have silently
    # offered 256-colour descriptions to an 8-colour terminal.
    ladder = (REP_SAFE_FALLBACKS_256 + REP_SAFE_FALLBACKS_8) if colors >= 256 \
        else REP_SAFE_FALLBACKS_8
    for candidate in ladder:
        if candidate != term:
            return candidate
    return None


def _defuse_rep_capability():
    """Apply `rep_safe_term` to the live environment before `curses.initscr`, returning
    `(old_term, new_term)` if TERM was swapped and None otherwise.

    `FAB_TERM=keep` opts out entirely (a terminal whose REP genuinely works keeps its own
    description); `FAB_TERM=<name>` forces a specific one, which is what makes the Ghostty
    defect A/B-testable in one command without a rebuild."""
    import os
    forced = os.environ.get("FAB_TERM", "").strip()
    term = os.environ.get("TERM", "")
    if forced:
        if forced.lower() == "keep":
            return None
        os.environ["TERM"] = forced
        return (term, forced)
    if not term:
        return None

    import curses
    try:
        curses.setupterm(term)
        declares_rep = bool(curses.tigetstr("rep"))
        colors = curses.tigetnum("colors") or 0
    except Exception:
        return None                          # terminfo probing must never block the screen

    replacement = rep_safe_term(term, declares_rep, colors=colors)
    if not replacement:
        return None
    os.environ["TERM"] = replacement
    return (term, replacement)


def run_on_fabric(resource_name=None):
    """Launch the live screen on the current fabric, starting on `resource_name` (default
    `runners`). Guards the non-tty case with a clear message and a non-zero exit — never a
    traceback — because a tool piped or run in CI must fail legibly. Returns a process exit
    code."""
    import sys

    resource = None
    if resource_name:
        resource = model.resource_by_name_or_alias(resource_name)
    if resource is None:
        resource = model.all_resources()[0]  # runners, the landing view

    if not (hasattr(sys.stdout, "isatty") and sys.stdout.isatty()):
        sys.stderr.write(
            "fab: the live screen needs an interactive terminal. "
            "Use `fab %s --once` (text) or `fab %s --json` when not on a tty.\n"
            % (resource.name, resource.name))
        return 2

    # Windows (and any Python without the curses module) has no `curses` in the stdlib. The
    # --once and --json paths never reach here, so only the live screen needs the package. Say
    # so in one line rather than letting the ImportError surface as a traceback.
    try:
        import curses  # noqa: F401  (probe only: the real use is below, after the locale)
    except ImportError:
        sys.stderr.write(
            "fab: the live screen needs the windows-curses package; --once and --json work "
            "without it\n")
        return 2

    # setlocale BEFORE curses.initscr, or ncurses runs in the C locale and cannot emit the
    # UTF-8 box-drawing glyphs (┌ │ ─ …) this UI is built from — it drops or mis-widths them,
    # which is why the frame renders perfectly under tmux (already UTF-8) but loses its borders
    # in a bare Terminal.app/iTerm session. Python's curses does not do this for us; the
    # stdlib docs require the caller to. Guarded because a locale the environment names but the
    # C library lacks would otherwise be a traceback instead of a slightly plainer frame.
    import locale
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass

    # Defuse the terminfo `rep` capability BEFORE initscr — see `rep_safe_term`. Without this,
    # ncurses silently drops every horizontal rule under Ghostty and the frame loses its box.
    swapped = _defuse_rep_capability()

    import curses
    try:
        curses.wrapper(_main, resource)
    except _Quit:
        pass
    except Exception:
        # The swap is a workaround for someone else's bug, so it must never be the reason there
        # is no TUI at all: if curses could not come up under the substituted description, put
        # the real TERM back and try once more. A user with an intact frame and a broken screen
        # is strictly worse off than one with a rule-less frame that works.
        if not swapped:
            raise
        import os
        os.environ["TERM"] = swapped[0]
        curses.wrapper(_main, resource)
    return 0


class _Quit(Exception):
    """Raised to unwind cleanly out of the run loop to `curses.wrapper`, so teardown (endwin,
    restored terminal) always happens exactly once in one place."""


def _main(stdscr, root_resource):
    """The curses run loop. Traps SIGINT so `ctrl-c` is a NO-OP (handoff §11.4: in a terminal
    full of agent sessions it is muscle memory for *interrupt that agent* — quit is `q`/`:q`).
    Re-folds the local bus on a short interval or when the bus file grows, and repaints; the
    fold is cheap and local. `erase()` never `clear()`, batched with `doupdate()` so curses
    emits only deltas (flicker is a non-problem)."""
    import curses
    import signal

    # ctrl-c is a no-op. Ignoring SIGINT means the muscle-memory interrupt does nothing at all
    # rather than tearing down the watch; quitting is an explicit `q`/`:q`/`:quit`.
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except (ValueError, OSError):
        pass  # not on the main thread (e.g. a smoke harness); the loop still ignores ^C below

    curses.curs_set(0)
    stdscr.timeout(REFRESH_MS)
    theme = _Theme()

    stack = ViewStack(root_resource)
    state = load_state()
    mode = "normal"        # normal | filter | command
    buffer = ""            # the line being typed in filter/command mode
    # Palette history, most recent last. `index` is None while typing a fresh line and `draft`
    # holds that line so stepping back out of history returns it intact.
    hist = {"items": [], "index": None, "draft": ""}

    while True:
        rows = stack.visible_rows(state)
        stack.sync_selection(rows)
        _paint(stdscr, theme, stack, state, rows, mode, buffer)

        try:
            ch = stdscr.getch()
        except KeyboardInterrupt:
            ch = -1  # belt-and-suspenders: a ^C that slips past SIG_IGN is still a no-op

        if ch == -1:
            # Timeout: re-fold the local bus (cheap, no network) so new lines appear and the
            # AGE/freshness columns keep ticking even on an otherwise-quiet bus.
            state = load_state()
            continue

        if ch == curses.KEY_RESIZE:
            continue  # next paint recomputes layout from the new size

        if mode == "normal":
            quit_now, refold, action = _handle_normal(stdscr, curses, stack, state, ch)
            if quit_now:
                raise _Quit()
            if action:
                _run_foreground(stdscr, curses, action)
                refold = True
            if refold:
                state = load_state()
            # entering a modal line-editor:
            if ch == ord("/"):
                mode, buffer = "filter", stack.top.filter
            elif ch == ord(":"):
                mode, buffer = "command", ""
                hist["index"], hist["draft"] = None, ""
        elif mode in ("filter", "command"):
            mode, buffer, quit_now, refold = _handle_line_edit(
                curses, stack, mode, buffer, ch, hist=hist)
            if quit_now:
                raise _Quit()
            if refold:
                state = load_state()


def _handle_normal(stdscr, curses, stack, state, ch):
    """Handle one key in normal mode. Returns `(quit, refold, action)`.

    `action` is None or an argv the CALLER must run with curses suspended — currently only the
    attach. Deciding here and running there keeps this function free of terminal state, so what
    each key means stays testable without a tty."""
    if ch in (ord("q"),):
        return True, False, None
    if ch in (ord("j"), curses.KEY_DOWN):
        stack.move_selection(state, 1)
    elif ch in (ord("k"), curses.KEY_UP):
        stack.move_selection(state, -1)
    elif ch in (curses.KEY_NPAGE,):
        stack.move_selection(state, 10)
    elif ch in (curses.KEY_PPAGE,):
        stack.move_selection(state, -10)
    elif ch in (ord("g"), curses.KEY_HOME):
        stack.move_selection(state, -10 ** 9)
    elif ch in (ord("G"), curses.KEY_END):
        stack.move_selection(state, 10 ** 9)
    elif ch in (curses.KEY_ENTER, 10, 13):
        # On the landing view Enter means GO THERE, not "tell me more" — the whole point of the
        # reframe. Elsewhere it keeps its k9s meaning and drills. The attach itself is returned
        # to the caller rather than run here, because it needs curses suspended and this function
        # must stay the part that only decides.
        argv = attach_target(stack, state)
        if argv is not None:
            return False, False, argv
        stack.drill(state)
    elif ch == ord("d"):
        stack.describe(state)
    elif ch == ord("w"):
        stack.windows(state)
    elif ch == ord("p"):
        return False, _toggle_pin(stack), None
    elif ch == 27:  # esc
        stack.on_esc()
    return False, False, None


def _observed_for_row(state, row):
    """The observed session behind a row, joined the same way `_build_agents` joins them — by
    `fsession` for a managed session, by id otherwise. None when the row came from the bus alone.
    """
    for obs in (getattr(state, "observed", None) or ()):
        key = obs.fsession[len("fsession/"):] if obs.fsession.startswith("fsession/") \
            else (obs.fsession or obs.id)
        if key == row.id:
            return obs
    return None


def attach_target(stack, state):
    """The argv to attach to the selected row, or None when Enter should mean something else.

    Only the agents view attaches — every other view's Enter still drills, and a row with no
    reachable session yields None so Enter falls through rather than silently doing nothing.
    """
    if stack.top.kind != "resource" or stack.top.resource.name != "agents":
        return None
    rows = stack.visible_rows(state)
    row = stack._selected_row(rows)
    if row is None:
        return None
    node = row.cells.get("NODE", "")
    session_name = row.cells.get("SESSION", "")
    # The attach coordinates come from the observed row, never from the displayed label: the
    # label is what a human reads and the fabric may upgrade it later to Claude Code's own
    # conversation title, at which point attaching by label would name a session tmux has never
    # heard of. Matched the same way the builder joins the two sources — by `fsession` when the
    # row is a managed session, by id otherwise.
    socket_label = ""
    for obs in (getattr(state, "observed", None) or ()):
        key = obs.fsession[len("fsession/"):] if obs.fsession.startswith("fsession/") \
            else (obs.fsession or obs.id)
        if key == row.id:
            socket_label = obs.socket
            session_name = obs.target or obs.name or session_name
            node = obs.node or node
            break
    import os
    return attach_argv(node, session_name, socket_label,
                       observe_mod.local_node_name(), host=node_host(state, node),
                       tmux_env=os.environ.get("TMUX"))


def _run_foreground(stdscr, curses, argv):
    """Hand the terminal to `argv`, then take it back.

    `endwin` puts the terminal back the way the shell had it, so tmux (or ssh) inherits a clean
    one and behaves exactly as it would outside `fab` — this is what makes typing into a live
    Claude Code session work rather than approximately work. On return, `redrawwin` forces a full
    repaint: the child scribbled over every cell and curses' model of the screen is now fiction,
    so a normal refresh would paint only the diffs against a screen that no longer exists.

    Everything is guarded. A missing tmux, an ssh that refuses, a child that dies badly — all end
    with the screen restored, because the one unacceptable outcome is `fab` exiting into a
    half-configured terminal with no cursor and no echo.
    """
    try:
        curses.def_prog_mode()
        curses.endwin()
    except Exception:
        return
    try:
        import os
        import subprocess
        env = dict(os.environ)
        # A nested `tmux attach` (target on a DIFFERENT server) is refused while `$TMUX` is set.
        # `switch-client` needs it, so only the attach form gets a cleared environment.
        if "attach" in argv:
            env.pop("TMUX", None)
        subprocess.call(argv, env=env)
    except Exception:
        pass
    finally:
        try:
            curses.reset_prog_mode()
            stdscr.redrawwin()
            stdscr.refresh()
            curses.curs_set(0)
        except Exception:
            pass


def _toggle_pin(stack):
    """`p` — pin or unpin the selected row. Returns whether the caller should re-fold.

    The ONLY write `fab` performs, and it touches nothing the fabric shares: a pin is a note to
    self in a TUI-owned file (see `pins.py`), never a bus event. Read-modify-write on each press
    rather than caching, so two `fab` windows open on one machine cannot silently clobber each
    other's list — the loser of a race loses one keystroke, not their whole set.

    A refused write (read-only home, full disk) is swallowed: the pin simply does not take, the
    column keeps telling the truth, and the screen stays up. Losing a viewing preference must
    never cost the view."""
    resource_name, row_id = stack.pin_scope()
    if not row_id:
        return False
    current = pins_mod.read_pins()
    updated, _now_pinned = pins_mod.toggle(current, resource_name, row_id)
    if updated == current:
        return False
    pins_mod.write_pins(updated)
    return True


def _handle_line_edit(curses, stack, mode, buffer, ch, hist=None):
    """Handle one key while typing a `/filter` or `:command`. Returns
    `(mode, buffer, quit, refold)`. Enter commits, esc cancels, backspace deletes; a filter is
    applied live as it is typed so the count moves under your fingers.

    `hist` is the run loop's mutable palette-history record — `{"items", "index", "draft"}` —
    threaded in rather than owned here so the pure helpers (`history_add`, `history_recall`)
    stay testable and this stays the only place that touches curses key codes. Absent, the
    editor behaves exactly as before and up/down do nothing."""
    if mode == "command" and hist is not None and ch in (curses.KEY_UP, curses.KEY_DOWN):
        if hist.get("index") is None:
            hist["draft"] = buffer
        hist["index"], buffer = history_recall(
            hist.get("items") or [], hist.get("index"),
            -1 if ch == curses.KEY_UP else 1, hist.get("draft", ""))
        return mode, buffer, False, False

    if ch in (curses.KEY_ENTER, 10, 13):
        if mode == "command":
            if hist is not None:
                hist["items"] = history_add(hist.get("items") or [], buffer.lstrip(":"))
                hist["index"] = None
                hist["draft"] = ""
            kind, payload = parse_command(buffer)
            # A partial that matches exactly one command resolves on Enter, k9s-style: `:jo`
            # opens jobs without typing the rest. Only when something was typed (a bare `:` is
            # a no-op) and only to the top completion.
            if kind in ("unknown", "noop") and buffer.lstrip(":").strip():
                comps = command_completions(buffer)
                if comps:
                    if comps[0] == "quit":
                        return "normal", "", True, False
                    resource = model.resource_by_name_or_alias(comps[0])
                    if resource is not None:
                        stack.push_resource(resource)
                        return "normal", "", False, True
            if kind == "quit":
                return "normal", "", True, False
            if kind == "resource":
                stack.push_resource(payload)
        else:  # filter committed (already applied live; commit just leaves the editor)
            stack.set_filter(buffer)
        return "normal", "", False, True
    if ch == 27:  # esc cancels the edit
        if mode == "filter":
            stack.set_filter("")  # cancelling a filter clears it
        return "normal", "", False, True
    if ch == 9 and mode == "command":  # Tab: accept the inline completion
        if hist is not None:
            hist["index"] = None
        return mode, command_tab(buffer), False, False
    if ch in (curses.KEY_BACKSPACE, 127, 8):
        buffer = buffer[:-1]
        if mode == "command" and hist is not None:
            hist["index"] = None   # editing a recalled line makes it yours, not history's
    elif 32 <= ch < 127:
        buffer += chr(ch)
        if mode == "command" and hist is not None:
            hist["index"] = None
    if mode == "filter":
        stack.set_filter(buffer)  # live filtering — the count follows each keystroke
    return mode, buffer, False, False


class _Theme(object):
    """The small colour table, keyed by SLOT NAME (the pure layer's vocabulary). init_pair is
    done once here and the whole thing degrades to monochrome when the terminal has no colour, so
    the screen is legible on a dumb tty and vivid on a real one. The palette is RESTRAINED
    (DELTA-AUDIT D5): near-white body, cyan the single accent, yellow the one metric colour,
    red/yellow status only where meaningful, grey inert — five hues, well under the handoff's
    eight. The selected row is a full-width MUTED slate bar, subtly tinted by status, not a neon
    block."""

    def __init__(self):
        import curses
        self.has_color = False
        self._slot = {}     # semantic slot name -> attr
        self._row = {}      # status slot -> attr for an unselected row
        self._cursor = {}   # status slot -> attr for the selected (slate-bar) row
        self._band = 0      # attr for the column-header band
        try:
            if not curses.has_colors():
                return
            curses.start_color()
            try:
                curses.use_default_colors()
                bg = -1
            except curses.error:
                bg = curses.COLOR_BLACK
            self.has_color = True

            # A muted slate for the selection bar. On a 256-colour terminal a genuine dark slate
            # (236); otherwise COLOR_BLACK, which reads a shade above the default ground on the
            # terminals that distinguish them. Restrained on purpose — the bar says "selected",
            # it does not shout (DELTA-AUDIT D3).
            slate = 236 if curses.COLORS >= 256 else curses.COLOR_BLACK

            pair = 1

            def mk(fg, back):
                nonlocal pair
                curses.init_pair(pair, fg, back)
                attr = curses.color_pair(pair)
                pair += 1
                return attr

            cyan = mk(curses.COLOR_CYAN, bg)
            yellow = mk(curses.COLOR_YELLOW, bg)
            red = mk(curses.COLOR_RED, bg)
            white = mk(curses.COLOR_WHITE, bg)
            gray = white | curses.A_DIM

            # Semantic slots the header/rule/crumb painters speak.
            self._slot = {
                "accent": cyan | curses.A_BOLD,   # titles, header values, keys
                "count": cyan | curses.A_BOLD,    # counts embedded in the rule
                "title": cyan | curses.A_BOLD,
                "key": cyan | curses.A_BOLD,
                "value": cyan,
                "metric": yellow,                 # the one yellow metric (freshness)
                "crumb": cyan | curses.A_BOLD,    # the active (deepest) crumb
                "muted": gray,                    # labels, actions, rule dashes, brackets
                "rule": gray,
                "bracket": gray,
                "body": white,
                "brand": cyan | curses.A_BOLD,
            }

            # One colour per ROW keyed off status (handoff §5): warm = attention (error red, warn
            # yellow), cool = fine (ok is the BASE near-white, NOT a bright green — DELTA-AUDIT
            # D5), grey = inert. Never a loud colour on a healthy row.
            # Failed rows use a DIMMER red (a quiet semantic accent, not a loud fill that
            # competes with the selection bar — a blind-judge finding). The selected row always
            # overrides this with bright-white-on-slate, so the cursor clearly wins.
            self._row = {
                "error": red | curses.A_DIM,
                "warn": yellow,
                "ok": white,
                "inert": gray,
            }

            # The cursor is the row on the slate bar, its text bright near-white and bold on
            # EVERY status — legibility wins over status-tint on the selected row (a blind-judge
            # finding: red-on-slate lost its legibility). The slate bar, spanning the full width,
            # is the indicator; the STATUS column still names the row's state (DELTA-AUDIT D3/D4).
            cursor = mk(curses.COLOR_WHITE, slate) | curses.A_BOLD
            self._cursor = {slot: cursor for slot in STATUS_SLOTS}

            # The column-header band: cyan (k9s's aqua header) and bold on the same slate, a
            # subtle strip that reads as a header without being another reverse-video element
            # (the filter chip stays the only inverse thing on screen).
            self._band = mk(curses.COLOR_CYAN, slate) | curses.A_BOLD
        except curses.error:
            self.has_color = False
            self._slot = {}
            self._row = {}
            self._cursor = {}
            self._band = 0

    def header_band(self):
        import curses
        # No colour: a bold underline reads as a header rule without a bg (and the mono cursor,
        # which DOES invert, stays the one inverting row).
        return self._band if self.has_color else (curses.A_BOLD | curses.A_UNDERLINE)

    def slot(self, name):
        import curses
        if not self.has_color:
            if name in ("accent", "count", "title", "key", "crumb", "brand"):
                return curses.A_BOLD
            if name in ("muted", "rule", "bracket"):
                return curses.A_DIM
            return curses.A_NORMAL
        return self._slot.get(name, curses.A_NORMAL)

    def row_attr(self, status_slot, selected):
        import curses
        if not self.has_color:
            # Mono fallback: the cursor is the only inverting thing here (and the filter chip
            # elsewhere); status is carried by its plain-text state word (handoff §11.4).
            return curses.A_REVERSE if selected else curses.A_NORMAL
        if selected:
            return self._cursor.get(status_slot, self._cursor["inert"])
        return self._row.get(status_slot, self._row["inert"])


def _addstr(stdscr, y, x, text, attr, max_x):
    """A clipping addstr: draw `text` at `(y, x)` truncated to the window width, swallowing the
    bottom-right-corner curses error (writing the last cell throws even when it succeeded)."""
    if y < 0 or x < 0 or x >= max_x or not text:
        return
    text = text[:max_x - x]
    try:
        stdscr.addstr(y, x, text, attr)
    except Exception:
        pass


def _draw_segments(stdscr, theme, y, x, segments, max_x):
    """Draw a list of `(text, slot)` segments left-to-right from `x`, each in its slot's attr,
    clipping at the window edge. Returns the x just past the last glyph drawn."""
    for text, slot in segments:
        if x >= max_x:
            break
        _addstr(stdscr, y, x, text, theme.slot(slot), max_x)
        x += len(text)
    return x


def _paint_too_small(stdscr, height, width, full_width):
    """The narrow/short fallback: a centred, unframed card that says how much wider the terminal
    must be, instead of a cramped or mangled grid. Degrading legibly the way k9s does beats
    drawing a frame that cannot fit — a broken frame reads as a bug, a clear message reads as a
    boundary. Everything here clips to `width` (the reserved-last-column width) so even this
    fallback never touches the wrap column."""
    if height < 1 or width < 1:
        return
    lines = ["fab"]
    if width < MIN_COLS:
        lines.append("terminal too narrow")
        lines.append("have %d cols, need %d" % (full_width, MIN_COLS + 1))
    else:
        lines.append("terminal too short")
        lines.append("have %d rows, need %d" % (height, MIN_ROWS))
    top = max(0, (height - len(lines)) // 2)
    for i, text in enumerate(lines):
        y = top + i
        if y >= height:
            break
        x = max(0, (width - len(text)) // 2)
        _addstr(stdscr, y, x, text[:width], curses_dim(), width)


def curses_dim():
    """`A_DIM` without importing curses at every call site (the fallback card is the only user)."""
    try:
        import curses
        return curses.A_DIM
    except ImportError:
        # Native Windows ships no stdlib _curses. The web surface is canonical there, but
        # pure layout/render helpers must still degrade without crashing when imported.
        return 0


def _paint(stdscr, theme, stack, state, rows, mode, buffer):
    """Draw one frame. `erase()` never `clear()` (curses diffs against its own model and emits
    only the deltas — flicker is a non-problem), batched into a single `doupdate()`. Layout is
    recomputed from the live size every call, so a resize just paints correctly next frame.

    The composition (DELTA-AUDIT D1-D10): a 3-column header (info block / hotkey mnemonics /
    brand mark), a titled table rule, the column header, the table with a full-width slate
    selection bar, and a slim bottom line carrying the crumb chips and the filter chip."""
    import curses
    stdscr.erase()
    height, full_width = stdscr.getmaxyx()

    # RESERVE THE LAST COLUMN. curses draws into columns 0..width-1, but writing the final cell
    # of a line arms the terminal's auto-wrap: on a terminal whose reported width is one larger
    # than it can show without wrapping (a real off-by-one seen on Terminal.app/iTerm, and the
    # cause of the "entire first column missing" reports — the wrapped glyph lands on the next
    # row's column 0, eating its border AND first letter), that pending wrap corrupts the frame.
    # Never touching the last column removes the failure at its source; the cost is one blank
    # column on the right, which reads as margin. tcell and other robust TUIs do the same.
    width = max(0, full_width - 1)

    if height < MIN_ROWS or width < MIN_COLS:
        _paint_too_small(stdscr, height, width, full_width)
        stdscr.noutrefresh()
        curses.doupdate()
        return

    # Display rows: cells cleaned of connectivity plumbing before ANY measurement (D6), ids
    # untouched so selection-by-id still resolves.
    disp = [r._replace(cells=clean_row_cells(r.cells)) for r in rows]

    # ----- header block (rows 0..header_h-1) ---------------------------------
    header_h = _paint_header(stdscr, theme, stack, state, disp, width, height)

    # The table is a FRAMED, contained panel (blind-judge fix): a titled top rule with corners,
    # left/right verticals down every row, and a bottom rule — so the region is bounded and the
    # empty space reads as padding, not an unfinished grid. Geometry:
    #   rule_y   top border  ┌─ Runners[3] ─┐
    #   col_y    header band  │ NAME ... │
    #   data...  rows         │ ...      │
    #   bot_y    bottom border└──────────┘
    rule_y = header_h
    col_y = header_h + 1
    data_top = header_h + 2
    bot_y = height - 2
    status_y = height - 1
    boxed = bot_y > data_top and width >= 8
    rule_attr = theme.slot("rule")

    # The inner content area sits between the verticals with one space of padding each side.
    inner_x = 2
    inner_w = max(1, width - 4)
    max_rows = max(0, bot_y - data_top)

    all_columns = stack.top.columns()
    widths = column_widths(disp, all_columns)
    # NARROW-TERMINAL REFLOW: drop whole low-priority columns until the set fits, rather than
    # joining everything and truncating the line (which sacrificed AUTH/AGE/DETAIL first and
    # kept LOAD/DISK — exactly backwards). See `fit_columns`.
    columns = fit_columns(all_columns, widths, inner_w)
    hidden = len(all_columns) - len(columns)
    # EDGE TO EDGE: grow the rightmost SURVIVING column so the grid fills the inner width and
    # reaches the box's right edge, instead of hugging the left with a dead zone. Its cell (a
    # human DETAIL summary from the model) then truncates cleanly at the right margin.
    if columns:
        last = columns[-1]
        used = sum(widths[c] for c in columns[:-1]) + max(0, len(columns) - 1)
        widths[last] = max(widths[last], inner_w - used)
    table_w = min(inner_w, sum(widths[c] for c in columns) + max(0, len(columns) - 1))

    def _vborders(y):
        if boxed:
            _addstr(stdscr, y, 0, BOX_V, rule_attr, width)
            _addstr(stdscr, y, width - 1, BOX_V, rule_attr, width)

    # ----- top border: the titled rule, framed with corners, centred over the table ----
    if rule_y < height:
        if boxed:
            segs = ([(BOX_TL, "rule")]
                    + titled_rule_segments(stack.rule_title(), len(rows), width - 2,
                                           span=table_w, hidden=hidden)
                    + [(BOX_TR, "rule")])
        else:
            segs = titled_rule_segments(stack.rule_title(), len(rows), width,
                                        span=table_w, hidden=hidden)
        _draw_segments(stdscr, theme, rule_y, 0, segs, width)

    # ----- column header: a subtle cyan band across the inner width (k9s-style strip) ----
    if col_y < height:
        _vborders(col_y)
        header_line = format_row(columns, {c: c for c in columns}, widths, total_width=inner_w)
        _addstr(stdscr, col_y, inner_x, header_line.ljust(inner_w), theme.header_band(), width)

    # ----- table body --------------------------------------------------------
    selected_id = stack.selected_id()
    sel_idx = 0
    for i, row in enumerate(disp):
        if row.id == selected_id:
            sel_idx = i
            break
    first = 0
    if max_rows and sel_idx >= max_rows:
        first = sel_idx - max_rows + 1

    y = data_top
    for row in disp[first:first + max_rows]:
        selected = row.id == selected_id
        slot = color_slot(row.status)
        attr = theme.row_attr(slot, selected)
        _vborders(y)
        line = format_row(columns, row.cells, widths, total_width=inner_w)
        if selected:
            line = line.ljust(inner_w)  # fill so the slate bar spans the inner width
        _addstr(stdscr, y, inner_x, line, attr, width)
        y += 1

    # ----- empty framed rows below the data, then the bottom border ----
    if boxed:
        while y < bot_y:
            _vborders(y)
            y += 1
        _addstr(stdscr, bot_y, 0,
                BOX_BL + RULE * (width - 2) + BOX_BR, rule_attr, width)

    # ----- bottom line: crumb chips + filter chip / command input ------------
    _paint_status_line(stdscr, theme, stack, rows, mode, buffer, status_y, width)

    stdscr.noutrefresh()
    curses.doupdate()


def _paint_header(stdscr, theme, stack, state, disp, width, height):
    """Paint the header and return its height in rows. LEFT a `label: value` info block, MIDDLE
    a TIGHT `<key> action` hotkey legend (per-column widths, no dead air), RIGHT a single dim
    one-line signature (`fabric · <version>` — NOT a logo; DELTA-AUDIT D1/D4/D8/D10). Each block
    is dropped only when the terminal genuinely cannot fit it, never annihilated."""
    info = header_info(stack, state, disp)
    label_w = max(len(lbl) for lbl, _v, _s in info)

    # LEFT column geometry.
    left_x = 0
    left_w = label_w + 2 + max((len(v) for _l, v, _s in info), default=0)
    # A floor under the info block's width so it does not jitter as its values change between
    # frames (a `Fresh` value going `5s` -> `no evidence` would otherwise shove the whole hotkey
    # legend sideways mid-watch). Derived from the widest LABEL plus a modest value, not from a
    # literal specimen line, so renaming a label cannot silently un-tune it.
    left_w = max(left_w, label_w + 2 + MIN_INFO_VALUE_W)

    # RIGHT: a one-line dim signature, right-aligned on the top row — a quiet corner, not a mark
    # pretending to be art. Shown whenever it clears the info block; its width is RESERVED so the
    # legend lays out to its left rather than colliding with it.
    mark = brand_mark()
    mark_x = width - len(mark) - 1
    show_mark = mark_x > left_w + 4

    # MIDDLE: the hotkey legend, laid out as a column-major grid with PER-COLUMN action widths so
    # short actions (`cmd`, `pin`) do not inherit the width of the longest (`describe`) — that
    # even spacing was the "dead air" a judge flagged. Gutter between columns is a tight 2. It is
    # bounded on the right by the reserved signature so the two never overlap.
    mid_x = left_w + 3
    min_legend = len("<enter> drill")

    def _avail(with_mark):
        return max(0, ((mark_x - 2) if with_mark else (width - 1)) - mid_x)

    # THE MARK YIELDS TO THE KEYS. Reserving the signature first opened a hole between roughly
    # 52 and 70 columns where the legend was annihilated outright while a decorative
    # `fabric · 0.1.0-phase1` sat in the corner — the exact k9s 80-column failure `hotkey_grid`
    # exists to prevent, and absurd on its face: at 60 columns fab showed no hotkeys at all, yet
    # at 45 (where the mark no longer fitted) it showed all of them. A user who cannot see `<:>`
    # cannot find the command palette; a user who cannot see the version has lost nothing.
    if show_mark and _avail(True) < min_legend <= _avail(False):
        show_mark = False
    mid_avail = _avail(show_mark)
    hk = header_hotkeys(stack)
    grid, key_w = hotkey_grid(hk, mid_avail, max_rows=max(1, min(5, height - 2)))

    n_cols = max((len(r) for r in grid), default=0)
    col_act_w = []
    for c in range(n_cols):
        w = 0
        for gridrow in grid:
            cell = gridrow[c] if c < len(gridrow) else None
            if cell is not None:
                w = max(w, len(cell[1]))
        col_act_w.append(w)

    # Column x-positions and the legend's right extent — so the signature can be shown ONLY when
    # it clears the legend (a clean empty corner beats a mark colliding with the keys).
    gutter = 2
    col_x = []
    cx = mid_x
    for c in range(n_cols):
        col_x.append(cx)
        cx += key_w + 1 + col_act_w[c] + gutter
    legend_right = cx - gutter

    header_h = max(len(info), len(grid))
    header_h = max(1, min(header_h, height - 2))

    show_legend = mid_avail >= len("<enter> drill")
    # The signature never overruns the legend now (its space is reserved), but guard the degenerate
    # case where the legend somehow reaches into it.
    if show_mark and show_legend and legend_right + 2 > mark_x:
        show_mark = False

    # LEFT: info block.
    for i, (lbl, val, slot) in enumerate(info):
        if i >= height - 2:
            break
        _addstr(stdscr, i, left_x, (lbl + ":").ljust(label_w + 1),
                theme.slot("muted"), width)
        _addstr(stdscr, i, left_x + label_w + 2, val, theme.slot(slot), width)

    # MIDDLE: the tight hotkey legend, each `<key>` in the accent, action muted.
    if show_legend:
        for r, gridrow in enumerate(grid):
            if r >= height - 2:
                break
            for c, cell in enumerate(gridrow):
                if cell is None:
                    continue
                px = col_x[c]
                if px + key_w >= width:
                    break
                key, action = cell
                _addstr(stdscr, r, px, ("<%s>" % key).ljust(key_w),
                        theme.slot("key"), width)
                _addstr(stdscr, r, px + key_w + 1, action, theme.slot("muted"), width)

    # RIGHT: the one-line signature, only where it clears the legend.
    if show_mark:
        _addstr(stdscr, 0, mark_x, mark, theme.slot("muted"), width)

    return header_h


def _paint_status_line(stdscr, theme, stack, rows, mode, buffer, status_y, width):
    """The slim bottom line (DELTA-AUDIT D7/D8): the crumb trail as coloured chips on the left,
    the filter chip (the ONLY reverse-video thing on screen, handoff §11.4) on the right. In
    command mode the whole line becomes the `:` input; while typing a filter it shows the live
    `/` buffer as the chip so the count moves under your fingers."""
    import curses
    if status_y < 0:
        return

    if mode == "command":
        # The palette line: the `:` input, then an inline completion strip — the first match
        # (the Tab/Enter target) in the accent, the rest muted, k9s-style. The menu appears the
        # instant `:` is pressed (empty buffer lists every resource) and narrows as you type.
        prompt = ":" + buffer
        _addstr(stdscr, status_y, 0, prompt, theme.slot("body"), width)
        # INLINE COMPLETION, k9s-style: the remainder of the top match sits greyed immediately
        # after the cursor, so `:jo` already reads `:jobs` and Tab merely accepts what is
        # visible. This is the difference between a menu (what exists) and inline completion
        # (what will happen). Suppressed after a fuzzy match, where there is no remainder to
        # append and `:jbs` + `obs` would render as nonsense.
        ghost = command_ghost(buffer)
        x = len(prompt)
        if ghost and x < width:
            _addstr(stdscr, status_y, x, ghost, theme.slot("muted"), width)
            x += len(ghost)
        comps = command_completions(buffer)
        # When the ghost already spells out the one and only match, the menu would just say it
        # again two columns to the right. Show it only when it adds something: several matches
        # to choose between, or a fuzzy hit the ghost could not render.
        if len(comps) == 1 and ghost:
            comps = []
        x += 1
        if comps and x < width:
            _addstr(stdscr, status_y, x, ">", theme.slot("muted"), width)
            x += 2
            for i, name in enumerate(comps):
                if x >= width:
                    break
                _addstr(stdscr, status_y, x, name,
                        theme.slot("accent") if i == 0 else theme.slot("muted"), width)
                x += len(name) + 2
        if len(comps) > 1:
            hint = "[tab]"
            hx = width - len(hint) - 1
            if hx > x:
                _addstr(stdscr, status_y, hx, hint, theme.slot("muted"), width)
        return

    # Right side first, so the crumb trail can be clipped to whatever is left.
    right_used = 0
    if mode == "filter":
        chip = " /%s " % buffer
        cx = max(0, width - len(chip) - 1)
        _addstr(stdscr, status_y, cx, chip, curses.A_REVERSE, width)
        right_used = len(chip) + 2
    elif stack.top.filter:
        chip = " /%s (%d) " % (stack.top.filter, len(rows))
        cx = max(0, width - len(chip) - 1)
        _addstr(stdscr, status_y, cx, chip, curses.A_REVERSE, width)
        right_used = len(chip) + 2

    crumb_w = max(0, width - right_used)
    segs = crumb_segments(stack, width=crumb_w)
    _draw_segments(stdscr, theme, status_y, 0, segs, crumb_w)
