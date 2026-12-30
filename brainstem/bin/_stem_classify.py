"""The ONE pane classifier (fleet RFC 4.1, step S2): `classify(lines, harness)` and its grammar.

Every collector runs THIS file and no other: fabric's and the laptop's stemd, the fleet-worker
adapter (S1), and from S7 the Windows watcher job. It is stdlib-only and imports nothing from
brainstem, so it can be shipped as one file and pinned by its hash:

    python3 _stem_classify.py --sha      sha256[:12] of this file, the classifier's pin

_stem.py re-exports every name here, so `C.classify` and the grammar constants keep working
for every existing caller. This file was moved out of _stem.py unchanged (S2 Part A); the
fixture-equality suite proves both doors classify every pane fixture identically.
"""
import hashlib
import os
import re
import sys

CAPTURE_FOOTER = 15             # lines of footer classify() looks at

_SGR = re.compile(r"\x1b\[[0-9;]*m")


def strip_sgr(line):
    """Colour off, every character kept. What the dialog tests must see."""
    return _SGR.sub("", line or "")


def _sgr_faint(params, faint):
    """Is faint (SGR 2) still on after this escape? `\x1b[m` is `\x1b[0m`. The numbers after a 38, 48 or
    58 are a COLOUR (`38;2;r;g;b`, `38;5;n`), so a 2 or a 0 among them says nothing about faint."""
    ps, i = (params or "0").split(";"), 0
    while i < len(ps):
        p = ps[i] or "0"
        if p in ("38", "48", "58") and i + 1 < len(ps):
            i += {"5": 3, "2": 5}.get(ps[i + 1], 2)
            continue
        if p == "2":
            faint = True
        elif p in ("0", "22"):
            faint = False
        i += 1
    return faint


def strip_ghost(line):
    """Dim runs dropped, then colour off. What is left is what a human typed.

    An unterminated faint run swallows the rest of the line on purpose: a ghost
    is the last thing painted on a composer row, and the terminal has no more
    line to reset on."""
    s = line or ""
    out, faint, i = [], False, 0
    for m in _SGR.finditer(s):
        if not faint:
            out.append(s[i:m.start()])
        i = m.end()
        faint = _sgr_faint(m.group(0)[2:-1], faint)
    if not faint:
        out.append(s[i:])
    return "".join(out)


# ----- footer classification -------------------------------------------------
#
# Deliberately conservative, in this order: dialog first (typing into a dialog
# is the one unrecoverable mistake), then working, then a bare composer.

_SPIN = "✻✽✶✳✢✻·∗*⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
# "✻ Cooking… (12s · esc to interrupt)" works; "✻ Cooked for 25m 11s" (past
# tense, turn over) deliberately does not, and neither does the background-agent
# wait line — see _BG_WAIT.
# TWO SHAPES, and the second was missing until 2026-11-04 (S1). Claude Code's
# spinner vocabulary has words that do not end in a bare "-ing": a hyphenated
# one ("✻ Razzle-dazzling… (43s · ↓ 274 tokens)") and a dropped g
# ("✻ Beboppin'…"). Both read as prompt-idle, and the build current on fabric
# that day no longer paints "esc to interrupt" at all, so nothing else caught
# them. Measured on the pane logs: 48 spinner words, those two unmatched. The
# second shape needs the LIVE TAIL, the ellipsis then the timer "(43s": _SPIN
# holds "*" and "·", which are also prose bullets, and "* Next…" or
# "  * Done… see above" must not make an idle pane read working (Daisy on
# 254ab33, F1). Over the pane-log corpus it matches spinner lines only.
# "*" AND "·" ARE ALSO PROSE BULLETS ("· Waiting on Bosun…" read as working,
# on main too; Daisy, 2026-11-05). After those two, an -ing word counts only
# with the live tail: the timer "(44s", or a hook running in place of it,
# "(running PreToolUse hook · 7s". The other glyphs keep the bare -ing,
# because a live spinner is not always painted with its tail. Sampled from
# rendered captures of every pane over two minutes: 54 -ing spinner lines;
# 4 bare ("✢ Galloping…"), all on non-ASCII glyphs; 4 with a hook in place
# of the timer. The glyph animates, so a bare frame on "*" or "·" reads idle
# for that frame; the next look sees it right.
_SPIN_PROSE = "*\u00b7"
_LIVE_TAIL = r"\u2026\s*\((?:\d|running\b)"
_WORKING_SPINNER = re.compile(
    r"^\s*(?:[" + re.escape(_SPIN.replace("*", "").replace("\u00b7", "")) + r"]\s+\w*ing\b"
    r"|[" + re.escape(_SPIN_PROSE) + r"]\s+\w*ing" + _LIVE_TAIL + r""
    r"|[" + re.escape(_SPIN) + r"]\s+[A-Z][\w'\u2019-]*" + _LIVE_TAIL + r")")
# "esc to interrupt" AS A STATUS LINE, never as a phrase in prose. It used to
# match anywhere in the last 15 rows, so an idle pane whose LAST ANSWER quoted
# the phrase read as `working`, and with no repaint, as `stalled`. That held
# every queued send to brainstem on 2026-10-23 (22:12Z, its reply had quoted
# "'esc to interrupt' appeared only at about 19:57"). The status forms, all
# measured in fixtures and the selftest:
#   the bare hint                 "  esc to interrupt"
#   a parenthesised status        "✻ Cooking… (34s · esc to interrupt)",
#                                 "⏳ Compacting conversation… (esc to interrupt)"
#   the footer hint               "⏵⏵ auto mode on (shift+tab to cycle) · … · esc to interrupt"
_ESC_INTERRUPT = re.compile(
    r"^\s*esc to interrupt\s*$"
    r"|\((?:[^()]*[·•]\s*)?esc to interrupt\)\s*$"
    r"|^\s*\u23f5\u23f5.*[·•]\s*esc to interrupt\s*$", re.I)
_PROCESSING = re.compile(r"\bProcessing[.…]")
# "✻ Waiting for 1 background agent to finish" IS NOT A RUNNING TURN, though
# it wears a spinner and an -ing word. It is drawn AFTER the turn ends, while
# agents the turn launched keep running, and the composer takes input.
# Measured twice: laptop multicam-dev %28 2026-10-21 (Stop hook `done`
# 14:11:58, then .56 held 40 min as "a turn is running" behind this line,
# with three sends stuck behind it), and the conductor fixture of 2026-08-17
# (`done` 05:19:45, `idle` 05:20:45, captured 05:23:45 showing this line).
# So it is not working evidence; the composer below decides, as for any
# finished turn. "esc to interrupt" anywhere still means working.
# "✻ Waiting for 1 dynamic workflow to finish" is the same frame for a Workflow
# run: castsmith 2026-11-10, a bare composer under it for hours while a long
# workflow ran, and the progress line below repaints only when a step changes. Read as
# a running turn it went `stalled` after 10 s quiet and `recovered` on the next
# step, about once a minute for hours, and each line woke the Conductor.
_BG_WAIT = re.compile(r"^\s*[" + re.escape(_SPIN) + r"]\s+Waiting for \d+ (?:background "
                      r"(?:agents?|tasks?|shells?)|dynamic workflows?) to finish\s*$", re.I)
# "✻ Running scheduled task (Nov 29 4:34am)" IS NOT A RUNNING TURN either. It is
# the static header a scheduled /loop task paints when it fires: a spinner glyph,
# then an -ing word, then the FIRE TIME in parentheses (a live spinner's
# parenthesis is a timer, "(12s · esc to interrupt)"). A task that fired into a
# usage limit leaves this line over a bare composer, and read as a spinner the
# pane went `stalled — turn never ended` (a steward lane, 2026-11-29, twice that
# day). The composer, the limit banner and "esc to interrupt" decide instead.
_SCHEDULED = re.compile(r"^\s*[" + re.escape(_SPIN) + r"]\s+Running scheduled task "
                        r"\((?:[A-Z][a-z]{2} \d{1,2},? )?\d{1,2}:\d{2}\s*[ap]m\)\s*$", re.I)

# "❯ 1. Yes" — the selected row of a Claude Code choice dialog. The composer's
# own ❯ is bare or followed by prose, never by "<digit>. <word>".
_CHOICE = re.compile(r"^[\s│┃|╎>]*[❯>]\s*\d+[.)]\s+\S")
_OPTION = re.compile(r"^[\s│┃|╎]*\d+[.)]\s+(yes|no|don't|do not|allow|deny|always|skip)",
                     re.I)
_ASK = re.compile(r"\b(do you want|do you trust|do you approve|proceed\?)", re.I)
_BOX = re.compile(r"[╭╰┌└][─═]{2,}|^[\s]*[│┃][^│┃]*[│┃]\s*$")
_YN = re.compile(r"[\[(]\s*y\s*/\s*n\s*[\])]|\by/n\b\s*\??", re.I)
# The permission-mode WARNING box. NOT the footer hint
# "⏵⏵ bypass permissions on (shift+tab to cycle)" — the extra token is
# required on the SAME line, so the hint can never trip it.
_BYPASS_BOX = re.compile(r"bypass permissions.*(accept|proceed|warning)"
                         r"|warning.*bypass permissions", re.I)

_COMPOSER_BARE = re.compile(r"^\s*[│┃]?\s*[❯>]\s*[│┃]?\s*$")
_NUDGE = re.compile(r"new task\?\s*/clear to save\s+([0-9][0-9.,]*\s*[kKmM]?)\s*tokens")

# Codex 0.147.0, captured 2026-08-21.  These do not participate in Claude
# classification: the pane stamp selects this grammar before any string is
# interpreted.  The model line plus composer is the stable idle frame in the
# paired fixture; ``Working`` is transient and therefore wins first.
_CODEX_WORKING = re.compile(
    r"^\s*•\s+Working\s*\([^)]*\besc to interrupt\b[^)]*\)\s*$", re.I)
_CODEX_COMPOSER_ANY = re.compile(r"^\s*›")
# NOT A DEFECT. RESOLVED AS A FALSE ALARM BY MEASUREMENT, 2026-08-28, and the
# distinction matters: NOTHING WAS FIXED HERE, because nothing was broken. The
# comment this replaces described an idle Codex pane as permanently
# undeliverable and deferred the repair for want of one capture. That capture
# has now been taken, live, on codex-cli 0.149.0:
#
#     empty composer:  \x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m
#                      cursor_x=2
#     genuine draft:   \x1b[1m›\x1b[0m this is a real human draft
#                      cursor_x=28
#
# Codex dims its placeholder in SGR 2, exactly as Claude does, so strip_ghost()
# already told the two apart and the delivery path already worked: the drain
# loop captures with esc=True (stemd, the C.gate call), and against these frames
# gate() answers ('send', 'composer is clear') for the empty one and holds on
# the draft. Both directions, on real bytes.
#
# WHAT MISLED THE ORIGINAL AUTHOR, AND ME, IS WORTH MORE THAN THE VERDICT. The
# fixture that showed the hold was captured with `capture-pane -p` and no `-e`,
# so the dimness the discriminator needs was not in it. A test that strips the
# evidence reports the absence of the evidence as a bug in the code. Re-deriving
# this cost two wrong alarms on 2026-08-28; the second was reading a raw
# capture-pane dump without trimming trailing blank lines, which C.capture()
# does and which classify() needs — untrimmed, every frame reads `unknown`.
#
# STILL OPEN, and separate: a Codex PICKER classifies `unknown`, not `dialog`
# (measured on the update prompt a fresh 0.149.0 session opens with). That is
# SAFE — the gate holds on unknown — but it yields no quotable question, so a
# director cannot mint an ask from it the way a Claude dialog allows.
_CODEX_COMPOSER_BARE = re.compile(r"^\s*›\s*$")
# THE FIRST-RUN DIALOGS, MEASURED 2026-08-28 AND NOT GUESSED. _classify_codex
# shipped with no permission-dialog vocabulary on purpose: an invented one fails
# open on text nobody has read. These two shapes were then observed live and
# cost a fleet migration most of an evening, so they are now grammar rather than
# a hole:
#
#   the self-upgrade picker, on any machine whose codex is behind --
#       ✨ Update available! 0.149.0 -> 0.150.1
#     › 1. Update now (runs `brew upgrade --cask codex`)
#       2. Skip
#       Press enter to continue
#
#   the directory trust prompt, on any project dir absent from
#   ~/.codex/config.toml's trusted list --
#       Do you trust the contents of this directory? …
#     › 1. Yes, continue
#       2. No, quit
#       Press enter to continue
#
# Both used to classify `unknown`. That is FAIL-SAFE — the write gate holds on
# unknown, so nothing was ever typed into them — and it is not good enough:
# `unknown` carries no question, so a director cannot mint an ask from it and
# the session simply goes quiet. Two project sessions sat on
# the trust prompt for thirteen minutes reading `unknown`, and the empty-looking
# panes were twice misread as a broken detector.
#
# BOTH SIGNALS ARE REQUIRED, and the conjunction is the control rather than
# belt-and-braces: a composer holding the draft `› 1. do the thing` matches the
# choice row on its own, and calling that a dialog would make a session
# undeliverable for typing a numbered list. The trailing confirmation line is
# what a real picker has and a draft does not.
# A QUESTION, NOT MERELY A QUESTION MARK. Measured against a live 0.150.1 frame
# 2026-08-31: scanning for "?" alone returned "?" itself, because codex paints
# `? for shortcuts` in the same frame and it is the nearest match going up. So
# the mark must END a sentence -- something before it, whitespace or line-end
# after it. The lookahead is what rejects a URL: `chatgpt.com/codex?app-landing`
# carries a "?" that no reader would call a question.
_CODEX_QUESTION = re.compile(r"(?P<q>\S[^?]*\?)(?=\s|$)")
_CODEX_CHOICE = re.compile(r"^\s*›\s*\d+\.\s+\S")
_CODEX_PRESS_ENTER = re.compile(r"^\s*Press enter to continue\s*$", re.I)
_CODEX_MODEL = re.compile(
    # Codex has rendered this with and without the leading separator across
    # 0.147.0 panes: `gpt-5.6-sol high · ~/workspace/...` and
    # `· gpt-5.6-sol high · /private/tmp/...`.  The separator is chrome, not
    # part of the model identity. Keep the model/effort/cwd grammar strict;
    # an unrecognised future footer must remain unknown.
    r"^\s*(?:·\s*)?gpt-[A-Za-z0-9._-]+\s+\S+\s+·\s+\S.*$", re.I)

# --- died ---------------------------------------------------------------
#
# The bug this exists for: on 2026-08-15 a session hit "API Error: Unable to
# connect to API (ENOTFOUND)" at 13:50, and because Claude Code hands the
# composer straight back after a fatal turn, the pane looked EXACTLY like a
# session that had finished cleanly. It read `prompt-idle` for 2h40m, which is
# the one wrong answer the dispatch design cannot survive — 'idle' is what
# grants permission to send.
#
# Patterns below are the observed corpus of terminal turn-enders across every
# transcript on this machine (grep isApiErrorMessage), not invented ones:
#   API Error: Unable to connect to API (ENOTFOUND)
#   API Error: Connection closed mid-response. …   / Response stalled mid-stream
#   API Error: 500 Internal server error. …        / 529 Overloaded
#   Login expired · Please run /login
#   Request timed out
#   You've hit your weekly limit · resets …        / monthly spend limit
# plus the raw node/OS deaths that reach the pane without Claude's framing.
_FATAL = re.compile(
    # ANCHORED, and that is load-bearing. Claude Code renders a fatal as its
    # own message, at the start of a line behind at most a bullet: "⏺ API
    # Error: …". A session that merely *mentions* one — this repo's own
    # sessions discuss "API Error:" constantly — has it mid-sentence. Matching
    # unanchored turns every conversation about the failure into a report of
    # it, which is the false alarm the Conductor exists to prevent.
    r"^[\s│┃╎]*[⏺⚠✗×!]?\s*(?:"
    r"API Error:"
    r"|Request timed out"
    r"|Login expired"
    r"|Invalid API key"
    r"|Authentication error"
    r"|OAuth token has expired"
    r"|Credit balance is too low"
    r"|You've hit your [\w\- ]*limit"
    r"|JavaScript heap out of memory"
    r"|FATAL ERROR:"
    r"|Killed: 9"
    r"|zsh: (?:segmentation fault|killed|abort|bus error)"
    r")",
    re.I)
# THE LIMIT BANNER BEHIND ⎿. A turn that STARTS into a usage limit (a scheduled
# task firing, or a typed prompt) renders the banner as that turn's result,
# indented behind ⎿, not as its own ⏺ message:
#   ✻ Running scheduled task (Nov 29 4:34am)
#     ⎿  You've hit your 5-hour limit · resets 5:50am (America/Winnipeg)
# _FATAL's bullet set leaves ⎿ out on purpose (it also fronts tool output, where a
# fatal-looking first line is only quoted text), so this ONE message gets its own
# anchored form: a tool's output starting with Claude Code's own limit sentence is
# not a case worth a false `dead`, and _fatal_line still clears it when the
# session speaks again. Fixture: panes/dead-limit-banner-scheduled-task.txt.
_LIMIT_BANNER = re.compile(r"^[\s│┃╎]*⎿\s*You've hit your [\w\- ]*limit\b", re.I)
# Deliberately absent: bare ENOTFOUND/ECONNREFUSED and a generic "Error:".
# Both appear in ordinary tool output several times a day. A crash violent
# enough to skip Claude's own framing drops the pane to a shell, and
# `never-started` catches that with no guessing at all.

# A line that proves the session did something AFTER the error — an assistant
# bullet or a recap. If one of these follows the fatal line, the error is
# history: the session was restarted and has spoken since.
#
# NOT the past-tense spinner summary. A real dead pane, captured 2026-08-15:
#
#     ⏺ API Error: Can't reach the API server — … (ENOTFOUND)
#
#     ✻ Crunched for 2m 59s
#
#     ─────────────────  ❯   ─────────────────
#
# "✻ Crunched for 2m 59s" is how Claude Code closes EVERY turn, including the
# ones that ended in an error. Reading it as proof of life put the pane straight
# back to `prompt-idle` — the exact bug, reintroduced one layer down. Caught
# only by running this against a session that had really died.
_TURN_MARK = re.compile(r"^\s*[⏺※]")

# --- chrome: the frame Claude Code paints regardless of what happened --------
# _RULE: the value classify() has ALWAYS run with. _stem.py defined _RULE twice, here as
# r"^[─━═╌_]{6,}$" and again ~2,600 lines later for the composer readers as
# r"^\s*[─━]{8,}"; at import the second won, so _has_cc_frame matched the second.
# Kept byte-for-byte as it behaved (S2 changes no classification); the dead first
# spelling is recorded here rather than silently revived.
_RULE = re.compile(r"^\s*[─━]{8,}")
_HINT = re.compile(r"⏵⏵|\? for shortcuts|shift\+tab to cycle|/clear to save"
                   r"|esc to interrupt|ctrl\+\w+ to ")
_COMPOSER_ANY = re.compile(r"^\s*[│┃]?\s*[❯>]")

# --- never started ----------------------------------------------------------
# A bare shell prompt with no Claude frame anywhere near it. Worth its own
# class because `❯` is also a popular shell prompt: without this, a window
# where Claude was never launched (or crashed out to the shell) classifies as
# `prompt-idle` and stem-send types an English instruction into zsh.
_SHELL_PROMPT = re.compile(r"[$%#>❯➜»]\s*$")


def _clean(line):
    """Trim a line out of its dialog box drawing so it reads as a sentence."""
    return (line or "").strip().strip("│┃|").strip()


def _has_cc_frame(rows):
    """Is Claude Code painting this pane at all? The composer box rules and the
    footer hint line are the two things it always draws and a shell never does."""
    return any(_HINT.search(l) or _RULE.match(l.strip()) for l in rows)


def _fatal_line(rows):
    """The fatal error the pane DIED on, or None.

    Two conditions, both required: a known terminal error is visible, and
    nothing after it is the session speaking again (an `⏺` bullet, a `※`
    recap). The second is what stops a restarted session from reading dead
    forever while its old error is still on screen — and it is deliberately
    narrow, see _TURN_MARK."""
    hit = None
    for i, line in enumerate(rows):
        if _FATAL.search(line) or _LIMIT_BANNER.search(line):
            hit = i
    if hit is None:
        return None
    for line in rows[hit + 1:]:
        if _TURN_MARK.search(line):
            return None
    return _clean(rows[hit])


class Footer(object):
    """What the bottom of a Claude Code pane is saying right now.

    state: 'dialog' | 'working' | 'dead' | 'never-started' | 'prompt-idle'
           | 'unknown'
    nudge: the "/clear to save 509.9k tokens" amount, or None
    why:   the line that decided it (for humans and for --explain output)

    `dead` and `never-started` exist because 'idle' used to mean three
    different things — finished, died, and never ran — and only one of them is
    safe to dispatch into. `prompt-idle` now means *finished* and nothing else."""

    __slots__ = ("state", "nudge", "why")

    def __init__(self, state, nudge=None, why=""):
        self.state = state
        self.nudge = nudge
        self.why = why

    def __repr__(self):
        return "Footer(%r, nudge=%r, why=%r)" % (self.state, self.nudge, self.why)


def _classify_claude(lines):
    """Classify a pane footer from its last ~15 lines.

    Order matters, and it is: dialog, working, dead, never-started,
    prompt-idle, unknown.

    `dialog` is tested FIRST even though the spec lists it second: a dialog
    pane that also shows a spinner must still read as dialog, because
    stem-send refuses on dialog and refusing wrongly is cheap while typing
    into a permission prompt is not.

    `working` outranks `dead` on purpose — a live spinner proves the session is
    alive no matter what error is still on screen above it.

    `dead` and `never-started` both outrank `prompt-idle`, and that is the
    whole point of them: all three paint the same bare composer, so whichever
    is tested first wins, and 'finished' must be the answer of last resort.

    Everything unrecognized is 'unknown', never a guess — 'when unsure, NOT
    dialog' cuts the other way for status, and stem-send only blocks on a
    positive match."""
    rows = [l.rstrip() for l in (lines or [])][-CAPTURE_FOOTER:]
    blob = "\n".join(rows)

    nudge = None
    m = _NUDGE.search(blob)
    if m:
        nudge = m.group(1).strip()

    def _ask_line(fallback):
        """Prefer the question itself as the evidence — the Conductor quotes it
        into the ledger and into the one notification it is allowed to send.

        A dialog whose question _ASK does not know still has one: the last line
        ending in "?" above the selected row. Without it the refusal read only
        "❯ 1. Yes", and on 2026-10-23 that was taken for a misclassified
        subagent message. It was Claude Code's "Teach auto mode about your
        environment?" prompt, a real choice dialog that an Enter would have
        answered "Yes".

        STANDING RULE (Daisy, 2026-10-23): every NEW dialog type found in the
        wild becomes a classifier fixture, like the auto-mode case in stemd's
        selftest 5a''. The second-Enter guard (safe_to_resubmit) is only as
        good as the dialog grammar it reads."""
        hit = next((l for l in rows if _ASK.search(l)), None)
        if hit is None and fallback in rows:
            above = rows[:rows.index(fallback)]
            hit = next((l for l in reversed(above) if l.strip().endswith("?")), None)
            if hit is not None:
                return _clean("%s %s" % (hit.strip(), fallback.strip()))
        return _clean(hit if hit else fallback)

    for line in rows:
        if _CHOICE.search(line) or _YN.search(line) or _BYPASS_BOX.search(line):
            return Footer("dialog", nudge, _ask_line(line))
    if _ASK.search(blob) and not _composer_below_ask(rows):
        for line in rows:
            if _OPTION.search(line) or _BOX.search(line):
                return Footer("dialog", nudge, _ask_line(line))

    for line in rows:
        if _ESC_INTERRUPT.search(line) or _PROCESSING.search(line) or (
                _WORKING_SPINNER.search(line) and not _BG_WAIT.search(line)
                and not _SCHEDULED.search(line)):
            return Footer("working", nudge, line.strip())

    fatal = _fatal_line(rows)
    if fatal:
        return Footer("dead", nudge, fatal)

    if not _has_cc_frame(rows):
        last = next((l for l in reversed(rows) if l.strip()), "")
        if not last or _SHELL_PROMPT.search(last):
            return Footer("never-started", nudge,
                          last.strip() or "empty pane — no Claude Code here")

    for line in reversed(rows):
        if _COMPOSER_BARE.match(line):
            return Footer("prompt-idle", nudge, line.strip() or "❯")

    return Footer("unknown", nudge, rows[-1].strip() if rows else "")


def _codex_dialog_why(rows, at, LOOK=8):
    """The question a Codex picker is asking, for the row block above `at`.

    THE POINT OF THIS FUNCTION IS THE ASK. A dialog that classifies correctly
    but reports nothing quotable is still a silent session: the notification
    rule is that you never raise one without the actual question, so a `why`
    of "" would leave a director with a state and no sentence.

    Searches UPWARD from the options for a question mark and returns the
    sentence ending at it -- "Do you trust the contents of this directory?" out
    of a paragraph that then runs on about prompt injection. Upward is the whole
    trick: Codex paints `? for shortcuts` at the TOP of the same frame, so
    scanning downward would answer "?" and call it a question.

    With no question mark, the first line of the block is the heading, which is
    what the upgrade picker leads with. It cannot use the CONTIGUOUS block for
    that: the picker blank-lines between every row, so "contiguous" is one line
    and the heading is two above it.

    Bounded to the rows just above the options so a long frame cannot donate
    unrelated chrome to a question it is not asking."""
    above = [r.strip() for r in rows[max(0, at - LOOK): at] if r.strip()]
    if not above:
        return rows[at].strip()
    for line in reversed(above):
        m = _CODEX_QUESTION.search(line)
        if m:
            # NO SECOND WORD-COUNT GUARD. One stood here and the 2026-08-31
            # campaign could delete it with the suite still green, because the
            # regex already does the work: `? for shortcuts` has nothing before
            # its mark and a query string has no space after it. Worse than
            # redundant -- it rejected a legitimate one-word question such as
            # "Continue?", so keeping an untested guard would have cost a real
            # ask to protect against a case the regex had already excluded.
            return m.group("q").strip()
    return above[0]


def _classify_codex(lines):
    """Classify the observed Codex footer grammar (0.147.0-0.150.1).

    A Codex frame is dispatchable only when both its ``›`` composer and model
    line are visible.  The two FIRST-RUN dialogs are recognised from measured
    shapes (see the grammar block above); anything still unrecorded is
    ``unknown`` and the write gate holds, so a future dialog keeps failing
    closed without pretending its text is understood."""
    rows = [l.rstrip() for l in (lines or [])][-CAPTURE_FOOTER:]
    for line in rows:
        if _CODEX_WORKING.search(line):
            return Footer("working", None, line.strip())
    # A LIVE COMPOSER OUTRANKS PICKER ROWS, and this order was measured rather
    # than reasoned. The dialog test ran FIRST until 2026-08-31, and a live
    # 0.150.1 probe pane that had already moved PAST its picker still carried
    # the old rows inside the 15-line footer window -- so a healthy idle session
    # classified `dialog` and the write gate REFUSED it. That is worse than the
    # silence this grammar was added to cure: it makes a working pane
    # undeliverable. A composer and a model line together mean the TUI is at its
    # prompt now, whatever is still scrolled above it.
    # LOCALITY, NOT VOCABULARY. The first cut asked "does this frame contain
    # picker rows" and excluded any choice-shaped `›` row from being the
    # composer. That answered three cases and broke on their conjunction:
    # STALE picker rows above a CURRENT composer holding a numbered draft
    # (`› 1. rewrite the parser`). Both `›` rows were excluded, so the frame had
    # no composer, fell through to `dialog`, and -- the part that matters --
    # opened all three human-key paths on a pane holding the operator's unsent
    # sentence. `enter` would have submitted it. Write-gate refuse was not
    # protection: the key channel is the opposite polarity and was wide open.
    #
    # WHAT SEPARATES THEM IS POSITION. A Codex picker owns the bottom of the
    # frame: its confirmation line sits BELOW its options and there is no model
    # footer, because the picker replaces the composer rather than sharing the
    # frame with it. A live prompt is the opposite -- the model footer is last,
    # and the composer is simply the final `›` row above it, whatever that row
    # happens to look like. So the question is not "is there a choice row"
    # (stale scrollback answers yes forever) but "is the confirmation BELOW the
    # composer", which only a current picker can be.
    idx = lambda rx, rows=rows: [n for n, l in enumerate(rows) if rx.match(l)]
    model_ats, press_ats = idx(_CODEX_MODEL), idx(_CODEX_PRESS_ENTER)
    model_at = model_ats[-1] if model_ats else None
    press_at = press_ats[-1] if press_ats else None
    composer_at = None
    if model_at is not None:
        above = [n for n in idx(_CODEX_COMPOSER_ANY) if n < model_at]
        composer_at = above[-1] if above else None
    if (composer_at is not None
            and (press_at is None or press_at < composer_at)):
        return Footer("prompt-idle", None, rows[model_at].strip())
    # The choice block that OWNS this confirmation, not merely the first one in
    # the window: with a stale picker still scrolled above a live one, the first
    # choice row belongs to the wrong question.
    if press_at is not None:
        owned = [n for n in idx(_CODEX_CHOICE) if n < press_at]
        if owned:
            return Footer("dialog", None, _codex_dialog_why(rows, owned[-1]))
    return Footer("unknown", None, rows[-1].strip() if rows else "")


_COMPOSER_RULE = re.compile(r"^\s*[─━]{8,}")


def _composer_below_ask(rows):
    """True when a live composer sits BELOW the last question line: the
    question is prose the session wrote, not a dialog. A Claude Code dialog
    replaces the composer; it never draws above a live one.

    Measured 2026-11-05: brainstem's own reply ended "...the hour-long soak.
    Do you want that?" under a markdown table drawn with box rows, the empty
    composer below it. _ASK plus a _BOX row read that as a dialog, and stemd
    refused three sends to the pane (the Conductor's). The choice rows
    ("❯ 1. Yes") are decided before this and never reach it."""
    last = None
    for i, line in enumerate(rows):
        if _ASK.search(line):
            last = i
    if last is None:
        return False
    for j in range(last + 1, len(rows)):
        line = rows[j]
        if _COMPOSER_BARE.match(line):
            return True
        if (j and _COMPOSER_RULE.match(rows[j - 1]) and _COMPOSER_ANY.match(line)
                and not _CHOICE.search(line)):
            return True
    return False


# The permission-mode line under an idle composer: "⏵⏵ auto mode on (shift+tab to cycle)", "⏵⏵ bypass
# permissions on" (both measured), "⏸ plan mode on" (Claude Code's own wording, no capture here), or the bare hint.
_MODE_LINE = re.compile(r"^\s*(?:(?:\u23f5\u23f5|\u23f8)\s+[a-z][a-z ]* on\b|\? for shortcuts)", re.I)


def _ghost_idle(rows):
    """True when the composer holds nothing but a GHOST, the faint suggestion Claude Code paints in an
    empty composer. `rows` still carry their colours: without them a ghost reads like a typed line, and the
    answer is no. Everything must be there: a rule, one prompt row at column 0 that is empty once its faint
    text is dropped, a rule, and under it a mode line as the LAST row with anything on it: a slash menu paints more
    rows there, and so does the shell that got the pane back from a Claude Code that left its last frame behind."""
    raw = list(rows or [])[-CAPTURE_FOOTER:]
    plain = [strip_sgr(r).rstrip() for r in raw]
    at = [i for i, r in enumerate(plain) if _COMPOSER_ANY.match(r)]
    if not at:
        return False
    i = at[-1]
    if not (plain[i][:1] == "\u276f" and 0 < i < len(plain) - 1
            and _RULE.match(plain[i - 1]) and _RULE.match(plain[i + 1])):
        return False
    under = [r for r in plain[i + 2:] if r.strip()]
    return len(under) == 1 and bool(_MODE_LINE.match(under[0])) \
        and bool(_COMPOSER_BARE.match(strip_ghost(raw[i])))


def classify(lines, harness="claude"):
    """Harness-dispatched footer classification.

    Missing harness means Claude, preserving every pre-adapter caller and pane.
    Harness strings are never unioned: identical text may intentionally mean
    different things under the two TUI grammars.

    ESCAPES ARE STRIPPED AT THIS DOOR, and were not until 2026-08-25. Every
    grammar below matches on visible text, so a row still carrying its SGR
    matched nothing and the pane came back `unknown`. That is fail-safe — the
    write gate holds on unknown — and it is still wrong: a live idle Codex pane
    captured with `-e` classified as `unknown` instead of `prompt-idle`.
    Nothing shipped hit it, because gate() happened to strip before calling
    here and no other caller passed escaped rows. It was an undocumented
    precondition on the most-called function in the file, held by luck rather
    than by anything, and filing the first escaped fixtures broke thirty-three
    scene assertions the moment they were read back.

    strip_sgr is a no-op on rows that have none, so this costs plain callers
    nothing and removes the whole class."""
    raw, lines = list(lines or []), [strip_sgr(l) for l in (lines or [])]
    if harness == "codex":
        return _classify_codex(lines)
    f = _classify_claude(lines)
    if f.state == "unknown" and _ghost_idle(raw):
        return Footer("prompt-idle", f.nudge, "\u276f")      # a dialog, a spinner or an error was ruled out first
    return f


def classifier_sha(full=False):
    """sha256 of this file with line endings normalised to LF (the 12-hex prefix for display,
    the full 64 hex with full=True, which is what the pinned lines carry): the pin every collector
    reports beside its output. Normalised because Git for Windows checks text out with CRLF
    by default, and a byte hash would then differ on a Windows runner for the identical grammar
    (S7 design, finding 3); .gitattributes pins LF as well, and either alone is enough."""
    with open(os.path.abspath(__file__), "rb") as f:
        h = hashlib.sha256(f.read().replace(b"\r\n", b"\n")).hexdigest()
    return h if full else h[:12]


def selftest():
    """The module stands alone and classifies. Run as `python3 -I _stem_classify.py --selftest`:
    -I keeps this file's own directory OFF sys.path, so an import of any brainstem sibling
    fails here, which is the point (S7 ships this one file, nothing beside it)."""
    leaked = sorted(m for m in sys.modules if m.startswith("_stem") and m != "_stem_classify")
    assert not leaked, "imports brainstem modules: %s" % leaked
    rule = "\u2500" * 40
    idle = [rule, "\u276f ", rule, "  ? for shortcuts"]
    assert classify(idle).state == "prompt-idle", classify(idle)
    assert classify(["\x1b[2m" + l + "\x1b[0m" for l in idle]).state == "prompt-idle"
    working = ["\u273b Cooking\u2026 (12s \u00b7 esc to interrupt)", rule, "\u276f ", rule]
    assert classify(working).state == "working", classify(working)
    shell = ["you@fabric:~$ "]
    assert classify(shell).state == "never-started", classify(shell)
    assert classify([]).state == "never-started", classify([])   # an empty pane: no agent
    # a GHOST in the composer (captured 2026-12-24 on 2.1.357, U+00A0 after the prompt) is an empty composer...
    mode = "\x1b[39m  \x1b[38;5;220m\u23f5\u23f5 auto mode on \x1b[38;5;248m(shift+tab to cycle)\x1b[39m"
    ghost = "\x1b[39m\u276f\u00a0\x1b[2mTry \"edit <filepath> to\u2026\"\x1b[0m"
    fresh = [rule, ghost, rule, mode]
    for m in (mode, "  \u23f5\u23f5 bypass permissions on", "  \u23f8 plan mode on (shift+tab to cycle)", "  ? for shortcuts"):
        assert classify([rule, ghost, rule, m]).state == "prompt-idle", (m, classify([rule, ghost, rule, m]))
    # ...and never outranks a dialog, a running turn or a fatal error on the same screen
    for above, want in ((["Do you want to proceed?", "\u276f 1. Yes", "  2. No"], "dialog"),
                        (["\u273b Cooking\u2026 (12s \u00b7 esc to interrupt)"], "working"),
                        (["\u23fa API Error: 500 Internal server error"], "dead")):
        assert classify(above + fresh).state == want, (want, classify(above + fresh))
        assert classify(above + [rule, "\u276f ", rule, mode]).state == want, want
    assert classify([rule, ghost, rule, "  \u23f5\u23f5 auto mode on (shift+tab to cycle) \u00b7 esc to interrupt"]).state == "working"
    assert classify(["Do you want to proceed?", "\u276f 1. Yes", "  2. No", mode]).state == "dialog"
    # whatever is not certain stays unknown
    typed = "\x1b[39m\u276f\u00a0"
    for what, rows in (("no colours: a ghost and a typed line look the same", [strip_sgr(r) for r in fresh]),
                       ("typed text", [rule, typed + "fix the parser", rule, mode]),
                       ("typed text, then faint text", [rule, typed + "fix\x1b[2m the parser\x1b[0m", rule, mode]),
                       ("a ghost painted in a colour", [rule, ghost.replace("[2m", "[38;5;248m"), rule, mode]),
                       ("colour 2 is green, not faint", [rule, typed + "\x1b[38;5;2mfix it\x1b[39m", rule, mode]),
                       ("true colour is not faint", [rule, typed + "\x1b[38;2;9;9;9mfix it\x1b[39m", rule, mode]),
                       ("no mode line", [rule, ghost, rule]),
                       ("another line under the composer", [rule, ghost, rule, "  something else"]),
                       ("no rule above", ["text", ghost, rule, mode]),
                       ("a shell under a frame Claude Code left behind", [rule, ghost, rule, mode, "user@host:~$ "]),
                       ("a bare shell prompt under it, past a blank row", [rule, ghost, rule, mode, "", "$ "]),
                       ("background colour 2", [rule, typed + "\x1b[48;5;2mfix it\x1b[49m", rule, mode]),
                       ("underline colour 2", [rule, typed + "\x1b[58;5;2mfix it\x1b[59m", rule, mode]),
                       ("the colon form is not parsed: it stays as text and holds", [rule, typed + "\x1b[38:5:2mfix it\x1b[39m", rule, mode]),
                       ("a menu under it", [rule, ghost, rule, mode, "  \u276f /clear   Start a new session"])):
        assert classify(rows).state == "unknown", (what, classify(rows))
    assert classify([rule, ghost, rule, mode, "", "\x1b[39m  "]).state == "prompt-idle", "blank rows under it are nothing"
    assert classify([rule, "\x1b[39m\u276f\u00a0\x1b[2mTry\x1b[38;5;0m this\x1b[0m", rule, mode]).state == "prompt-idle", \
        "faint, then a separate colour: still faint"
    assert _sgr_faint("48;5;2", False) is False and _sgr_faint("58;5;2", False) is False \
        and _sgr_faint("38;5;0", True) is True, "background, underline, and a colour 0 that resets nothing"
    assert _sgr_faint("2;38;5;0", False) is True and _sgr_faint("38;5;2", False) is False \
        and _sgr_faint("38;2;0;2;0;2", False) is True and _sgr_faint("", True) is False, "colour numbers"
    with open(os.path.abspath(__file__), "rb") as f:
        body = f.read()
    assert classifier_sha() == hashlib.sha256(body.replace(b"\r\n", b"\n")).hexdigest()[:12]
    # the same grammar checked out with CRLF must pin to the same sha
    assert hashlib.sha256(body.replace(b"\n", b"\r\n").replace(b"\r\r\n", b"\r\n")
                          .replace(b"\r\n", b"\n")).hexdigest()[:12] == classifier_sha()
    assert len(classifier_sha(full=True)) == 64 and classifier_sha(full=True)[:12] == classifier_sha()
    print("_stem_classify: selftest ok (classifier %s)" % classifier_sha())
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--sha"]:
        print(classifier_sha(full=True))
        sys.exit(0)
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    print("usage: _stem_classify.py --sha | --selftest", file=sys.stderr)
    sys.exit(2)
