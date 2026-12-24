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

FAB RUNS INSIDE TMUX AND DRIVES IT. The operator's inversion, superseding an earlier design in which
`fab` composed panes that each nested a `tmux attach`: "I think we actually reinvert it so that
fab is running within tmux." tmux is the outer multiplexer; `fab` occupies one pane as the
NAVIGATOR; Enter and hop issue tmux commands. Nothing is wrapped, embedded or emulated.

WHY THAT IS THE DESIGN AND NOT A REARRANGEMENT. The wrapping version worked — it passed a
sixteen-point parity check against a live Claude Code session — but it passed by MANAGING three
fragilities that the operator had already written down when they probed the same shape in cc-cockpit
(2026-08-06, "this doesn't seem elegant and has a bit of a smell to it"):

    (1) the outer client eats the prefix
    (2) two clients on one session clamp sizing
    (3) telling panes apart by `pane_current_command`, "which is how it broke twice"

Driving tmux removes all three at the root rather than working around them. There is one tmux
layer, so there is one prefix and nothing to collide with. A local session is MOVED into the
workspace with `join-pane`, so there is never a second client to clamp against. Provenance lives
in tmux pane options (`@perch-home-*`) that travel with the pane, so nothing ever inspects a
command line to work out what a pane is.

WHERE THE OLD MECHANISM STILL APPLIES. A REMOTE session cannot be moved — `ssh -t <host> tmux
attach` in the pane remains the answer, and is still tmux-native at both ends. The nesting there
is between two DIFFERENT tmux servers, which share neither a prefix nor a client, so (1) and (2)
do not arise; only that path needs the private key table and the derived prefix. The same is true
of any context with no local tmux to drive.

THE COST, stated plainly: a joined pane is MOVED, so its home window disappears while it is
borrowed and is rebuilt from the recorded provenance on release (verified: name and index restore
exactly). A session whose only window holds only that pane cannot survive the move at all, so
`join_would_destroy` refuses it and the caller falls back to `switch-client`.

EVERYTHING HERE IS PURE except `read_layout`/`write_layout`. Slot definitions in, tmux argv out.
The caller runs them. That is what makes a layout testable without a terminal, a tmux, or a
fabric.
"""
from __future__ import annotations

import base64
import json
import copy
import os
import re
import shlex

from .skein import ensure_dir
from .skein import state_home

#: Layout file under `state_home()`. Part of fab's config, so a workspace survives a restart:
#: The operator arranges their panels once and `eye` puts them back.
#:
#: MID-MIGRATION, on the same read-new-then-legacy rule as the `@perch` pane options and the
#: installed `lib/` path. Every machine that has ever run this has a `perch-layout.json`, so
#: `read_layout` falls back to it; see `LegacyLayoutFilenameTest` for why the write side does
#: NOT dual-write the way the pane options do.
LAYOUT_FILENAME = "mindseye-layout.json"
LEGACY_LAYOUT_FILENAME = "perch-layout.json"

#: The tmux session eye composes. Named, not generated, so a second `eye` re-attaches to
#: the workspace already running rather than building a rival one beside it.
DEFAULT_SESSION = "eye"

#: Fallback prefix when the operator's own is unknown. NOT simply "the workspace prefix" — see
#: `choose_prefix`, which picks one that differs from the prefix the sessions INSIDE the panels
#: use. Hardcoding this was a real defect: it assumed the inner sessions used tmux's default
#: `C-b`, and the operator's server-global prefix is `C-a`, so the workspace would have swallowed the
#: very key they press to talk to the agent in the panel.
DEFAULT_PREFIX = "C-a"

#: The alternative, used when the operator's prefix is already the default above.
ALTERNATE_PREFIX = "C-b"


#: What a nested REMOTE tmux is assumed to use when its prefix cannot be asked: tmux's own
#: default. fabric runs it unchanged, and an unconfigured server anywhere does too.
TMUX_DEFAULT_PREFIX = "C-b"


def choose_prefix(inner_prefix, preferred=""):
    """A workspace prefix that does NOT collide with the sessions inside it.

    THE COLLISION, measured on the operator's machine. A workspace pane runs a nested `tmux attach`, so
    two tmux layers are stacked and each grabs its prefix key first. If they share one, the outer
    workspace consumes every prefix press and the inner session — the agent they are actually
    talking to — can never be reached with its own keys. tmux's default is `C-b` and this module
    originally hardcoded `C-a` on that assumption; their server-global prefix turned out to BE
    `C-a`, so the default collided on the one machine it was written for.

    `inner_prefix` is one prefix or a collection of them: every tmux nested in the panes, from
    `inner_prefixes`. A single LOCAL prefix was the second defect: in the Mac workspace `perch`
    every slot is a remote attach to fabric, whose prefix is `C-b`, while the Mac's own is `C-a`.
    Avoiding only the local one picked `C-b`, the remote sessions' own key, and the operator's `C-a j`
    fell through to the pane (2026-10-27).

    So the prefix is derived, not assumed: an explicit `preferred` wins if it does not collide,
    otherwise the first default that is free. When every default is taken (a local `C-a` slot and
    a remote `C-b` slot in one workspace) there is no free choice, and `C-b` is returned as
    before; the caller says so. Pure, so the whole rule is testable with no tmux.
    """
    if isinstance(inner_prefix, str):
        inner_prefix = [inner_prefix]
    inner = {p.strip() for p in (inner_prefix or ()) if p and p.strip()}
    preferred = (preferred or "").strip()
    if preferred and preferred not in inner:
        return preferred
    for candidate in (DEFAULT_PREFIX, ALTERNATE_PREFIX):
        if candidate not in inner:
            return candidate
    return ALTERNATE_PREFIX


def inner_prefixes(layout, local_node="", local_prefix="", remote_prefix=None):
    """The prefixes of the tmux servers a workspace's panes will put a client of INSIDE it.

      local session   `local_prefix`: a joined pane, or a nested attach to this same server.
      remote session  `remote_prefix(node, socket)`, the far server's own prefix, which is NOT
                      ours: `ssh -t <host> tmux attach` reaches a different server. Unknown ("" or
                      no function) is taken as tmux's default, `TMUX_DEFAULT_PREFIX`.
      command slot    nothing: an argv, local or over ssh, is not a tmux client.

    Returns a set, empty strings dropped. Pure apart from the callable it is handed."""
    out = set()
    for slot in layout.get("slots") or ():
        if slot.get("kind") == SLOT_COMMAND or not slot.get("target"):
            continue
        node = slot.get("node") or ""
        if node and local_node and node != local_node:
            found = remote_prefix(node, slot.get("socket") or "") if remote_prefix else ""
            out.add((found or "").strip() or TMUX_DEFAULT_PREFIX)
        elif (local_prefix or "").strip():
            out.add(local_prefix.strip())
    return out

#: The hop keys, bound without a prefix inside the workspace. See `build_commands`.
HOP_NEXT_KEY = "M-]"
HOP_PREV_KEY = "M-["

#: The SAME THREE VERBS AS THE PREFIX PATH, as direct chords, for a substrate that cannot give
#: eye the prefix at all. psmux is one: see `PREFIX_PATH_SHELLS` for the measurements.
#:
#: Alt-based and deliberately beside `HOP_NEXT_KEY`/`HOP_PREV_KEY`, because those two already
#: prove the shape works there — one key, one table, one command, no prefix. They are NOT a
#: second way to do the same thing on tmux: on a substrate with a working prefix path these are
#: not bound, so there is exactly one set of chords in any given workspace and `docs/KEYS.md`
#: can say which by naming the substrate.
DIRECT_PICK_KEY = "M-j"
DIRECT_PINNED_KEY = "M-c"

#: Shells whose tmux implements the mechanisms eye's prefix path is built out of. The list is
#: short because the path needs FOUR things at once and psmux 3.3.8 provides none of them —
#: while accepting every one of the commands with rc=0, which is why this constant exists
#: instead of a runtime probe that would read success and believe it.
#:
#: MEASURED ON psmux 3.3.8 (66cf613), the Windows machine, 2026-09-25, each one read back out of psmux's
#: OWN `list-keys`/`show-options` rather than inferred:
#:
#:   `set-option prefix None`          accepted, IGNORED — `show-options` still reports `C-b`,
#:                                    so the prefix keeps preempting and never reaches our table
#:   `bind-key -T <table> Any …`       accepted, DROPPED — absent from `list-keys` afterwards
#:   `bind-key <k> cmd ';' cmd2`       accepted, TRUNCATED to the first command
#:   `bind-key -n <key> …`             accepted, DROPPED — psmux's `root` table stays empty
#:
#: The first three are each independently fatal to the path, and the middle one is the dangerous
#: one: `Any` is the catch-all that hands every key eye does not claim back to the operator's own
#: `prefix` table. Without it, a client that entered `eye-prefix` would sit in a table holding
#: three keys and no way out — every other binding the operator has, dead, until they pressed one
#: of our three. Emitting a prefix path that cannot work is worse than not emitting one, so on
#: these shells eye binds `DIRECT_*_KEY` instead and leaves the prefix entirely alone.
PREFIX_PATH_SHELLS = ("posix",)

#: Shells whose tmux dispatches through a session's private `key-table` AT ALL — which is the
#: mechanism every key eye binds depends on, and the reason this constant is separate from
#: `PREFIX_PATH_SHELLS` rather than folded into it.
#:
#: MEASURED ON psmux 3.3.8, 2026-09-25, with a real keystroke: a psmux client attached inside
#: another psmux pane (so its stdin is a genuine pty), a session with `key-table eye`, and a
#: PLAIN `q` — no modifier to lose — bound in table `eye`. The binding did not fire. The `q`
#: went through to the pane as text. psmux accepts `set-option key-table`, stores it, and reads
#: it back correctly from `show-options`; it never consults it when looking a key up.
#:
#: So on psmux there is NO table eye is allowed to write that psmux will dispatch. Its `prefix`
#: table does dispatch (measured the same way: a plain-letter prefix, then a bound key, fired
#: `run-shell`) — and that table is server-global, which CONTRACT §3.1 forbids eye from touching.
#: `root` cannot be written at all there (`bind-key -n` is dropped).
#:
#: eye therefore binds NOTHING on such a shell, rather than binding five keys that cannot fire
#: and documenting them as though they can. The operator's own `~/.tmux.conf` is where a Windows
#: workspace gets its chords — psmux reads that file, and a binding the operator wrote into their
#: own prefix table is their act, not eye reaching into a global table. `docs/KEYS.md` carries the
#: config to paste.
#:
#: This corrects a claim the 2026-09-14 katra entry made in the other direction: the WezTerm-era
#: `M-]`/`M-[` hop keys were never verified to FIRE on Windows either, only to be registered.
KEY_TABLE_SHELLS = ("posix",)

#: The workspace's private key table. Session-local, so the hop keys exist inside the
#: workspace and nowhere else on the tmux server. See `build_commands`.
KEY_TABLE = "eye"

#: eye's SECOND private table: the one the operator's prefix leads to inside the workspace.
#: Everything about why it exists is in `build_commands`' prefix block; the short version is that
#: `C-a j` had to mean something different inside eye without a single byte changing in the
#: server-global `prefix` table, and tmux only offers one way to do that.
PREFIX_TABLE = "eye-prefix"

#: Every key table eye is allowed to write into. The rule (CONTRACT §3.1) is not "one table",
#: it is "never a SERVER-GLOBAL one" — `root`, `prefix` and `copy-mode` belong to the operator and
#: to every other session on the machine. Named as a set so the tests can assert the rule rather
#: than a count, and so a third private table would not need the rule restating.
PRIVATE_TABLES = (KEY_TABLE, PREFIX_TABLE)

#: The key that opens the hop picker, pressed after the prefix: `C-a j`.
#:
#: `j` because it is already the key the operator's fingers use for "show me the sessions" — their
#: ~/.tmux.conf binds it globally to a `ccs` popup. That popup is a pre-eye leftover: it lists
#: only local tmux sessions and ends in `switch-client`, so choosing one yanks their whole client
#: out of the workspace instead of repointing a panel. Inside eye the same key now repoints the
#: hop panel; outside eye it still opens `ccs`, untouched.
PICK_KEY = "j"

#: How much of the terminal the picker popup takes. A share rather than a size: the list is one
#: line per session and the terminal is whatever it is.
PICK_POPUP_WIDTH = "80%"
PICK_POPUP_HEIGHT = "60%"

#: How tall the picker's pane is where it cannot be a popup. Lines, not a share: the list is one
#: row per session plus a title and a prompt, and a percentage of an unknown terminal is either
#: wasteful or truncating.
PICK_PANE_LINES = "16"


PICK_PANE_PRINT_FORMAT = "#{pane_id} #{session_name} #{window_index}.#{pane_index}"


def pick_pane_split(session, lines=PICK_PANE_LINES, printed=False):
    """The BARE split that opens the picker's temporary pane. Pure.

    WHY THIS EXISTS AT ALL. `display-popup -E` is the right presentation and it is what tmux
    gets. psmux accepts it, draws the frame with the right title, and then prints *"Failed to
    start popup shell"* inside it — measured on 3.3.8 with three different command forms,
    including a bare `cmd /c echo`, with a client attached. `display-menu` renders nothing at
    all. Neither reports an error: both return rc 0, which on this substrate means only that
    the command parsed.

    A pane is the one surface psmux definitely has, and unlike an overlay it is VERIFIABLE —
    `capture-pane` can read it back, which is how this was confirmed to render rather than
    taken on trust.

    TWO COMMANDS, AND WHY THEY CANNOT BE ONE:

      * `split-window` with a command argument is silently ignored here — the split happens and
        the command does not, which is how a workspace built this way ends up with three shells.
        So the split is made BARE and the pane is then respawned. That is not a workaround
        invented for the picker: it is what `cli` already does when it builds the workspace,
        for the same reason.
      * the two cannot be chained into one binding with `\\;` either, because psmux keeps only
        the first command of a chained binding. So the caller runs both, and the KEY binding is
        a single `run-shell` into `eye` — one command, which is the shape that works.

    The caller then fills the pane with `respawn_command`, so the picker is spawned by exactly
    the same argv-form `eye hop` already repoints panes with: `-- powershell.exe -NoLogo
    -NoProfile -EncodedCommand …`. A bare quoted string in that position is ignored, which is
    the reason this routes through the proven builder rather than composing its own.
    """
    cmd = ["tmux", "split-window", "-v", "-l", str(lines)]
    if printed:
        # Make the split REPORT the pane it created, so the caller never re-lists panes to
        # learn what it just made. psmux builds the pane on its command queue and a
        # `run-shell` caller's immediately-following `list-panes` races that queue and misses
        # it — read as "the picker pane was not created" though the pane was there (eye,
        # 2026-10-20: the split printed `%26 eye`, the pane was present).
        cmd += ["-P", "-F", PICK_PANE_PRINT_FORMAT]
    cmd += ["-t", session]
    return cmd


def pick_pane_respawn(pane_target, argv, shell="posix"):
    """Fill the picker's pane — and let it CLOSE when the picker exits.

    THE ONE PLACE `shell_for`'s PERSISTENCE IS WRONG. Every slot pane is wrapped in a loop that
    prints `[… exited] Enter to re-enter` and waits, because a slot whose command exits takes
    the layout's geometry with it (CONTRACT §4.3). A modal is the opposite: choosing a session
    and then having to dismiss a dead pane is not a modal, it is a mess, and the first live run
    left exactly that — a shell prompt sitting in a fourth pane after the pick succeeded.

    So this one pane is spawned bare. When `eye pick` returns, the pane goes, the zoom goes with
    it, and the arrangement is back without the operator doing anything. That is the behaviour
    `display-popup -E` gives on tmux for free, reconstructed from the pieces psmux has.

    THE PANE UNZOOMS ITSELF ON THE WAY OUT, and that is not tidiness. psmux does NOT clear
    `window_zoomed_flag` when the zoomed pane dies: measured 2026-09-26, the picker closed
    cleanly and left the flag at 1, which stranded the Hop panel at 120x59 on top of the other
    two. The layout looked destroyed and the only way back was a manual `prefix z`.

    So the unzoom runs INSIDE the pane, after the picker returns and before the pane exits —
    the last moment anything can still address it. It is conditional on the flag rather than a
    bare toggle, because `resize-pane -Z` toggles: firing it when the zoom had already gone
    would zoom the arrangement instead of restoring it, turning a cosmetic bug into the same
    bug pointed the other way.
    """
    if not pane_target:
        return None
    body = shell_command(argv, shell)
    if shell == "powershell":
        body = ("%s; if ((& tmux display-message -p '#{window_zoomed_flag}') -eq '1') "
                "{ & tmux resize-pane -Z -t %s }" % (body, _psq(pane_target)))
    # `pane_arguments` applies `powershell_invocation` itself. Encoding here as well produced a
    # payload whose decoded body was another `powershell.exe -EncodedCommand …`, which psmux
    # refused — and the only symptom was eye's own "could not start the picker in its pane".
    return ["tmux", "respawn-pane", "-k", "-t", pane_target] + pane_arguments(body, shell)


def zoom_pane_command(pane_target):
    """Zoom one pane to fill the window — the closest thing to a modal psmux has.

    `display-popup` draws a centred frame and psmux cannot start a shell in one; `display-menu`
    renders nothing. `resize-pane -Z` is implemented, and confirmed by reading
    `#{window_zoomed_flag}` back as 1 rather than by trusting its exit status, which on this
    substrate means nothing. Zoomed, the picker covers the arrangement the way an overlay would,
    and unzooms by ceasing to exist.
    """
    return ["tmux", "resize-pane", "-Z", "-t", pane_target]

#: The mouse bindings the workspace needs, and it needs them BECAUSE of the key table above.
#:
#: WHY CLICKS WERE DEAD, which is the whole scar. tmux's mouse support is not a mode — it is
#: `mouse on` plus a handful of ordinary key bindings in the ROOT table, and mouse buttons arrive
#: as keys named `MouseDown1Pane`, `WheelUpPane` and so on. Pointing a session's `key-table` at a
#: private table replaces the root lookup wholesale: the hop keys work, and every default mouse
#: binding stops existing. The operator turned `mouse on` by hand and nothing happened, which looked
#: like a broken tmux and was a table that had never been told what a click means. Key tables do
#: NOT inherit; anything the workspace wants, the workspace binds.
#:
#: `-t =` on each one is tmux's exact-match target — the pane the mouse event happened in, rather
#: than whichever pane happened to be active when it arrived.
#:
#: The minimal set that makes click-focus, wheel-scroll and border-drag work, and no more.
#: `WheelDownPane` is in it because "wheel-scroll works" is not half true: an alt-screen agent
#: pane asks for the mouse itself, and without the binding the wheel only turns one way in the
#: panel the operator spends their day in.
#:
#: NOTHING IS BOUND IN `copy-mode`. That table is SERVER-GLOBAL, exactly like `root` and `prefix`,
#: so binding into it would change a key's meaning in every one of the operator's sessions — the mistake
#: `bind-key -n` makes, one table over. It is also unnecessary: a pane in copy mode is dispatched
#: through its MODE table by tmux itself, which already carries the mouse defaults, and the
#: session key-table does not intercept it.
#:
#: `"\\;"` AND NOT `";"`, which is worth the two lines because it silently half-works. Measured
#: on tmux 3.6a: a bare `;` argument is a command separator at tmux's OWN argv level, so
#: `bind-key … MouseDown1Pane select-pane -t = ; send-keys -M` binds `select-pane` alone and then
#: executes `send-keys -M` on the spot — which fails with `no mouse target` and leaves a binding
#: in the table that looks right in `list-keys` until you notice the second half is missing. The
#: escaped form is one literal argument, and the whole command list lands in the binding. This is
#: what `\;` in a tmux.conf has always meant; it is only surprising from a caller that builds
#: argv instead of writing a config line.
SEP = "\\;"

#: Whether a drag or multi-click belongs to a pane that is ALREADY in copy mode (extend or move the
#: selection there) rather than starting a new selection.
#:
#: tmux's root default also hands the drag to any application that asked for the mouse
#: (`#{mouse_any_flag}`). Eye deliberately does not: every agent pane asks (Claude Code runs on the
#: alternate screen with mouse tracking on, measured 2026-12-03 on every agent pane of a live fleet), so
#: the default would have left a drag over an agent pane, which is most of what the workspace shows,
#: as uncopyable as before. In eye a drag is always tmux's selection; clicks and the wheel still
#: reach the application.
IN_MODE = "#{pane_in_mode}"

MOUSE_BINDINGS = (
    # Click a pane to focus it, and pass the click through to whatever is running there — a
    # Claude pane wants the click itself for its own selection.
    ("MouseDown1Pane", ["select-pane", "-t", "=", SEP, "send-keys", "-M"]),
    ("WheelDownPane", ["select-pane", "-t", "=", SEP, "send-keys", "-M"]),
    # Scroll up: hand the wheel to the application when it has asked for the mouse, otherwise
    # enter copy mode so the wheel scrolls tmux's own history. `-e` leaves copy mode again when
    # the scroll reaches the bottom, so it never strands anyone in a mode they did not choose.
    ("WheelUpPane", ["if-shell", "-F", "-t", "=", "#{mouse_any_flag}",
                     "send-keys -M", "copy-mode -e -t ="]),
    # Drag a border to resize. This is the one the operator will use on the board: it is how the top
    # half of the Conductor column gets to be whatever share of it they want.
    ("MouseDrag1Border", ["resize-pane", "-M"]),
    ("MouseDown1Status", ["select-window", "-t", "="]),
    # SELECT AND COPY, which this table silently took away. `mouse on` means tmux, not the
    # terminal, owns every drag, so with no `MouseDrag1Pane` here a drag did NOTHING: the terminal
    # was not allowed to select and tmux was never told to. Copy worked in every other session
    # only because those run with mouse off and the terminal selects natively. These follow
    # tmux's own root defaults (3.4 `list-keys -T root`), minus `-H`, which older tmux lacks, and
    # minus the hand-off to an app that asked for the mouse (`IN_MODE` says why): the drag starts
    # copy mode, and copy mode's own `MouseDragEnd1Pane` copies (to the terminal's clipboard via
    # OSC 52 under the default `set-clipboard external`).
    ("MouseDrag1Pane", ["if-shell", "-F", IN_MODE, "send-keys -M", "copy-mode -M"]),
    ("DoubleClick1Pane", ["select-pane", "-t", "=", SEP, "if-shell", "-F", IN_MODE,
                          "send-keys -M",
                          "copy-mode ; send-keys -X select-word ; run-shell -d 0.3 ; "
                          "send-keys -X copy-pipe-and-cancel"]),
    ("TripleClick1Pane", ["select-pane", "-t", "=", SEP, "if-shell", "-F", IN_MODE,
                          "send-keys -M",
                          "copy-mode ; send-keys -X select-line ; run-shell -d 0.3 ; "
                          "send-keys -X copy-pipe-and-cancel"]),
)

#: The navigator's width, as a share of the terminal, clamped.
#:
#: A FIXED 44 was the first-run defect the operator hit: fab's own minimum is 49, so the default layout
#: opened onto fab's too-small card. The degradation message was right; the default that provoked
#: it was not, and a default that violates its own navigator's minimum is a bug however good the
#: error is. The minimum is now ASKED of fab (`skein.navigator_min_cols`) rather than copied, so
#: the two cannot drift apart again.
#:
#: A share rather than a constant because the right width depends on the terminal: on a wide one
#: the navigator should show SESSION, PROJECT and STATE together; on a narrow one it should take
#: as little as fab will tolerate and leave the rest to the conversation, which is the actual
#: work.
NAVIGATOR_SHARE = 0.30

#: Above this there is nothing more for the navigator to show — `fab agents` has run out of
#: columns worth adding and the space belongs to the conversation.
NAVIGATOR_MAX = 72

#: A conversation narrower than this is not usable: at 19 columns Claude Code cannot draw its
#: paste indicator or its ctrl+r overlay. eye warns rather than refusing — the operator may
#: genuinely want a cramped two-panel view — but it says so once.
CONVERSATION_MIN = 60


def navigator_width(total_cols, minimum, share=NAVIGATOR_SHARE, maximum=NAVIGATOR_MAX):
    """How many columns the navigator gets. Pure.

    Never below `minimum` — that is fab's floor and the whole point of the fix. Never above
    `maximum`, because past that the navigator is hoarding space it cannot use. In between, a
    share of the terminal.
    """
    try:
        total = int(total_cols or 0)
    except (TypeError, ValueError):
        total = 0
    minimum = max(1, int(minimum or 1))
    if total <= 0:
        return minimum
    want = int(total * share)
    return max(minimum, min(want, maximum, max(minimum, total - 1)))


def layout_warning(total_cols, nav_cols, conversation_min=CONVERSATION_MIN):
    """A one-line warning when the terminal cannot seat both panels comfortably, or "".

    Said once, at build time, rather than enforced: a cramped workspace is the operator's call to
    make, but discovering WHY the agent panel is unusable should not be.
    """
    try:
        rest = int(total_cols or 0) - int(nav_cols or 0)
    except (TypeError, ValueError):
        return ""
    if int(total_cols or 0) <= 0 or rest >= conversation_min:
        return ""
    return ("this terminal is %d columns: the navigator needs %d, leaving %d for the "
            "conversation.\n       Agent panels below about %d columns cannot draw their paste "
            "or history overlays." % (total_cols, nav_cols, max(0, rest), conversation_min))

#: Whether a layout gets a navigator pane when it does not say.
#:
#: TRUE, AND THAT IS COMPATIBILITY RATHER THAN A PREFERENCE. Every layout written before the flag
#: existed has a navigator and its operator has arranged panels around it; a default of false would
#: silently delete a panel from every one of them on the next reset. So the field is opt-OUT: the
#: default layout keeps its navigator, and a layout that has typed `"navigator": false` is stating
#: a deliberate shape.
#:
#: WHY ANYONE WOULD TURN IT OFF. The operator's workspace is two primary panels — the pinned Conductor and
#: the hop panel — plus the board stacked over the first. `fab agents` is a THIRD thing to look at
#: in a row that only has room for the two they talk to, so every `eye --reset` was resurrecting a
#: pane they closed by hand a minute later. A panel the operator closes every single time is not a
#: default that needs tuning, it is a panel they do not want, and the layout is where they say so.
NAVIGATOR_DEFAULT = True

#: Slot kinds. `session` attaches to a fabric/tmux session; `command` runs any argv.
SLOT_SESSION = "session"
SLOT_COMMAND = "command"
SLOT_KINDS = (SLOT_SESSION, SLOT_COMMAND)

#: The default layout, used the first time and by `eye --reset`. Two slots, because that is
#: the shape the operator described: one thing always there, one thing they move through. The third
#: (notes, logs, a shell) is added by the operator, not assumed for them.
#: The pinned slot's default target. An EMPTY pinned slot is what produced the 2026-08-19
#: morning: with nowhere to talk to the Conductor, the old cockpit home TUI kept the role by
#: mirroring a project session into its own pane, and every doorbell nudge aimed at the
#: Conductor was typed into whichever project the mirror happened to be showing. The fix is not
#: a better guess about which pane is the chat — it is for the chat to exist by default.
DEFAULT_CONDUCTOR = "conductor"

#: THE BOARD PANEL IS RETIRED (the operator, 2026-11-05, relayed verbatim by the Conductor: "we don't
#: need the board on any eye. it's useless you can close it everywhere and take it out of eye
#: across the fleet"). It was a default command slot running `cockpit-board-tui` /
#: `stem-board-tui`, stacked over the pinned Conductor. A fresh layout no longer has it, and a
#: saved layout that still names one of these commands loses that slot on the next read
#: (`normalise_layout`), so no eye anywhere needs a hand edit to stop building it. The board's
#: PINS are not retired: the Wire reads them. `stack` stays an ordinary field any slot may use.
RETIRED_COMMANDS = frozenset(("cockpit-board-tui", "stem-board-tui"))

#: A stacked slot's share of the column it sits on, when it does not say.
STACK_SIZE = 50

#: The layout field naming the ssh host whose `fab sessions --json` is the FLEET'S view.
#:
#: WHY A RUNNER NEEDS IT. `fab` folds this machine's own bus, and a runner's bus holds only its
#: own sessions: a runner tails the conductor by cursor and mirrors nothing (CONTRACT §16.28). So
#: on the laptop, once it rejoined as a runner of `fabric` (2026-09-29), `eye pick` listed the
#: laptop plus whatever the laptop had mirrored back when IT was the conductor — two probes of a retired VM
#: runner, 44 days dead — and nothing from fabric or the Windows machine. Measured 2026-10-01. The
#: conductor's own `fab` lists the whole fleet; this field says which machine that is. Absent
#: means "this machine's fab", which is right on the conductor and on a machine with no fabric.
FLEET_FIELD = "fleet"

DEFAULT_LAYOUT = {
    "session": DEFAULT_SESSION,
    "prefix": DEFAULT_PREFIX,
    "slots": [
        {"id": "pinned", "kind": SLOT_SESSION, "target": DEFAULT_CONDUCTOR, "cycle": [],
         "size": 50},
        {"id": "hop", "kind": SLOT_SESSION, "target": "", "cycle": [], "size": 50},
    ],
}


# ----- the layout (pure) ----------------------------------------------------


_SHELL_SEPARATORS = re.compile(r"&&|\|\||[;|&\n()]")
_SHELL_KEYWORDS = frozenset(("do", "then", "else", "!", "{"))
_SHELLS = frozenset(("sh", "bash", "zsh", "dash", "ksh", "powershell", "pwsh", "cmd"))
#: Programs that run the command after them: a head to strip, with the options of each that take
#: a value as the next word. `timeout` also takes a duration (a reviewer's F1 on 36b2519).
_WRAPPERS = {"env": ("-u", "-C", "--unset", "--chdir"), "exec": ("-a",), "nohup": (),
             "nice": ("-n", "--adjustment"), "setsid": (), "stdbuf": ("-i", "-o", "-e"),
             "timeout": ("-s", "-k", "--signal", "--kill-after"), "time": (),
             "watch": ("-n", "--interval")}


def _retired(command):
    """True when a retired panel is RUN by this command slot. The program is found the same way
    in the argv and in every segment of a shell script (`sh -c`, `bash -lc`, `powershell
    -Command`, `cmd /c`; a script splits at `;`, `&&`, `||`, `|`, `&` and parentheses): past
    shell keywords, `VAR=value` and wrappers (`env`, `nohup`, `timeout 5`, `watch -n2`, ...).
    A retired name that is only an ARGUMENT (`vim .../stem-board-tui`, `grep stem-board-tui
    notes`) is not a run of it (a reviewer's N1 on 4034640, F1 on 36b2519)."""
    return _runs_retired([str(w) for w in command], 0)


def _runs_retired(words, depth):
    words = _strip_heads(words)
    if not words:
        return False
    program = _program_name(words[0])
    if program in RETIRED_COMMANDS:
        return True
    if program.lower() in _SHELLS and depth < 4:
        for k, word in enumerate(words[1:-1], 1):
            flag = _script_flag(program, word)
            if flag == "file":                    # `pwsh -File x.ps1`: x is the program
                return _runs_retired(words[k + 1:], depth + 1)
            if flag == "script":
                script = " ".join(words[k + 1:])
                return any(_runs_retired(segment.split(), depth + 1)
                           for segment in _SHELL_SEPARATORS.split(script))
    return False


def _script_flag(shell, word):
    """"script" for the flag after which a shell reads a script, "file" for PowerShell's
    `-File`, else None. A POSIX shell takes `-c` inside a short-option cluster (`-lc`, `-ec`);
    PowerShell's long single-dash options (`-ExecutionPolicy`) are not clusters."""
    shell, w = shell.lower(), word.lower()
    if shell == "cmd":
        return "script" if w in ("/c", "/k") else None
    if shell in ("powershell", "pwsh"):
        return {"-c": "script", "-command": "script", "-file": "file", "-f": "file"}.get(w)
    return "script" if w.startswith("-") and not w.startswith("--") and "c" in w else None


def _strip_heads(words):
    words = list(words)
    while words:
        head = words[0]
        if head in _SHELL_KEYWORDS or (not head.startswith("-") and "=" in head.split("/")[0]):
            words.pop(0)                          # a keyword or a VAR=value prefix
            continue
        wrapper = _program_name(head)
        if wrapper not in _WRAPPERS:
            break
        words.pop(0)
        while words and words[0].startswith("-"):
            option = words.pop(0)
            if option == "--":
                break
            if option in _WRAPPERS[wrapper] and words:
                words.pop(0)                      # that option's value
        if wrapper == "timeout" and words:
            words.pop(0)                          # the duration
    return words


def _program_name(word):
    name = os.path.basename(word.strip("'\"").replace("\\", "/"))
    for ext in (".exe", ".cmd", ".ps1"):
        if name.lower().endswith(ext):
            name = name[:-len(ext)]
    return name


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
        if kind == SLOT_COMMAND and _retired(command):
            seen.discard(sid)
            continue                      # the retired board panel: see `RETIRED_COMMANDS`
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
            # Which node the target lives on — the local/remote fork that decides whether the
            # pane is JOINED (tmux moves the real one in) or runs `ssh -t`.
            "node": str(entry.get("node") or ""),
            "command": command,
            "cycle": cycle,
            "size": size if 0 < size < 100 else 0,
            # A slot that sits ABOVE another rather than beside it. See `stack_plan`.
            "stack": _stack(entry.get("stack")),
        })
    if not slots:
        # A DEEP copy: a shallow one hands every caller the module constant's
        # nested `cycle` list (and `stack` dict), and one caller editing a layout
        # it believes it owns would rewrite the default for the whole process.
        slots = [dict(copy.deepcopy(s), stack=dict(s["stack"]) if s.get("stack") else None)
                 for s in DEFAULT_LAYOUT["slots"]]
    slots = _place_stacks(slots)
    layout = {
        "session": str(raw.get("session") or DEFAULT_SESSION),
        "prefix": str(raw.get("prefix") or DEFAULT_PREFIX),
        "navigator": _navigator(raw),
        "slots": slots,
    }
    # Where the fleet-wide `fab` lives — see `FLEET_FIELD`. Written only when set, so every layout
    # that never asked for it round-trips byte-for-byte as before.
    fleet = str(raw.get(FLEET_FIELD) or "").strip()
    if fleet:
        layout[FLEET_FIELD] = fleet
    return layout


def _navigator(raw):
    """Whether this layout wants a navigator pane. Pure and total.

    ABSENT IS NOT FALSE, and the `or` idiom the two fields above use would make it so — which is
    exactly the bug that field ordering hides. `str(x or default)` is right for a session name
    because an empty name means "I did not say"; for a boolean the value the operator typed IS
    `false`, and treating it as "I did not say" would ignore the only thing the field exists to
    express. So the KEY's presence decides, and only then its value.

    Written into every normalised layout, which is what makes it survive `write_layout` — eye
    rewrites this file on every hop and pick, and a flag dropped by the round trip is a flag that
    lasts until the next keystroke.
    """
    if not isinstance(raw, dict) or "navigator" not in raw:
        return NAVIGATOR_DEFAULT
    return bool(raw.get("navigator"))


def has_navigator(layout):
    """Whether this layout has a navigator pane. Total — `build_commands` is handed un-normalised
    layouts by its own tests and by anything that builds one by hand."""
    return _navigator(layout if isinstance(layout, dict) else {})


def _stack(raw):
    """A slot's `stack` declaration, or None. Pure and total.

    `{"over": "<slot id>", "size": <percent>}` — "put me in the top half of that
    slot's column". Tolerant like everything else that reads this file: a
    missing or unparseable size takes the default rather than costing the stack,
    because a percentage is the least important thing anybody typed.
    """
    if not isinstance(raw, dict):
        return None
    over = str(raw.get("over") or "").strip()
    if not over:
        return None
    try:
        size = int(raw.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return {"over": over, "size": size if 0 < size < 100 else STACK_SIZE}


def _place_stacks(slots):
    """Drop the stacks that cannot be built, and move each survivor to sit
    immediately before the slot it stacks on. Pure.

    THE ORDER IS NOT COSMETIC. Position in `slots` is the pane order — `pane_index`
    says so and `title_panes` and `_repoint` both depend on it — and tmux inserts
    a `-b` split's new pane BEFORE the pane it split. So a stacked slot occupies
    the pane slot just ahead of its target, and a layout that lists it anywhere
    else describes an arrangement tmux will not build. Reordering here means a
    hand-edited layout is right whatever order the human typed, rather than
    subtly off by one pane in every lookup.

    Three things are refused rather than half-built, each because the alternative
    is an arrangement nobody asked for:

      an unknown target      nothing to stack on. The slot stays, as an ordinary
                             panel in the row — losing the panel would be a
                             harsher punishment for a typo than losing its
                             position.
      stacking on itself     a column of one.
      stacking on a stack    a three-deep column is a different thing from "a
                             slot above another", and the second one over the
                             same target is the one that loses, so the layout
                             stays predictable when someone adds a third.
    """
    by_id = {}
    for slot in slots:
        by_id.setdefault(slot.get("id"), slot)
    taken = set()
    for slot in slots:
        stack = slot.get("stack")
        if not stack:
            continue
        over = by_id.get(stack["over"])
        if over is None or over is slot or over.get("stack") or stack["over"] in taken:
            slot["stack"] = None
            continue
        taken.add(stack["over"])
    stacked = {}
    for slot in slots:
        if slot.get("stack"):
            stacked.setdefault(slot["stack"]["over"], []).append(slot)
    out = []
    for slot in slots:
        if slot.get("stack"):
            continue
        out.extend(stacked.get(slot.get("id"), ()))
        out.append(slot)
    return out


def stacked_slots(layout):
    """Every slot that sits on top of another, in layout order. Pure and total —
    it is handed raw dicts by `build_commands` as well as normalised ones."""
    out = []
    for slot in (layout.get("slots") or ()):
        if isinstance(slot, dict) and isinstance(slot.get("stack"), dict) \
                and slot["stack"].get("over"):
            out.append(slot)
    return out


def has_stack(layout):
    """Whether anything in this layout is stacked — which is the question
    `select-layout even-horizontal` has to ask before it runs, because that
    layout flattens a column back into the row."""
    return bool(stacked_slots(layout))


def row_widths(layout, total_cols, navigator_cols=0):
    """`[(slot_id, columns)]` for the slots that sit in the ROW, at this window width. Pure.

    THE ANSWER `even-horizontal` GIVES WHEN IT IS ALLOWED TO RUN. A layout with a stack cannot run
    it — it would flatten the column back into the row — so the widths it would have restored have
    to be computed instead, and this is where. Measured on the operator's workspace: `join-pane -h` takes
    its space from the pane it lands beside, so every hop moved the border a little further left
    until the Conductor sat at 160 columns and the hop panel at 54. Nothing was restoring it,
    because the one thing that used to (`even-horizontal`) is exactly what the stack forbids.

    A STACKED SLOT HAS NO WIDTH OF ITS OWN and is not in the answer: it rides the column of the
    slot it stacks on, and resizing it sideways would be resizing that same column twice.

    `size` IS READ THE WAY LAYOUT.md DOCUMENTS IT — "percentage for the split, or 0 for even".
    Slots that declare one get it; the rest split what is left of the hundred evenly between them;
    the whole set is then scaled onto the columns actually available, so a layout whose
    percentages do not add to 100 still fills the window rather than leaving a gap. The last slot
    takes the REMAINDER rather than its own rounding, which is what makes the widths add up to the
    window exactly — every pane rounding independently is how a column goes missing.

    Two subtractions before any of that, both of them real columns:

      the borders   tmux spends one column on the divider between each pair of panes in the row,
                    so `window_width` is never the sum of the pane widths.
      the navigator when the layout has one it is a row pane too, and its width is not a share of
                    anything — `navigator_width` decides it and `_size_navigator` applies it. Its
                    columns are reserved here so the two do not fight over the same space.

    `[]` — do nothing — when the window width is unknown or the row cannot be seated in the
    columns that are left. A guessed width is worse than the drift it would be correcting.
    """
    try:
        total = int(total_cols or 0)
    except (TypeError, ValueError):
        total = 0
    stacked = {s.get("id") for s in stacked_slots(layout)}
    row = [s for s in (layout.get("slots") or ())
           if isinstance(s, dict) and s.get("id") and s.get("id") not in stacked]
    if total <= 0 or not row:
        return []
    panes = len(row) + (1 if has_navigator(layout) else 0)
    usable = total - (panes - 1)
    if has_navigator(layout):
        try:
            usable -= max(0, int(navigator_cols or 0))
        except (TypeError, ValueError):
            return []
    if usable < len(row):
        return []
    declared = 0
    unsized = 0
    for slot in row:
        try:
            size = int(slot.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if 0 < size < 100:
            declared += size
        else:
            unsized += 1
    spare = max(0, 100 - declared) / float(unsized) if unsized else 0.0
    weights = []
    for slot in row:
        try:
            size = int(slot.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        weights.append(float(size) if 0 < size < 100 else spare)
    if sum(weights) <= 0:
        weights = [1.0] * len(row)
    scale = usable / sum(weights)
    out = []
    used = 0
    for index, slot in enumerate(row[:-1]):
        # Never take so much that a later pane cannot have its one column.
        cols = min(max(1, int(round(weights[index] * scale))),
                   usable - used - (len(row) - 1 - index))
        out.append((slot["id"], cols))
        used += cols
    out.append((row[-1]["id"], usable - used))
    return out


def slot_by_id(layout, slot_id):
    for slot in layout.get("slots") or ():
        if slot.get("id") == slot_id:
            return slot
    return None


#: What an ssh target must look like: an optional `user@`, then a plain host name or address.
#: Letters, digits, `.`, `_` and `-` only, and never a leading `-`: the target is one argv
#: element to ssh, and one that starts with `-` would be read as an option (`-oProxyCommand=…`
#: runs a local command). No spaces, no shell characters, no `:` or `/`.
SSH_TARGET_RE = re.compile(
    r"(?:[A-Za-z0-9_][A-Za-z0-9._-]{0,31}@)?[A-Za-z0-9][A-Za-z0-9._-]{0,252}")

_LOOPBACK_NAMES = ("localhost", "ip6-localhost", "ip6-loopback")

#: One dotted part of a host that is a NUMBER to a resolver: `0x` then hex digits (or none), or
#: digits. A host made only of such parts is an address, never a name.
_NUMERIC_PART_RE = re.compile(r"0x[0-9a-f]*|[0-9]+")


def is_loopback_host(host):
    """Whether `host` (no `user@`) names THIS machine by loopback: `localhost` in any case,
    127.0.0.0/8, 0.0.0.0/8, `::1`, `::`, and the short and hex spellings the resolver also takes
    (`127.1`, `0x7f.0.0.1`, `2130706433`). ALSO True for an all-numeric host that is not a
    valid address at all (`0x`, `127.0x`, `256.0.0.1`): refused with the loopbacks, not
    guessed at. Pure: nothing is resolved, so a DNS name that happens to resolve to loopback
    is not caught here."""
    name = str(host or "").strip().lower().strip("[]").rstrip(".")
    if not name:
        return False
    if name in _LOOPBACK_NAMES or name.endswith(".localhost") or name.startswith("localhost."):
        return True
    if ":" in name:
        try:
            import ipaddress
            address = ipaddress.ip_address(name.split("%", 1)[0])
        except ValueError:
            return False
        mapped = getattr(address, "ipv4_mapped", None)
        if mapped is not None:
            return mapped.is_loopback or mapped.is_unspecified
        return address.is_loopback or address.is_unspecified
    parts = name.split(".")
    if not all(_NUMERIC_PART_RE.fullmatch(part) for part in parts):
        return False                                    # a name, not a number
    # Every part is a number (`0x` hex, leading-`0` octal, decimal), so this is an address or
    # it is nothing. One that does not parse (`0x`, `127.0x`, `09.0.0.1`, five parts, a part
    # too large) is REFUSED with the loopbacks rather than guessed at: resolvers have differed
    # on such spellings (an old inet_aton reads a bare `0x` as 0).
    if len(parts) > 4:
        return True
    numbers = []
    for part in parts:
        try:
            if part.startswith("0x"):
                numbers.append(int(part[2:], 16))
            elif len(part) > 1 and part.startswith("0"):
                numbers.append(int(part, 8))
            else:
                numbers.append(int(part, 10))
        except ValueError:
            return True
    # inet_aton's rule: the last number fills every byte the earlier ones left.
    if any(n > 255 for n in numbers[:-1]) or numbers[-1] >= 256 ** (5 - len(numbers)):
        return True
    value = numbers[-1]
    for index, number in enumerate(numbers[:-1]):
        value += number << (8 * (3 - index))
    return (value >> 24) in (0, 127)


def ssh_target_problem(target):
    """Why `target` may not be handed to ssh as its destination, or "" when it may. Pure.

    Loopback is refused because an ssh to it lands on THIS machine: after a tunnel cutover a
    runner's API address is `127.0.0.1`, and an attach sent there opened the local machine's
    session under the remote one's name."""
    if not isinstance(target, str) or not target:
        return "is empty"
    if target.count("@") > 1:
        return "is not a plain [user@]host name"
    host = target.rpartition("@")[2]
    if is_loopback_host(host):
        return "is a loopback address, which is this machine (or a number that is no address)"
    if not SSH_TARGET_RE.fullmatch(target):
        return "is not a plain [user@]host name"
    return ""


def ssh_target(node, labels):
    """`(target, problem)`: where to ssh for the runner `node` with inventory `labels`. Pure.

    The `ssh=` label when the line has one, else the NODE NAME (the operator's ssh alias for
    the machine). NEVER the `host=` label: that is where the node's API answers, and behind a
    tunnel it is loopback. An `ssh_user=` (or `user=`) label is put in front when the target
    names no user itself. A target that fails `ssh_target_problem` is refused: `target` is ""
    and `problem` says which node, what was wrong and what to write, and nothing is used in
    its place."""
    labels = labels if isinstance(labels, dict) else {}
    node = node if isinstance(node, str) else ""
    label = labels.get("ssh")
    label = label if isinstance(label, str) else ""
    base = label or node
    user = labels.get("ssh_user") or labels.get("user") or ""
    target = "%s@%s" % (user, base) if (user and isinstance(user, str) and base
                                         and "@" not in base) else base
    bad = ssh_target_problem(target)
    if not bad:
        return target, ""
    shown = node if SSH_TARGET_RE.fullmatch(node or "") else "?"
    if label:
        return "", ("node %s: its ssh= label %s; set ssh=<alias or user@host> on its runners "
                    "line to an address that reaches it" % (shown, bad))
    return "", ("node %s: its name %s, so it cannot be the ssh target; add "
                "ssh=<alias or user@host> to its runners line" % (shown, bad))


#: ssh options for every connection a slot holds open.
#:
#: Without them a connection that died while the machine slept (or the network moved under it)
#: is not NOTICED: the pane shows a frozen remote screen until a keystroke times out, sometimes
#: minutes later. With them ssh gives up 45s after the far end stops answering, exits 255, and
#: the slot's loop reconnects (`shell_for`). The operator, 2026-10-02: the junk "is constantly coming up
#: after wake ... or after switching machines".
SSH_KEEPALIVE = ["-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"]


def ssh_argv(host, remote_command):
    """`ssh` with the keepalive options and a tty, running `remote_command` on `host`, or None
    when `host` is not a target ssh may be given (`ssh_target_problem`).

    `--` comes before the host, so ssh can never read it as an option whatever it holds."""
    if ssh_target_problem(host):
        return None
    return ["ssh"] + SSH_KEEPALIVE + ["-t", "--", host, remote_command]


#: DECRST for every terminal mode a remote program can leave switched ON in a slot's pane.
#:
#: WHY. A remote tmux (or the TUI inside it — Claude Code tracks the mouse) turns on mouse
#: reporting, SGR encoding, bracketed paste, focus events and the alternate screen. When the
#: ssh dies (sleep, a machine switch) nothing on the far end lives to switch them off, and the
#: pane's terminal — psmux's per-pane emulator on Windows, tmux's on POSIX — keeps them. Every
#: mouse motion is then encoded as `ESC[<35;x;yM` and TYPED into whatever runs in the pane next:
#: the "Enter to re-enter" prompt echoes it as junk. Measured on the Windows machine, 2026-10-02: after
#: killing a slot's ssh, a mouse sweep delivered `ESC[<35;2;1M ESC[<35;3;2M ...` to the pane's
#: input; with this written first, nothing (alternating trials, two each).
#:
#: mouse 1000/1002/1003, encodings 1005/1006/1015, bracketed paste 2004, focus 1004, alternate
#: screen 1049 — then show the cursor.
RESET_MODES = ("1000", "1002", "1003", "1005", "1006", "1015", "2004", "1004", "1049")


def _reset_powershell():
    """A PowerShell statement writing the reset (`$e` must hold ESC)."""
    return '[Console]::Out.Write("%s$e[?25h")' % "".join("$e[?%sl" % m for m in RESET_MODES)


def _reset_posix():
    """A POSIX `printf` writing the reset."""
    return "printf '%s\\033[?25h'" % "".join("\\033[?%sl" % m for m in RESET_MODES)


#: Set for a LOCAL psmux attach nested in a slot, so the nested client reads its console as VT.
#:
#: WHY. A psmux client turns mouse reporting on in whatever terminal it runs in. Nested in a
#: slot, that terminal is a psmux pane, which then sends every mouse move to the client as
#: `ESC[<35;x;yM`. The client's default reader takes console KEY events, so it does not see
#: mouse reports there: it forwards them as TYPED TEXT into the session it shows, together with
#: the replies to its own colour queries (`ESC]11;rgb:…`). That happens whatever the inner
#: pane runs, Claude Code included, and it is the junk the operator kept seeing after a hop. Measured
#: on the Windows machine, 2026-10-03, with a scratch client: a fresh slot whose FIRST occupant was a
#: plain logger got 23 of 23 mouse moves as text, and a real Claude's prompt filled with
#: `[?997;1n]10;rgb:…[<35;2;1M[<35;3;2M…` as soon as the hop attached.
#:
#: psmux reads its console as VT, parsing mouse reports and query replies as such, when it
#: thinks it is behind ssh (`SSH_TTY`, its "SSH input module"). That is literally the situation
#: here: its input arrives as VT through a ConPTY. With it set, the same trials gave 0 reports
#: and no query junk. Arrows, Esc, Shift+Tab, Ctrl+C, Enter and typed bursts arrived the same
#: as without it. psmux's `update-environment` does not carry `SSH_TTY`, so the inner session's
#: environment is unchanged. On this path the client hands the server REAL mouse events, and the
#: server forwards them only to an app that asked: a VT-input reader that never sent DECSET got
#: 0 of 23, and one that sent `?1003h ?1006h` got 23 of 23 with the ESC intact. Claude Code
#: v2.1.288 sends `?1000h ?1002h ?1003h ?1006h` itself on entering fullscreen. It parsed about
#: 1,000 such reports, while streaming, without one reaching its composer (2026-10-03).
#: (`PSMUX_PIPE_VT` looks like the knob but is not: it expects a
#: pipe, fails `PeekNamedPipe` on a console, and the client dies with "terminal input stream
#: closed" the next time input arrives.)
NESTED_PSMUX_ENV = ("SSH_TTY", "eye-nested-psmux")


def _program(argv):
    """argv[0]'s file name, lowercased, from a path in either separator style."""
    return str((argv or [""])[0]).replace("\\", "/").rsplit("/", 1)[-1].lower()


def _is_local_attach(argv):
    """A `tmux|psmux [-L x] attach …` run in the pane itself, not over ssh."""
    name = _program(argv)
    return (name in ("tmux", "tmux.exe", "psmux", "psmux.exe")
            and any(a in ("attach", "attach-session") for a in argv[1:]))


#: Backoff for a slot whose ssh lost its connection: 2s, doubling, never more than this.
RECONNECT_MAX_DELAY = 60


def _is_ssh(argv):
    name = _program(argv)
    return name in ("ssh", "ssh.exe")


#: Prefixed to every remote `tmux attach`, so the far end can find tmux at all.
#:
#: A non-interactive ssh command reads no login profile, and on macOS Homebrew puts tmux in
#: `/opt/homebrew/bin` (Apple silicon) or `/usr/local/bin` (Intel), neither of which is on that
#: PATH. The laptop's is `~/.cargo/bin:/usr/bin:/bin:/usr/sbin:/sbin`, so a plain
#: `tmux attach` failed there with "command not found" (measured from the Windows machine, 2026-10-02).
#: The remote's own PATH stays FIRST, so a Linux host resolves the same tmux it always did.
#:
#: NO QUOTES, on purpose. A shell assignment is not field-split, so the value needs none, and on
#: Windows this string goes through PowerShell 5.1, which does not escape a `"` embedded in a
#: native argument. A quoted form would reach ssh mangled.
#:
#: A POSIX FAR SHELL IS ASSUMED, and for a Windows node that is not established. Windows sshd
#: hands the command to cmd.exe, or to PowerShell when DefaultShell is set, and neither reads
#: `PATH=$PATH:… tmux …` as an assignment followed by a command, so the attach FAILS there
#: (nothing is injected: every word is a fixed string or a name that passed
#: `remote_name_problem`). It is left as it is rather than guessed at: which shell the Windows
#: nodes run, and what attach line psmux accepts under it, has not been measured
#: (docs/LAYOUT.md says so, and says what to measure).
REMOTE_TMUX_PATH = "PATH=$PATH:/opt/homebrew/bin:/usr/local/bin"


def _remote_quote(part):
    """One word of a command for another host, quoted for the shell there. A word `shlex.quote`
    would leave bare stays bare, except one starting with `=`, which is ALWAYS quoted;
    everything else is single-quoted by `_sq`, which never writes a double quote.

    WHY `=`. `shlex.quote` counts `=` as safe, so `=demo-frontend` went out bare, and zsh (the
    macOS login shell) expands a leading `=` as a command lookup: `zsh:1: demo-frontend not
    found`, measured from the Windows machine against the laptop, 2026-10-02. bash leaves the
    word alone, which is why every attach to fabric worked. Quoted, both pass it to tmux as
    written.

    WHY NOT `shlex.quote` FOR THE REST. It writes `'"'"'` for an embedded `'`, and from a
    Windows eye that `"` meets PowerShell 5.1 and then ssh.exe's argument parser, which strip
    it, and the quoting falls open on the far host (the relay's B1).
    """
    part = str(part)
    if shlex.quote(part) == part and not part.startswith("="):
        return part
    return _sq(part)


#: What a SESSION NAME must look like to go into a command for ANOTHER host, where a shell on
#: the far side parses it (and, from a Windows client, PowerShell and ssh.exe's argument parser
#: before that). Letters, digits and `_ @ + -`, never a leading `-`, `@` or `+`, at most 128.
#: No space, quote, `;`, `$`, backtick, `|`, `&`, `<>`, `*`, `%`, `=`, `,`, `:` or `/`: nothing
#: a POSIX shell, cmd.exe or PowerShell acts on. And no `.`: tmux reads `a.b` in a target as
#: window `a`, pane `b`, and never gives a session a name with `.` or `:` in it.
REMOTE_SESSION_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_@+-]{0,127}")

#: The same for a tmux SOCKET LABEL (`-L <label>`), which keeps `.`: the label is a file name
#: in tmux's socket directory, one argv word that tmux never parses as a target, and `.`
#: means nothing to any of the shells. Never a leading `.` or `-`, and never `/`.
REMOTE_SOCKET_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@+-]{0,127}")


def remote_name_problem(session, socket=""):
    """Why a session name (and its socket label, when there is one) may not go into a command
    for another host, or "" when both may. Pure. The reason never repeats the refused value."""
    if not isinstance(session, str) or not REMOTE_SESSION_RE.fullmatch(session):
        return "its session name is not a plain name (letters, digits and _ @ + -)"
    if socket and (not isinstance(socket, str) or not REMOTE_SOCKET_RE.fullmatch(socket)):
        return "its tmux socket is not a plain name (letters, digits and _ . @ + -)"
    return ""


def slot_command(slot, local_node="", host=""):
    """The argv a slot's pane runs, or None when the pane's content is not a command at all.

    Three cases, and the middle one is the point of the inversion:

      command slot   its argv, verbatim.
      LOCAL session  None — a local session is not RUN in the pane, it is MOVED into it with
                     `join-pane`. Returning None is how the caller knows to drive tmux instead of
                     spawning something. The one exception is a session the join would destroy,
                     which the caller attaches instead (`local_attach_argv`).
      remote session `ssh -t -- <host> tmux attach`. A different tmux server at the far end, so no
                     prefix or client is shared with ours and the nested-attach fragilities do
                     not arise. This is the case the PTY work still answers.
    """
    if slot.get("kind") == SLOT_COMMAND:
        argv = list(slot.get("command") or []) or None
        node = slot.get("node") or ""
        if argv and node and local_node and node != local_node:
            # A COMMAND ON ANOTHER NODE runs there, over the same `ssh -t` as a remote session.
            # Measured on the Windows machine, 2026-09-30: its board pane ran the LOCAL `stem-board-tui`,
            # which reads the Windows machine's state home, where no ask or pin has ever been written. So
            # it showed "nothing waiting on you" while fabric had open asks. The board belongs
            # to the node that holds the asks: `eye slot board --node fabric`.
            if not host:
                return None
            # The argv is the OPERATOR'S, from the layout, so no name rule applies to it. Each
            # word is quoted for the far shell, and a command holding a `"` anywhere is not sent
            # (`remote_command_problem`): from a Windows eye no quoting survives one.
            if remote_command_problem(argv):
                return None
            return _no_double_quote(ssh_argv(host, " ".join(_remote_quote(part) for part in argv)))
        return argv
    target = slot.get("target") or ""
    if not target:
        return None
    node = slot.get("node") or ""
    if node and local_node and node != local_node:
        if not host:
            return None
        # THE NAME AND THE SOCKET COME OFF THE BUS (whoever reported the session), and here they
        # become part of a string a shell on the far host parses. Quoting alone is not enough:
        # from a Windows eye the string passes PowerShell 5.1 and ssh.exe's argument parser
        # first, where a `'` in a name reopens the quoting on the far host, and a cmd.exe far
        # end ignores single quotes altogether. So anything that is not a plain name is
        # REFUSED (`remote_name_problem`): None, nothing run, and never a local attach instead.
        if remote_name_problem(target, slot.get("socket") or ""):
            return None
        inner = ["tmux"] + (["-L", slot["socket"]] if slot.get("socket") else [])
        # `-t =<name>`: tmux's exact-match form. Without the `=`, `chess` attaches to
        # `orchard`, which is unnerving when the destination is a live conversation.
        inner += ["attach", "-t", "=%s" % target]
        # QUOTED as well, because ssh's remote command is a STRING handed to a shell on the far
        # host. On a plain name the quoting changes nothing but the `=` word, so the command is
        # the one every real session has always got.
        return _no_double_quote(ssh_argv(
            host, REMOTE_TMUX_PATH + " " + " ".join(_remote_quote(part) for part in inner)))
    return None


def remote_command_problem(argv):
    """Why a command slot's argv may not be sent to another node, or "". Pure."""
    if any('"' in str(part) for part in argv or ()):
        return "its command holds a double quote, which eye does not send to another node"
    return ""


def _no_double_quote(argv):
    """`argv`, or None when any element holds a `"` (or `argv` is None). The last check on
    every command for another host: on Windows, PowerShell 5.1 and ssh.exe's argument parser
    read the argv before any POSIX shell does, and a `"` in it collapses the quoting."""
    if argv is None or any('"' in part for part in argv):
        return None
    return argv


def slot_refusal(slot, local_node=""):
    """Why a slot on ANOTHER node gets no command from `slot_command` whatever its address, or
    "". Pure, and the reason never repeats the refused name or command."""
    node = slot.get("node") or ""
    if not (node and local_node and node != local_node):
        return ""
    if slot.get("kind") == SLOT_COMMAND:
        return remote_command_problem(slot.get("command") or ())
    if slot.get("target"):
        return remote_name_problem(slot.get("target"), slot.get("socket") or "")
    return ""


def local_attach_argv(slot):
    """`tmux attach -t =<name>` for a LOCAL session that cannot be borrowed.

    The one local case that is run in the pane rather than moved into it: a session with a
    single window and a single pane, which `join-pane` would destroy (`join_would_destroy`). A
    second client on the same server shows it and leaves it where it is; `shell_for` clears
    `$TMUX` so tmux accepts the nesting, as it does for the remote path. `=` is exact match.
    """
    target = slot.get("target") or ""
    if not target:
        return None
    argv = ["tmux"] + (["-L", slot["socket"]] if slot.get("socket") else [])
    return argv + ["attach", "-t", "=%s" % target]


#: The suffix on a jump session that TYPES through a relay (`jump_session_name(..., typing=True)`).
TYPING_JUMP_SUFFIX = "-rw"


def jump_session_name(name, node, typing=False):
    """The local session `eye pick --switch` opens a remote session in: `<name>@<node>`, or
    `<name>@<node>-rw` for a jump that types through a relay. The two never share a name, so a
    read-only jump session still open from before is never reused as the typing one (or back).

    tmux rewrites `.` and `:` in a session name (they are target syntax), so they are replaced
    here first — otherwise `has-session -t =<name>` would never find the session it just made.
    """
    raw = "%s@%s" % (name, node) + (TYPING_JUMP_SUFFIX if typing else "")
    return raw.replace(".", "_").replace(":", "_")


def is_local_session_slot(slot, local_node=""):
    """Whether this slot is a LOCAL session — the `join-pane` path rather than a command."""
    if slot.get("kind") != SLOT_SESSION or not slot.get("target"):
        return False
    node = slot.get("node") or ""
    return not (node and local_node and node != local_node)


# ===== driving tmux, rather than wrapping it ================================
#
# THE INVERSION (the operator, superseding the wrapping design): "I think we actually reinvert it so
# that fab is running within tmux." tmux is the outer multiplexer, `fab` runs in a pane as the
# NAVIGATOR, and Enter/hop DRIVE tmux rather than embedding anything.
#
# That is not a rearrangement, it is what makes the parity bar meet itself. Their own recorded
# reservation about the nested design (cc-cockpit's conductor-as-home probe, 2026-08-06 — "this
# doesn't seem elegant and has a bit of a smell to it") names three fragilities, and driving tmux
# removes all three at the root instead of managing them:
#
#   (1) "the outer client eats the prefix" — gone. There is ONE tmux layer, so there is one
#       prefix and nothing to collide with. `choose_prefix` and the private key table exist for
#       the remote case only.
#   (2) "two clients on one session clamp sizing" — gone for local targets. A joined pane is
#       MOVED, not attached a second time, so there is never a second client to clamp against.
#   (3) "the doorbell has to tell panes apart by pane_current_command, which is how it broke
#       twice" — avoided. Provenance lives in tmux PANE OPTIONS (`@perch-home-*`), which survive
#       the move and say exactly where a pane came from; nothing here ever inspects a command
#       line to work out what a pane is.
#
# WHERE EACH MECHANISM APPLIES, so the boundary is written down rather than rediscovered:
#
#   local session   -> `join-pane`. The real pane, moved. Native, no nesting, no second client.
#   remote session  -> `ssh -t <host> tmux attach` in the pane. Still tmux-native at both ends;
#                      the nesting is between two DIFFERENT tmux servers, which cannot share a
#                      prefix or a client, so (1) and (2) do not arise. This is where the PTY
#                      work continues to earn its place.
#   any command     -> run it. A notes file, a log, a shell.
#
# THE COST OF `join-pane`, stated plainly because it is real: the pane is MOVED. Its home window
# disappears while it is in the workspace and is rebuilt from the recorded provenance when it is
# released. Verified: name and index restore exactly (`1:agent 2:server` before and after). The
# one case that is NOT recoverable is a session whose only window has only that pane — moving it
# destroys the session outright, name and all. `join_would_destroy` refuses that, and the caller
# falls back to `switch-client`, which is lossless.

#: The pane option saying WHICH SLOT a pane is. Stamped by `title_panes` on every build and every
#: apply, and read back by the repoint to find the panel it must move.
#:
#: THE SCAR IS THE SAME ONE, ONE LAYER OUT. Provenance lives in pane options because inferring it
#: cost the operator two breakages (§2.4); a slot's PANE was still being inferred, from position in the
#: layout plus one for the navigator. That arithmetic is right exactly while the pane count and
#: the slot count agree, and their live workspace on the day the hop defect was measured had two
#: panes for two slots — no navigator — so `pinned` resolved to the hop panel and `hop` resolved
#: to nothing at all. The verb wrote the layout, printed success, and moved no pane. A pane that
#: says what it is cannot be miscounted.
#:
#: `-id` ON THE END, AND IT IS NOT COSMETIC. tmux USER OPTIONS CASCADE: `#{@name}` on a pane falls
#: back to the window's, then the session's, then the global value. `build_commands` already sets
#: a SESSION option called `@perch-slot`, so a pane option of the same name would mean every
#: un-stamped pane cheerfully reporting the session's value — and on a freshly built workspace,
#: before anything has been stamped, that is EVERY pane reporting the same slot id and the lookup
#: resolving it to the navigator. Measured on tmux 3.6a; the panes really do answer with the
#: session's value.
# ----- the pane-option namespace, and why it is migrating rather than renamed -------------
#
# These options are stamped on panes that are BORROWED RIGHT NOW and they are the only record
# of where each conversation came from. Rename them in place and the next build meets a pane
# stamped by the previous one, finds no provenance, decides it is not ours, and leaves a live
# session in a workspace it cannot be sent home from — CONTRACT §2's unrecoverable failure.
#
# So the migration is three releases, not one edit:
#   1. (here) WRITE BOTH names, READ new-then-legacy, UNSET both. Old and new builds can each
#      release a pane the other borrowed.
#   2. later: stop writing the legacy name, once no pane on any machine predates step 1.
#   3. later still: stop reading it.
# `tests/test_cli.py::LegacyPerchNamespaceTest` is the guard, and it was written before the
# code and seen to fail.
NS = "@mindseye"
LEGACY_NS = "@perch"

SLOT_OPT = NS + "-slot-id"
LEGACY_SLOT_OPT = LEGACY_NS + "-slot-id"
LABEL_OPT = NS + "-label"
LEGACY_LABEL_OPT = LEGACY_NS + "-label"

#: Pane options carrying a joined pane's provenance. Read back to release it home.
HOME_SESSION_OPT = NS + "-home-session"
HOME_WINDOW_OPT = NS + "-home-window"
HOME_INDEX_OPT = NS + "-home-index"
LEGACY_HOME_SESSION_OPT = LEGACY_NS + "-home-session"
LEGACY_HOME_WINDOW_OPT = LEGACY_NS + "-home-window"
LEGACY_HOME_INDEX_OPT = LEGACY_NS + "-home-index"

#: (current, legacy) for every option that travels on a pane. Readers try the current name
#: first and fall back; writers set both; `release` unsets both.
HOME_OPTS = (
    (HOME_SESSION_OPT, LEGACY_HOME_SESSION_OPT),
    (HOME_WINDOW_OPT, LEGACY_HOME_WINDOW_OPT),
    (HOME_INDEX_OPT, LEGACY_HOME_INDEX_OPT),
)


def join_would_destroy(window_count, pane_count):
    """Whether moving this pane out would destroy its session. Pure.

    tmux removes a window when its last pane leaves and a session when its last window goes, so a
    one-window one-pane session does not survive having its pane borrowed — measured: the session
    was simply gone, name and all, and no `break-pane` can bring the NAME back. The operator's sessions
    have two windows so they survive, but a session someone started plainly does not, and losing
    the name loses the row in `fab agents` and every way of finding it again.
    """
    return int(window_count or 0) <= 1 and int(pane_count or 0) <= 1


def join_commands(src_pane, dest_pane, home_session, home_window, home_index, horizontal=True):
    """Move `src_pane` into the workspace beside `dest_pane`, recording where it came from.

    Provenance is written BEFORE the move, because pane options travel with the pane and there is
    no other reliable way afterwards to say which session a pane belonged to — the alternative,
    matching on `pane_current_command`, is the exact mechanism the operator's notes record breaking
    twice.
    """
    if not src_pane or not dest_pane:
        return []
    return [
        # BOTH NAMES, during the migration: a build that only knows the legacy name must still
        # be able to send this pane home if it is the one running when release is called.
        ["tmux", "set-option", "-p", "-t", src_pane, HOME_SESSION_OPT, str(home_session or "")],
        ["tmux", "set-option", "-p", "-t", src_pane, HOME_WINDOW_OPT, str(home_window or "")],
        ["tmux", "set-option", "-p", "-t", src_pane, HOME_INDEX_OPT, str(home_index or "")],
        ["tmux", "set-option", "-p", "-t", src_pane, LEGACY_HOME_SESSION_OPT,
         str(home_session or "")],
        ["tmux", "set-option", "-p", "-t", src_pane, LEGACY_HOME_WINDOW_OPT,
         str(home_window or "")],
        ["tmux", "set-option", "-p", "-t", src_pane, LEGACY_HOME_INDEX_OPT,
         str(home_index or "")],
        ["tmux", "join-pane", "-h" if horizontal else "-v", "-s", src_pane, "-t", dest_pane],
    ]


def release_command(pane, home_session, home_window, home_index):
    """Send a borrowed pane back where it came from, restoring its window name and index.

    `-d` so returning a pane does not drag the operator's focus out of the workspace with it.
    """
    if not pane or not home_session:
        return None
    target = "%s:%s" % (home_session, home_index) if str(home_index or "") else "%s:" % home_session
    argv = ["tmux", "break-pane", "-d", "-s", pane]
    if home_window:
        argv += ["-n", str(home_window)]
    argv += ["-t", target]
    return argv


def switch_command(session, tty=""):
    """Jump the navigator's own client to a session — the primary, lossless action.

    Nothing is moved, nested or copied: it is the same `switch-client` an operator types, so
    parity is not a property to be tested but the absence of anything to test. `-c` names our own
    tty because tmux otherwise picks the server's most recently active client, which is somebody
    else's terminal (measured, and it moved the operator's).
    """
    if not session:
        return None
    argv = ["tmux", "switch-client"]
    if tty:
        argv += ["-c", tty]
    return argv + ["-t", "=%s" % session]


#: Every character PowerShell reads as a SINGLE quote: the ASCII one and the four curly ones
#: (U+2018, U+2019, U+201A, U+201B). Any of them ends a single-quoted string.
_PS_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"


def _psq(value):
    """Single-quote one PowerShell argument. EVERY single-quote character PowerShell knows is
    doubled, the curly ones as well as the ASCII one: PowerShell ends a single-quoted string
    on any of them, so a value holding U+2019 would otherwise close the quote and the rest
    would be read as code. Doubling is PowerShell's own escape for each of them. (The curly
    DOUBLE quotes, U+201C to U+201E, mean nothing inside single quotes.)"""
    text = str(value)
    for quote in _PS_SINGLE_QUOTES:
        text = text.replace(quote, quote * 2)
    return "'" + text + "'"


def shell_command(argv, shell="posix"):
    """Quote an argv as one command for the shell tmux/psmux will invoke."""
    if shell == "powershell":
        return "& " + " ".join(_psq(arg) for arg in (argv or ()))
    argv = list(argv or ())
    if not argv:
        return ""
    # The verb is generated by eye; values after it still come from layout data.
    return " ".join([_q(argv[0])] + ([str(argv[1])] if len(argv) > 1 else []) +
                    [_q(arg) for arg in argv[2:]])


def powershell_invocation(script):
    """A quote-free PowerShell command line safe for psmux command strings."""
    encoded = base64.b64encode(str(script).encode("utf-16le")).decode("ascii")
    return "powershell.exe -NoLogo -NoProfile -EncodedCommand %s" % encoded


def pane_arguments(script, shell="posix"):
    """Arguments that start one pane command under tmux or psmux."""
    if shell == "powershell":
        encoded = base64.b64encode(str(script).encode("utf-16le")).decode("ascii")
        return ["--", "powershell.exe", "-NoLogo", "-NoProfile", "-EncodedCommand", encoded]
    return [script]


def shell_for(argv, placeholder="", label="", filler="", shell="posix"):
    """One shell string for tmux, which takes pane commands as a string, not an argv.

    `label` and `placeholder` are PRINTED in the pane, and a label is usually the slot's
    target, a name off the bus: both go through `shown` first, so neither can carry an escape
    sequence to the terminal.

    AN EMPTY SLOT IS NOT A DEAD END. The operator's first run showed `slot pinned has no target yet`
    with no instruction — a message that reports the state and not the remedy, which on a first
    run is the entire interaction. An empty pane now RUNS THE THING THAT FILLS IT (`filler`,
    normally `eye fill <slot>`): it lists the sessions eye can see and takes a number. The
    empty state and the way out of it are the same pane, so there is nothing to go and look up.

    It falls back to a printed message and a wait only when there is no filler to run, because a
    pane whose command exits takes the layout's geometry with it (CONTRACT §4.3).

    `$TMUX` is cleared for the remote path, where a nested attach is refused while it is set. A
    pane also outlives what it runs: when the command exits the pane says so and waits, so a
    detach returns you to the panel rather than deleting it.
    """
    if shell == "powershell":
        # EVERY occupant starts with the reset, whatever it is. A hop or a repoint replaces the
        # pane's process, and the previous occupant (a remote tmux, Claude Code) may have been
        # killed mid-session with mouse reporting on. psmux's own `respawn-pane -k` was measured
        # clearing the pane's modes (2026-10-03), so this guards anything that swaps a slot's
        # process without one: a tmux whose respawn does not, an occupant that turns modes on
        # and is gone before the loop's own end-of-command reset runs.
        start = "$e = [char]27; %s; " % _reset_powershell()
        if not argv:
            if filler:
                return start + ("while ($true) { & { %s }; if (-not $?) { break } }; "
                                "while ($true) { [void](Read-Host) }") % filler
            message = shown(placeholder) or "empty slot"
            return start + "Write-Output %s; while ($true) { [void](Read-Host) }" % _psq(message)
        body = shell_command(argv, shell)
        slot_label = _psq(shown(label) or "this slot")
        # psmux refuses a nested attach on `PSMUX_SESSION` as well as `$TMUX` ("sessions
        # should be nested with care, unset PSMUX_SESSION to force", measured 2026-10-02): with
        # only `$TMUX` cleared, every LOCAL session attached in a panel exited at once.
        #
        # WHEN THE COMMAND ENDS, for any reason, the terminal modes it may have left on are
        # reset BEFORE anything is printed (`RESET_MODES`), and again at the prompt. An ssh that
        # LOST its connection (exit 255, which is ssh's own failure code) reconnects by itself
        # with backoff — 2s doubling to `RECONNECT_MAX_DELAY`, back to 2s after a connection
        # that held for a minute — instead of waiting for an Enter nobody knows to press.
        # Anything else (a clean detach, the session ending) waits for Enter, as before.
        #
        # A LOCAL attach runs with `NESTED_PSMUX_ENV`, or every mouse move over the panel is
        # typed into the session it shows. See there.
        nested = ""
        if _is_local_attach(argv):
            nested = "$env:%s = %s; " % (NESTED_PSMUX_ENV[0], _psq(NESTED_PSMUX_ENV[1]))
        script = ("$e = [char]27; $d = 2; while ($true) { $env:TMUX = $null; "
                  "$env:PSMUX_SESSION = $null; $env:PSMUX_TARGET_SESSION = $null; @NESTED@"
                  "$t0 = Get-Date; @RESET@; @BODY@; $rc = $LASTEXITCODE; @RESET@; "
                  "if (@RECONNECT@ -and $rc -eq 255) { "
                  "if (((Get-Date) - $t0).TotalSeconds -ge 60) { $d = 2 }; Write-Output ''; "
                  "Write-Output ('[{0}: connection lost - reconnecting in {1}s]' -f @LABEL@, $d); "
                  "Start-Sleep -Seconds $d; $d = [Math]::Min($d * 2, @MAX@); continue }; "
                  "$d = 2; Write-Output ''; "
                  "Write-Output ('[{0} exited] Enter to re-enter, or repoint it with: "
                  "eye slot' -f @LABEL@); @RESET@; [void](Read-Host) }")
        return (script.replace("@NESTED@", nested)
                .replace("@BODY@", body).replace("@RESET@", _reset_powershell())
                .replace("@RECONNECT@", "$true" if _is_ssh(argv) else "$false")
                .replace("@MAX@", str(RECONNECT_MAX_DELAY)).replace("@LABEL@", slot_label))

    if not argv:
        start = "%s; " % _reset_posix()
        if filler:
            # `|| break` so a filler that fails does not spin; `exec cat` then holds the pane.
            return start + "while :; do %s || break; done; exec cat" % filler
        message = shown(placeholder) or "empty slot"
        return start + "printf '%%s\\n' %s; exec cat" % _q(message)

    body = " ".join(_q(a) for a in argv)
    label = _q(shown(label) or "this slot")
    # The same reset (at the start of every occupant, and when it ends), reconnect and backoff
    # as the PowerShell loop above. `NESTED_PSMUX_ENV` is not applied: the nested-client defect
    # was measured on psmux, and `SSH_TTY` means something real to a POSIX shell.
    script = ("d=2; while :; do unset TMUX; t0=$(date +%s); @RESET@; @BODY@; rc=$?; @RESET@; "
              "if [ @RECONNECT@ = 1 ] && [ \"$rc\" -eq 255 ]; then "
              "[ $(( $(date +%s) - t0 )) -ge 60 ] && d=2; "
              "printf '\\n[%s: connection lost - reconnecting in %ss]\\n' @LABEL@ \"$d\"; "
              "sleep \"$d\"; d=$((d * 2)); [ \"$d\" -gt @MAX@ ] && d=@MAX@; continue; fi; "
              "d=2; printf '\\n[%s exited] Enter to re-enter, or repoint it with: eye slot\\n' "
              "@LABEL@; @RESET@; read -r _ || exit 0; done")
    return (script.replace("@BODY@", body).replace("@RESET@", _reset_posix())
            .replace("@RECONNECT@", "1" if _is_ssh(argv) else "0")
            .replace("@MAX@", str(RECONNECT_MAX_DELAY)).replace("@LABEL@", label))


def _q(s):
    """Single-quote for /bin/sh. Every pane command is composed here and some of it comes from
    config a human edited, so quoting is not optional."""
    return "'" + str(s).replace("'", "'\"'\"'") + "'"


def _pane_body(layout, slot_id, command, shell="posix"):
    """What a pane actually runs, filling in the placeholder for one that is waiting to have a
    real session JOINED into it.

    A pane awaiting a join is created empty and held open with a legible message until the real
    pane is moved in — created empty rather than running an attach, which is the whole inversion.
    """
    if command is not None:
        return command
    slot = slot_by_id(layout, slot_id) or {}
    return shell_for(None, "slot '%s' — joining %s…" % (slot_id, slot.get("target") or "?"),
                     shell=shell)


NAVIGATOR_SLOT = "navigator"


def resolve_argv(argv, resolve=None):
    """`(argv, note)` with a bare command name replaced by its absolute path.

    TWO PROBLEMS, ONE PLACE. tmux's server environment is whatever it was started with and
    regularly not the login shell's PATH — the same fact `_navigator_bin` exists for — so a pane
    that ran a bare name would fail on exactly the machines where the workspace matters most.
    And a command slot whose tool is simply not installed must cost that PANEL and never the
    build: a `while :; do cockpit-board-tui; …; done` wrapper around a missing binary is a loop
    reprinting `command not found`, which looks like a crash and is not one.

    So an unresolvable name returns `(None, note)` and the caller shows the note instead — one
    line saying which command is missing. A name that already contains a separator is somebody's
    explicit path and is passed through untouched; `resolve=None` disables the whole thing, which
    is what keeps this function out of the way of every existing caller and test.
    """
    if not argv or resolve is None:
        return list(argv or []), ""
    name = str(argv[0])
    # Layouts move with the operator. A POSIX path remains an explicit path
    # when the layout is inspected on Windows, and a Windows path remains one
    # when inspected from Unix; only checking the host separator rewrites the
    # other platform's path as though it were a bare command name.
    if "/" in name or "\\" in name:
        return list(argv), ""
    found = resolve(name)
    if found:
        return [found] + list(argv[1:]), ""
    return None, "%s is not on PATH — this panel needs it installed" % name


def pane_plan(layout, local_node="", fab_bin="fab", navigator_cmd="", eye_bin="",
              resolve=None, shell="posix"):
    """`[(slot_id, shell_command_or_None)]` in pane order. Pure — the layout's whole meaning.

    `None` marks a pane whose content is JOINED rather than spawned (a local session). The caller
    creates the pane empty and moves the real one in; nothing is nested.

    `resolve` is injected rather than imported so this stays pure: the caller knows how to find a
    binary on PATH, and this file stays testable with no filesystem at all.

    THE NAVIGATOR IS A PANE THE LAYOUT ASKS FOR, not a fixture. `"navigator": false` leaves it out
    of the plan entirely, and out of the plan is the only place it can be left out of: every pane
    downstream — the row, the stacks, the titles, the width — is derived from this list, so a
    navigator suppressed anywhere else would be a pane still counted by everything that counts.
    """
    plan = []
    if has_navigator(layout):
        navigator = navigator_cmd or fab_bin
        if shell == "powershell":
            plan.append((NAVIGATOR_SLOT, shell_command([navigator, "agents"], shell)))
        else:
            plan.append((NAVIGATOR_SLOT, "exec %s agents" % _q(navigator)))
    for slot in layout.get("slots") or ():
        if is_local_session_slot(slot, local_node):
            plan.append((slot.get("id"), None))
            continue
        argv = slot_command(slot, local_node)
        placeholder = "slot '%s' has no target yet — set one with: eye slot %s <session>" % (
            slot.get("id"), slot.get("id"))
        label = slot.get("target") or slot.get("id") or "slot"
        filler = shell_command([eye_bin, "fill", slot.get("id")], shell) if eye_bin else ""
        argv, note = resolve_argv(argv, resolve)
        if note:
            # NOT the filler. `eye fill` lists sessions to point a slot at, which is no answer
            # at all to "the tool this panel runs is not installed" — it would offer the operator
            # a menu of the wrong thing.
            placeholder, filler = note, ""
        plan.append((slot.get("id"), shell_for(argv, placeholder, label, filler, shell=shell)))
    return plan


def parse_tmux_version(text):
    """(major, minor) out of `tmux -V` / `psmux -V` text ("tmux 3.4", "tmux next-3.5", "tmux 3.3a",
    "psmux 3.3.8"), or None when there is no number in it. Pure."""
    m = re.search(r"(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def split_size(percent, tmux_version=None):
    """The arguments that give a split `percent` percent, in the one spelling that works.

    `-l N%` since tmux 3.1, and on psmux (where it behaves exactly as `-p N`). `-p N` FAILS on tmux 3.4
    with "size missing" in a window no client is attached to, and a workspace is always built detached
    (the client attaches after), so on 3.4 every split failed and the workspace was its navigator pane
    alone (found 2026-11-29 on Ubuntu 24.04, tmux 3.4; `-l 50%` measured working in the same window).
    Before 3.1 `-l` takes cells only, so `-p` stays for those. An unknown version gets the modern form.
    `tmux_version` is the text of `tmux -V`, an (major, minor) tuple, or None."""
    v = parse_tmux_version(tmux_version) if isinstance(tmux_version, str) else tmux_version
    if v is not None and tuple(v) < (3, 1):
        return ["-p", str(percent)]
    return ["-l", "%s%%" % percent]


def build_commands(layout, width=None, height=None, fab_bin="", local_node="",
                   operator_prefix="", navigator_cmd="", resolve=None, shell="posix", tmux_version=None):
    """Every tmux command needed to CREATE the workspace, as a list of argv. Pure.

    Ordered: create the session with the first pane of the row, split for each of the rest, set
    the workspace's own prefix, even the row, stack whatever sits on top of something, then the
    titles and the key table. Row splits are vertical (side-by-side) which is what "a panel here
    and a panel there" means on a wide terminal; a slot's `size` is its percentage when it
    declares one.

    THE FIRST PANE IS THE FIRST ROW ENTRY, NOT `plan[0]`, and the difference only shows up on a
    layout with `"navigator": false`. While the navigator was unconditional it was always both —
    always present, never stacked — so `new-session` could take `plan[0]` and every stack could be
    measured from the pane after it. Drop the navigator from a layout whose first slot is the
    stacked board (the operator's is) and `plan[0]` becomes a pane that must not be created yet: it is
    split off its target LAST, and creating the session with it would put the board where the
    Conductor goes and then split the board again. Taking the row's own head fixes both cases with
    one list, and leaves the navigator build byte-identical.
    """
    plan = pane_plan(layout, local_node=local_node, fab_bin=fab_bin or "eye",
                     navigator_cmd=navigator_cmd, eye_bin=fab_bin, resolve=resolve, shell=shell)
    if not plan:
        return []
    # Does any slot nest another tmux? Only a REMOTE session does; that is what decides whether
    # the prefix must be moved out of the way.
    nested = any(slot.get("kind") == SLOT_SESSION and slot.get("target")
                 and not is_local_session_slot(slot, local_node)
                 for slot in (layout.get("slots") or ()))
    session = layout.get("session") or DEFAULT_SESSION
    out = []

    # THE ROW IS WORKED OUT FIRST, before a single pane is created. A stacked slot is not part of
    # it — see the stacking block below for why it cannot be, and why it has to come after
    # `even-horizontal`.
    stacked = stacked_slots(layout)
    skip = {s.get("id") for s in stacked}
    row = [(sid, cmd) for sid, cmd in plan if sid not in skip]
    if not row:
        # Everything in this layout stacks on something that is not here to be stacked on. There
        # is no pane to create the session with, and a session created with a stacked slot is the
        # arrangement the docstring above refuses to build.
        return []

    first_id, first_cmd = row[0]
    new = ["tmux", "new-session", "-d", "-s", session]
    if width:
        new += ["-x", str(width)]
    if height:
        new += ["-y", str(height)]
    first_body = _pane_body(layout, first_id, first_cmd, shell=shell)
    if shell == "powershell":
        # psmux's warm-server new-session path can refuse a direct argv even
        # though respawn-pane accepts the identical argv. Claim the pane with
        # its default shell, then replace that shell in place.
        out.append(new)
        out.append(["tmux", "respawn-pane", "-k", "-t", session] +
                   pane_arguments(first_body, shell))
    else:
        new += pane_arguments(first_body, shell)
        out.append(new)
    out.append(["tmux", "set-option", "-t", session, NS + "-slot", first_id])
    out.append(["tmux", "set-option", "-t", session, LEGACY_NS + "-slot", first_id])

    # SPLIT THE ACTIVE PANE, never a numbered one. Window and pane numbering are user
    # configuration — the operator's tmux sets `pane-base-index 1` — so a hardcoded `session:0.0`
    # addresses a pane that does not exist and every split silently fails, leaving a
    # "workspace" of one pane. Targeting the session alone means the ACTIVE pane, and tmux makes
    # each new pane active, so successive splits chain across the row without anyone counting.
    # THE ROW IS BUILT FIRST AND ALONE; its head is already the session's one pane.
    for slot_id, command in row[1:]:
        split = ["tmux", "split-window", "-h", "-t", session]
        slot = slot_by_id(layout, slot_id) or {}
        if slot.get("size"):
            split += split_size(slot["size"], tmux_version)
        split += pane_arguments(_pane_body(layout, slot_id, command, shell=shell), shell)
        out.append(split)

    # WHICH KEY IS THE WORKSPACE'S PREFIX — still only moved when something is actually nested.
    #
    # Under the wrapping design every pane nested a `tmux attach`, so the workspace HAD to take a
    # different prefix or it would eat every press aimed at the agent. Driving tmux removes that:
    # a local session is a moved pane in the operator's own tmux, one layer, one prefix — and
    # changing WHICH KEY it is would be a gratuitous break of the muscle memory the parity bar
    # exists to protect. The operator's prefix is C-a; a workspace that silently made it C-b would fail
    # the bar in the same way a swallowed keystroke does.
    #
    # A REMOTE slot is still a nested attach (to another host's tmux), and there the two layers do
    # compete, so the derived prefix applies exactly then and not otherwise.
    prefix = (layout.get("prefix") or DEFAULT_PREFIX) if nested else ""

    # THE SESSION'S `prefix` OPTION IS SET TO `None`, AND THE KEY IS BOUND IN eye's OWN TABLE
    # INSTEAD. This looks like it contradicts the paragraph above and does not: the KEY does not
    # move. What moves is which table catches it first, and that is the only lever tmux gives.
    #
    # MEASURED ON TMUX 3.6a (isolated socket, real pty, `-f /dev/null`): the session's prefix
    # option PREEMPTS the session's key-table. tmux checks "is this key the prefix?" before it
    # looks the key up at all, and on a match forces the client into the SERVER-GLOBAL `prefix`
    # table. So while `prefix` is `C-a`, a `bind-key -T eye C-a …` is dead code that never
    # fires — which is exactly what the previous version of this block was, harmlessly, because
    # it bound C-a to the same thing tmux was already doing.
    #
    # It stops being harmless the moment eye needs `C-a j` to mean something of its own. The
    # global `prefix` table binds `j` to a `display-popup` picker that ends in `switch-client`,
    # which yanks the whole client out of the workspace; eye cannot change that binding, because
    # `prefix` is server-global and CONTRACT §3.1 forbids writing to it — the operator still wants the
    # old picker everywhere else.
    #
    # Setting the option to `None` ON THIS SESSION ONLY removes the preemption, so the key lands
    # in eye's table and eye decides what it means. `prefix2` too: it is a second prefix key
    # with the same preemption. Both are session options addressed with `-t <session>`, never
    # `-g` — the same discipline as `mouse on` and `pane-border-status`.
    #
    # Verified end to end on the probe: `C-a j` opens eye's picker, `C-a c` still makes a
    # window, `C-a Left` still moves a pane and still REPEATS. See PREFIX_TABLE below for how.
    #
    # AND ONLY WHERE THE OPTION IS ACTUALLY HONOURED. psmux accepts both of these with rc=0 and
    # keeps the old `prefix` anyway — `show-options -t <session> prefix` still reports `C-b`
    # afterwards (measured 2026-09-25; `PREFIX_PATH_SHELLS` carries the full list). A command
    # that reports success and does nothing is the worst shape of all for this particular option,
    # because everything downstream of it here is written on the assumption that it took: eye
    # would go on to bind a whole prefix path into a table the prefix never reaches. So the
    # option is not sent where it is a no-op, and the path it enables is not built there either.
    if shell in PREFIX_PATH_SHELLS:
        out.append(["tmux", "set-option", "-t", session, "prefix", "None"])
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
    # Even the panes out; the navigator's fixed width is applied by the caller, which can
    # resolve its pane ID. Addressing it as `<session>.0` here looked obvious and was wrong for
    # the second time today: `pane-base-index 1` means pane 0 does not exist and the resize
    # silently does nothing, leaving the navigator with 150 columns and the conversation with 49.
    if len(row) > 1:
        out.append(["tmux", "select-layout", "-t", session, "even-horizontal"])

    # ===== SLOTS THAT SIT ON TOP OF OTHER SLOTS ==============================
    #
    # The operator's ask: the board goes in the TOP HALF of the Conductor's column, not in a fourth
    # column of its own. THE MECHANISM IS A `-b -v` SPLIT OF AN ALREADY-BUILT ROW PANE, applied
    # last, and each of those three words was forced by something:
    #
    #   `-v`, LAST.   The obvious version — split the column vertically at the moment its pane is
    #                 created — does not work, because the NEXT `-h` split then splits the bottom
    #                 half instead of the whole row, and the panel after the stacked one comes out
    #                 half height. The row has to be finished before anything is stacked on it.
    #
    #   AFTER `even-horizontal`. That layout puts every pane in one row BY DEFINITION, so running
    #   it after a stack would flatten the column straight back out. It is still wanted — it is
    #   what makes the row even — so it runs while the row is still only a row. Everything else
    #   that re-evens (cli's `_repoint`, after a join) has to ask `has_stack` first, for exactly
    #   this reason.
    #
    #   `select-pane -L`, NOT A PANE NUMBER. To split the pane in the middle of the row we have to
    #   be standing on it, and the active pane after the row is the rightmost one. Addressing the
    #   target as `<session>.N` is the mistake this file has already made twice — `pane-base-index`
    #   is user configuration, the operator's is 1, and a numbered target silently addresses nothing.
    #   Directional movement has no such assumption: N presses left from the right-hand end of a
    #   row of full-height panes lands on the Nth pane from the right, whatever anyone numbered
    #   them.
    #
    # RIGHT TO LEFT, which is the one ordering that stays true. Each stack turns a full-height
    # column into two half-height panes, and moving `-L` ACROSS one of those is ambiguous — tmux
    # would have to pick which half. Working from the right means every column crossed on the way
    # to the next target is still whole.
    #
    # The new pane lands BEFORE its target in tmux's pane list (that is what `-b` means), which is
    # why `_place_stacks` puts the slot immediately before its target in the layout: the two
    # orders agree, and every `pane_index` lookup downstream keeps working untouched.
    #
    # THE ROW IS INDEXED FROM ITS OWN HEAD, which is pane 0 whether that pane is the navigator or
    # the first slot of a layout that has none. Counting from the pane AFTER the navigator worked
    # only while there was always a navigator to count from: with `"navigator": false` the board's
    # target is the row's head, which such a count leaves out of the map entirely, and a stack
    # whose target is not in the map is silently dropped — the board simply never appearing.
    if stacked:
        bodies = dict(plan)
        at = {sid: i for i, (sid, _cmd) in enumerate(row)}
        active = len(row) - 1
        if shell == "powershell":
            # tmux leaves the rightmost split active; psmux restores the FIRST pane after
            # select-layout. Walk to the right edge without relying on pane numbers before
            # applying the right-to-left stack.
            #
            # `len(row) - 1`, NOT `len(row)`, because `select-pane -R` WRAPS. From the first
            # pane of a two-pane row, two moves went left -> right -> wrap -> left and landed
            # back where it started, so every stack was built on the wrong column: the board
            # ended up under the Conductor on the left while Hop held the whole right side.
            # Measured on the Windows machine 2026-09-26 — `%1 conductor at(0,0)`, `%4 board at(0,35)`,
            # `%3 hop 60x59 at(60,0)` — which is the arrangement mirrored, not a resize.
            #
            # One move short of a full lap is the only count that lands on the last pane from a
            # known start and cannot wrap past it.
            for _ in range(max(0, len(row) - 1)):
                out.append(["tmux", "select-pane", "-t", session, "-R"])
        for slot in sorted(stacked, key=lambda s: -at.get(s["stack"]["over"], -1)):
            over = at.get(slot["stack"]["over"])
            if over is None:
                continue
            for _ in range(max(0, active - over)):
                out.append(["tmux", "select-pane", "-t", session, "-L"])
            split = ["tmux", "split-window", "-b", "-v", "-t", session]
            if slot["stack"].get("size"):
                # THE PERCENTAGE IS INVERTED ON psmux, and silently. tmux gives the NEW pane
                # `-p N`; psmux gives N to the pane being SPLIT and the remainder to the new
                # one. Measured on 3.3.8 in a 40-row window: `-b -v -p 25` produced 28/9 and
                # `-b -v -p 75` produced 8/29 — so a board asked for 25% of the column came
                # back holding three quarters of it. `-l 25%` behaves identically, so this is
                # not a deprecated-flag problem and switching to `-l` would not fix it.
                size = slot["stack"]["size"]
                if shell == "powershell":
                    size = 100 - int(size)
                split += split_size(size, tmux_version)
            split += pane_arguments(
                _pane_body(layout, slot.get("id"), bodies.get(slot.get("id")), shell=shell),
                shell)
            out.append(split)
            active = over

    # PANE TITLES BY SLOT, not by whatever the pane happens to be running. The operator's first run
    # showed `2 cat` and `3 cat` across the borders — the placeholder command leaking into the
    # UI, naming the implementation instead of the thing. Titles come from the layout, and the
    # border is enabled for THIS WINDOW only (`-w -t <session>`), never globally: a server-wide
    # `pane-border-status` would put borders on every session on the machine, which is the same
    # class of mistake as `bind-key -n`.
    out.append(["tmux", "set-option", "-w", "-t", session, "pane-border-status", "top"])
    # The border shows the SLOT's label and, when the pane has a title of its own, that too.
    # A borrowed agent pane carries a live title — Claude Code sets it to what the conversation is
    # currently doing — which is more useful than any static name, but on its own it loses which
    # PANEL you are looking at. Composing both keeps the operator's ask (the slot/target name is always
    # visible) without throwing away the better information the agent volunteers.
    border_format = " #{pane_title} " if shell == "powershell" else (
        # Read the current label, falling back to the legacy one for a pane an older
        # build stamped. tmux's own conditional does the fallback: no second call.
        " #{?#{@mindseye-label},#{@mindseye-label},#{@perch-label}}"
        "#{?pane_title, · #{pane_title},} ")
    out.append(["tmux", "set-option", "-w", "-t", session, "pane-border-format",
                border_format])

    # MOUSE ON, AND SESSION-SCOPED — `-t <session>`, never `-g`.
    #
    # The Conductor turned this on live with `-g` and it worked, which is why it is worth being
    # explicit about the trade rather than copying the line. `mouse` is a session option, so `-g`
    # sets the default for EVERY session on the server: fifteen live Claude conversations would
    # silently change how selection and copy behave, and terminal-native drag-select — the thing
    # most people reach for without thinking — becomes tmux's selection instead of the terminal's.
    # That is a change to sessions nobody asked to change, and it is the same shape of mistake as
    # `bind-key -n` and a server-wide `pane-border-status`.
    #
    # Scoped here it survives a rebuild (this runs on every build) and stops at the workspace's
    # edge. The cost, stated: a session the operator opens outside eye has no mouse unless they turn it
    # on themselves, which is exactly the status quo it started from.
    out.append(["tmux", "set-option", "-t", session, "mouse", "on"])

    # NOTHING AT ALL WHERE NOTHING CAN FIRE. `KEY_TABLE_SHELLS` carries the measurement; the
    # short version is that psmux never consults a session's `key-table`, so every binding below
    # would be registered, readable back from `list-keys`, and dead. Five advertised chords that
    # silently do nothing is a worse failure than no chords, because the operator cannot tell it
    # from their own mistake — which is exactly how this went unnoticed since the cutover.
    if fab_bin and shell in KEY_TABLE_SHELLS:
        if shell == "powershell":
            hop = powershell_invocation(shell_command([fab_bin, "hop"], shell))
            hop_prev = powershell_invocation(
                shell_command([fab_bin, "hop", "--prev"], shell))
            pick = powershell_invocation(shell_command([fab_bin, "pick", "hop"], shell))
            focus_pinned = powershell_invocation(
                shell_command([fab_bin, "focus", "pinned"], shell))
        else:
            hop = "%s hop" % _q(fab_bin)
            hop_prev = "%s hop --prev" % _q(fab_bin)
            pick = "%s pick hop" % _q(fab_bin)
            focus_pinned = "%s focus pinned" % _q(fab_bin)
        out.append(["tmux", "bind-key", "-T", KEY_TABLE, HOP_NEXT_KEY, "run-shell",
                    hop])
        out.append(["tmux", "bind-key", "-T", KEY_TABLE, HOP_PREV_KEY, "run-shell",
                    hop_prev])
        # ===== THE PREFIX PATH, AND WHY IT NEEDS A SECOND PRIVATE TABLE ==================
        #
        # The prefix key now arrives in eye's own table (the `prefix None` block above says
        # why). It leads to `eye-prefix`, a table eye owns, holding exactly one binding of
        # its own — the picker — plus a catch-all that hands every OTHER key to the global
        # prefix table as if eye were not here.
        #
        # THE CATCH-ALL IS THE WHOLE TRICK, and it is a real tmux mechanism rather than a
        # workaround. `Any` matches any key not otherwise bound in the table. `send-keys -K`
        # sends a key TO THE CLIENT, so it is looked up in the client's key table rather than
        # typed into the pane — and, per tmux(1), "if no keys are given and the command is bound
        # to a key, then that key is used", so the catch-all forwards whatever was actually
        # pressed. Preceded by `switch-client -T prefix`, the key is re-dispatched through the
        # SERVER-GLOBAL prefix table: every one of the operator's own bindings fires, unchanged,
        # from a table eye has not written a byte into.
        #
        # WHAT WAS REJECTED, so nobody re-derives it. tmux does NOT fall through from a private
        # table to `prefix` on its own — an unmatched key falls back to the session's DEFAULT
        # table (ours) and then to the pane, which would have silently eaten `C-a c`, `C-a d` and
        # every other binding the operator has. The alternative was to CLONE `list-keys -T prefix` into
        # `eye-prefix` at build time: 92 bindings on this machine, re-parsed out of tmux's own
        # output, stale the moment they edit ~/.tmux.conf, and wrong in a way nobody would notice
        # for weeks. One `Any` binding is the smaller and the truer thing.
        #
        # THE COST, stated: a key pressed after the prefix inside eye takes one extra trip
        # through tmux's command queue. Repeat (`-r`) bindings still repeat — measured.
        if shell in PREFIX_PATH_SHELLS:
            prefix_key = prefix or operator_prefix or DEFAULT_PREFIX
            out.append(["tmux", "bind-key", "-T", KEY_TABLE, prefix_key,
                        "switch-client", "-T", PREFIX_TABLE])
            out.append(["tmux", "bind-key", "-T", PREFIX_TABLE, PICK_KEY, "display-popup", "-E",
                        "-w", PICK_POPUP_WIDTH, "-h", PICK_POPUP_HEIGHT,
                        pick])
            out.append(["tmux", "bind-key", "-T", PREFIX_TABLE, "c", "run-shell",
                        focus_pinned])
            out.append(["tmux", "bind-key", "-T", PREFIX_TABLE, "Any",
                        "switch-client", "-T", "prefix", SEP, "send-keys", "-K"])
            # THE MOUSE BINDINGS GO IN THE SAME PRIVATE TABLE, and they are here rather than
            # beside `set-option mouse on` for one reason: pointing `key-table` at this table is
            # what DELETED the mouse, so the replacements belong in the same block as the thing
            # that deleted them. Without `fab_bin` no key table is set, root's own defaults still
            # apply, and re-binding them here would be binding over something that already works.
            #
            # They are inside this branch for a second reason, which is not the same one. Every
            # binding in `MOUSE_BINDINGS` is TWO commands (`select-pane -t =` then `send-keys -M`,
            # so the pane takes focus AND the agent still gets its own click), and psmux keeps
            # only the first — measured, `PREFIX_PATH_SHELLS`. Emitting them there would focus the
            # pane and then SWALLOW the click, which is strictly worse than psmux's own
            # option-driven mouse handling that `set-option mouse on` above already turned on.
            for key, command in MOUSE_BINDINGS:
                out.append(["tmux", "bind-key", "-T", KEY_TABLE, key] + list(command))
        else:
            # NO PREFIX PATH HERE, SO THE THREE VERBS BECOME THREE CHORDS. Same commands, same
            # private table as the hop keys, one command each — the only binding shape this
            # substrate actually keeps. The prefix is left completely alone: psmux's own `C-b c`
            # still makes a window and `C-b [` still enters copy mode, exactly as they do outside
            # eye, which is the §5.2 answer (a thing that behaves identically on a direct attach
            # is not a parity failure). What eye must not do is ADVERTISE `C-b j` and then not
            # deliver it, which is what the code this replaces did.
            out.append(["tmux", "bind-key", "-T", KEY_TABLE, DIRECT_PICK_KEY,
                        "display-popup", "-E", "-w", PICK_POPUP_WIDTH, "-h", PICK_POPUP_HEIGHT,
                        pick])
            out.append(["tmux", "bind-key", "-T", KEY_TABLE, DIRECT_PINNED_KEY, "run-shell",
                        focus_pinned])

        # NO `send-prefix` ESCAPE HATCH, deliberately. The obvious nested-tmux convention is to
        # bind `<prefix> <prefix>` to forward one press inward — but that binding lives in the
        # `prefix` key table, which is SERVER-GLOBAL, so adding it would change the meaning of a
        # key in every one of the operator's sessions. That is the same mistake as `bind-key -n`,
        # one table over.
        #
        # It is also unnecessary here: `choose_prefix` guarantees the workspace's prefix DIFFERS
        # from the inner sessions', and the workspace's key table binds only the hop keys and its
        # own prefix. The inner prefix is not in that table, so it passes straight through to the
        # pane and reaches the session's own tmux untouched. Parity is preserved by not
        # intercepting the key, which is better than intercepting it and forwarding it back.
        out.append(["tmux", "set-option", "-t", session, "key-table", KEY_TABLE])
    return out


def respawn_command(pane_target, argv, placeholder="", label="", filler="", shell="posix"):
    """The tmux command that repoints ONE pane at something else, without disturbing the rest.

    `respawn-pane -k` replaces what a pane runs IN PLACE, so the layout's geometry — the thing
    The operator arranged — survives a hop. Rebuilding the session would reset every pane to a default
    size and lose the arrangement, which is the one thing a persistent workspace must not do.

    `pane_target` is a tmux PANE ID (`%12`), resolved by the caller. Not an index: pane numbering
    is user configuration (`pane-base-index`) and a pane id is stable for the life of the pane,
    so a hop cannot land on the wrong panel because of someone's `.tmux.conf`.
    """
    if not pane_target:
        return None
    command = ["tmux", "respawn-pane", "-k", "-t", pane_target]
    return command + pane_arguments(
        shell_for(argv, placeholder, label, filler, shell=shell), shell)


def spawn_beside_command(pane_target, argv, placeholder="", label="", filler="",
                         shell="posix"):
    """A command slot's argv in a NEW pane beside `pane_target`, for when the pane being replaced
    is a BORROWED conversation.

    `respawn-pane -k` is the right tool for an ordinary pane and a conversation-killer for this
    one: `-k` kills what the pane is running, and what a borrowed pane is running IS the agent
    (CONTRACT §2.1). Pointing a session slot at a command — `eye slot hop --cmd vim notes.md`
    while hop holds a live Claude — would therefore have destroyed the conversation.

    So the command is spawned BESIDE the borrowed pane and the borrowed pane is then released
    home, which is the same two-step the session path uses and for the same reason: the pane that
    is leaving must not leave before the pane that replaces it has arrived, or the layout has a
    hole in it and a failure has nowhere to fall back to.
    """
    if not pane_target:
        return None
    command = ["tmux", "split-window", "-h", "-t", pane_target]
    return command + pane_arguments(
        shell_for(argv, placeholder, label, filler, shell=shell), shell)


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


# ----- the pick list (pure) -------------------------------------------------
#
# What `eye pick` shows, worked out with no curses, no tmux and no fabric — the same seam that
# let the layout be verified before a pane ever existed. The picker's UI is a hundred lines of
# stdlib curses in `pick.py`; everything that DECIDES what is in the list is here.
#
# TWO SOURCES, ONE LIST. The local tmux server knows what is running on this machine, including
# the sessions the operator started by hand that the fabric has never heard of. `fab sessions --json`
# knows what the FABRIC has: the same machine's managed sessions plus every other node's. Neither
# is a superset, so the list is the merge — and the merge is where the marks come from, because
# the interesting facts are exactly the ones one source has and the other does not.
#
# A BROKEN ENRICHMENT NEVER BREAKS THE BASE. `fab` absent, `fab` erroring, `fab` printing
# something this does not recognise: each yields no fabric rows and a local-only list. The
# picker's job is to put a session in a panel, and it can still do that with tmux alone.


def _cell(value):
    """One cell of `fab`'s table, with its "nothing here" rendering turned back into nothing.

    `fab` prints `-` for an empty column because a blank cell in an aligned table reads as a bug.
    Carrying that dash into a merge would make "no project" beat a real project name from the
    other source, which is the wrong way round.
    """
    text = str(value or "").strip()
    return "" if text == "-" else text


#: `fab sessions` STATE values that mean no tmux session is there to attach to. The bus keeps
#: every session it ever saw; these are the ones that finished, or never started.
UNOPENABLE_STATES = ("ended", "refused", "envelope-refused", "unassigned")


def fabric_rows(payload):
    """Pick rows from a parsed `fab sessions --json` document. Pure and total.

    Total because the input is another program's output: a `fab` that has changed its columns, a
    `fab` that printed a warning first, a `fab` from a different release. Anything unrecognised
    yields fewer rows, never an exception — see the note above about enrichment.

    `id` is `<runner>/<name>` and is used as the fallback for both fields, because it is the one
    part of the document that is structural rather than presentational.
    """
    rows = []
    if not isinstance(payload, dict):
        return rows
    for entry in (payload.get("rows") or []):
        if not isinstance(entry, dict):
            continue
        cells = entry.get("cells")
        cells = cells if isinstance(cells, dict) else {}
        ident = str(entry.get("id") or "")
        name = _cell(cells.get("NAME")) or (ident.rsplit("/", 1)[-1] if ident else "")
        if not name:
            continue
        node = _cell(cells.get("RUNNER"))
        if not node and "/" in ident:
            node = ident.split("/", 1)[0]
        rows.append({
            "name": name,
            "node": node,
            "agent": "",
            "project": _cell(cells.get("PROJECT")),
            "state": _cell(cells.get("STATE")),
            "socket": "",
        })
    return rows


def snoozed_names(payload):
    """The session names of snoozed projects from a `fab sessions --json` document (its
    top-level `snoozed` list). Pure and total: anything else is the empty set."""
    names = payload.get("snoozed") if isinstance(payload, dict) else None
    return frozenset(n for n in (names or ()) if isinstance(n, str) and n)


def without_snoozed(rows, snoozed, show_all=False):
    """`rows` minus those named in `snoozed`, unless `show_all`. Pure."""
    if show_all or not snoozed:
        return list(rows)
    return [r for r in rows if r.get("name") not in snoozed]


#: The agents the hop list is for, as Galaxy Brain's observer names them.
AGENT_NAMES = ("claude", "codex")


def is_live_agent(row):
    """True when a merged row is a LIVE AGENT session: what `eye pick` lists by default. Pure.

    LIVE MEANS CONFIRMED, NOT BELIEVED. Two things confirm a session: this machine's tmux listing
    it (`source` local or both, on a row that is not remote), or `live: confirmed` — the index's
    word (`stem-sessions --json`) that a runner's own listing had it, or the fleet host's tmux
    did. A bus record alone (`believed`, an activity-only row, a `fab sessions` row) is a claim
    the index never checked, and `unconfirmed-gone` is one it checked and found false.

    AGENT MEANS NOT RULED OUT BY SOMEONE WHO LOOKED. `claude`/`codex` from the observer is an
    agent. An EMPTY agent (or `unknown`) is a row nobody could classify — every remote row, and
    every local row on Windows, where the observer has no `ps` — and the index's confirmation
    is required instead of a tmux listing, so the Windows list is the index's list rather than
    "every psmux session". `shell` is the observer having looked and seen no agent.
    """
    row = row or {}
    agent = str(row.get("agent") or "")
    confirmed = row.get("live") == "confirmed"
    if agent in AGENT_NAMES:
        listed = row.get("source") in ("local", "both") and not row.get("remote")
        return listed or confirmed
    if agent in ("", "unknown"):
        return confirmed
    return False


#: The index's `source` for a row an adapter READ on its host (brainstem's `stem-sessions`:
#: a fleet-worker VM's pane, a Windows runner's psmux pane).
OBSERVED_SOURCE = "observed"


def relay_problem(relay):
    """Why a `mindseye-relays.json` entry cannot be used, or "" when it can. Pure.

    An entry is `{"via": "<node>", "command": ["<argv>", ...]}`: `via` a node eye has an address
    for (the fleet host), `command` the argv that, run THERE, reaches the target host and runs one
    more argument, the far tmux command, on it (a wrapper such as `fleet-worker ssh <node> -tt`).
    An optional `"typing": true` lets the JUMP attach without `-r` (`relay_attach_argv`); it must be
    a JSON boolean, and anything else makes the whole entry unusable rather than read as yes.
    """
    if not isinstance(relay, dict):
        return "not an object"
    via = relay.get("via")
    if not isinstance(via, str) or not via or via.startswith("-") or any(c.isspace() for c in via):
        return "via is not a node name"
    command = relay.get("command")
    if not isinstance(command, list) or not command \
            or not all(isinstance(part, str) and part for part in command):
        return "command is not a non-empty list of non-empty strings"
    if "typing" in relay and not isinstance(relay["typing"], bool):
        return "typing is not true or false"
    return ""


def _sq(part):
    """POSIX single quoting that NEVER emits a double quote: `'` becomes `'\\''`. `shlex.quote`
    writes `'"'"'`, and on Windows that `"` meets PowerShell 5.1 (which does not escape an
    embedded quote in a native argument) and then ssh.exe's CRT parser (which strips it), and the
    quoting collapses. Single quotes and backslashes pass both untouched."""
    return "'" + str(part).replace("'", "'\\''") + "'"


def relay_attach_argv(via_host, relay, target, socket="", typing=False):
    """The argv that shows `target` READ-ONLY on a host eye reaches only through a relay, or None
    when the name (or socket) is not one eye will pass through a relay. Pure.

    `ssh -t <via_host> <relay command...> 'tmux attach -r -t =<target>'`. READ-ONLY BY DEFAULT:
    tmux's read-only client ignores every key but detach and switch, so the pane can be watched
    and never typed into. Typing into a lane through the relay's key is an access grant (the
    operator granted it for the jump on card effcf5), so `-r` is dropped only when BOTH say so:
    the caller passes `typing=True` (only the jump does; a panel never types) AND the operator's
    entry carries `"typing": true` (the JSON boolean, nothing truthy). Either one alone is `-r`.

    QUOTED TWICE, because two shells parse it: the far tmux command is ONE argument to the relay,
    quoted for the TARGET host's shell, then the relay's whole argv is quoted for the VIA host's.

    AND THE NAME IS CHECKED FIRST, because on Windows a third and fourth parser sit in front of
    those shells (PowerShell 5.1, then ssh.exe's CRT) that no POSIX quoting survives intact if it
    contains a double quote (the security review's B1: `q"; touch /tmp/p3; "` ran on the via host). So a target
    or socket that is not a plain name (`remote_name_problem`, the one rule for every command
    eye sends to another host) is refused, every layer is quoted with `_sq`, and an argv
    that would still carry a `"` anywhere (an operator's command part) is refused too.
    """
    if remote_name_problem(target, socket):
        return None
    read_only = not (typing is True and relay.get("typing") is True)
    inner = ["tmux"] + (["-L", socket] if socket else []) + ["attach"] \
        + (["-r"] if read_only else []) + ["-t", "=%s" % target]
    far = " ".join(_sq(part) for part in inner)
    return _no_double_quote(
        ssh_argv(via_host, " ".join(_sq(part) for part in list(relay["command"]) + [far])))


def mark_read_only(rows, host_for):
    """`rows`, with `read_only: True` on every remote OBSERVED row whose node `host_for` gives
    no address. Pure apart from `host_for`. Such a row is a live session (an adapter read its
    pane on its last pass) on a host this machine has no ssh path to, a fleet-worker VM: it is
    listed, says read-only, and is never opened (`pick_line`, cli `_refuse_read_only`)."""
    out = []
    for row in rows or ():
        row = dict(row)
        if row.get("remote") and row.get("index_source") == OBSERVED_SOURCE \
                and not host_for(row.get("node") or ""):
            row["read_only"] = True
        out.append(row)
    return out


def merge_sessions(local, fabric, workspace_session="", borrowed=None, local_node=""):
    """The picker's rows: local tmux merged with the fabric's, deduped by name. Pure and total.

    `local` and `fabric` are lists of plain dicts (`name`, and optionally `node`, `agent`,
    `project`, `state`, `socket`, and from the index `live` and `index_source`). `borrowed`
    maps a session name to the SLOT it is currently borrowed into.

    THE WORKSPACE ITSELF IS NEVER OFFERED. Borrowing a pane out of the session eye is composing
    would move a panel into itself — at best the layout eats its own navigator, at worst the pane
    running the picker is the one being moved while it is asking the question.

    A SESSION ALREADY BORROWED IS LISTED, AND MARKED. Hiding it would be the tidier list and the
    wrong one: "where is orchard?" is the question the picker is open to answer, and the answer
    "in the pinned panel, two panels left" is a better one than silence. Choosing it again is
    then a no-op the repoint recognises rather than a mystery.

    LOCAL FACTS WIN ON A COLLISION. The observer walked the process tree and knows the pane is
    running `claude`; `fab sessions` knows the bus record. Where both describe one session, the
    local answer is the more specific one and the fabric fills only what it left empty — except
    `node`, which the fabric knows and tmux cannot.

    A REMOTE SESSION IS KEYED BY ITS NODE TOO. Names are unique per tmux server, not per fleet:
    fabric, the Windows machine and the laptop each run a `conductor`. Deduping by name alone folded
    fabric's into the laptop's local one and made it unpickable.

    A FABRIC ROW THAT CANNOT BE OPENED IS NOT OFFERED. `ended`, `refused` and friends are bus
    history; choosing one would run `ssh -t ... tmux attach` at a session that is not there. Local
    tmux rows are never dropped this way — tmux listing a session is proof it exists.
    """
    borrowed = borrowed or {}
    order = []
    by_name = {}

    def _add(entry, source):
        name = str((entry or {}).get("name") or "").strip()
        node = str((entry or {}).get("node") or "")
        remote = bool(node and local_node and node != local_node)
        if not name or (name == workspace_session and not remote):
            return
        key = "%s/%s" % (node, name) if remote else name
        row = by_name.get(key)
        if row is None and source == "fabric" and \
                str((entry or {}).get("state") or "") in UNOPENABLE_STATES:
            return
        if row is None:
            row = {"name": name, "node": "", "agent": "", "project": "", "state": "",
                   "socket": "", "live": "", "index_source": "", "source": source}
            by_name[key] = row
            order.append(key)
        else:
            row["source"] = "both" if row["source"] != source else source
        for field in ("node", "agent", "project", "state", "socket", "live", "index_source"):
            if not row.get(field):
                row[field] = str((entry or {}).get(field) or "")
        # THE INDEX'S STATE WINS: the bus-folded index (`stem-sessions`) is the fleet's word on
        # what a session is doing (started, confirmed...), where the local observer's
        # running/attached only says a tmux client is or is not on it. No daemon is needed: the
        # index is a file the bus keeps. A row the index does not know keeps the observer's.
        if source == "fabric" and (entry or {}).get("state"):
            row["state"] = str(entry["state"])

    for entry in (local or ()):
        _add(entry, "local")
    for entry in (fabric or ()):
        _add(entry, "fabric")

    rows = []
    for name in order:
        row = by_name[name]
        node = row.get("node") or ""
        row["remote"] = bool(node and local_node and node != local_node)
        row["slot"] = str(borrowed.get(name) or "")
        rows.append(row)
    # Local first, agents before shells, then by name. The picker opens on the first row and the
    # row the operator wants is almost always a local conversation.
    rows.sort(key=lambda r: (r["remote"], r["agent"] not in ("claude", "codex"), r["name"]))
    return rows


def shown(text, limit=0):
    """`text` as it may be PRINTED: every character a terminal could act on rather than draw
    (control characters, ESC, the C1 range, bidi overrides, zero-width and other format
    characters, line and paragraph separators: whatever `str.isprintable` refuses) becomes
    `?`, and with a `limit` the result is cut to it with an ellipsis. Pure.

    Session names, node names, labels and projects come off the bus, from whoever reported
    the session. Printed raw, one holding an escape sequence would be obeyed by the
    operator's terminal."""
    text = "".join(c if c.isprintable() else "?" for c in str("" if text is None else text))
    return text if not limit or len(text) <= limit else text[:max(0, limit - 1)] + "…"


def _clip(text, width):
    return shown(text or "", width)


def pick_line(row):
    """One row of the picker, as text. Pure — which is what makes `eye pick --list-only` and
    the curses list the same list rather than two renderings that drift.

        orchard              claude  started   orchard        laptop             · in hop
        pilot-probe            -       -         -                host-b (remote)

    The third column is the session's STATE: the index's word (`stem-sessions`: started, ...) when
    it has one, else the local observer's (running, attached). Nothing known: `remote` for a
    session on another runner (this machine cannot read its pane), `-` for a local one.

    The trailing mark is the whole reason the merge exists: `· in <slot>` says this conversation
    is already in the workspace and where, and `(remote)` says choosing it will run `ssh -t`
    rather than move a pane, because a pane on another machine cannot be moved. `(read-only)`
    (`mark_read_only`) is a session on a host eye has no address for: listed, not opened.
    """
    row = row or {}
    where = row.get("node") or "-"
    if row.get("read_only"):
        # the host in full, then what choosing it can do: it is listed, never opened
        where = "%s (read-only)" % _clip(where, 18)
    elif row.get("remote"):
        where = _clip("%s (remote)" % where, 18)
    else:
        where = _clip(where, 18)
    line = "%-18s %-6s %-13s %-9s %-18s" % (_clip(row.get("name"), 18),
                                            _clip(row.get("agent") or "-", 6),
                                            _clip(row.get("state") or
                                                  ("remote" if row.get("remote") else "-"), 13),
                                            _clip(row.get("project") or "-", 9),
                                            where)
    if row.get("slot"):
        line += " · in %s" % shown(row["slot"], 32)
    return line.rstrip()


# ----- persistence ----------------------------------------------------------


def layout_path(path=None):
    """Where the layout is WRITTEN, and where it is looked for first."""
    return path or os.path.join(state_home(), LAYOUT_FILENAME)


def legacy_layout_path():
    """The pre-migration name, read only when the live one is absent. See `LAYOUT_FILENAME`."""
    return os.path.join(state_home(), LEGACY_LAYOUT_FILENAME)


def read_layout(path=None):
    """The saved layout, or the default. Never raises — a corrupt config costs the arrangement,
    never the ability to open a workspace.

    THE LEGACY NAME IS TRIED ONLY WHEN THE LIVE FILE IS ABSENT, and only when the caller did not
    name a path. A file that exists and is broken is answered with the default, exactly as it
    was before the migration: reaching past it to an older file would restore an arrangement
    from an unknown date without saying so, and the operator's next write would then overwrite
    the very file they were about to be told to look at.
    """
    named = path is not None
    for candidate in ((path,) if named else (layout_path(), legacy_layout_path())):
        try:
            with open(candidate, "r", encoding="utf-8") as f:
                return normalise_layout(json.load(f))
        except OSError:
            continue                        # absent or unreadable — try the older name
        except (UnicodeDecodeError, ValueError):
            break                           # present but broken — §4.1, take the default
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
# `respawn_command` repoints one slot without disturbing the others, and `eye slot <id> <target>`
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
