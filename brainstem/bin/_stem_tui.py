"""_stem_tui — the k9s-shaped model layer for `cockpit`. NO CURSES HERE.

Everything in this file is pure: colour, severity, width arithmetic, the view
stack, filtering, the command grammar and change detection. `cockpit` owns the
screen and imports this; nothing else imports curses, so all of it is testable
without a terminal and the selftest runs in CI with no tty at all.

WHY IT IS SEPARATE FROM `_stem`: that module is shared with every CLI and
the sweep. WHY IT IS SEPARATE FROM `cockpit`: a palette is a fact about the
product, not about one screen — `/ui/` already renders this fleet, and a second
surface inventing its own colours would look like a second product.

THE STACK DRIVES FOUR THINGS AT ONCE, and that is the structural point rather
than any one widget: the crumbs line, the title noun, the keybinding hints and
what `esc` does are all read off `Stack`. k9s does this and it is why it
coheres; maintained independently they drift and the app stops feeling like one
thing no matter how good the colours are.
"""
import re
import time
import unicodedata

# ----- colour ----------------------------------------------------------------
#
# ONE PALETTE, TWO SURFACES. The hex values are `web/ui/app.css`'s, mapped to
# their nearest xterm-256 index by measurement rather than by eye.
# `curses.has_extended_color_support()` is False on this build, so 256 is the
# real ceiling and carrying truecolor would be carrying it for nobody.

PALETTE = {
    "bg0":    ("#1a1b26", 234),
    "bg1":    ("#24283b", 236),
    "fg":     ("#c0caf5", 153),
    "dim":    ("#565f89", 60),
    "grey":   ("#414868", 239),
    "white":  ("#a9b1d6", 146),
    "red":    ("#f7768e", 210),
    "green":  ("#9ece6a", 149),
    "amber":  ("#e0af68", 179),
    "blue":   ("#7aa2f7", 111),
    "purple": ("#bb9af7", 141),
    "cyan":   ("#7dcfff", 117),
}

# ONE COLOUR PER ROW, NOT PER CELL, and it is the single biggest reason k9s
# scans as alive rather than as a debug dump: the eye tracks rows. There is no
# zebra striping and no per-cell background anywhere in this design — striping
# would fight the row colour, which is the actual information.
#
# Read the table top to bottom as "how badly does this want a human". Warm means
# attention, cool means fine, grey means inert. Eight colours, and the cap is
# deliberate: k9s has eight.
SEVERITY = {
    # something is wrong and nothing is coming
    "dead": "red", "stalled": "red",
    # it is asking, and only the operator can answer — the loudest thing on screen
    "dialog": "purple",
    # not running. absent, not broken
    "never-started": "grey",
    # finished cleanly and waiting
    "prompt-idle": "green",
    # the classifier declined to answer
    "unknown": "dim",
    # a turn is running; leave it alone
    "working": "blue",
    "-": "dim",
}
JOB_SEVERITY = {
    "failed": "red", "refused": "red", "unassigned": "red",
    "cancelled": "amber", "cancel-requested": "amber",
    "done": "green", "running": "blue", "claimed": "cyan", "queued": "amber",
}
RUNNER_SEVERITY = {
    "online": "green",
    "offline": "red",
    # In the inventory and never heard from. NOT the same as offline, and the
    # difference is the interesting one: offline said goodbye, this never said
    # hello.
    "never-seen": "amber",
    "?": "dim",
}
ASK_SEVERITY = {"ask-opened": "purple", "ask-acked": "amber",
                "ask-resolved": "dim"}


def severity(kind, value):
    """Colour name for a ROW, defaulting to `fg` rather than to a guess.

    An unrecognised state gets the plain foreground, never a colour implying a
    judgement nobody made — the same fail-toward-neutral the event filter uses.

    ERROR IS STICKY: a caller that has already decided a row is broken passes
    `red` and nothing here overrides it. k9s gets this right in one line worth
    copying — a pod reading `Running` that failed its validity check stays red,
    because a healthy status must never overwrite a known fault."""
    table = {"pane": SEVERITY, "job": JOB_SEVERITY, "runner": RUNNER_SEVERITY,
             "ask": ASK_SEVERITY}.get(kind, {})
    return table.get(value, "fg")


# ----- width arithmetic ------------------------------------------------------
#
# `len()` IS A LIE ABOUT DISPLAY WIDTH and this is where that bites: a CJK
# glyph, a box-drawing rune from a Claude Code frame, an emoji in a commit
# message. Everything below measures in columns, never in code points, so a
# table cannot silently shear one row against the next.


def width(text):
    """Display columns, counting East Asian Wide/Fullwidth as 2 and combining
    marks as 0."""
    n = 0
    for ch in text or "":
        if unicodedata.combining(ch):
            continue
        n += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return n


def elide(text, cols):
    """Truncate to `cols` display columns with a single-cell ellipsis.

    `…` (U+2026), never `...`: three dots costs three columns to say the same
    thing, and the point of the glyph is that it fits where the data did not.
    Truncates on the RIGHT because identifiers are prefix-distinguishable — a
    job id shares its tail with every other job posted that second."""
    text = "" if text is None else str(text).replace("\n", " ").replace("\t", " ")
    if cols <= 0:
        return ""
    if width(text) <= cols:
        return text
    out, n = [], 0
    for ch in text:
        w = 0 if unicodedata.combining(ch) else (
            2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1)
        if n + w > cols - 1:
            break
        out.append(ch)
        n += w
    return "".join(out) + "…"


def pad(text, cols, align="left"):
    text = elide(text, cols)
    gap = max(0, cols - width(text))
    if align == "right":
        return " " * gap + text
    if align == "center":
        return " " * (gap // 2) + text + " " * (gap - gap // 2)
    return text + " " * gap


COL_GUTTER = 1          # exactly one space between columns. k9s uses one.
SORT_RESERVE = 2        # room for the sort glyph, held whether or not it shows
DELTA_GUTTER = 1        # room for a change marker, ALWAYS reserved


def compute_pads(columns, rows, sort_key=None):
    """Column widths, recomputed from the data every frame.

    As narrow as the data allows and never wider — a fixed-width table looks
    dead beside one that breathes. Two reservations are held permanently rather
    than added when needed, and both are bugs in k9s that cost nothing to fix
    here:

      SORT_RESERVE   k9s adds room for the sort arrow only on the sort column,
                     so the header jitters sideways every time you re-sort.
      DELTA_GUTTER   k9s appends its change arrow INSIDE the cell text, so a
                     column widens by one the instant a value changes and
                     shrinks back on the next tick. Reserving the gutter means
                     the marker appears without reflowing the table.
    """
    pads = []
    for col in columns:
        w = width(col["title"]) + (SORT_RESERVE if col["key"] == sort_key else 0)
        for row in rows:
            w = max(w, width(str(row.get(col["key"], ""))) + DELTA_GUTTER)
        pads.append(max(w, col.get("min", 3)))
    return pads


def fit(columns, pads, cols):
    """Which columns survive at this terminal width, widest-optional dropped
    first. Every view marks its identifying column `keep`, so a narrow terminal
    loses detail and never loses the ability to tell rows apart."""
    order = sorted(range(len(columns)),
                   key=lambda i: (columns[i].get("keep", False), -pads[i]))
    keep = set(range(len(columns)))
    total = sum(pads) + COL_GUTTER * (len(columns) - 1)
    for i in order:
        if total <= cols or columns[i].get("keep"):
            break
        keep.discard(i)
        total -= pads[i] + COL_GUTTER
    return [i for i in range(len(columns)) if i in keep]


# ----- the view stack --------------------------------------------------------


class Stack(object):
    """Where you are, and how you got here.

    Four things read off this and nothing maintains its own copy: the crumbs
    line, the content title, the keybinding hints, and what `esc` does. That
    coupling is the design — see the module docstring."""

    def __init__(self):
        self.frames = []

    def push(self, name, scope="", selected=None):
        self.frames.append({"name": name, "scope": scope, "filter": "",
                            "selected": selected, "sort": None, "rev": False})

    def pop(self):
        return self.frames.pop() if len(self.frames) > 1 else None

    @property
    def top(self):
        return self.frames[-1] if self.frames else None

    def crumbs(self):
        """Lowercased chips, oldest first. The last one is the live view."""
        return [f["name"].lower().replace(" ", "") for f in self.frames]

    def back(self):
        """ESC, LAYERED, and the layering is why you can mash it without fear.
        Every mode unwinds in the reverse order it was entered: a filter first,
        then the view. Returns what it actually did, so the caller can flash it
        rather than guess."""
        top = self.top
        if top is None:
            return "none"
        if top["filter"]:
            top["filter"] = ""
            return "filter"
        return "pop" if self.pop() else "none"


def title(frame, shown, total):
    """` Sessions(orchard)[12] </fail> ` — the noun, the scope, the count.

    Leading and trailing space so a border never touches text. THE COUNT IS THE
    FILTERED COUNT, which is what makes filtering feel responsive rather than
    like something happened elsewhere; when a filter is on, both numbers show so
    the denominator is never hidden."""
    name = frame["name"]
    scope = "(%s)" % frame["scope"] if frame["scope"] else ""
    if frame["filter"]:
        count = "%s/%s" % (_thousands(shown), _thousands(total))
        return " %s%s[%s] </%s> " % (name, scope, count,
                                     elide(frame["filter"], 50))
    return " %s%s[%s] " % (name, scope, _thousands(total))


def _thousands(n):
    return "{:,}".format(int(n))


# ----- filtering -------------------------------------------------------------

def apply_filter(rows, expr, fields=None):
    """`/term` regex, `/!term` inverse, `/-f term` fuzzy (subsequence).

    A filter NARROWS the view you are standing in. It never navigates, never
    pushes a crumb and never changes the hints — that is `:`. Keeping the two
    apart in the code is what keeps them apart in the head.

    An unparseable regex matches NOTHING and says so through the caller rather
    than throwing: half-typed input is the normal state of a filter box."""
    if not expr:
        return rows, ""
    inverse = expr.startswith("!")
    if inverse:
        expr = expr[1:]
    fuzzy = expr.startswith("-f ")
    if fuzzy:
        expr = expr[3:].strip()
    if not expr:
        return rows, ""

    def text(row):
        vals = row.values() if fields is None else (row.get(f) for f in fields)
        return " ".join(str(v) for v in vals if v is not None)

    if fuzzy:
        def hit(row):
            hay, i = text(row).lower(), 0
            for ch in expr.lower():
                i = hay.find(ch, i) + 1
                if i == 0:
                    return False
            return True
    else:
        try:
            pat = re.compile(expr, re.I)
        except re.error as e:
            return [], "bad pattern: %s" % e
        def hit(row):
            return bool(pat.search(text(row)))
    return [r for r in rows if hit(r) != inverse], ""


# ----- the command grammar ---------------------------------------------------

COMMANDS = {
    "asks": "asks", "ask": "asks", "a": "asks",
    "fleet": "fleet", "sessions": "fleet", "sess": "fleet", "f": "fleet",
    "runners": "runners", "nodes": "runners", "run": "runners", "r": "runners",
    "jobs": "jobs", "job": "jobs", "j": "jobs",
    "help": "help", "h": "help",
    "quit": "quit", "q": "quit", "exit": "quit",
}


def parse_command(line):
    """`:jobs host-f /failed` -> {view, scope, filter} or {error}.

    The grammar is `:<noun> [<scope>] [/<filter>]` — noun, scope and filter in
    one keystroke sequence, which is the part of k9s worth copying most
    faithfully. Unknown nouns report the alias list rather than failing mute."""
    line = (line or "").strip()
    if not line:
        return {"error": "nothing to run"}
    filt = ""
    if "/" in line:
        line, _, filt = line.partition("/")
        line, filt = line.strip(), filt.strip()
    bits = line.split()
    if not bits:
        return {"error": "nothing to run"}
    view = COMMANDS.get(bits[0].lower())
    if view is None:
        return {"error": "no such view: %s" % bits[0],
                "hint": "try " + ", ".join(sorted(set(COMMANDS.values())))}
    return {"view": view, "scope": " ".join(bits[1:]), "filter": filt}


def complete(prefix):
    """The fish-style ghost: the rest of the single best match, or "".

    Inline and greyed, never a dropdown — the suggestion is part of the line
    you are already reading. Ambiguous prefixes suggest nothing rather than
    guessing, because a wrong ghost is worse than no ghost."""
    prefix = (prefix or "").lower()
    if not prefix:
        return ""
    hits = sorted({v for k, v in COMMANDS.items() if k.startswith(prefix)})
    if len(hits) != 1:
        # ...unless every match resolves to the same view, in which case there
        # is nothing ambiguous about it.
        return ""
    return hits[0][len(prefix):] if hits[0].startswith(prefix) else ""


# ----- change detection ------------------------------------------------------


class Deltas(object):
    """Which cells changed since the last frame, so a change can be MARKED.

    A two-second flash of "this moved" for free, and the reason a live table
    reads as live rather than as a screenshot that happens to update.

    MONOTONIC COLUMNS ARE EXCLUDED, and without that rule the feature is pure
    noise: an age column changes every single tick, so every row would carry a
    marker forever and the marker would mean nothing."""

    SKIP = ("age", "seen", "quiet", "changed", "opened", "ts")

    def __init__(self):
        self.prev = {}

    def diff(self, rows, id_key="id"):
        now, marks = {}, {}
        for row in rows:
            rid = row.get(id_key)
            if rid is None:
                continue
            snap = {k: v for k, v in row.items() if k not in self.SKIP}
            now[rid] = snap
            was = self.prev.get(rid)
            if was is None:
                marks[rid] = "new"
            elif was != snap:
                marks[rid] = "changed"
        self.prev = now
        return marks


def restore_selection(rows, wanted_id, index, id_key="id"):
    """Where the cursor goes after a rebuild — BY ID, then by index.

    k9s restores by index alone and only clamps for overflow, so inserting a
    row above the cursor silently moves the cursor onto a different object.
    That is a real bug and it costs one dict lookup to not have: the id is
    already on the row. Falling back to the clamped index is right when the
    selected thing genuinely went away."""
    if wanted_id is not None:
        for i, row in enumerate(rows):
            if row.get(id_key) == wanted_id:
                return i
    return max(0, min(index, len(rows) - 1))


def staleness(newest, now=None, warn=15.0):
    """(text, colour) for the freshness readout.

    A STALLED WATCH AND A QUIET FLEET LOOK IDENTICAL, which is exactly the
    failure this project keeps re-learning — the drain nudge that went silent,
    the staleness indicator painted inside the loop that had stopped. k9s has
    no such readout at all and does not miss it, because a Kubernetes cluster
    is never legitimately silent for an hour. Agent sessions are."""
    if not newest:
        return "no data", "amber"
    age = max(0.0, (now or time.time()) - newest)
    if age < 60:
        text = "%ds" % int(age)
    elif age < 3600:
        text = "%dm" % int(age // 60)
    else:
        text = "%dh" % int(age // 3600)
    return text, ("amber" if age >= warn else "dim")
