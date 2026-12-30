#!/usr/bin/env python3
"""_stem — shared plumbing for the conductor's cockpit-* helpers.

Not a CLI. The four helpers next to this file (stem-status, stem-peek,
stem-send, stem-events) are single-file executables that import this by
inserting their own *realpath* dirname on sys.path — so they keep working
through the ~/.local/bin symlinks install.sh drops.

What lives here:

  tmux(...)          the ONLY place anything shells out to tmux. Honors
                     $COCKPIT_TMUX (path to a fake shim) so selftests run
                     with no live server. Never raises, never blocks forever.
                     On native Windows it answers through _stem_wezterm
                     instead when terminal_backend() says "wezterm".
  agent_window(...)  session -> window_id, resolved by window NAME ('agent')
                     then window index 1. Name-based targeting (`-t sess:agent`)
                     proved unreliable live — always resolve to a window_id.
  agent_target(...)  session -> where its agent ACTUALLY is: its own pane, or
                     the pane perch borrowed away from it, and NEVER a pane
                     perch borrowed IN from somewhere else. THE ONE resolver
                     for send / peek / status / sweep / transcript — see its
                     docstring for why looking inside the session is neither
                     enough nor, by itself, safe.
  classify(...)      footer classification from the last ~15 pane lines.
                     capture-pane is ground truth; @cc_state is only a hint.
  frozen_batch(...)  which of several panes did NOT repaint over a few seconds —
                     the only way to tell a running turn from a wedged one.
  events / cursor    byte-offset cursor over $CC_COCKPIT_STATE/events.jsonl,
                     tolerant of truncation, rotation and half-written lines.
  fake_tmux(...)     selftest support: a logging tmux shim written to a temp dir.

State home is $CC_COCKPIT_STATE or ~/.cockpit ($COCKPIT_HOME is taken — relay
uses it for ~/.claude/cockpit).

ponytail: no daemon, no deps — the bus is a file and the cursor is an integer.
"""
import hashlib
import io
import json
import os
import threading
import re
import secrets
import shutil
import subprocess
import sys
import time
# THE CLASSIFIER LIVES IN ITS OWN FILE (fleet RFC S2): one module every collector runs,
# pinned by its hash. Re-exported here so every existing `C.<name>` keeps working.
import _stem_flock as _flock  # noqa: E402  (the one portable lock: C.lock_ex / C.lock_sh / C.unlock)


def scratch_home(path):
    """{"HOME": path, "USERPROFILE": path}: the ONE way a selftest or a child points a home at a
    scratch directory. On Windows expanduser("~") reads USERPROFILE, not HOME, so a HOME alone
    left ~ at the REAL profile there: stem-skill's selftest wrote skills into the operator's own
    ~/.agents/skills on the real Windows machine (717a8d7). tools/scratch_home_lint.py holds every
    HOME assignment in bin/ to setting USERPROFILE beside it."""
    return {"HOME": path, "USERPROFILE": path}


def utf8_stdio():
    """stdout and stderr in UTF-8 on every OS (errors="replace"), whatever they are connected to.
    A pipe on Windows defaults to cp1252, so a tool's em dash went out as byte 0x97 and a parent
    reading UTF-8 died on it (the real Windows run of rows 24/21: stem-board-tui's no-tty
    refusal; R16's U+FFFD was the same class). Every tool that imports this module gets it;
    the three that do not (stem-codex-hook, stem-usage-capture, stem-watch-job) call the same
    lines themselves."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


utf8_stdio()
from _stem_flock import lock_ex, lock_sh, unlock  # noqa: E402,F401
from _stem_classify import (  # noqa: E402,F401
    CAPTURE_FOOTER,
    Footer,
    _ASK,
    _BG_WAIT,
    _BOX,
    _BYPASS_BOX,
    _CHOICE,
    _CODEX_CHOICE,
    _CODEX_COMPOSER_ANY,
    _CODEX_COMPOSER_BARE,
    _CODEX_MODEL,
    _CODEX_PRESS_ENTER,
    _CODEX_QUESTION,
    _CODEX_WORKING,
    _COMPOSER_ANY,
    _COMPOSER_BARE,
    _COMPOSER_RULE,
    _ESC_INTERRUPT,
    _FATAL,
    _HINT,
    _LIVE_TAIL,
    _NUDGE,
    _OPTION,
    _PROCESSING,
    _SGR,
    _SHELL_PROMPT,
    _SPIN,
    _SPIN_PROSE,
    _TURN_MARK,
    _sgr_faint,
    _WORKING_SPINNER,
    _YN,
    _classify_claude,
    _classify_codex,
    _clean,
    _codex_dialog_why,
    _composer_below_ask,
    _fatal_line,
    _has_cc_frame,
    classifier_sha,
    classify,
    strip_ghost,
    strip_sgr,
)

AGENT_WINDOW = "agent"          # cc-cockpit's per-project Claude window
FALLBACK_INDEX = "1"            # ...and the index it normally sits at
CAPTURE_DEFAULT = 60            # stem-peek's default
# What the groomer reads when it checks whether a quoted fragment is still on a
# pane. Deeper than the footer because a dialog an ask quotes can have scrolled
# up behind a wall of tool output without going anywhere.
CAPTURE_GROOM = 200
STALL_GAP = 1.5                 # seconds between freeze-probe captures
# Extra captures that must all be identical, so the probe spans GAP*ROUNDS =
# 4.5s. Was 2 (3.0s), which sat INSIDE the measured tail: real inter-write gaps
# in working panes ran to 3.38s over 8840 samples on 2026-08-17. The naps are
# batched across every working pane, so this costs one extra 1.5s per
# stem-status call and not one per session.
#
# This is still the twitchier of the two stall tests, deliberately. The daemon
# decides the same thing from a continuous byte stream and can afford
# STALL_QUIET = 10s of margin; a CLI that has to stop and stare cannot, and
# `--no-probe` is there for when even 4.5s is too much. Do not read the two
# numbers as one threshold that drifted.
STALL_ROUNDS = 3
# THE DAEMON'S SURVEY RE-READS A QUIET PANE AT MOST THIS OFTEN (2026-12-23, the
# coordinator host's idle CPU). A survey every 2 s used to capture every pane every pass:
# about 12 `capture-pane` forks per pass for a fleet sitting at finished prompts,
# most of the daemon's idle CPU and much of the tmux server's. A pane's screen
# changes only when its program writes, and tmux stamps every write on
# `#{window_activity}`, which the survey's `list-windows` already returns. So
# `survey(memo=...)` reuses the last capture of a pane whose window clock has not
# moved since that capture, and captures it anyway once the capture is this old.
# The backstop covers anything that redraws without output (a resize tmux reflows
# itself), and 30 s is its bound: at 10 s the backstop alone came to about 1.4 captures a
# second for 14 quiet panes (tools/stemd_idle_bench.sh). A working pane repaints every
# second, so it is captured every pass, as before. Only the daemon passes a memo: every
# CLI survey still captures everything.
SURVEY_RECAPTURE = 30.0

# ----- per-harness liveness --------------------------------------------------
#
# STALL IS A TEMPORAL MEASUREMENT, AND IT WAS CALIBRATED FOR ONE HARNESS.
# Claude Code repaints roughly once a second for as long as a turn runs — the
# spinner is a LOCAL render loop, so even a long API wait keeps it painting.
# That is the entire premise of stall detection here: silence cannot happen
# while a turn is alive, therefore silence means the render loop stopped.
#
# Codex does not make that promise, and nobody has measured whether it makes
# any. On 2026-08-21, hours after the operator rehosted the fleet, `mail-muncher` was
# reported `stalled — no output for 11s` while sitting healthy and idle, with
# no `recovered` line after it, because an unchanged Codex frame looks exactly
# like a Claude render loop that died.
#
# So the threshold is not tuned for Codex — it is WITHHELD. `expects_repaint`
# false means this code declines to infer anything from silence, and an
# unchanged Codex `working` frame stays `working`. That is the honest answer
# until somebody measures a real Codex repaint rate, and it fails toward
# saying nothing rather than toward crying wolf. Claude's numbers are
# untouched, byte for byte.
# `stall_quiet` is None for BOTH entries on purpose. The quiet threshold is
# stemd's `STALL_QUIET` and belongs to the daemon that measures it; naming it
# again here would be a second definition of one number, which is the drift
# this codebase keeps having to repair. What lives here is the QUESTION —
# should silence be read at all — and the daemon answers "how long" itself.
HARNESS_LIVENESS = {
    "claude": {"expects_repaint": True, "stall_quiet": None},
    "codex": {"expects_repaint": False, "stall_quiet": None},
}


def harness_liveness(harness=None):
    """Liveness metadata for a harness; unknown and missing both mean Claude."""
    return HARNESS_LIVENESS.get(harness or "claude", HARNESS_LIVENESS["claude"])


def expects_repaint(harness=None):
    """Can silence from this harness be read as a stopped render loop?"""
    return bool(harness_liveness(harness)["expects_repaint"])
ECHO_GRACE = 0.3                # settle window before typing — see stemd's
                                # drain loop, the one writer that still types
SEND_GAP = 4.5                  # enforced minimum between sends to one pane

# One list-windows call answers everything status needs: which sessions exist,
# where each agent window is, its @cc_state hint and its last activity.
WIN_FMT = ("#{session_name}|#{window_index}|#{window_id}|#{window_name}"
           "|#{@cc_state}|#{window_activity}")
# ...and one list-panes call answers the OTHER question a session name can now
# have: where its agent actually is. perch borrows panes between sessions with
# `join-pane`, so `#{session_name}` is where the pane is sitting and
# `#{@perch-home-session}` is whose it is. Both are needed, and so is
# `#{window_id}` — @cc_state and the activity clock are window facts, and a
# borrowed pane's window belongs to perch. Fields are '|'-separated because the
# label is EMPTY on almost every pane; see list_panes().
# THE HOME LABEL HAS TWO NAMES DURING THE MIGRATION, and the new one is
# APPENDED rather than inserted: this format is parsed positionally, so putting
# it beside the legacy field would shift `pane_current_command` and
# `@stem_harness` under every existing reader. Appending costs one index at the
# end and moves nothing.
#
# It is also the case the separator comment below was written for. This is the
# THIRD field whose value can be empty, and it is now trailing — whitespace
# splitting would have collapsed it into nothing at all rather than merely
# shifting a column.
PANE_FMT = ("#{pane_id}|#{session_name}|#{window_id}|#{@perch-home-session}"
            "|#{pane_current_command}|#{@stem_harness}"
            "|#{@mindseye-home-session}|#{@stem_claim}|#{@stem_author_role}"
            "|#{pane_pid}|#{@stem_account}|#{session_created}|#{@cc_role}"
            "|#{window_index}|#{pane_index}"
            # eye-contract/1 (SC-01), APPENDED for the reason above: what an attach needs to
            # know (clients on the session, its window-size option, the multiplexer's version)
            # and what a screen needs (the pane's size and cursor), all from this one call so
            # neither /api/fleet nor /api/screen forks tmux again. `#{window-size}` is an
            # OPTION read as a format variable; a multiplexer that cannot expand one leaves it
            # empty or (WezTerm's shim) as the literal `#{...}`, and both read as "not reported".
            "|#{session_attached}|#{window-size}|#{version}"
            "|#{pane_width}|#{pane_height}|#{cursor_x}|#{cursor_y}|#{cursor_flag}")


# ----- state home ------------------------------------------------------------


def state_home():
    """$CC_COCKPIT_STATE or ~/.cockpit. Never created here — readers must
    degrade to 'nothing yet' when it is missing (it is, before install)."""
    return os.environ.get("CC_COCKPIT_STATE") or os.path.expanduser("~/.cockpit")


def events_path():
    return os.path.join(state_home(), "events.jsonl")


def cursor_path():
    return os.path.join(state_home(), "events.cursor")


# ----- tmux ------------------------------------------------------------------


def tmux_bin():
    return os.environ.get("COCKPIT_TMUX") or "tmux"


# ----- the terminal backend: tmux, or WezTerm on native Windows -------------
#
# PORTED FROM THE host-b FORK, not designed here. The unpacked tree
# host-b ran stemd from (cut from main at 374d873) carried this seam and
# bin/_stem_wezterm.py; its bytes came off host-b through job
# 20260928-022737-e7e79e, sha256-verified against host-b's own listing
# (docs/receipts/2026-09-28-c0a819-host-b-inventory.md), and it was ruled
# ADOPT-AND-UPSTREAM on bar item 8. The selection logic below is the fork's,
# faithfully — including its one asymmetry: terminal_backend() falls back to
# "tmux" if the adapter cannot be imported, while tmux() reports 127. Both
# only differ when bin/_stem_wezterm.py is missing, and changing either is a
# redesign the ruling did not grant.
#
# THE KNOWN MISMATCH, stated so nobody finds it by outage: on nt this picks
# WezTerm whenever a wezterm binary is found and $COCKPIT_TMUX is unset. On
# host-b galaxy-brain runs psmux (a tmux.exe) and the measured conductor is
# a psmux session, with WezTerm's mux beside it — so this seam will look in
# WezTerm and not see that conductor unless COCKPIT_TMUX names psmux's
# tmux.exe. Which backend stemd needs there is monorepo M7's to MEASURE.
def terminal_backend():
    """The local pane provider. Tests that inject COCKPIT_TMUX stay on tmux."""
    if os.name == "nt" and not os.environ.get("COCKPIT_TMUX"):
        try:
            import _stem_wezterm
            if _stem_wezterm.available():
                return "wezterm"
        except (ImportError, OSError, ValueError):
            pass
    return "tmux"


def _hidden_win_kwargs():
    """subprocess kwargs that keep a child's console window from appearing.

    stemd on Windows runs windowless (started by a supervisor), so every
    console child it spawns -- tmux/psmux, python, git -- would otherwise pop
    a visible console. STARTF_USESHOWWINDOW + SW_HIDE hides the window without
    touching the process group or signal behaviour. {} off win32, so POSIX
    calls are unchanged."""
    if os.name != "nt" or not hasattr(subprocess, "STARTUPINFO"):
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return {"startupinfo": si}


def cmd_payload(command):
    """The text a `cmd.exe /d /s /c "..."` runs for `command` (a list): EVERY argument in double quotes, so the
    cmd metacharacters `| & < > ^` inside one stay data. The format strings this project hands tmux
    (WIN_FMT, PANE_FMT) are full of `|`, which an unquoted cmd line takes for a pipe: a .cmd tmux wrapper
    failed with "no tmux server" on the real Windows run of row 19. A `"` inside an argument is doubled, which
    both the C runtime (a literal quote) and cmd (the quote state flips twice) keep inside the quoted run.
    `%VAR%` in an argument would still be expanded by cmd; tmux arguments do not carry one."""
    return " ".join(_cmd_quote(str(a)) for a in command)


def _cmd_quote(arg):
    """One argument for cmd and the C runtime. A run of backslashes before a quote (an embedded one, or the
    closing one) is DOUBLED, as subprocess.list2cmdline does: the runtime reads 2n backslashes and a quote as n
    backslashes and a delimiter, and an odd count as a literal quote, so the argument C:\\ written as "C:\\"
    would lose its closing quote. An embedded quote is written as two quotes, not backslash-quote (see
    cmd_payload)."""
    out, bs = ['"'], 0
    for ch in arg:
        if ch == "\\":
            bs += 1
            continue
        if ch == '"':
            out.append("\\" * (bs * 2) + '""')
        else:
            out.append("\\" * bs + ch)
        bs = 0
    out.append("\\" * (bs * 2) + '"')
    return "".join(out)


def cmd_argv(command, comspec=None):
    """[comspec, "/d", "/s", "/c", '"<payload>"']: the outer quote pair is cmd's documented /s /c boundary.
    On Windows hand CreateProcess ONE string (cmd_line), not this list: CPython would re-escape the payload's
    quotes with backslashes, which cmd does not understand."""
    return [comspec or os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"), "/d", "/s", "/c",
            '"' + cmd_payload(command) + '"']


def cmd_line(command, comspec=None):
    argv = cmd_argv(command, comspec)
    return subprocess.list2cmdline(argv[:4]) + " " + argv[4]


def tmux(args, timeout=10):
    """Run tmux with args; return (rc, stdout). Never raises: no tmux binary,
    no server, a dead window — all degrade to a non-zero rc and empty output.

    On native Windows with WezTerm available (and no $COCKPIT_TMUX) the same
    argv is answered by _stem_wezterm.run() instead, in the same (rc, stdout)
    shape — see terminal_backend() above."""
    if os.name == "nt" and not os.environ.get("COCKPIT_TMUX"):
        try:
            import _stem_wezterm
            if _stem_wezterm.available():
                return _stem_wezterm.run(args, timeout=timeout)
        except (ImportError, OSError, ValueError):
            return 127, ""
    try:
        command = [tmux_bin(), *args]
        fake_dir = os.environ.get("COCKPIT_FAKE_DIR")
        if fake_dir:
            timeout = max(timeout, 60)     # selftests only: a busy node is not a pane that cannot be read
        if os.name == "nt" and fake_dir:
            command = [sys.executable, os.path.join(fake_dir, "tmux.py"), *args]
        # CreateProcess cannot execute a .cmd directly.  This branch is used
        # by the Windows selftest shim (and supports an explicitly configured
        # administrative wrapper); normal native operation never reaches it
        # because the WezTerm adapter above is selected first.
        use_shell = (os.name == "nt" and not fake_dir and
                     tmux_bin().lower().endswith((".cmd", ".bat")))
        if use_shell:
            # one string on real Windows (see cmd_argv); the list is the seam the POSIX selftests drive
            command = cmd_line(command) if sys.platform == "win32" else cmd_argv(command)
        # UTF-8 pinned both ways (fork, for Windows): without it the parent
        # decodes pane text with the console code page, and every footer glyph
        # this project classifies on (❯, ⏵, ✻) arrives as mojibake.
        p = subprocess.run(command, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           **_hidden_win_kwargs())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 127, ""
    return p.returncode, p.stdout


def list_windows():
    """Every window on the server as a dict. [] when there is no server."""
    rc, out = tmux(["list-windows", "-a", "-F", WIN_FMT])
    wins = []
    if rc != 0:
        return wins
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) < 6:
            continue
        session, index, wid, name, state, activity = parts[:6]
        if not wid:
            continue
        wins.append({
            "session": session,
            "index": index,
            "id": wid,
            "name": name,
            "state": state,
            "activity": int(activity) if activity.isdigit() else 0,
        })
    return wins


def sessions(wins):
    """Session names, in list-windows order, deduped."""
    seen, out = set(), []
    for w in wins:
        if w["session"] not in seen:
            seen.add(w["session"])
            out.append(w["session"])
    return out


def agent_window(session, wins=None):
    """The window_id of a session's agent window, or None.

    Resolution order: window named 'agent' -> window at index 1 -> the
    lowest-indexed window (so an oddly-built session still peeks somewhere
    rather than failing). Callers target the returned window_id, never a name.

    LOOKS INSIDE THE SESSION AND NOWHERE ELSE, which is why almost nothing
    should call it directly any more: a session whose pane perch borrowed still
    has windows, and this answers with the shell placeholder standing in them.
    `agent_target` is the one to ask; this stays the honest window half of it."""
    if wins is None:
        wins = list_windows()
    mine = [w for w in wins if w["session"] == session]
    if not mine:
        return None
    for w in mine:
        if w["name"] == AGENT_WINDOW:
            return w["id"]
    for w in mine:
        if w["index"] == FALLBACK_INDEX:
            return w["id"]
    return sorted(mine, key=lambda w: int(w["index"]) if w["index"].isdigit() else 999)[0]["id"]


def list_panes():
    """Every pane on the server as a dict. [] when there is no server.

    Split on '|' and not on whitespace, which is the whole reason PANE_FMT
    carries separators at all: the home label is unset on almost every pane and
    tmux expands an unset user option to nothing. There are now TWO such fields,
    the legacy `@perch-home-session` and the current `@mindseye-home-session`,
    and the second is trailing — so whitespace splitting would drop it entirely
    rather than shift it. Whitespace splitting
    would then quietly slide `pane_current_command` into the label's column —
    and the label is the one field this table exists to be asked about, so a
    parser that can confuse `zsh` for a session name is a parser that answers
    the borrowing question wrong in the direction that types somewhere."""
    rc, out = tmux(["list-panes", "-a", "-F", PANE_FMT])
    panes = []
    if rc != 0:
        return panes
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) < 5 or not parts[0]:
            continue
        pid, session, wid, legacy_home, cmd = parts[:5]
        harness = parts[5] if len(parts) > 5 else ""
        # CURRENT NAME FIRST, LEGACY AS FALLBACK — the one place this is
        # resolved, so no caller has to know the label is mid-migration.
        #
        # The fallback is not defensive padding. Measured on the live fleet
        # 2026-08-26, with step 1's dual-write running: %39 carried BOTH names,
        # and %0 carried ONLY `@perch-home-session=conductor` — stamped before
        # step 1 and never restamped. Reading the new name alone loses that pane
        # today, not at step 2.
        home = (parts[6] if len(parts) > 6 else "") or legacy_home
        panes.append({"id": pid, "session": session, "window": wid,
                      "home": home, "cmd": cmd, "harness": harness,
                      "claim": parts[7] if len(parts) > 7 else "",
                      "role": parts[8] if len(parts) > 8 else "",
                      "pid": parts[9] if len(parts) > 9 else "",
                      "account": parts[10] if len(parts) > 10 else "",
                      # the session record's instance (fleet RFC S2): trailing,
                      # so every older reader of this row is unchanged
                      "created": parts[11] if len(parts) > 11 else "",
                      # stem-home's pane label (`conductor` | `main`), read by the
                      # host placement seed (fleet RFC S3); trailing, like `created`
                      "cc_role": parts[12] if len(parts) > 12 else "",
                      # where the pane sits inside its session (trailing): the only unambiguous way to name it
                      # on a server whose window and pane ids repeat from one session to the next (psmux)
                      "win_index": parts[13] if len(parts) > 13 else "",
                      "pane_index": parts[14] if len(parts) > 14 else "",
                      # eye-contract/1 (SC-01), trailing: raw strings, read through
                      # pane_clients / pane_window_size / mux_info / pane_size / pane_cursor
                      "clients": parts[15] if len(parts) > 15 else "",
                      "window_size": parts[16] if len(parts) > 16 else "",
                      "mux_version": parts[17] if len(parts) > 17 else "",
                      "width": parts[18] if len(parts) > 18 else "",
                      "height": parts[19] if len(parts) > 19 else "",
                      "cursor_x": parts[20] if len(parts) > 20 else "",
                      "cursor_y": parts[21] if len(parts) > 21 else "",
                      "cursor_flag": parts[22] if len(parts) > 22 else ""})
    return panes


# ----- what the eye needs to attach and draw (eye-contract/1, SC-01) ---------
#
# Every value below comes from list_panes()'s one call. A value the multiplexer did not report is
# None, NEVER a guess: on psmux some of these formats may not expand, and an eye that reads None
# for `clients` must assume another client may be attached (EPIC-stemd-contracts decision 12).

#: tmux's `window-size` option values. Anything else is not reported.
WINDOW_SIZES = ("latest", "largest", "smallest", "manual")
_MUX_VERSION = re.compile(r"\A[A-Za-z0-9._+-]{1,32}\Z")


def _reported(value):
    """The format's value, or "" when the multiplexer did not expand it."""
    v = (value or "").strip()
    return "" if v.startswith("#{") else v


def _count(value):
    v = _reported(value)
    return int(v) if v.isdigit() and len(v) <= 9 else None


def pane_clients(pane):
    """How many clients are attached to the pane's session (`#{session_attached}`), or None."""
    return _count((pane or {}).get("clients"))


def pane_window_size(pane):
    """The session's effective `window-size` option, one of WINDOW_SIZES, or None."""
    v = _reported((pane or {}).get("window_size"))
    return v if v in WINDOW_SIZES else None


def mux_name():
    """Which multiplexer `tmux()` drives: WezTerm on native Windows without $COCKPIT_TMUX,
    psmux on Windows with it, tmux everywhere else. Decided from the platform, never asked."""
    if os.name == "nt" and not os.environ.get("COCKPIT_TMUX"):
        return "wezterm"
    if sys.platform == "win32":
        return "psmux"
    return "tmux"


def mux_info(pane):
    """{name, version}: version is `#{version}` when reported and plausible, else None."""
    v = _reported((pane or {}).get("mux_version"))
    return {"name": mux_name(), "version": v if _MUX_VERSION.match(v) else None}


def pane_size(pane):
    """(cols, rows) of the pane, each an int or None."""
    p = pane or {}
    return _count(p.get("width")), _count(p.get("height"))


def pane_cursor(pane):
    """{x, y, visible} when the multiplexer reported all three, else None."""
    p = pane or {}
    x, y, flag = _count(p.get("cursor_x")), _count(p.get("cursor_y")), _reported(p.get("cursor_flag"))
    if x is None or y is None or flag not in ("0", "1"):
        return None
    return {"x": x, "y": y, "visible": flag == "1"}


def screen_pane(wid, session, wins, panes):
    """The list_panes() row of `session`'s agent pane `wid` (a pane id, or the window id whose
    pane it is), scoped to that session as survey() scopes it, or {} when the list has none."""
    _wins_s, panes_s = session_scope(session, wins or [], panes or [])
    return next((p for p in panes_s if p.get("id") == wid), None) or \
        next((p for p in panes_s if p.get("window") == wid), None) or {}


def ids_collide(wins, panes):
    """True when one window id or pane id belongs to MORE THAN ONE session in these lists.

    tmux hands out `@N` and `%N` server-wide, so on tmux this is False and nothing that asks it changes. psmux runs
    one server per session and numbers from the start in each (the real Windows run of row 19: four sessions, one
    `@1`), so there a bare id names a different window in every session and resolves in only one of them: every
    session read the same pane and "shared a window" with the rest. Collision is the evidence, so it is asked of
    the data rather than of the OS."""
    for rows, key in ((wins or [], "id"), (panes or [], "window"), (panes or [], "id")):
        owner = {}
        for r in rows:
            if owner.setdefault(r[key], r["session"]) != r["session"]:
                return True
    return False


def qualified_target(target, session, wins, panes):
    """`target` (a window id `@N` or pane id `%N`) spelled so it can only mean THIS session's: `=session:INDEX`
    for a window and `=session:INDEX.PANE` for a pane, from the same lists. Unchanged if the lists do not carry
    the indexes (an older fixture), so the worst case is today's behaviour. Used only where ids_collide()."""
    if not target:
        return target
    if str(target).startswith("@"):
        w = next((w for w in wins or [] if w["session"] == session and w["id"] == target), None)
        return "=%s:%s" % (session, w["index"]) if w and w.get("index") != "" else target
    if str(target).startswith("%"):
        p = next((p for p in panes or [] if p["session"] == session and p["id"] == target), None)
        if p and p.get("win_index", "") != "" and p.get("pane_index", "") != "":
            return "=%s:%s.%s" % (session, p["win_index"], p["pane_index"])
    return target


PSMUX_ATTACHED_REFUSAL = ("psmux session is attached (or its state is unknown); typing could land in the "
                          "operator's pane")


def psmux_attached(session, run=None, platform=None):
    """Is a client attached to `session`? True / False, or None when that cannot be told (the session is not listed,
    or the command fails). False off Windows, without running anything: the threat is psmux resolving a target to
    the attached client's active pane. `run` and `platform` are test seams (default C.tmux and sys.platform)."""
    if (platform or sys.platform) != "win32":
        return False
    rc, out = (run or tmux)(["list-sessions", "-F", "#{session_name}\t#{session_attached}"])
    if rc != 0:
        return None
    for line in out.splitlines():
        name, _, count = line.rpartition("\t")
        if name == session:
            try:
                return int(count) > 0
            except ValueError:
                return None
    return None


def psmux_attached_refusal(session, state_home=None, platform=None, run=None):
    """"" when typing at `session` is allowed, else PSMUX_ATTACHED_REFUSAL. Allowed: not Windows, or nobody is
    attached, or the operator's switch file `psmux-attached-ok` is in the state home. Unknown refuses."""
    if psmux_attached(session, run=run, platform=platform) is False:
        return ""
    home = state_home or globals()["state_home"]()      # the parameter shadows the function of the same name
    if os.path.exists(os.path.join(home, "psmux-attached-ok")):
        return ""
    return PSMUX_ATTACHED_REFUSAL


_WINDOW_FORM = re.compile(r"=[^:=]+:[0-9]+\Z")


def window_qualified(target):
    """True for the WINDOW form of a qualified target, `=SESSION:INDEX`, and for nothing else.

    A real psmux resolves it to the right session when window and pane ids repeat across sessions (the ID-facts run
    on the Windows machine, 2026-11-29: `=s1:0` -> s1, `=s2:0` -> s2, while a bare `@1` resolved to ONE session), and typed
    keys reach the named session through it (his refreshed row 19 run at gb 27b26031, 4 of 4). The pane form
    `=SESSION:INDEX.PANE` is proven the same way: `proven_target` accepts both, and this function stays the window form
    alone because a window target types into the window's ACTIVE pane, so `ambiguous_window` and the drain's hold need to
    tell the two apart. A bare `@N`/`%N` is the very thing that misroutes and is neither."""
    return bool(_WINDOW_FORM.match(str(target or "")))


def ambiguous_window(target, session, panes):
    """True when `target` is the WINDOW form `=SESSION:INDEX` and that window holds MORE THAN ONE pane of the session.

    A window target types into the window's ACTIVE pane, so it is only as good as the guarantee that the window has one
    pane. `session_target` returns the pane form `=SESSION:INDEX.PANE` whenever `agent_target` can name the agent pane;
    it falls back to the window form only when it cannot (an agent run under a shell, so no pane reads as claude). With
    several panes in that window the active one may be anything, so a sender must not type there (brainstem's note on
    the lifts). Counted from the pass's own pane list by the indexes it carries; False for every other target."""
    if not window_qualified(target):
        return False
    idx = target.rsplit(":", 1)[1]
    return len([p for p in panes or [] if p.get("session") == session and str(p.get("win_index", "")) == idx]) > 1


_PANE_FORM = re.compile(r"=[^:=]+:[0-9]+\.[0-9]+\Z")


def proven_target(target):
    """True for the two qualified forms a real psmux has been seen to route correctly when ids repeat across sessions:
    the window form `=SESSION:INDEX` (the ID-facts run, 2026-11-29) and the pane form `=SESSION:INDEX.PANE` (the
    refreshed row 19 run at gb 27b26031: for typed keys `=S:I.P` and `=S:I` landed in the named session 4 of 4, while the
    bare pane id landed in the WRONG session 3 times of 4). A bare `@N` / `%N` is neither, and neither is a list that
    carries no indexes to build a form from. The refusal of a sender on a server whose ids repeat is lifted for exactly
    these targets and no others."""
    return window_qualified(target) or bool(_PANE_FORM.match(str(target or "")))


def session_scope(session, wins, panes):
    """(wins, panes) as `session` should see them: its own rows only where ids repeat across sessions (psmux), the
    lists untouched everywhere else (every tmux server)."""
    if ids_collide(wins, panes):
        return ([w for w in wins if w["session"] == session], [p for p in panes if p["session"] == session])
    return wins, panes


def session_target(session, wins=None, panes=None):
    """(target, wid) for a session's agent pane: `target` is what to hand to tmux, `wid` the raw id for anything that
    records one (bus events keep `window: wid`). (None, None) when the session has no agent pane.

    THE ONE RESOLVER every sender and reader is meant to go through (katra: option C).

      * ids unique across sessions (every tmux server: `ids_collide` is False): `target == wid`, exactly what
        `agent_target` returns, so every existing `-t @4` / `-t %27` is unchanged byte for byte;
      * ids repeat across sessions (psmux): the session's windows and panes are scoped to ITSELF before resolving, so
        `agent_target`, `target_harness`, `hint_rivals` and `target_is_viewer` cannot see another session's rows, and
        `target` is the qualified spelling `=SESSION:INDEX[.PANE]`, which can only mean this session's pane. If the
        lists carry no indexes (an older fixture) `qualified_target` leaves the id as it was: today's behaviour.

    `wins` and `panes` are the caller's one pair of server-wide reads, shared, never re-read here when given."""
    wins = list_windows() if wins is None else wins
    panes = (list_panes() if wins else []) if panes is None else panes
    if not wins:
        return None, None
    wins_s, panes_s = session_scope(session, wins, panes)
    wid = agent_target(session, wins_s, panes_s)
    if not wid:
        return None, None
    if wins_s is not wins:                      # scoped: ids repeat, so qualify
        return qualified_target(wid, session, wins_s, panes_s), wid
    return wid, wid


# A STAMP IS A CLAIM ABOUT THE PAST, and nothing ever retracts it. Only
# `stem-codex-hook` writes `@stem_harness`, only ever to "codex", and there is
# no un-stamp path anywhere in bin/ — so a pane that once ran Codex and is
# later reused for Claude Code keeps saying "codex" for the rest of its life.
# Measured 2026-08-24: galaxy-brain (%12), audio-studio (%10) and
# total-connect-client (%8) were all stamped codex while running Claude. The
# Codex grammar matches nothing on a Claude footer, so all three classified
# `unknown` — and `unknown` is not a cosmetic problem. gate() then looks for a
# `›` composer on a pane that paints `❯`, finds none, and answers
# ("hold", "no composer visible") for ever: three idle sessions that could not
# be delivered to, with nothing on the bus to say why.
#
# The pane carries the contradiction itself, already collected in PANE_FMT and
# needing no extra tmux call: `pane_current_command` was `2.1.241` on all
# three, the version string Claude Code's node process wears. It fails
# agent_command(cmd, "codex") and passes the Claude test. That is EVIDENCE,
# which is why this checks the command rather than running both grammars and
# preferring whichever looks more confident — two guesses do not make a fact.
#
# DELIBERATELY ONE-WAY AND DELIBERATELY NARROW. Only a codex stamp is doubted,
# because only a codex stamp can be stale. Only `claude` or a version number
# retracts it; `node` does NOT, even though agent_command accepts it for
# Claude, because a Codex build reporting `node` would demote itself here and
# the fleet would lose a real Codex pane to this check. Ambiguous evidence
# leaves the stamp standing.
_CLAUDE_PROOF = ("claude",)


def stamp_is_stale(pane):
    """Does this pane's own command retract its codex stamp? Evidence only.

    TWO OF THE GUARDS AROUND THIS ARE UNOBSERVABLE TODAY, and that is recorded
    here so the next mutation campaign does not spend an hour re-deriving it.
    A sweep on 2026-08-25 deleted each and the suite stayed green:

      - the `value == "codex"` test in pane_harness(). Doubting a claude stamp
        changes nothing because the retraction TARGET is "claude": a stamp that
        already says claude is retracted to the value it already had. It stops
        being a no-op the moment there is a third harness.
      - the `agent_command(cmd, "codex")` early return here. Every command that
        passes it — `codex`, `codex-*` — is also absent from _CLAUDE_PROOF and
        does not begin with a digit, so the fall-through answers False anyway.
        It stops being a no-op if _CLAUDE_PROOF ever overlaps a codex spelling.

    Both stay. They encode the rule the comment above states, and a guard that
    is currently redundant is how the rule survives the next edit; deleting
    them would leave the invariant resting on a coincidence of two unrelated
    lists. What they must NOT get is a fixture pretending to measure them."""
    cmd = os.path.basename(((pane or {}).get("cmd") or "").strip())
    if not cmd or agent_command(cmd, "codex"):
        return False
    # A CLAUDE RUN UNDER A SHELL READS "sh" (three fleet sessions), so the
    # command alone never retracted a stale codex stamp there: on 2026-11-09 a
    # nested `codex exec` stamped operator-c's Claude pane codex and 7 sends were held
    # 19 min, then refused (review N2). For a shell, look at the agent NEAREST
    # the pane in its process tree: a `claude` there retracts the stamp. No
    # agent found (a booting pane) still retracts nothing.
    if cmd in SHELL_COMMANDS and str((pane or {}).get("pid") or "").isdigit():
        return tree_agent(int(pane["pid"])) == "claude"
    return cmd in _CLAUDE_PROOF or cmd[:1].isdigit()


SHELL_COMMANDS = frozenset(("sh", "bash", "zsh", "dash", "fish", "ksh"))


def _children(pid):
    try:
        with open("/proc/%d/task/%d/children" % (pid, pid)) as f:
            return [int(x) for x in f.read().split()]
    except (OSError, ValueError):
        pass
    try:
        out = subprocess.run(["ps", "-o", "pid=", "--ppid", str(pid)], capture_output=True,
                             text=True, timeout=2, **_hidden_win_kwargs()).stdout
        return [int(x) for x in out.split() if x.isdigit()]
    except (OSError, subprocess.SubprocessError):
        return []


def _comm(pid):
    try:
        with open("/proc/%d/comm" % pid) as f:
            return f.read().strip()
    except OSError:
        return ""


def tree_agent(pid, children=None, comm=None, depth=6):
    """The agent nearest a pane's process, breadth first: "claude" or "codex",
    or None. Reads child pids and comm names only: never a process's argv or
    its env vars.
    A Codex nested under Claude is deeper, so the pane reads claude."""
    return tree_agent_pid(pid, children, comm, depth)[0]


def tree_agent_pid(pid, children=None, comm=None, depth=6):
    """(agent, pid) for the agent nearest a pane's process, or (None, None).
    tree_agent() is this without the pid; the account stamp needs the pid."""
    children, comm = children or _children, comm or _comm
    frontier, seen = [pid], {pid}
    for _ in range(depth):
        nxt = []
        for p in frontier:
            for c in children(p):
                if c in seen:
                    continue
                seen.add(c)
                name = comm(c)
                if name in _CLAUDE_PROOF or name[:1].isdigit():
                    return "claude", c
                if name == "codex" or name.startswith("codex-"):
                    return "codex", c
                nxt.append(c)
        frontier = nxt
        if not frontier:
            break
    return None, None


# ----- the account a session runs on (multi-account S5, G1, G2) --------------
#
# WHICH ACCOUNT A CLAUDE PROCESS USES IS FIXED AT LAUNCH and cannot be read back
# without its environment or a credential, and both are ruled out (review A2,
# the loop brief). So the account is RECORDED by whoever launched it, as a NAME,
# on the pane: `@stem_account` = "NAME:PID", where PID is the claude process the
# name was recorded for.
#
# THE PID IS WHAT KEEPS THE NAME FROM GOING STALE (review G2). A pane option
# outlives the process it described; `@stem_harness` said codex on Claude panes
# for days for exactly that reason. A respawned pane, or a `claude --resume`
# typed into the shell a lane fell back to, runs a DIFFERENT claude pid, so the
# old name no longer matches and the pane reads `unknown` until its launcher
# records it again. A name with no pid, or one we cannot check, is not trusted.
#
# UNRECORDED IS `unknown`, NEVER THE DEFAULT ACCOUNT (review G1). A session
# started by hand carries no name, and calling it "default" would put a guess
# into the 2:1 count. Allocation leaves `unknown` out of the count entirely.
ACCOUNT_OPT = "@stem_account"
ACCOUNT_UNKNOWN = "unknown"
ACCOUNT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,15}$")


def agent_pid(pane, children=None, comm=None):
    """The claude process a pane is running, as an int, or None. The pane's own
    process when claude IS the pane command, else the nearest claude in its
    tree. Child pids and comm names only, never argv or environ."""
    comm = comm or _comm
    raw = str((pane or {}).get("pid") or "").strip()
    if not raw.isdigit():
        return None
    pid = int(raw)
    own = comm(pid)
    if own in _CLAUDE_PROOF or own[:1].isdigit():
        return pid
    name, child = tree_agent_pid(pid, children, comm)
    return child if name == "claude" else None


def parse_account_stamp(value):
    """("NAME", PID) from an `@stem_account` value, or (None, None) when it is
    absent or malformed. A bare name with no pid is malformed on purpose."""
    name, _, pid = (value or "").strip().partition(":")
    if not ACCOUNT_NAME_RE.match(name) or not pid.isdigit():
        return None, None
    return name, int(pid)


def pane_account(pane, children=None, comm=None):
    """The account NAME this pane's claude was launched on, or "unknown".

    A name is believed only while the claude process it was recorded for is
    the one the pane is running now (G2); anything else is unknown (G1)."""
    name, pid = parse_account_stamp((pane or {}).get("account"))
    if name is None:
        return ACCOUNT_UNKNOWN
    live = agent_pid(pane, children, comm)
    if live is None or live != pid:
        return ACCOUNT_UNKNOWN
    return name


def session_accounts(sessions, wins=None, panes=None, children=None, comm=None):
    """{session: account NAME or "unknown"} for each named session, from one
    list-windows and one list-panes call.

    ONLY A PANE THE SESSION OWNS answers for it. A shell-fronted Claude pane
    (`sh`, `bash`: most of this fleet) fails agent_command(), so agent_target()
    can hand back a WINDOW, and the first pane in that window may be a guest
    perch borrowed in. Believing it credited the host with the guest's account
    and left the guest unknown (lap 1 critic, measured with fakes)."""
    wins = wins if wins is not None else list_windows()
    panes = panes if panes is not None else list_panes()
    out = {}
    for s in sessions:
        tgt = agent_target(s, wins, panes) if wins else None
        pane = next((p for p in panes if p["id"] == tgt), None) if tgt else None
        if pane is None and tgt:
            pane = next((p for p in panes if p["window"] == tgt
                         and pane_owner(p) == s), None)
        if pane is not None and pane_owner(pane) != s:
            pane = None
        if pane is None:
            # a borrowed shell-fronted pane: owned by s, running a claude
            pane = next((p for p in panes if pane_owner(p) == s
                         and agent_pid(p, children, comm) is not None), None)
        out[s] = pane_account(pane, children, comm) if pane else ACCOUNT_UNKNOWN
    return out


def stamp_account(target, name, wait=20.0, step=0.5, sleep=None, children=None,
                  comm=None):
    """Record that the claude in `target` was launched on account `name`.
    (True, pid) once written; (False, reason) when there is no claude to bind
    the name to within `wait` seconds, in which case NOTHING is written and the
    pane stays unknown. The caller is the launcher, which knows the account
    because it chose it; nothing here reads a token or an environment."""
    if not ACCOUNT_NAME_RE.match(name or ""):
        return False, "not an account name: %r" % (name,)
    sleep = sleep or time.sleep
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        rc, out = tmux(["display-message", "-p", "-t", target, "#{pane_pid}"])
        ppid = out.strip() if rc == 0 else ""
        if not ppid.isdigit():
            # No pane, or no pid for it: waiting will not produce one.
            return False, "no pane pid for %s" % target
        pid = agent_pid({"pid": ppid}, children, comm)
        if pid is not None:
            rc, _ = tmux(["set-option", "-p", "-t", target, ACCOUNT_OPT,
                          "%s:%d" % (name, pid)])
            return (True, pid) if rc == 0 else (False, "tmux set-option rc %d" % rc)
        if time.monotonic() >= deadline:
            return False, "no claude process in %s after %.0fs" % (target, wait)
        sleep(step)


def pane_harness(pane):
    """The authoritative pane-level harness, defaulting legacy panes to Claude.

    The stamp moves with a pane when perch uses ``join-pane``.  Missing means
    Claude so every pre-adapter pane retains its old behavior without a data
    migration.  Unknown values also take the conservative legacy path rather
    than turning an arbitrary command into an agent.

    A codex stamp the pane's own running command contradicts is treated as
    stale — see the block comment above for why that is measured, not guessed."""
    value = (pane or {}).get("harness") or "claude"
    if value not in ("claude", "codex"):
        return "claude"
    if value == "codex" and stamp_is_stale(pane):
        return "claude"
    return value


def agent_command(cmd, harness="claude"):
    """Does this pane look like it is running the stamped agent harness?

    conductor_pane()'s last-resort test, lifted verbatim so the two agree: a
    numeric command (claude is a node process the shell often reports by pid)
    or the two names it otherwise wears. Deliberately narrow — a `Python`
    cockpit TUI matching this once cost the Director its doorbell, and the
    comment at the bottom of conductor_pane() is the record of it.

    Codex is additive and stamp-gated: the word ``codex`` is never unioned into
    the Claude detector.  A shell command named codex without ``@stem_harness``
    remains outside the fleet; a stamped Codex pane accepts the installed
    binary's observed ``pane_current_command=codex`` spelling."""
    cmd = os.path.basename((cmd or "").strip())
    if harness == "codex":
        return cmd == "codex" or cmd.startswith("codex-")
    return bool(cmd) and (cmd[:1].isdigit() or cmd in ("claude", "node"))


def shell_fronted_agents(session, panes):
    """This session's own panes whose agent runs UNDER A SHELL, nearest first.

    A RESPAWNED PANE RUNS ITS AGENT UNDER `bash -c`, and `pane_current_command`
    then names the shell: a non-interactive bash that does not exec its last
    command keeps the foreground process group, and the agent is its child in
    that group. Measured 2026-11-10 after `restore.sh --relaunch` moved
    brainstem-accounts: claude was alive with its composer on screen in %34
    (window 0, `claude`), the pane read `bash`, agent_target fell through to
    agent_window's index-1 rule, and that is the `server` window, whose bare
    `$` classified `never-started`. stem-send would have refused it.

    Asked only when the session has NO pane whose own command is the agent, so
    an ordinary session never pays for the walk and never loses its direct pane
    to a shell whose tree happens to hold an agent too. Child pids and comm
    names only, through tree_agent (B4)."""
    out = []
    for p in panes:
        if p["session"] != session or pane_owner(p) != session:
            continue
        cmd = os.path.basename((p.get("cmd") or "").strip())
        pid = str(p.get("pid") or "")
        if cmd in SHELL_COMMANDS and pid.isdigit() \
                and tree_agent(int(pid)) == pane_harness(p):
            out.append(p)
    return out


def pane_owner(pane):
    """WHOSE pane this is, as opposed to where it happens to be sitting.

    The one place that answer is computed, because every rule below has to
    agree about it. perch stamps `@perch-home-session` on a pane when it MOVES
    it with `join-pane`, so the label is the owner whenever there is one, and
    the session the pane is currently in is the owner when there is not (which
    is almost every pane on the server — an unset user option expands to
    nothing). A label naming the session the pane is already in is a pane perch
    released and relabelled rather than one it borrowed; it is still that
    session's own, and both branches say so."""
    return pane["home"] or pane["session"]


def agent_target(session, wins=None, panes=None):
    """A session name -> the tmux target its agent is IN, or None.

    THE PANE IS THE SESSION, wherever the pane happens to be living. perch
    composes its workspace with `join-pane`, which MOVES a project's Claude
    pane into the `perch` session and leaves a shell window behind under the
    old name. Everything here that answered "which pane is this session's
    agent" by looking inside that session then read the placeholder: on
    2026-08-19 `orchard` was working away in pane %7 (borrowed into perch,
    `@perch-home-session=orchard`) while stem-status and the sweep called
    it `never-started`, rang the operator with a down-alarm for a healthy session, and
    stem-send refused to dispatch to it. Same defect as 95a3144's, one layer
    out: a tmux pane option travels with the pane, a session name does not.

    A BORROWED PANE IS NOT THE HOST'S, WHICHEVER WAY YOU ASK. The first cut of
    this said "the session's own windows win outright, whenever any pane in
    them is running an agent" — and a pane perch borrowed IN is sitting in
    perch's window, running an agent. So the rule claimed it: `perch`, which
    hosts %164 (`@perch-home-session=conductor`) and %7 (`=orchard`) and owns
    no composer of its own, resolved to one of its guests. The Watch then
    measured that pane's turn TWICE — once correctly as its home session's, and
    once as perch's — and on 2026-08-19, within twenty minutes, put two phantom
    `perch stalled` / `perch recovered` pairs on the bus for a session that has
    never run an agent in its life. `pane_owner` is the exclusion, applied once
    here so nothing downstream has to remember it.

    Resolution order, and each step earns its place:

      1. THE SESSION'S OWN PANE, sitting in the session. A stale
         `@perch-home-session` left on a pane perch has finished with must
         never outrank a session's live local composer, and this ordering is
         what guarantees it — the fallback is only ever consulted by a session
         with nothing of its own to offer. It answers with the PANE and not
         with `agent_window`'s window, because a window is measured through
         whichever pane is ACTIVE in it: `capture-pane -t @150` and
         `pipe-pane -t @150` in a perch-composed window read a guest, which is
         how the phantom above was measured even after the label was checked.
         Naming the pane makes the exclusion hold at measurement time and not
         merely at resolution time. Ties go to the pane in `agent_window`'s
         window, so the ordinary one-composer session resolves where it always
         did.
      2. THE BORROWED PANE: fleet-wide, the first pane this session OWNS
         wherever it sits. An EMPTY label matches nothing — every unborrowed
         pane on the server carries one, and a resolver that treated "" as a
         wildcard would hand back a stranger's pane for a session name nobody
         has ever heard of.
      3. `agent_window`'s answer anyway, which may be None. A session with
         windows but no agent anywhere is exactly what `never-started` is for,
         and stem-send's refusal ("no Claude in that pane, the text would be
         RUN") is right about it — it just has to be the answer of last resort
         rather than the first one. It is WITHHELD from a session that is
         merely hosting somebody else's agent in that window: there is nothing
         of this session's to measure there, and answering anyway is the
         phantom again by the back door — the same capture, the same stall, the
         same retraction. `None` reads as "no agent window", which is the
         truth about a workspace session, and no silent class is claimed for
         it (see SILENT/ALIVE: `-` proves nothing either way, so it neither
         alarms nor announces a recovery).

    `wins` and `panes` are passed in by anything resolving more than one
    session (survey, the drain loop) so the two server-wide calls are paid once
    per pass and not once per session."""
    if wins is None:
        wins = list_windows()
    if panes is None:
        panes = list_panes()
    wid = agent_window(session, wins)
    # "This session's own agent panes", computed ONCE. Both of the rules that
    # follow are a filter over this list and nothing else re-derives it.
    mine = [p for p in panes
            if pane_owner(p) == session
            and agent_command(p["cmd"], pane_harness(p))]
    local = [p for p in mine if p["session"] == session]
    if not local:
        local = shell_fronted_agents(session, panes)       # 1, under a shell
    if local:                                              # 1
        return next((p["id"] for p in local if p["window"] == wid),
                    local[0]["id"])
    if mine:                                               # 2
        return mine[0]["id"]
    if wid is not None and any(p["window"] == wid and pane_owner(p) != session
                               and agent_command(p["cmd"], pane_harness(p))
                               for p in panes):
        return None                                        # 3, withheld
    return wid                                             # 3


def target_harness(target, panes=None):
    """Harness stamped on ``target``; missing/unknown means Claude.

    Callers that already paid for ``list_panes`` pass it.  Direct send/peek
    paths resolve the pane option from tmux at the last responsible moment so
    a perch move cannot separate the classification grammar from the pane it
    describes."""
    if panes is not None:
        pane = next((p for p in panes if p["id"] == target), None)
        if pane is None and target and not target.startswith("%"):
            pane = next((p for p in panes if p["window"] == target
                         and p.get("harness")), None)
        return pane_harness(pane)
    if not target:
        return "claude"
    # ASK FOR THE RETRACTION IN THE SAME BREATH AS THE CLAIM. This path used to
    # request `#{@stem_harness}` alone and return it, which meant the staleness
    # test in pane_harness() guarded the survey path and not this one — so
    # `stem-send`, `stem-peek` and every other direct caller still classified a
    # Claude pane with the Codex grammar whenever an old stamp said codex, and
    # still held ("no codex composer …") for ever on a pane that was free.
    #
    # `pane_current_command` costs nothing extra: it is a second field in a
    # display-message call already being made, not a second shell-out, so the
    # drain loop pays the same as before. Piped rather than space-separated for
    # the reason PANE_FMT gives: the stamp is EMPTY on almost every pane, and a
    # space-separated pair would then hand back the command as the stamp.
    rc, out = tmux(["display-message", "-p", "-t", target,
                    "#{@stem_harness}|#{pane_current_command}|#{pane_pid}"])
    if rc != 0:
        return "claude"
    fields = (out.splitlines()[0].split("|") + ["", "", ""])[:3] if out.strip() \
        else ["", "", ""]
    return pane_harness({"harness": fields[0].strip(), "cmd": fields[1].strip(),
                         "pid": fields[2].strip()})


def target_window(target, wins=None, panes=None):
    """The window record a target sits in, or None.

    A window_id is its own answer; a borrowed pane's window is perch's, not the
    emptied home session's, and that is the honest place to read @cc_state and
    the activity clock from — cc-flag.sh stamps them on whatever window the
    pane is in when the turn ends."""
    if not target:
        return None
    if not target.startswith("%"):
        return next((w for w in (wins or []) if w["id"] == target), None)
    pane = next((p for p in (panes or []) if p["id"] == target), None)
    if pane is None:
        return None
    return next((w for w in (wins or []) if w["id"] == pane["window"]), None)


def capture(target, lines=CAPTURE_DEFAULT, esc=False):
    """The last `lines` lines of a pane, trailing blanks dropped.

    `-S -N` starts N lines into the scrollback and runs to the bottom of the
    visible pane, so it over-collects on purpose; the tail happens here.

    esc=True adds `-e`, keeping the SGR escapes. Only the doorbell wants them,
    and only because an agent's placeholder/autosuggestion is distinguishable
    from typed text by nothing except being dim — see strip_ghost()."""
    args = ["capture-pane", "-p"] + (["-e"] if esc else [])
    rc, out = tmux(args + ["-S", "-%d" % lines, "-t", target])
    if rc != 0:
        return []
    rows = out.split("\n")
    while rows and not rows[-1].strip():
        rows.pop()
    return rows[-lines:]




def footer_of(target, lines=CAPTURE_FOOTER, harness=None):
    """capture + classify in one go."""
    return classify(capture(target, lines), harness or target_harness(target))


# ----- the freeze probe: is `working` still true? ----------------------------
#
# The other half of the silent-death problem. A footer can say `working`
# forever: "esc to interrupt" and the spinner are painted text, and text does
# not go away when the process behind it wedges. The state machine has no event
# for "a turn that never ended" — nothing is emitted, so nothing rings.
#
# So measure instead of asserting. A live Claude Code turn repaints at least
# once a second (the spinner glyph rotates, the elapsed counter ticks). A pane
# that is byte-identical across several seconds is not running; it is stuck.
# This is a reading, not a claim — which is the only kind of alert worth having.


def pane_in_mode(target):
    """True when the pane is in copy/scrollback mode. Such a pane is frozen ON
    PURPOSE — a human scrolled it — and must never be reported stalled."""
    rc, out = tmux(["display-message", "-p", "-t", target, "#{pane_in_mode}"])
    return rc == 0 and out.strip() == "1"


def frozen_batch(first, gap=STALL_GAP, rounds=STALL_ROUNDS, lines=CAPTURE_FOOTER,
                 sleep=None):
    """Which of these panes did not repaint?

    `first` is {target: already-captured footer} — the classification pass
    already paid for that capture, so this only adds the re-reads. Panes drop
    out the moment they change, so the healthy case costs one `gap` and the
    batch is done in parallel wall-clock rather than per-pane."""
    import time as _t
    nap = sleep or _t.sleep
    still = set(first)
    for _ in range(max(1, rounds)):
        if not still:
            break
        nap(gap)
        for target in sorted(still):
            if capture(target, lines) != first[target]:
                still.discard(target)
    return {t for t in still if not pane_in_mode(t)}


def fmt_secs(secs):
    """3.0 -> '3s', 90 -> '1m30s'. For 'no repaint in Ns' messages."""
    secs = int(round(secs))
    return "%dm%02ds" % (secs // 60, secs % 60) if secs >= 60 else "%ds" % secs


# ----- the survey: every session, classified ---------------------------------


def hint_rivals(win, panes, session):
    """Other sessions that could have written this window's hook hint.

    THE QUESTION IS WHO CAN WRITE IT, NOT WHO IS SITTING THERE, and getting
    that wrong in the obvious direction breaks the legitimate case. Both
    `cc-flag.sh` and `stem-codex-hook` set `@cc_state` with `set-window-option`
    on the window their pane is in, so only an AGENT pane can ever author one. A
    borrowed composer sitting in perch's window beside two `zsh` panes has
    exactly one possible author — itself — and its hint is its own; suppressing
    that would throw away a true reading to avoid a false one. A window holding
    two agents owned by two sessions has two authors and no way to tell which
    wrote what, and that is the case with no honest answer.

    Empty set means "attributable", which is every ordinary session."""
    if not win:
        return set()
    authors = set(pane_owner(p) for p in (panes or [])
                  if p["window"] == win["id"]
                  and agent_command(p["cmd"], pane_harness(p)))
    return authors - {session} if len(authors) > 1 else set()


# ----- viewer panes: a client showing ANOTHER session's pane ---------------
#
# perch on the laptop is the operator's window onto the Conductor: its pane runs
# `ssh -t fabric tmux attach -t conductor`, so what is ON it is the
# Conductor's Claude, and every classifier reads it as a Claude session. Its
# byte clock, though, is an ssh client's — quiet whenever the far pane is
# quiet, bursty when a network hop buffers — so the liveness verdict flapped
# stalled/recovered dozens of times an hour, and each flap woke the Conductor's
# drain to read about its own pane through a window. A viewer has no liveness
# of its own to report; the session it shows reports its own, where it runs.
#
# Decided on the pane's FOREGROUND COMMAND, which is a measurement: a Claude or
# Codex pane is never in the foreground as one of these. And by name for the
# one viewer the fleet already runs, so a peer still on older code — which
# emits the flapping lines with no `viewer` mark — is quiet in the drain
# before it upgrades.
VIEWER_COMMANDS = ("ssh", "mosh", "mosh-client", "et", "tmux", "psmux", "screen")
VIEWER_SESSIONS = ("perch", "eye")
VIEWER_LIVENESS = ("stalled", "recovered")


def is_viewer_command(cmd):
    """True when a pane's foreground command is a terminal CLIENT."""
    base = os.path.basename(str(cmd or "").strip()).lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base in VIEWER_COMMANDS


def target_is_viewer(target, panes):
    """Is the pane `target` resolves to a client view of somewhere else?"""
    pane = next((p for p in panes or () if p["id"] == target), None)
    if pane is None and target and not str(target).startswith("%"):
        pane = next((p for p in panes or () if p["window"] == target), None)
    return bool(pane) and is_viewer_command(pane.get("cmd"))


def viewer_liveness(ev):
    """A stalled/recovered line about a VIEWER, which says nothing about any
    session. Never the Conductor's own: its stall is the one the sweep must
    still escalate, and it is measured on its own pane, not through a window."""
    if not isinstance(ev, dict) or ev.get("state") not in VIEWER_LIVENESS:
        return False
    if ev.get("session") == CONDUCTOR_NAME:
        return False
    return ev.get("viewer") is True or ev.get("session") in VIEWER_SESSIONS


# ----- session-unowned this machine cannot act on ------------------------
#
# A `session-unowned` line asks for a placement. Two kinds of it can never be
# answered here, and each woke the drain once per instance for nothing:
# - a VIEWER (eye on a Windows host, 2026-12-04): a client window has no project to
#   own it. Matched by the `viewer` mark, or by name (VIEWER_SESSIONS) for a peer
#   whose stemd predates the mark. Never the Conductor.
# - a session on another host this machine does not serve: `stem-place` refuses
#   to place it ("does not serve host"), and the fold refuses a placement
#   mirrored for another host (H5). The operator lists it with
#   `stem-place --exempt HOST SESSION`, one `host:session` per line in
#   UNOWNED_EXEMPT under the state home. Only this machine's own file counts;
#   nothing on the bus can add to it.
# Both stay on the bus. Only session-unowned is matched: a stuck page still wakes.
UNOWNED_STATE = "session-unowned"
UNOWNED_EXEMPT = "unowned-exempt"
# the same plain names _stem_liveness folds placements with (it imports this module)
_EXEMPT_HOST_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
_EXEMPT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_unowned_exempt_cache = [None, frozenset()]


def unowned_exempt_path():
    return os.path.join(state_home(), UNOWNED_EXEMPT)


def read_unowned_exempt(path=None):
    """frozenset of (host, session) on the exempt list; empty when absent or unreadable.
    Cached on (path, mtime, size), so the drain's per-event check costs one stat."""
    path = path or unowned_exempt_path()
    try:
        st = os.stat(path)
    except OSError:
        return frozenset()
    sig = (path, st.st_mtime_ns, st.st_size)
    if _unowned_exempt_cache[0] == sig:
        return _unowned_exempt_cache[1]
    out = set()
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(1 << 16)
    except OSError:
        return frozenset()
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        host, _, ses = line.partition(":")
        if _EXEMPT_HOST_RE.match(host) and _EXEMPT_NAME_RE.match(ses):
            out.add((host, ses))
    _unowned_exempt_cache[:] = [sig, frozenset(out)]
    return _unowned_exempt_cache[1]


def unowned_exempt(ev, exempt=None):
    """'viewer' or 'listed' for a session-unowned this machine cannot act on, else ''."""
    if not isinstance(ev, dict) or ev.get("state") != UNOWNED_STATE:
        return ""
    lv = ev.get("liveness")
    if not isinstance(lv, dict):
        return ""
    host, ses = lv.get("host"), lv.get("session")
    if not (isinstance(host, str) and isinstance(ses, str) and host and ses):
        return ""
    if ses == CONDUCTOR_NAME:
        return ""
    if lv.get("viewer") is True or ev.get("viewer") is True or ses in VIEWER_SESSIONS:
        return "viewer"
    if (host, ses) in (read_unowned_exempt() if exempt is None else exempt):
        return "listed"
    return ""


def memo_capture(memo, tgt, wid, win, lines, now=None, recapture=SURVEY_RECAPTURE):
    """The pane rows for `tgt`: a fresh `capture`, or, from `memo`, the last capture of
    the same window when tmux says nothing was written to that window since. `memo` is
    {target: {"wid", "act", "at", "rows"}}, owned by one caller (the daemon's survey
    loop); None means capture, always.

    REUSED ONLY WHEN ALL HOLD: the window clock (`activity`, whole seconds) is non-zero
    and unchanged; it is BELOW the whole second the last capture started in, so output in
    that same second cannot hide behind an equal stamp (the racy-stat rule); and that
    capture is younger than `recapture` by `now`. `at` is taken BEFORE the capture, so
    anything written during or after it carries a stamp at or past `at`'s second and
    forces the next read. A clock that steps backwards also forces it."""
    act = (win or {}).get("activity") or 0
    now = time.time() if now is None else now
    m = memo.get(tgt) if memo is not None else None
    if (m is not None and m["wid"] == wid and act and m["act"] == act
            and act < int(m["at"]) and 0 <= now - m["at"] < recapture):
        return m["rows"]
    rows = capture(tgt, lines)
    if memo is not None:
        memo[tgt] = {"wid": wid, "act": act, "at": now, "rows": rows}
    return rows


def survey(lines=CAPTURE_FOOTER, probe=True, gap=STALL_GAP, rounds=STALL_ROUNDS,
           sleep=None, memo=None):
    """[{session, state, activity, pane, note, why, wid}] — one row per session.

    `memo` (the daemon's survey loop only): reuse a quiet pane's last capture, see
    `memo_capture` and SURVEY_RECAPTURE. Absent, every pane is captured, as always.

    Two passes, because one of the seven verdicts cannot be read off a single
    frame: everything is classified from one capture, then the panes that
    claimed `working` are re-read a couple of seconds later. The ones that
    never repainted are `stalled`.

    Unsorted — stem-status wants attention-first, stem-sweep wants none.
    Lives here rather than in either of them because both must agree about what
    a pane is doing, and the sweep runs with nobody watching it."""
    wins = list_windows()
    # One list-panes for the whole pass, not one per session: the borrowing
    # question is server-wide and the answer is the same for everybody in it.
    panes = list_panes()
    out, live, targets = [], {}, {}
    for name in sessions(wins):
        # ONE RESOLVER (katra: option C). `tgt` is what tmux is read through, `wid` the raw id the rows and the bus
        # record. On a tmux server they are the same string and the lists are the whole server's, exactly as before.
        # Where ids REPEAT across sessions (psmux) the session's rows are scoped to itself and `tgt` is the qualified
        # =SESSION:INDEX.PANE, so four sessions that each have @1 are four windows, not one (the real Windows run of
        # row 19: all four read the same pane, and "shared a window" with each other).
        tgt, wid = session_target(name, wins, panes)
        wins_s, panes_s = session_scope(name, wins, panes)
        win = target_window(wid, wins_s, panes_s)
        targets[name] = tgt
        if wid is None:
            out.append({"session": name, "state": "-", "activity": 0,
                        "pane": "-", "note": "no agent window", "why": "",
                        "wid": None, "harness": "claude"})
            continue
        pane = memo_capture(memo, tgt, wid, win, lines)
        harness = target_harness(wid, panes_s)
        f = classify(pane, harness)
        # `win` is whatever window the target is in NOW, and it can be None for
        # a pane that moved between the two server-wide calls above. The hints
        # it carries are hints; the classification is the measurement.
        #
        # AND A SHARED WINDOW'S HINTS BELONG TO NOBODY. `@cc_state` and
        # `#{window_activity}` are WINDOW-scoped, and perch composes windows
        # holding panes from several sessions — so one option and one clock get
        # read under every one of their names. Measured 2026-08-27: perch's
        # window @3 held %7 (perch), %0 (conductor's) and %12
        # (galaxy-brain's), and `stem-status` reported galaxy-brain `working`
        # with an age resetting to 1s for over an hour while it sat at a
        # finished handoff, its pane byte-identical from 17:45 to 18:53. The
        # hint was the CONDUCTOR's turn, and the clock was the conductor's
        # output; neither was ever about galaxy-brain.
        #
        # This is the third time `#{window_activity}` has been read as "this
        # pane" when it meant "some pane in this window" — see docs/PROBES.md
        # §6, where it is already listed — and `@cc_state` has the identical
        # defect for the identical reason. It is fixed the way the other two
        # were: NO CLAIM. The classification below is a measurement of THIS
        # pane and stands; the hints are dropped and the row says why.
        rivals = hint_rivals(win, panes_s, name)
        hint_state = (win or {}).get("state") or "-"
        hint_act = (win or {}).get("activity") or 0
        notes = []
        if f.nudge:
            notes.append("/clear to save %s tokens" % f.nudge)
        if rivals:
            hint_state, hint_act = "-", 0
            notes.append("shares a window with %s — the hook hint and the "
                         "activity clock could be either one's"
                         % ", ".join(sorted(rivals)))
        viewer = target_is_viewer(wid, panes_s)
        if viewer:
            notes.append("a viewer (client of another session's pane) — no "
                         "liveness verdict of its own")
        # The pane's identity for the session record (fleet RFC S2): the agent
        # PANE, its pid and its session's creation time, from the same
        # list-panes call, so no extra tmux round trip.
        _p = next((p for p in panes_s if p["id"] == wid), None) or \
            next((p for p in panes_s if p["window"] == wid), None) or {}
        out.append({"session": name, "state": hint_state,
                    "activity": hint_act, "pane": f.state,
                    "note": "  ".join(notes),
                    "why": f.why, "wid": wid, "harness": harness,
                    "viewer": viewer, "pane_id": _p.get("id", ""),
                    "pane_pid": _p.get("pid", ""), "created": _p.get("created", ""),
                    "cc_role": _p.get("cc_role", ""),
                    # eye-contract/1 (SC-01): from the same list-panes row, so no extra fork
                    "clients": pane_clients(_p), "window_size": pane_window_size(_p),
                    "mux": mux_info(_p)})
        if f.state == "working" and not viewer:
            live[tgt] = pane

    if memo is not None:
        seen = set(targets.values())
        for gone in [k for k in memo if k not in seen]:
            del memo[gone]               # a pane that left keeps nothing here
    if probe and live:
        waited = fmt_secs(gap * max(1, rounds))
        for frozen in frozen_batch(live, gap, rounds, lines=lines, sleep=sleep):
            for r in out:
                # A frozen frame is only EVIDENCE for a harness that promises
                # to repaint. For any other, the freeze probe measured
                # something real and it means nothing, so the row keeps the
                # `working` its footer actually showed.
                if targets.get(r["session"]) == frozen and r["wid"] is not None and \
                        expects_repaint(r.get("harness")):
                    # `why` stays the line that said `working` — for a stall
                    # that IS the evidence, since the point is that it is still
                    # on screen and no longer true.
                    r["pane"] = "stalled"
                    r["note"] = ((r["note"] + "  ") if r["note"] else "") + \
                        "no repaint in %s — turn never ended" % waited
    return out


# ----- event bus -------------------------------------------------------------


def read_cursor():
    try:
        with open(cursor_path(), "r", encoding="utf-8") as f:
            return max(0, int((f.read().strip() or "0")))
    except (OSError, ValueError):
        return 0


def write_cursor(offset):
    """Persist the byte offset. Creates the state home if needed."""
    path = cursor_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("%d\n" % max(0, int(offset)))
    os.replace(tmp, path)


def split_bus(text, keepends=False):
    """Bus text as lines, split on "\\n" and NOTHING ELSE (review G1-4 on 3ded59c).

    `str.splitlines()` also breaks on U+2028, U+2029, U+0085, \\x0b, \\x0c and
    \\x1c-\\x1e, and the bus is written with ensure_ascii=False, so any of those
    can sit raw inside a JSON string: one event became two unparseable halves.
    Same shape as splitlines() otherwise: no final empty element, and
    `keepends` keeps each "\\n"."""
    parts = text.split("\n")
    tail = parts.pop()
    if keepends:
        parts = [p + "\n" for p in parts]
    if tail:
        parts.append(tail)
    return parts


def unconsumed():
    """(text, new_offset) for everything past the cursor.

    Rules: a missing events.jsonl is 'nothing yet', not an error. A cursor
    beyond EOF means the log was truncated or rotated — reset to 0 and replay.
    A half-written trailing line (a hook mid-append) is left unconsumed so the
    next call gets it whole."""
    path = events_path()
    try:
        size = os.path.getsize(path)
    except OSError:
        return "", 0
    off = read_cursor()
    if off > size:
        off = 0
    try:
        with open(path, "rb") as f:
            f.seek(off)
            raw = f.read()
    except OSError:
        return "", off
    # CUT AND COUNT ON THE RAW BYTES, decode only afterwards (katra
    # 2026-10-24 bus-pump offset). An invalid byte decodes to U+FFFD, which
    # re-encodes to three bytes, so an offset taken from the decoded text ran
    # past the real file position: the cursor landed past EOF and the next
    # read reset to 0 and replayed the whole bus.
    cut = raw.rfind(b"\n")
    raw = raw[:cut + 1] if cut >= 0 else b""
    return raw.decode("utf-8", "replace"), off + len(raw)


def unconsumed_count():
    """Lines past the cursor, counted as they stream past. The same rules as
    unconsumed() (a cursor past EOF counts from 0; a half-written last line is
    not counted) without holding the text: /api/bus calls this on every
    overview poll, and unconsumed() materialises everything past the cursor,
    about 6x its size (50 MB of bus took 285 MB). Harmless while the Conductor
    keeps up; a cursor reset to 0 would make each poll cost gigabytes."""
    path = events_path()
    try:
        size = os.path.getsize(path)
    except OSError:
        return 0
    off = read_cursor()
    if off > size:
        off = 0
    n = 0
    try:
        with open(path, "rb") as f:
            f.seek(off)
            for line in f:
                if line.endswith(b"\n") and line.strip():
                    n += 1
    except OSError:
        return 0
    return n


def parse_event(line):
    """A dict for a well-formed event line, else None. Bad lines are the
    hook's problem, never a crash here."""
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


# ----- bus integrity: append-only, and now checked -------------------------
#
# THE CONTRACT IS APPEND-ONLY and on 2026-08-17 something rewrote the bus in
# place anyway. The file shrank, every cursor pointing past the new end reset
# to zero, and the Conductor replayed twelve days — 5,001 events — as if they
# had just happened. Nothing anywhere said the file had changed underneath it.
# That is the project's own recurring failure with a new address: a signal that
# stops being true has to say so.
#
# WHY A CHECKSUM AND NOT A SIZE CHECK. Size catches a truncation only while the
# file is still short. A rewrite that drops the first ten days and then keeps
# appending is BIGGER than the original within a day, and a size watcher sees
# nothing wrong ever again. But the first bytes of an append-only log are
# immutable by definition, so a head checksum catches every in-place rewrite
# whatever the size does afterwards. That is the whole reason this is not three
# lines comparing integers.
#
# THREE SIGNALS, because they fail in different directions:
#   inode      the file was REPLACED (rename, mv, recreate). The only one that
#              catches a replacement identical in both size and head.
#   size       it shrank. What a reader hits first, and the number a human
#              wants quoted, so it is reported ahead of the head when both fire.
#   head sha   it was rewritten IN PLACE and grew back. The one no size
#              comparison can ever see, and the reason this is not three lines
#              comparing integers.
#
# WHO DID IT IS NOT RECOVERABLE and this does not pretend otherwise. After the
# fact the filesystem knows what changed, not who changed it. The event names
# WHAT — old and new size, both head checksums, both first-event timestamps, and
# how much history is gone — which is enough to attribute it to a window of time
# and to whatever else was running then.

BUS_HEAD = 4096                 # bytes of head to fingerprint
BUS_INTEGRITY = "bus-integrity.json"
BUS_REWRITTEN = "bus-rewritten"


def integrity_path():
    return os.path.join(state_home(), BUS_INTEGRITY)


def bus_fingerprint(path=None, head_len=BUS_HEAD):
    """{ino, size, head, head_len, first_ts} for the bus, or None if absent.

    `head` is sha256 over the first `head_len` bytes, and `head_len` RECORDS
    HOW MANY WERE ACTUALLY READ — which is the whole correctness of this.
    Hashing "the first 4096 bytes" of a 2KB file hashes the entire file, so
    every append changes the digest and every append looks like a rewrite. The
    selftest caught exactly that. A comparison must therefore re-hash the SAME
    prefix length the baseline used, not a window that grows with the file."""
    path = path or events_path()
    try:
        st = os.stat(path)
        with open(path, "rb") as f:
            head = f.read(max(0, head_len))
    except OSError:
        return None
    first_ts = 0
    nl = head.find(b"\n")
    if nl > 0:
        try:
            first = json.loads(head[:nl].decode("utf-8", "replace"))
            first_ts = int(first.get("ts") or 0) if isinstance(first, dict) else 0
        except ValueError:
            first_ts = 0
    return {"ino": st.st_ino, "size": st.st_size, "head_len": len(head),
            "head": hashlib.sha256(head).hexdigest(), "first_ts": first_ts}


def load_integrity():
    try:
        with open(integrity_path(), encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def save_integrity(fp):
    """Best effort. A baseline we could not persist means one duplicate report
    after a restart, which is far cheaper than refusing to watch."""
    try:
        path = integrity_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(fp, f, sort_keys=True)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def bus_violation(prev, now):
    """A one-line description of how the bus stopped being append-only, or None.

    Ordered by how much the reader can conclude from it: replacement first,
    then in-place rewrite, then a bare shrink. Growth alone is never a
    violation — that is the file working."""
    if not prev or not now:
        return None
    if prev.get("ino") and now["ino"] != prev["ino"]:
        return "replaced (inode %s -> %s)" % (prev["ino"], now["ino"])
    # SIZE BEFORE HEAD, because both fire on a truncation and "truncated,
    # N bytes gone" is the more useful sentence than "the head changed".
    if now["size"] < prev.get("size", 0):
        return "truncated (%d -> %d bytes)" % (prev["size"], now["size"])
    if prev.get("head") and now["head"] != prev["head"]:
        return "rewritten in place (head sha %s -> %s)" % (
            prev["head"][:12], now["head"][:12])
    return None


def bus_integrity_event(prev, now, why, at=None):
    """The one loud line. Everything a reader needs to size the damage.

    IT LANDS AT THE END OF THE REWRITTEN FILE, which is the best an append-only
    log can do and is worth understanding rather than working around: a
    Conductor mid-replay reaches this last, after the stale history. So the
    message leads with the instruction — what you just read is a REPLAY — and
    `CLAUDE.md` says the same, because the event cannot arrive before
    the confusion it explains."""
    lost = max(0, prev.get("size", 0) - now["size"])
    gap = ""
    if prev.get("first_ts") and now.get("first_ts") \
            and now["first_ts"] > prev["first_ts"]:
        gap = " · history before %s is GONE" % time.strftime(
            "%Y-%m-%d %H:%M", time.localtime(now["first_ts"]))
    return {"ts": int(at or time.time()), "session": "", "window": "",
            "state": BUS_REWRITTEN,
            "msg": ("THE BUS IS APPEND-ONLY AND SOMETHING BROKE THAT: %s%s. "
                    "Any events you just read from before this line may be a "
                    "REPLAY of old history, not new activity — check their "
                    "timestamps before acting. %s bytes no longer present."
                    % (why, gap, lost))[:400],
            "cwd": "", "ntype": "", "source": "stemd", "last_msg": "",
            "bus": {"why": why, "was": prev, "now": now, "lost_bytes": lost}}


# ----- the deterministic filter: what is worth a Conductor turn ---------------
#
# ONE TABLE, TWO MOMENTS. "Should this wake the Director" and "should the
# Director read this" are the same question asked before and after it is awake,
# so they are one implementation here rather than two that agree today. The
# nudge asks whether the unread tail holds anything worth a turn; the reader
# asks which lines to show. Neither has its own opinion.
#
# MEASURED, on the live bus, 2026-08-17: 4451 events over 12.0 days = 370/day,
# of which the Director's OWN lifecycle events are 2337 — over half the bus is
# it watching itself. The ruled filter (ARCHITECTURE-RATIFIED.md carried-forward
# point 1, PROPOSALS-CONDUCTOR.md §2.1) plus the rules below take that to
# 49.1/day with no model in the loop. The point of the number is the
# denominator: everything else in that document is priced against how much the
# Director must read.
#
# THE FIRST VERSION WAS TOO BROAD, and one live batch found it. See
# `event_noise`: dropping `done` wholesale hid a fleet session's commit report,
# which is the founding complaint wearing this filter as a disguise. The cost
# of the correction is 400 lines over 12 days. That is the right trade and it
# is not close — the whole asymmetry argument says so.
#
# A DENY-LIST, NOT A WHITELIST, and the direction is the whole safety argument.
# An event kind nobody has classified is SHOWN. That is the same rule the nudge
# already holds for `runner-exploded` and the same rule `silent_findings` holds
# for an unrecognised class: ambiguity fails toward the human, because a false
# keep costs one line of reading and a false drop costs an ask nobody ever sees.
# The measured asymmetry (PROPOSALS-CONDUCTOR.md §2.3) is ~2 `needs_me` a day
# against ~12 wakeups a day; those are not the same mistake.
#
# EVERY RULE IS NAMED, and `event_noise` returns the NAME rather than a bool, so
# a suppressed line can always be asked why. A filter that cannot explain itself
# is one nobody can audit, and this one stands between the fleet and the only
# reader who can act.
#
# NOTHING HERE TOUCHES THE BUS. No event is dropped, rewritten or acked by this
# module; it decides what to PRINT and what to WAKE for. `stem-events --all`
# shows every suppressed line, and the count is stated on every call, because a
# filter that hides its own volume is the ledger bug with a new address.

RUNNER_SOURCE = "runner/"       # `source` prefix a fabric runner writes under
CONDUCTOR_NAME = "conductor"    # the one session whose own noise is not mail
# The three literal values that are 76.2% of the bus by themselves — but NOT
# uniformly noise, and the first live batch caught this filter getting that
# wrong. See `event_noise` for the corrected rule and what it cost.
LIFECYCLE = ("working", "done", "idle")
# A FLEET SESSION'S TURN ENDING IS THE DIRECTOR'S PRIMARY INPUT. `done` is how
# it tells done-clean from needs-fix from blocked-on-human, and every `done`
# on this bus carries the session's own closing prose. It is signal from any
# session but the Director itself, full stop.
ALWAYS_SIGNAL = ("done", "dead", "stalled", "never-started", "needs_me")
# The Director reading echoes of its own outbound sends — 16.7% more. `sent`
# and `queued` are written BY stemd ABOUT a message the Director itself
# asked for; it already knows. A `sent` from anywhere else is not this.
# `send-recheck` (2026-11-05) is stemd saying what it found a minute after a
# send-unsubmitted: bookkeeping about its own typing. When the finding needs
# anyone, the ask-opened line written beside it is the one that wakes.
# `requeued` (2026-11-05): a held send carried across a stemd restart, from
# the journal. Not news: its `queued` line was, and its outcome will be.
# `send-cancelled` (2026-11-09): a sender withdrawing its own held send, which
# it already knows about, like a supersede.
OUTBOUND_ECHO = ("sent", "queued", "send-superseded", "send-recheck", "requeued",
                 "send-cancelled")
# WHO WROTE IT — AND THE BUS IS APPEND-ONLY, SO A SOURCE NAME IS FOREVER.
#
# The daemon was renamed `cockpitd` -> `stemd` on 2026-08-21 and the filter was
# changed with it, one string for one string. That broke the filter on the spot,
# and not for the reason a rename usually breaks something: 2,823 events already
# on this bus say `cockpitd`, and they will say it for as long as the file
# exists, because the log is append-only and history is not rewritten. Every one
# of them stopped matching. The Director's own delivery echoes started arriving
# as escalations, the shown-ratio went from 12.6% to 33.1%, and it bought an
# empty wake per delivery — the exact disease the third exemption exists to
# cure, reintroduced by a find-and-replace.
#
# So these are TUPLES and the old names stay in them permanently. They are not
# deprecation shims to be cleaned up later: `cockpitd` is the true, correct
# name of the thing that wrote those 2,823 lines, and a reader that forgets it
# is a reader that misreads its own history. Renaming the binary again adds a
# third entry; it never replaces one.
DAEMON_SOURCES = ("stemd", "cockpitd")
FOCUS_SOURCES = ("stem-focus", "cockpit-focus")
# Somebody pressed a key and watched it land. `pressed` is the operator's own
# keystroke echoing back at them; `press-refused` is NOT here, because that is
# a keypress that did NOT land, and a failed action is news.
INPUT_ECHO = ("pressed",)
# A runner saying it is still there. Its ABSENCE is the signal; its presence
# means precisely nothing changed. Emitted every 300s per runner.
RUNNER_STEADY = ("runner-health",)
# A HOST'S RECORD STEP SAYING IT IS STILL THERE (the Conductor, 2026-12-12): one
# `host-pass` per host per 5 min (fleet RFC S2), local and mirrored from every peer,
# about 12.6k on the live bus. The same terms as runner-health: its ABSENCE is the
# signal, and the record view reads it off the bus directly (_stem_records), never
# through this filter. Its transition is `host-unreachable` (_stem_liveness), its
# own line, which wakes. See host_steady for the exact test.
HOST_STEADY = ("host-pass",)
# A RUNNER THE OPERATOR PAUSED (2026-12-17): stemd's outbound route check withholds the
# bearer from a runner whose `runners` line carries `paused=<why>`, and writes one
# `fed-bearer-withheld` line per peer per 6 h with reason `paused` (_stem_fedbearer). The
# pause is the operator's own deliberate state, so the line says nothing changed. Every
# OTHER withhold reason (not-granted, bad-label, not-private, ...) is a finding and wakes.
# See runner_paused for the exact test.
RUNNER_PAUSED_STATE = "fed-bearer-withheld"
RUNNER_PAUSED_REASON = "paused"
# QUIET INFORMATION (2026-11-11, fix B on the operator's card 20261111-691dc3). These
# are lines that are real news but need nobody to ACT: progress on work the
# Conductor itself dispatched, a report already on Overview, a daemon's own
# bookkeeping. Each one used to buy a full Conductor turn. Measured over 12 h on
# 2026-11-11: 69 of 122 drain nudges woke it for batches holding nothing that
# escalates, most of them the Conductor's own hourly fabric probes ticking
# queued, claimed, running and done.
#
# QUIET IS NOT NOISE. They are not filtered from the reader: `stem-events` and
# the digest show every one. They only stop WAKING, and they ride the next real
# wake, or the QUIET_MAX backstop (60 min) in stemd's gate if no real wake comes. Each
# entry is a test on the WHOLE line, never the state alone, for the reason the
# 2026-08-17 over-filter is the standing warning against:
#   * a job that finished is quiet only if it finished CLEAN (outcome done and
#     exit 0); a non-zero or odd ending is mail;
#   * a cancel is quiet whoever asked: the `requester` / `requested_by` on
#     job lines says `conductor` for jobs other lanes posted (the Conductor,
#     2026-11-11: 22f5f6, ec1f1e and three cancels), so no wake rule may key
#     on it;
#   * `daemon-start` is quiet only after a CLEAN stop (`after: clean-stop`):
#     after a crash the Conductor checks @cc_role and the held sends;
#   * NO ask state is quiet. An ask is opened and closed by stem-ask writing
#     the bus itself, so nothing on the line says who did it by peer
#     attribution, and the ruling (2026-11-12) keys any quiet ask on
#     exactly that: a lane could otherwise close another lane's ask, or open
#     one marked as the Conductor's, unseen. That waits for asks minted and
#     closed through stemd;
#   * and, before any of that, prose that reads as a question (`ask_shaped`) is
#     never quiet, whatever the state.
# Anything not named here keeps its old verdict, so an unknown state still
# fails toward nudging.
QUIET_JOB_PROGRESS = ("job-claimed", "job-running")
QUIET_JOB_CANCELS = ("job-cancelled", "job-cancel-requested")
QUIET_SELF_REPORTS = ("artifact-published", "pipe-restored")
DAEMON_START = "daemon-start"
CLEAN_STOP = "clean-stop"         # daemon-start's `after` when the last stop was clean
# FYI MAIL (fix C): a lane report recorded for the Conductor instead of typed
# into its pane (`stem-send --fyi conductor`). Quiet like a self-report; the
# digest prints each one on its own line with its words.
FYI_STATE = "lane-fyi"
# MAIL FROM A RUNNER (2026-11-21, the Conductor's ask): a plain `stem-send
# conductor` on a machine whose Conductor is on ANOTHER machine. Nothing can be
# typed (no write path crosses machines), so stemd records one `lane-mail` line
# on the runner's own bus and the federation mirror carries it to fabric's.
# NOT quiet: a reply or a question is what a plain send is, so it wakes.
MAIL_STATE = "lane-mail"
# GATE RUNS (the Conductor's ruling on brainstem's gate-runs note §1b,
# 2026-11-25): the gate-runs-poll puts every farm-b/farm-c container run on the
# bus. A run starting, and a run ending CLEAN, are a clean job-done's twins:
# quiet. Clean is every one of rc 0, output_bytes > 0, outcome `ended`, and
# secs within the run's expected_secs, ALL read from the line itself; a field
# missing or of the wrong type is not clean. Only the collector's own source
# counts. run-capped, run-oom, run-no-output, run-overdue,
# gate-host-unreachable and any other run-ended always wake.
GATE_RUNS_SOURCE = "gate-runs-poll"
QUIET_GATE_RUNS = ("run-started", "run-ended")
# LIVENESS (the fleet RFC, 4.1 and R2; the Conductor's ruling 2026-11-27): a
# `session-state` line (a class transition) is quiet information, and so is a
# `session-stuck` for `working-stale`, which goes to the owner only. Every
# other session-stuck, session-unowned and host-unreachable wakes. Only a line
# carrying its `liveness` payload counts. See _stem_liveness.
# host-pass: a host's record step is alive (fleet RFC S2, review P1): one line per
# 5 min per host, so the record view can tell a quiet host from a silent one.
# session-unobservable: a placed loop attached (so never captured) for 60 min, for its owner
# only (fleet RFC S7, SPEC-RFC-S7 Delta 3 probe 22).
QUIET_LIVENESS = ("session-state", "session-stuck", "host-pass", "session-unobservable")
# SUPERSEDED, NOT MERGED (the fleet RFC 4.1, brainstem's E-3; S3): on a host whose
# stemd runs the session record WITH local paging, the stuck rule is that pane's one
# alarm, and stemd's own `stalled`/`recovered` stay on the bus as history and feed no
# wake. Only a line that host's stemd marked (`superseded_by: session-state`, written
# only once its paging is live) counts, never the Conductor's own, and never a line
# from any other detector (the sweep's stalls still wake).
QUIET_SUPERSEDED = ("stalled", "recovered")
SUPERSEDED_BY = "session-state"
# A PLACEMENT CHANGED (fleet RFC S3, the probe 12): a re-kind, a re-project or an
# unplace of an existing placement, emitted by whichever step folds placements, for any
# writer. Quiet: it is the visible record of who moved a session's routing, read on
# Overview, not a wake. Only a line carrying its `place_change` payload counts.
QUIET_PLACEMENT = ("session-placement-changed",)
# THE WORK LEDGER (fleet RFC S6, 4.3 and 4.6; brainstem's plan section 5): the routine task-* and
# lease-* lines are news for Overview and the owner, not a Conductor turn. task-late is quiet at
# rungs 1 (the owner) and 2 (the steward) only: rung 3 is the Conductor's by definition, and wakes.
# task-rejected (E-4's counted finding) is not listed, so it wakes. Only a line carrying its
# `task` / `lease` payload counts. See _stem_task.
QUIET_LEDGER = ("task-opened", "task-moved", "task-beat", "task-blocked", "task-unblocked",
                "task-handoff", "task-claimed", "task-nudged", "task-late",
                "lease-wanted", "lease-taken", "lease-released", "lease-overdue")
# PER-LANE ROTATION'S BOOKKEEPING (stemd, LANE_ROTATE_ALLOW): each step of a lane's rotation is one
# line under the lane's name, from source stemd only. Quiet: the Conductor did not ask for it and
# acts on none of it. NOT here: `lane-rotate-stuck`, the third abandon in a row, which wakes.
QUIET_LANE_ROTATE = ("lane-rotate-asked", "lane-rotate-deferred", "lane-rotate-cleared",
                     "lane-rotate-abandoned", "lane-rotate-halted", "lane-rotate-refused",
                     "lane-rotate-failed", "lane-rotate-skipped")
# FABRIC OPERATIONS (2026-12-22): the routine lane, project, link, hook, tell and grant
# lines. NOT here: `join-accepted` (the Conductor audits every join), `grant-clearance` (a clearance
# can be forged by anyone who can write the bus, so each one is seen), and every other new kind,
# so they wake.
QUIET_FABRIC_OPS = ("lane-observed", "lane-requested", "lane-up", "lane-hold", "lane-unhold",
                    "lane-down-requested", "lane-reaped", "project-registered", "project-opened",
                    "project-evicted", "link-up", "join-invited",
                    "hooks-present", "tell-requested", "tell-relayed",
                    "lane-grant-instantiated")
# THE KEY LEDGER (security review ruling L2 (2026-12-22)): key-added and key-revoked are quiet ONLY from this
# machine's keys-access ledger: source exactly KEY_LEDGER_SOURCE and no `origin` key at all (a
# mirrored line carries its peer's node name there). Every other key-* line wakes.
KEY_LEDGER_SOURCE = "gb-keys"
QUIET_KEY_LEDGER = ("key-added", "key-revoked")
# A SESSION'S CLAUDE CODE VERSION (2026-12-22): one line per session carrying its
# `claude_version` payload {node, session, running, installed, behind}, where `behind` counts
# releases between the running build and the newest one. Quiet while a session is at most one
# release behind (`behind` an int, not a bool, equal to 0 or 1). Two or more behind, a negative
# or non-int count, or no payload at all wakes, so a malformed line fails toward nudging.
CLAUDE_VERSION_STATE = "claude-version"
CLAUDE_VERSION_QUIET_BEHIND = (0, 1)
# THE BOARD FEED'S DROP COUNT (security review ruling, 2026-12-22): `board-feed-dropped` says how
# many sessions the privacy filter left off the board, count and runner only. It is news for the
# record, not a Conductor turn, so it is quiet from source board-feed only. Its sibling
# `board-feed-refused` (the board is not publishing) is not listed, so it still wakes.
BOARD_FEED_SOURCE = "board-feed"
QUIET_BOARD_FEED = ("board-feed-dropped",)
# THE EYE DOOR'S REPEATED ROUTE MISSES (2026-12-23): a viewer polling a GET route the
# read-only eye door does not serve put one waking `eye-door-refused` line on the bus a
# minute. stemd's tally now marks a GET `route` refusal `door.repeat: true` when its route
# shape is one of the exact paths the eye polls (EYE_DOOR_POLL_SHAPES, interim) and already
# woke the Conductor in the last hour, and ONLY that line is quiet: source exactly stemd, no
# `origin` key (local, never mirrored), session empty, method GET, reason route, route one of
# EYE_DOOR_POLL_SHAPES, the marker exactly True, an int count from 1 to
# EYE_DOOR_QUIET_COUNT_MAX, no `keys`. The first line per shape per hour, every other shape
# (7431's own routes, write routes, the `/api/*`, `/`, `/*` and `*` buckets), every other
# method or reason (`host` included: the door checks the Host
# before the route, so DNS rebinding always wakes; `segment`, `deadline`), a flood line, the
# overflow line and eye-door-down all wake. See eye_door_route_repeat.
EYE_DOOR_REFUSED_STATE = "eye-door-refused"
QUIET_EYE_DOOR = (EYE_DOOR_REFUSED_STATE,)
#: INTERIM (security review ruling, 2026-12-23): the EXACT paths the eye viewer polls that the
#: door does not serve, each its own literal route shape (stemd's eye_door_class), and the only
#: shapes whose GET `route` repeats may be quiet. Exact means exact: no trailing slash, no
#: case folding, no extra segment; a near miss is the `/api/*` bucket, which always wakes.
#: DROP THESE once SC-05's routes are on the pin (the door then serves them) or the eye stops
#: polling unserved routes.
EYE_DOOR_POLL_SHAPES = ("/api/sessions-index", "/api/focus")
#: A repeat line counting more refusals than this (one line per key per minute) is a flood,
#: not a poll, and wakes (security review: ~120 a minute).
EYE_DOOR_QUIET_COUNT_MAX = 120
# A WORKER VM NOT READ (2026-12-23, the infra steward's report): when the worker-panes adapter
# cannot read a VM, it writes ONE `host-not-read` line for the host, in place of one
# `session-state ... -> unknown (host not read)` per pane, and ONE `host-read-again` when a
# read succeeds. Both are quiet, and only from the adapter's own source (WORKER_PANES_SOURCE,
# _stem_workerpanes.SOURCE) with no `origin` key at all, with a `liveness` naming the host and
# a failed-pass count. A failure that persists is `host-unreachable`, which wakes, once.
WORKER_PANES_SOURCE = "adapter:worker-panes"
QUIET_HOST_READ = ("host-not-read", "host-read-again")
# THE ROTATE MARKER'S OWN LINES (the security review's plan, part B, 2026-12-23): stemd says when it set,
# cleared or let expire the Conductor's `rotating` marker (see ROTATING_MAX). Telling the
# Conductor that its own marker toggled is noise, so they are quiet, and only from source
# stemd under the Conductor's own name; the same state from anything else wakes. stemd's
# nudge gate never wakes on them anyway (they are under the Conductor's name); this is for
# `stem-events --wait`, which has no such exemption. A rotate that FAILS still says so on
# its own line (`rotate-abandoned`, `rotate-failed`), which is not here and still wakes.
# `rotate-marker-expired` is NOT quiet (security review condition 4): a marker that ran
# its 600 s out is a rotate that did not finish, so it WAKES, and stemd writes it with
# session "" rather than the Conductor's, which stemd's own nudge gate would skip.
ROTATE_MARKER_SET = "rotate-marker-set"
ROTATE_MARKER_CLEARED = "rotate-marker-cleared"
ROTATE_MARKER_EXPIRED = "rotate-marker-expired"
QUIET_ROTATE_MARKER = (ROTATE_MARKER_SET, ROTATE_MARKER_CLEARED)
# THE HOLD IS CAPPED (security review condition 2): at most ROTATE_HOLD_CAP seconds of
# marker-held time in any rolling ROTATE_HOLD_WINDOW. Past it the marker is ignored by every
# reader and stemd writes ONE `rotate-marker-overheld` per ask, which is NOT quiet and is not
# under the Conductor's name (stemd's nudge gate skips the Conductor's own lines), so it wakes.
ROTATE_MARKER_OVERHELD = "rotate-marker-overheld"
ROTATE_HOLD_CAP = 900
ROTATE_HOLD_WINDOW = 3600
# The stemd lines that END a marker, matched by their `rotate.ask_at` (see marker_verdict).
ROTATE_MARKER_ENDS = (ROTATE_MARKER_CLEARED, ROTATE_MARKER_EXPIRED, ROTATE_MARKER_OVERHELD)
# A CHAT OPENED TO A PAIRED EYE, AND ITS END (the scrollback ruling, 2026-12-25): the audit line of a read that was
# signed for, so it is quiet, and only from this machine's stemd in exactly these two forms (eye_read_quiet). Its third
# form, `many` (a device that opened a great many in an hour), wakes, and so does every refusal and cap line.
EYE_READ = "eye-read"
QUIET_STATES = QUIET_JOB_PROGRESS + QUIET_JOB_CANCELS + QUIET_SELF_REPORTS + (
    "job-done", DAEMON_START, FYI_STATE) + QUIET_GATE_RUNS + QUIET_LIVENESS + QUIET_SUPERSEDED + QUIET_PLACEMENT \
    + QUIET_LEDGER \
    + QUIET_LANE_ROTATE \
    + QUIET_FABRIC_OPS \
    + QUIET_KEY_LEDGER \
    + (CLAUDE_VERSION_STATE,) \
    + QUIET_BOARD_FEED \
    + QUIET_EYE_DOOR \
    + QUIET_HOST_READ \
    + QUIET_ROTATE_MARKER \
    + (EYE_READ,)
# NEVER SKIPPED UNDER THE CONDUCTOR'S OWN NAME (security review ruling, 2026-12-24). Two readers
# drop or hold what the Conductor itself caused: stemd's nudge gate (unread_all_noise) skips every
# line whose `session` is the Conductor's, and quiet_info holds back the routine kinds. The `session`
# on a line is whatever its writer put there, so anyone who can append to the bus could file a
# change of WHO MAY WRITE, SEND, ANSWER OR JOIN under that name and nobody would be told. A line of
# one of these kinds under that name is mail and wakes at once, whatever its `source` or `origin`
# (never_skip_own). Under any other name nothing changes here: quiet_info decides as before.
# Pinned exactly by stemd's selftest (part nudge). Not here, on purpose: a use of access that
# already stands, a request, a refusal, a heartbeat, connectivity.
NEVER_SKIP_OWN_STATES = (
    # grants (stem-grant): the standing record, its revocation, a cut clearance, a lane's grant
    "grant-clearance", "grant-recorded", "grant-revoked", "lane-grant-instantiated",
    # who may answer or send through the eye door
    "answer-key-changed", "answer-key-removed", "eye-device-changed",
    "eye-device-store-unavailable", "eye-protected-list",
    # device credentials (galaxy-brain, 7c)
    "device-accepted", "device-rotated", "device-scope-granted", "device-revoked",
    # deploy keys: added, gone, and still able to write when they should not be
    "key-added", "key-revoked", "key-revoke-failed", "key-orphan",
    # who is a peer, by which credential, and who was let in
    "peer-admitted", "peer-revoked", "peer-token-created", "peer-token-accepted",
    "legacy-switch", "loopback-trusted", "join-invited", "join-accepted")


def never_skip_own(e, conductor=CONDUCTOR_NAME):
    """True for a line under the Conductor's own name whose kind changes who may write
    (NEVER_SKIP_OWN_STATES): no self-skip and no quiet rule may hold it back."""
    return (isinstance(e, dict) and e.get("session") == conductor
            and e.get("state") in NEVER_SKIP_OWN_STATES)


# THE ONE FABRIC STATE THE FLEET WRITES ABOUT ITSELF. Every other `job-*` line
# on this bus comes from a `runner/*` source with no requester at all — that is
# the fabric TALKING BACK, and it is news by definition. `job-queued` is the
# opposite direction: it is written when somebody asks for work, it carries a
# `requester`, and when that requester is one of ours it is the fabric spelling
# of stemd's own outbound echo. Named here rather than as a literal in the
# gate because the requester test, not the state, is what makes it an echo.
JOB_QUEUED = "job-queued"
# WHO IS WATCHING, not what is happening. The fabric's `api.py` emits these
# when anything opens or closes a read-only session stream — so the cockpit's
# own CLI, drilling into a session, would write a pair of these about ITSELF
# every time the operator looked at something. Observer lifecycle, and the fabric's
# own docs call it "low value, not actionable" (docs/EVENTS.md §6). `mode` on
# these has exactly one value, `"read-only"`: there is no input verb in the
# fabric's vocabulary, so watching can never be an act.
ATTACH_ECHO = ("session-attached", "session-detached")


# stem-skill's bookkeeping states (docs/SKILLS-AND-MEMORY.md, "Where each rule
# would sit"). Here rather than in _stem_skill so this table needs no import.
SKILL_SOURCE = "stem-skill"
SKILL_BOOKKEEPING = ("skill-staged", "skill-materialised")

# The stem-ops broker's traffic (docs/STEM-OPS.md; the spec section 12,
# "Conductor drain"): every forwarded op writes an `ops-requested` and an
# `ops-result`, which is a caller's own business and its own stdout. They stay on
# the bus for the panel feed. What a person should hear about, an
# `ops-mismatch` from reconciliation, is not in here and wakes as usual.
OPS_SOURCE = "stem-ops"
OPS_TRAFFIC = ("ops-requested", "ops-result")


# ----- channel-projection: steady unless its counts move -----------------
#
# A channel projector reports its generation every ~2.5s whether or not
# anything changed: "gen N: 10 pending, 0 settled of 10 offered". Measured on
# 2026-09-29 off the laptop's mirrored bus: 0.39/s over 204 minutes, gen past
# 324,000, the counts unchanged for weeks. The digest escalated every one, and
# once live that is a Director wake every minute, forever. Like runner-health,
# its PRESENCE says nothing changed; unlike runner-health, its counts CAN
# change, and a change is news (something settled, or a new offer arrived).
# So a line is steady exactly when its (pending, settled, offered) equal the
# previous line's for the same origin and consumer. The generation is ignored:
# it moves every tick by construction.
#
# "Previous" reaches back before the cursor, as stemd's peer_believed_up does,
# so the first line of each drain does not re-escalate a count the Director
# already read. A line whose counts cannot be parsed, or with no predecessor
# in the look-behind, is MAIL: the safe direction.
PROJECTION_STATE = "channel-projection"
PROJECTION_LOOKBEHIND = 256 * 1024
_PROJECTION_COUNTS = re.compile(r"(\d+) pending, (\d+) settled of (\d+) offered")


def projection_key(ev):
    """(origin, session) for a channel-projection line, else None."""
    if not isinstance(ev, dict) or ev.get("state") != PROJECTION_STATE:
        return None
    return (ev.get("origin") or "", ev.get("session") or "")


def projection_counts(ev):
    """(pending, settled, offered) parsed from `msg`, or None."""
    m = _PROJECTION_COUNTS.search((ev or {}).get("msg") or "")
    return tuple(int(x) for x in m.groups()) if m else None


def projection_seed(before, path=None, lookbehind=PROJECTION_LOOKBEHIND):
    """{key: counts} for the LAST projection line per key in the bytes before `before`."""
    seed = {}
    start = max(0, before - lookbehind)
    try:
        with open(path or events_path(), "rb") as f:
            f.seek(start)
            raw = f.read(max(0, before - start))
    except OSError:
        return seed
    text = raw.decode("utf-8", "replace")
    if start:
        cut = text.find("\n")
        text = text[cut + 1:] if cut >= 0 else ""
    for line in split_bus(text):
        if PROJECTION_STATE not in line:
            continue
        ev = parse_event(line)
        key, counts = projection_key(ev), projection_counts(ev)
        if key is not None and counts is not None:
            seed[key] = counts
    return seed


class ProjectionMemory(object):
    """Feed it projection lines IN BUS ORDER; `steady(ev)` says whether each
    repeats its predecessor's counts. Call it once per line: it remembers."""

    def __init__(self, seed=None):
        self.last = dict(seed or {})

    def steady(self, ev):
        key, counts = projection_key(ev), projection_counts(ev)
        if key is None or counts is None:
            return False
        prev = self.last.get(key)
        self.last[key] = counts
        return prev == counts


class NoiseCtx(object):
    """The `ctx` event_noise asks what one event cannot answer alone.
    `peer_up` answers False (keep the runner-online), exactly as no ctx did."""

    def __init__(self, before=None, path=None):
        self.projections = ProjectionMemory(
            projection_seed(before, path) if before is not None else None)

    def peer_up(self, _src):
        return False

    def projection_steady(self, ev):
        return self.projections.steady(ev)


def host_steady(ev):
    """True for a well-formed `host-pass` heartbeat, local or mirrored: the exact state,
    a daemon source, no session, and a `liveness` payload whose `records` is a count
    (the only shape host_pass_event writes). Anything else, a line that reads as a
    question included, is not steady and keeps waking: ambiguity fails toward the
    Conductor. Every host-pass is steady, first or not, as every runner-health is:
    a host coming back is not news this line carries (a failure is host-unreachable)."""
    if not isinstance(ev, dict) or ev.get("state") not in HOST_STEADY:
        return False
    if ev.get("source") not in DAEMON_SOURCES or ev.get("session"):
        return False
    lv = ev.get("liveness")
    if not isinstance(lv, dict):
        return False
    n = lv.get("records")
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        return False
    return not ask_shaped("%s %s" % (ev.get("last_msg") or "", ev.get("msg") or ""))


def runner_paused(ev):
    """True for stemd's withheld line about a PAUSED runner, local or mirrored: the exact
    state, source exactly `stemd`, reason exactly `paused`, a non-empty peer, session
    `runner/<peer>` (the only shape withheld_event writes), and nothing that reads as a
    question. Anything else keeps waking: ambiguity fails toward the Conductor."""
    if not isinstance(ev, dict) or ev.get("state") != RUNNER_PAUSED_STATE:
        return False
    if ev.get("source") != "stemd" or ev.get("reason") != RUNNER_PAUSED_REASON:
        return False
    peer = ev.get("peer")
    if not isinstance(peer, str) or not peer or ev.get("session") != "runner/%s" % peer:
        return False
    return not ask_shaped("%s %s" % (ev.get("last_msg") or "", ev.get("msg") or ""))


def event_noise(ev, ctx=None):
    """Why this event is not worth a Conductor turn, or None if it is.

    Returns a short rule name — `"lifecycle"`, `"outbound-echo"`, and so on —
    so every suppression is attributable. None means SHOW IT.

    `ctx`, when given, answers questions this table cannot answer from one
    event alone. Today that is `ctx.peer_up(source)`: a `runner-online` is news
    the first time a peer appears and a resumption when the bus already had it
    up. With no ctx the question goes unasked and the event is KEPT, which is
    the safe direction and the reason this parameter is optional rather than
    required.

    Not a judgement about importance. It is a judgement about REDUNDANCY: every
    rule here names something the reader already knows or something that says
    nothing changed. Nothing is filtered for being merely uninteresting."""
    if not isinstance(ev, dict):
        return None                       # cannot classify it: show it
    state = ev.get("state")
    src = ev.get("source") or ""
    if state in LIFECYCLE:
        # THE OVER-FILTER OF 2026-08-17, corrected on its first live batch.
        # This used to drop all three values outright, so agent-fabric's 19:05
        # `done` — carrying a full commit-and-push report in `last_msg` — was
        # classified as churn and hidden. That is the founding complaint with
        # the filter's name on it: the thing that got lost was exactly the kind
        # of thing the Director exists to read.
        #
        # The noise here was never the state value. It is (a) the Director
        # reading its OWN turn endings, which is 911 of the 1311 `done` lines
        # on this bus, and (b) a bare transition carrying nothing to read.
        #
        # RE-MEASURED 2026-08-25, because a count cited as evidence should be
        # checkable and not archaeological: 2209 of 3785. The ratio moved from
        # 69% to 58% as the fleet grew, and the rule is unaffected — the
        # Director's own endings are still the single largest population on the
        # bus. The 2026-08-17 figure is left as it stands; it is what was
        # measured when the rule was written.
        if ev.get("session") == CONDUCTOR_NAME:
            return "self-noise"
        if state in ALWAYS_SIGNAL:
            return None
        # `last_msg` is where a session's own prose lands; `msg` on an `idle`
        # is the hook's invariant boilerplate ("Claude is waiting for your
        # input", 719 of 719 on this bus; re-measured 2026-08-25, 1674 of
        # 1724 with the other 50 carrying no `msg` at all — still not one line
        # a human wrote, which is the claim that matters and is now asserted in
        # `stem-events --selftest` against the live bus rather than counted
        # once). So this keeps an `idle` or a
        # `working` that ever carries something a human wrote, and drops the
        # bare tick — rather than assuming the state value settles it, which
        # is the assumption that just failed.
        if (ev.get("last_msg") or "").strip():
            return None
        return "lifecycle"
    if state in OUTBOUND_ECHO and src in DAEMON_SOURCES:
        return "outbound-echo"
    if state in INPUT_ECHO and src in DAEMON_SOURCES:
        return "input-echo"
    if state == "clear" and src == "startup":
        # A session was /clear'd or started. The manual already calls this
        # noise in so many words; it is the largest single kind left after the
        # ruled drops, at 7.1/day.
        return "session-hygiene"
    if state == "focus" and src in FOCUS_SOURCES:
        # The mirror pane was pointed somewhere — by the Director itself, or by
        # the operator at the picker. Either way the actor already knows.
        return "focus-echo"
    if state in ATTACH_ECHO:
        return "attach-echo"
    if viewer_liveness(ev):
        # A client window's byte clock, not a session's — see VIEWER_COMMANDS.
        return "viewer-liveness"
    if unowned_exempt(ev):
        # A placement nobody here can make: a viewer, or a listed session on a host
        # this machine does not serve. See UNOWNED_EXEMPT.
        return "unowned-exempt"
    if host_steady(ev):
        # A host's record step, still alive (HOST_STEADY): absence is the signal.
        return "host-steady"
    if runner_paused(ev):
        # A runner the operator paused in the runners file (RUNNER_PAUSED): nothing changed.
        return "runner-paused"
    if state == "sweep-tick" and src == "sweep":
        # The sweep's own heartbeat: its absence is the signal, never its
        # presence. A finding travels as its own event, which is not noise.
        return "sweep-steady"
    if state == PROJECTION_STATE and ctx is not None \
            and getattr(ctx, "projection_steady", None) is not None \
            and ctx.projection_steady(ev):
        # Unchanged counts: see ProjectionMemory. A change, or the first line,
        # falls through to None and is shown.
        return "projection-steady"
    if state in SKILL_BOOKKEEPING and src == SKILL_SOURCE:
        # The actor just staged or copied it and already knows. What a skill
        # FINDING says — unadmitted, drifted, collision — is never in here.
        return "skill-bookkeeping"
    if state in OPS_TRAFFIC and src == OPS_SOURCE:
        # Broker traffic: the caller holds the result already. A reconcile
        # mismatch is not in OPS_TRAFFIC and is shown.
        return "ops-traffic"
    if isinstance(src, str) and src.startswith(RUNNER_SOURCE):
        if state in RUNNER_STEADY:
            return "runner-steady"
        if state == "runner-online" and ctx is not None \
                and ctx.peer_up(src):
            return "runner-resumption"
    return None


def worth_a_turn(ev, ctx=None):
    """The same decision as `event_noise`, as the boolean callers usually want."""
    return event_noise(ev, ctx) is None


def split_events(lines, ctx=None):
    """(shown, suppressed) — suppressed as [(rule, event)], order preserved.

    Unparseable lines are SHOWN, as `None` events paired with their raw text by
    the caller: a line this code cannot read is a line it cannot vouch for."""
    shown, hidden = [], []
    for line in lines:
        ev = parse_event(line)
        rule = event_noise(ev, ctx) if ev is not None else None
        if rule is None:
            shown.append(line)
        else:
            hidden.append((rule, line))
    return shown, hidden


# ----- how much text a queued message may carry --------------------------
#
# THE BUS BOUNDS THE RECORD, SO THE SENDER MUST BOUND THE TEXT. Galaxy Brain's
# `bus.append` caps a record at `MAX_RECORD_BYTES` and does not merely truncate
# an oversize one — it REPLACES the payload with a `bus-record-oversize`
# notice. So a message too big to record does not arrive shortened; it arrives
# as nothing at all, which is the loudest possible version of the failure this
# whole thread has been about.
#
# The number is mirrored rather than imported because galaxybrain is a separate
# distribution that may not be installed beside this one; `stemd`'s selftest
# asserts the two agree whenever it IS importable, so drift is caught wherever
# it can be seen.
BUS_RECORD_MAX = 256 * 1024

# Reserve for the other nine fields, the JSON punctuation, and the `msg` line
# the event carries alongside the text. Generous on purpose: the cost of
# reserving too much is a lower ceiling on a message nobody sends, and the cost
# of reserving too little is the payload vanishing.
BUS_RECORD_RESERVE = 16 * 1024

# Worst-case bytes one character can occupy once JSON-escaped: a control
# character becomes `\u0012`. Dividing by this makes the character limit safe
# for ANY input rather than for the ASCII that is merely typical.
BUS_WORST_BYTES_PER_CHAR = 6

#: The most text one queued message may carry. Everything accepted at this size
#: is preserved in full through a terminal loss — that is the invariant, and it
#: is exact rather than approximate.
SEND_TEXT_MAX = (BUS_RECORD_MAX - BUS_RECORD_RESERVE) // BUS_WORST_BYTES_PER_CHAR


# ----- the event schema marker (STABILITY.md, "Event schema") ---------------
#
# Every line a stack component writes carries top-level `"schema": 1`, outside
# the ten base keys. Mirrored from galaxybrain.events (SCHEMA_KEY / SCHEMA)
# rather than imported, for the same reason BUS_RECORD_MAX is: galaxybrain may
# not be installed beside this one. A reader goes through `event_schema`: a
# line without the key is schema 1, because the bus is append-only and old
# lines stay as they were written. The number is the version of THAT LINE'S
# SHAPE FOR ITS KIND: 1 for every kind this layer writes, except the grant
# lines (grant-recorded, grant-revoked, ruling-recorded), which are at 2 and
# are written by stem-grant unchanged. No generic reader refuses a number
# above 1.
EVENT_SCHEMA_KEY = "schema"
EVENT_SCHEMA = 1


def stamp_event(ev):
    """`ev` with the schema marker added, as a new dict (the caller's is not
    touched). A key the writer set itself is kept. Every bus writer in this
    layer calls it at the write point, so no builder can forget it."""
    if not isinstance(ev, dict) or EVENT_SCHEMA_KEY in ev:
        return ev
    out = dict(ev)
    out[EVENT_SCHEMA_KEY] = EVENT_SCHEMA
    return out


def event_schema(ev):
    """The schema number of a line READ from the bus; missing means 1."""
    v = ev.get(EVENT_SCHEMA_KEY, 1) if isinstance(ev, dict) else 1
    return v if isinstance(v, int) and not isinstance(v, bool) else 1


# ONE WAY TO APPEND A LINE TO A SHARED LOG (R18 finding 6, the real Windows run at gb a4c0683).
# On POSIX an O_APPEND write is atomic, so two writers cannot clobber each other. On Windows an append is
# a seek to the end and then a write, so two handles that seek together write over each other and a line
# is lost (stemd's _selftest_fedbearer saw 3 of 4 back-to-back withheld lines). So every writer here takes
# the SAME two locks gbd's bus_lock takes: a thread lock (same process: the threads hold separate handles)
# and the file lock on `<log>.lock` (other processes, gbd included: galaxybrain.bus locks `<bus>.lock`
# one byte at offset 0, the very range _stem_flock locks). The write is ONE os.write of the whole line on a
# binary descriptor (LF on every OS: offsets are bytes), looped only for a short write, all under the lock.
_APPEND_TLOCK = threading.Lock()
APPEND_LOCK_TIMEOUT_S = 10.0


def append_bytes(path, data):
    """Append `data` (bytes, whole lines) to `path` under the thread lock and `<path>.lock`. True on success;
    False on any OSError or when the lock is not won in APPEND_LOCK_TIMEOUT_S (a stuck holder must not hang a
    hook: a lost line is reported, never silent), like galaxybrain.bus.append."""
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        binary = getattr(os, "O_BINARY", 0)
        with _APPEND_TLOCK:
            lfd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT | binary, 0o644)
            try:
                try:
                    _flock.lock_ex(lfd, timeout=APPEND_LOCK_TIMEOUT_S)
                except BlockingIOError:
                    # ONE stderr line, so a lost line is never silent: which log, how long, that nothing
                    # was written. No line content (a bus line can carry a message).
                    sys.stderr.write("stem: %s.lock was held for %.0fs; this line was NOT appended to %s\n"
                                     % (os.path.basename(path), APPEND_LOCK_TIMEOUT_S, os.path.basename(path)))
                    return False
                try:
                    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | binary, 0o644)
                    try:
                        view = memoryview(data)
                        while view:
                            n = os.write(fd, view)
                            view = view[n:]
                    finally:
                        os.close(fd)
                finally:
                    _flock.unlock(lfd)
            finally:
                os.close(lfd)
        return True
    except OSError:
        return False


def append_event(ev):
    """Append one event to the bus. Same shape and same single O_APPEND write
    as cc-flag.sh, so a reader cannot tell a hook's event from a sweep's except
    by the `source` field.

    The bus is the durable record: everything that writes here must do so
    BEFORE it tries anything as fragile as waking the Conductor. Returns True
    on success; a full disk is a reason to skip the wake-up, not to crash."""
    line = json.dumps(stamp_event(ev), ensure_ascii=False) + "\n"
    return append_bytes(events_path(), line.encode("utf-8"))


# ----- asks: the durable inbox (D-4) -----------------------------------------
#
# THE FOUNDING COMPLAINT. The operator's is that actionable fragments get lost — an
# ask surfaces in a chat turn, the turn scrolls, and the thing needing their hands
# is gone. `ledger.md` was the answer and it is prose: entries carry no id, so
# closing one is manual surgery on a markdown line, and on 2026-08-17 it held
# asks eleven days old beside asks already satisfied with no way to tell them
# apart. A ledger that keeps a stale ask is a notification that cried wolf,
# just slower.
#
# WHAT THE DESIGN FIXES (PLAN.md D-4, ratified as ARCHITECTURE-RATIFIED.md
# carried-forward point 3): one mint path, a machine-recognisable id, and every
# layer above referencing `[ask:<id>]` instead of paraphrasing. A manager
# cannot lose an ask it is forbidden to restate; a router cannot dismiss one it
# cannot mint. Both layers may lose conversation. Neither can lose an ask.
#
# WHERE THE STATE LIVES, WHICH THE DESIGNS DO NOT SAY. D-4 specifies "atomic
# ledger append + bus event" and the proposals ask for versioned compare-and-set
# with idempotency keys. Those two cannot both be true of a prose markdown file,
# and that gap is real rather than an omission — so this decides it:
#
#   THE BUS IS THE STORE. An ask's state is a FOLD over `ask-opened` /
#   `ask-acked` / `ask-resolved` lines, not a field anybody mutates.
#
# Which buys, for free and by construction: compare-and-set (append-only, and
# the fold is order-dependent), durability across a daemon restart, an audit
# trail that outlives every process, and one store rather than two that
# disagree. It is the same move `peer_believed_up` makes for peer liveness and
# the rig makes for its scenes — derive, never remember. `ledger.md` becomes a
# RENDERING of the open set, which is what permanently fixes the stale-entry
# bug: a resolved ask stops being rendered because it stopped being open, not
# because someone edited a line.
#
# THE LEGACY PROSE IS NOT TOUCHED. `ledger.md` today holds twelve real asks in
# a human's words, several carrying judgement no fold can reconstruct. Nothing
# here rewrites, migrates or deletes it; the new inbox renders beside it and
# moving those twelve across is a human's call, not a script's.

ASK_OPEN, ASK_ACK, ASK_RESOLVED = "ask-opened", "ask-acked", "ask-resolved"
ASK_AUDIT_FAIL = "ask-audit-fail"
ASK_STATES = (ASK_OPEN, ASK_ACK, ASK_RESOLVED)
# Every ask line carries one of ASK_STATES as a JSON string, and json.dumps
# writes them verbatim, so a line without this substring cannot be an ask
# line. Checking it before json.loads is what makes a fold of the 328 MB bus
# 0.6 s instead of 4.7 s (measured on fabric 2026-10-21: 1,220 ask lines out of
# 848,423). Works on str and bytes lines alike.
ASK_LINE_MARK = '"ask-'
# open -> acknowledged -> resolved, and `resolved` is absorbing. An ack after a
# resolve is a late echo of something already finished, never a reopening: an
# ask that could come back from resolved would make "what is waiting on the operator"
# depend on arrival order rather than on what happened.
ASK_RANK = {ASK_OPEN: 0, ASK_ACK: 1, ASK_RESOLVED: 2}
# A SNOOZE (Overview's decision queue, CONTRACT-ask-snooze.md, 2026-11-12). Not
# a state in the rank: it never opens, acks or resolves anything. Written only
# by stemd behind requests-respond-token. The fold keeps `snoozed_until`, the
# time the ask wakes (an un-snooze, until 0, wakes it at that line's ts), so
# "snoozed now" is `snoozed_until > now` and the sweep's aging counts from
# the wake.
ASK_SNOOZED = "ask-snoozed"
SNOOZE_MAX = 14 * 86400
ASK_ID_RE = re.compile(r"\[ask:([0-9]{8}-[0-9a-f]{6})\]")
#: What an ask decides that only the operator's own typed words may grant (`stem-ask --gated`). A mark for whoever
#: shows or answers it; the receivers' own rule is what enforces it, so an ask without the mark grants nothing either.
GATED_CLASSES = ("access", "creds", "spend", "public", "agent", "contact", "legal", "hold")


def new_ask_id(now=None):
    """`20260817-9f3c1a` — the day, then six random hex.

    THE DOCS DO NOT SPECIFY THIS; every occurrence in the designs is the
    literal placeholder `[ask:<id>]`. Sortable by day because the first
    question about an open ask is always how old it is, and short enough that
    the operator can read one out loud. Random rather than sequential so that two
    mints racing cannot collide on a counter neither of them owns."""
    stamp = time.strftime("%Y%m%d", time.localtime(now or time.time()))
    return "%s-%s" % (stamp, secrets.token_hex(3))


def ask_event(ask_id, state, session, text="", src_offset=None, now=None, by=None):
    """One bus line. Same ten base keys as every other event, plus one `ask`
    payload object — the shape the fabric already uses for `job`/`sess`/`fab`,
    so nothing downstream needs a special case to read past it. `by` is who
    acted: the minting session on an opening line, the CLOSING session on a
    resolve (the fold reads the opener's `by` from the first opening line only)."""
    ask = {"id": ask_id, "project": session or ""}
    if by:
        ask["by"] = str(by)[:64]
    if text:
        ask["text"] = text[:2000]
    if src_offset is not None:
        # The originating line, by byte offset — the correlation the design
        # asks for. An offset rather than a copy: the bus is append-only, so
        # the offset stays true forever and a copy could drift from it.
        ask["src_offset"] = int(src_offset)
    return {"ts": int(now or time.time()), "session": session or "",
            "window": "", "state": state, "msg": (text or "")[:400],
            "cwd": "", "ntype": "", "source": "stem-ask",
            "last_msg": "", "ask": ask}


# ----- who did it ------------------------------------------------------------
#
# THE BUS LOGS STATES, NOT ACTIONS, AND THAT IS A MISSING FIELD RATHER THAN A
# MISSING EVENT TYPE. Measured 2026-08-27 across 28,451 records: every one
# carries ts, session, window, state, msg, cwd, ntype, source — and `session` is
# the TARGET of the action while `source` is the emitting COMPONENT (stemd,
# hook, runner). `origin`, the only other candidate, is a fabric NODE name
# (host-f, host-e). There is nowhere to record WHO ACTED.
#
# So attribution in this fleet was prose inside a message body and nothing else,
# which means a name at the top of a message carried exactly the authority of
# any other sentence the sender typed — and no mechanism could separate a spoof
# from a relay, a paraphrase, or an honest mix-up between two correspondents
# writing in the same register. That is not a hypothetical: a directive reached
# this session attributed to a steward who says she did not write it, and
# neither of us could confirm or refute it from anything on disk.
#
# It is the same hole as the delegation metric having no data. Both were missed
# for the same reason: everyone was hunting a missing EVENT TYPE rather than a
# missing FIELD. A log of states is not a log of actions.
#
# ABSENT, NEVER DEFAULTED — the same rule as the claim token, for the same
# reason. A process with no identity in its environment is not "probably the
# session it is running in"; it is unattributed, and recording a guess would
# make the field worth less than nothing on exactly the records where it
# matters.
def actor():
    """Who is performing this action, or "" when nothing can say.

    `KATRA_AUTHOR` is exported into every session stem-open creates and is a
    durable, human-legible name. It is preferred over anything derived because
    it was captured when it was true, and because a derived answer changes when
    a pane is borrowed — perch moves panes between sessions, so `#{session_name}`
    would attribute a borrowed session's actions to perch.
    """
    who = (os.environ.get(AUTHOR_ENV) or "").strip()
    if who:
        return who
    # THE FALLBACK COVERS THE BORROWED CASE AND IS EMPTY FOR THE NATIVE ONE,
    # which is the inverse of the common case and must be stated rather than
    # discovered. perch stamps `@perch-home-session` on a pane WHEN IT MOVES —
    # see the block at pane_harness — so a pane that has always lived in its own
    # session is never stamped at all. Measured 2026-08-27: 2 of 30 live panes
    # carry a home label.
    #
    # So `actor` will be ABSENT for every currently-running session, and for the
    # entire backlog, until stem-open has re-created each one with KATRA_AUTHOR
    # in its environment. A column of empties means "nothing could say", NOT
    # "nobody is acting", and anything that displays this field should say so.
    #
    # The primary path is the one that will carry the data. This is a
    # second-best for panes perch has touched, kept because it is correct where
    # it applies rather than because it is broad.
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return ""
    rc, out = tmux(["display-message", "-p", "-t", pane,
                    "#{@mindseye-home-session}|#{@perch-home-session}"])
    if rc != 0:
        return ""
    cur, _, legacy = out.strip().partition("|")
    return (cur or legacy).strip()


# ----- the claim token: stem's half of the katra seam ------------------------
#
# katra records that a task is claimed and stores an OPAQUE token. stem answers
# what that token means right now. The dependency points one way and must keep
# pointing that way: katra is a public tool that has to work under Codex on a
# machine with no stem installed, so it never reads stem and never resolves
# anything.
#
# WHERE THE BINDING LIVES IS THE WHOLE DESIGN. A token has to be resolvable, and
# the join is required to persist nothing — which sounds contradictory until the
# binding lives somewhere already durable that ALSO dies at the right moment.
# It is a tmux pane option, the same mechanism as `@stem_harness` and
# `@perch-home-session`, and it travels with the pane through perch's
# `join-pane` exactly as those do.
#
# The property that makes that the right choice rather than merely a working
# one: THE BINDING DIES WITH THE PANE. So a katra claim whose token no longer
# resolves is not an error to handle — it IS abandoned work, with no expiry
# logic, no garbage collection and nothing to keep in sync. One half of the
# seam's disagreement signal falls out of the storage choice instead of being
# computed.
#
# NOTHING HERE WRITES. Resolution is one `list-panes` and a comparison.
# TWO FIELDS, TWO LIFETIMES — the seam ruling applied one level down.
#
# The token below is a NONCE and dies with the pane, which is what makes
# abandoned work free. That same property destroys authorship: once the pane is
# gone, `claimed_by: a3f8...` resolves to nothing and there is no record of WHO
# — so "who created and ranked this task", the metric the operator named as sharpest,
# would be destroyed by the mechanism that answers a different question. Worse,
# it would LOOK recorded.
#
# So the nonce answers NOW and stays ephemeral, and authorship is a separate
# durable pair of human-legible strings that katra keeps across time. They are
# not the same field and neither substitutes for the other.
#
# CAPTURED AT CREATION, STORED VERBATIM, NEVER RESOLVED LATER. Resolving a name
# to a role at read time answers with TODAY'S role, not the role at authorship,
# and roles change — which is the stale-record failure this whole repo exists
# to catch. "Who ranked this, in what capacity, at the time" has to be written
# down while it is true.
# THE VARIABLE NAMES BELONG TO THE READER, NOT THE WRITER, and that is why
# they are `KATRA_*` even though stem is what exports them. katra is a released
# public tool that must run under Codex on a machine with no stem installed;
# these are its INPUT interface, and a public binary documenting `STEM_AUTHOR`
# would tie its published surface to one private fleet's vocabulary. stem is
# one populator of these; somebody else's CI is another, and it should not have
# to have heard of stem to set them. devlog proposed this and it is better than
# the names I proposed.
#
# The tmux option names stay `@stem_*`: those are stem's own storage, nothing
# outside this fleet reads them, and they sit beside `@stem_harness`.
CLAIM_ENV = "KATRA_CLAIM_TOKEN"
# The harness stamp. Written by stem-codex-hook at runtime and, since
# 2026-08-28, by stem-open AT CREATION — which is the difference between a
# Codex pane the fleet can see and one it cannot: an UNSTAMPED pane running
# `codex` fails agent_command() under the default claude harness, so it is not
# a misclassified agent, it is not an agent at all. No status row, nothing to
# deliver to, nothing to stop, until the first hook fires.
HARNESS_OPT = "@stem_harness"
CLAIM_OPT = "@stem_claim"
AUTHOR_ENV = "KATRA_AUTHOR"
AUTHOR_ROLE_ENV = "KATRA_AUTHOR_ROLE"
AUTHOR_ROLE_OPT = "@stem_author_role"

# katra records an UNKNOWN claimant when its variable was unset but the work was
# taken up anyway — "somebody did this and the environment could not say who",
# which is a different fact from "nobody took it up". Resolution must keep them
# apart, or the abandoned-work signal is lost for exactly the panes least likely
# to be instrumented.
CLAIM_UNKNOWN = "unknown"

# WHAT RESOLUTION CANNOT DO, stated here and printed by the tool, because both
# limits are correct behaviour that is badly surprising when discovered rather
# than read.
CLAIM_LIMITS = (
    "An exported variable is inherited by SUBPROCESSES, so a subagent's writes "
    "carry the token of the session that spawned it. Resolution cannot "
    "separate them, and a claim made by a subagent resolves to its parent.",
    "A claim is COMMITTED TO GIT; the binding is a tmux option on this "
    "machine. Any other machine, a fresh clone, or CI resolves every token to "
    "ABANDONED. That is correct — the session really is not running there — "
    "and it means an ABANDONED verdict off this fleet says nothing about the "
    "work.",
)


def new_claim_token():
    """32 hex. Opaque by construction: no session name, no date, no structure.

    Deliberately carries NOTHING katra could be tempted to parse. If it encoded
    the session, katra would eventually read it — not by design but because it
    was there — and the one-directional dependency would be gone without anyone
    deciding to remove it."""
    return secrets.token_hex(16)


def resolve_claim(token, panes=None):
    """{token, session, pane, state, live} — what a claim means right now.

    `state` is one of:

      * `working` / `prompt-idle` / `dialog` / ... — the pane's own footer
        class, whatever the classifier says about it.
      * `ABANDONED` — the token resolves to no live pane. The claim outlived
        the session that made it, which is the signal, not a failure.
      * `AMBIGUOUS` — two panes carry the same token. Cannot happen from one
        minting path and is reported rather than resolved, because picking one
        would make an identity bug look like an answer.

    Persists nothing and is never cached: this is a question about NOW, and a
    remembered answer is exactly what stops being true without saying so."""
    if not token:
        return {"token": "", "session": "", "pane": "", "state": "NO CLAIM",
                "live": False, "role_now": "",
                "why": "no token: nobody took this work up"}
    if token == CLAIM_UNKNOWN:
        # NOT ABANDONED. katra writes this when someone claimed the work in an
        # environment that could not say who. Reporting it as abandoned would
        # say the claim outlived its session, which is a statement about
        # something that was never known — and it would land hardest on the
        # least instrumented panes, which are the ones most likely to be
        # abandoned for real.
        return {"token": token, "session": "", "pane": "",
                "state": "UNKNOWN CLAIMANT", "live": False, "role_now": "",
                "why": "the work was claimed but the environment carried no "
                       "token — unresolvable, which is not the same as "
                       "abandoned"}
    hits = [p for p in (panes if panes is not None else list_panes())
            if p.get("claim") == token]
    if not hits:
        return {"token": token, "session": "", "pane": "", "state": "ABANDONED",
                "live": False, "role_now": "",
                "why": "no live pane carries this token — the session that "
                       "claimed it is gone"}
    if len(hits) > 1:
        return {"token": token, "session": "", "live": False, "role_now": "",
                "pane": ",".join(p["id"] for p in hits), "state": "AMBIGUOUS",
                "why": "%d panes carry the same token; resolving it would make "
                       "an identity bug look like an answer" % len(hits)}
    p = hits[0]
    sess = p.get("home") or p.get("session") or ""
    f = footer_of(p["id"], harness=pane_harness(p))
    return {"token": token, "session": sess, "pane": p["id"],
            "state": f.state, "live": True, "why": f.why or "",
            # Read off the pane rather than derived from the session name: the
            # role recorded at authorship is katra's to keep, and this is only
            # what the pane says about itself right now.
            "role_now": p.get("role") or ""}


# ----- the manager's recorded answer -----------------------------------------
#
# SAME MECHANISM AS AN ASK, ON PURPOSE, and not a second one. An answer is
# minted by appending, its id travels, and the set is a fold — so an answer
# cannot be lost to a crash, cannot be paraphrased away, and counting them is
# reading the bus rather than parsing prose.
#
# WHY IT IS RECORDED AT ALL. The Manager's answer used to be prose typed into a
# pane, and a `dissent` field in prose is unobservable: an omitted null looks
# like an absent one, and a pushback metric reading that channel would report
# ZERO whether the tier was inert or the instrument was blind. Two causes, one
# reading — the defect this codebase keeps finding, and it would have shipped
# inside the one metric designed to detect a tier going quiet.
#
# The structure exists at the moment the tier is defined, which is cheap now and
# expensive once nine managers are answering in prose.
# A DISSENT HAS THREE FATES AND THE MECHANISM COULD ONLY RECORD ONE.
#
# The first version had `answer-filed` and `answer-overridden` and no verb for
# conceding — so a dissent the Director ACCEPTED and one they ignored were the
# same bytes, both rendering as "override: NOT ANSWERED". That is the typed-null
# defect this tool was built to fix, reappearing one layer up at the override.
#
# It is worse here than it was there, because of what it costs to miss. The
# decorative-tier pathology — dissents recorded and never heeded — is the one a
# healthy-looking pushback count hides, and it is measurable ONLY if acceptance
# is recordable. Without this the chain can see a dissent that was overruled and
# cannot see one that was won.
#
# Found by the Director conceding a dissent and discovering there was nowhere to
# say so. Recording an override was cheap to build because someone wanting to
# overrule has a reason to reach for the tool; nobody reaches for a tool to
# agree, which is exactly why agreement had to be given a verb.
ANSWER_FILED = "answer-filed"
ANSWER_OVERRIDDEN = "answer-overridden"
ANSWER_ACCEPTED = "answer-accepted"
ANSWER_STATES = (ANSWER_FILED, ANSWER_OVERRIDDEN, ANSWER_ACCEPTED)
ANSWER_FIELDS = ("doing", "next", "blocked_on", "priority_claim", "dissent",
                 "confidence")


def answer_event(aid, state, session, payload, now=None):
    """One bus line carrying an `answer` object, in the ask payload's shape."""
    ans = dict(payload or {})
    ans["id"] = aid
    ans["project"] = session or ""
    msg = ans.get("dissent") or ans.get("doing") or ""
    return {"ts": int(now or time.time()), "session": session or "",
            "window": "", "state": state, "msg": str(msg)[:400],
            "cwd": "", "ntype": "", "source": "stem-answer",
            "last_msg": "", "answer": ans}


def fold_answers(lines):
    """{answer_id: record} folded over bus lines, in file order.

    An override attaches to the answer it names. An override for an answer this
    reader never saw is KEPT rather than dropped, for the same reason a
    resolve for an unseen ask is: the log may have been truncated, and dropping
    it would under-report the thing that costs someone a sentence to say."""
    out = {}
    for line in lines:
        ev = parse_event(line)
        if ev is None or ev.get("state") not in ANSWER_STATES:
            continue
        ans = ev.get("answer")
        if not isinstance(ans, dict):
            continue
        aid = ans.get("id")
        if not aid:
            continue
        rec = out.setdefault(aid, {"id": aid, "project": ans.get("project", ""),
                                   "filed": None, "overridden": None,
                                   "accepted": None, "override_reason": "",
                                   "accept_reason": ""})
        if ev["state"] == ANSWER_FILED:
            rec.update({k: ans.get(k) for k in ANSWER_FIELDS})
            rec["filed"] = ev.get("ts")
            rec["project"] = ans.get("project") or rec["project"]
        elif ev["state"] == ANSWER_ACCEPTED:
            rec["accepted"] = ev.get("ts")
            rec["accept_reason"] = ans.get("accept_reason") or ""
        else:
            rec["overridden"] = ev.get("ts")
            rec["override_reason"] = ans.get("override_reason") or ""
    return out


def dissent_fate(rec):
    """`accepted` | `overridden` | `unanswered` | `none` for one record.

    THREE FATES, NOT TWO. `unanswered` is a real state and must not collapse
    into either of the others: a dissent nobody has answered is a Director who
    has not looked, which is different from one who agreed and different again
    from one who overruled. Collapsing it was the original defect."""
    if not (rec.get("dissent") or "").strip():
        return "none"
    if rec.get("accepted") and rec.get("overridden"):
        # Both recorded. Report the LATER one rather than picking by rank: the
        # bus is ordered and a mind changed later is still the answer.
        return "accepted" if rec["accepted"] >= rec["overridden"] else "overridden"
    if rec.get("accepted"):
        return "accepted"
    if rec.get("overridden"):
        return "overridden"
    return "unanswered"


def pushbacks(recs, since=0):
    """(dissents, answers, overridden) over the folded set.

    THE COUNT IS A FLOOR AND NEVER A SCORE, and every caller that prints it
    must print that too. It can REFUTE inertness — a non-zero count is evidence
    the tier is alive — and it can never CONFIRM health, because a typed
    `dissent` costs nothing and a reflexive one is indistinguishable from a
    considered one at this resolution.

    It must also never become a target: a pushback count optimised toward is a
    pushback count filled in reflexively, which is the exact degradation it
    exists to detect.

    The richer signal is the CHAIN — dissent, then override, then outcome —
    which separates two pathologies this number reads identically: a tier that
    never disagrees, and one that disagrees and is never heeded. `overridden` is
    returned so that chain can be built later; nothing computes it yet."""
    filed = [r for r in recs.values()
             if r.get("filed") and r["filed"] >= since]
    dis = [r for r in filed if (r.get("dissent") or "").strip()]
    return len(dis), len(filed), len([r for r in dis
                                      if dissent_fate(r) == "overridden"])


def dissent_fates(recs, since=0):
    """{fate: count} over the dissents in the window.

    THIS IS THE CHAIN'S FIRST LINK, and the reason acceptance had to become
    recordable. A bare pushback count reads an inert tier and a decorative one
    identically — the second being the one a healthy-looking number hides. The
    split tells them apart:

      * many dissents, all OVERRIDDEN -> decorative. The tier speaks and is
        never heeded, which is worse than silence because it looks like health.
      * many dissents, mostly UNANSWERED -> nobody is reading them.
      * a mix of accepted and overridden -> the tier is doing its job and so is
        the Director.

    It still cannot see whether a heeded dissent CHANGED anything downstream.
    That is the rest of the chain and it is not built."""
    out = {"accepted": 0, "overridden": 0, "unanswered": 0}
    for r in recs.values():
        if not (r.get("filed") and r["filed"] >= since):
            continue
        fate = dissent_fate(r)
        if fate in out:
            out[fate] += 1
    return out


def is_ask_line(line):
    mark = ASK_LINE_MARK if isinstance(line, str) else ASK_LINE_MARK.encode()
    return mark in line


# THE [project:<id>] TAG — ONE RULE, TWO READERS (the Conductor, 2026-11-10).
# Overview (commit 705eee9, deployed 7c78010) files an ask whose text STARTS
# with `[project:<id>]` under that project whatever the minting session; the
# fold here does the same, so `stem-ask --list`, stemd's /api/requests and the
# compliance table agree with Overview's waiting-on section. The pattern is the
# home's project id. (`stem-ask --project` is the structured way; the tag is
# what was already written.)
#
# THE PATTERN IS OVERVIEW'S, character for character (ov-base/server/front.js
# PROJECT_TAG, review R2): leading whitespace allowed, case ignored, the id
# lowercased. ONE DIFFERENCE, STATED: Overview applies the tag only when the id
# is a REGISTERED project and otherwise falls back to the session; brainstem has
# no copy of Overview's registry, so it files the ask under the tag's id
# regardless. For a registered id (the case the tag exists for) both readers
# agree; for an unregistered one, `stem-ask --list` names the tag and Overview
# names the session.
ASK_PROJECT_TAG = re.compile(r"^\s*\[project:([a-z0-9][a-z0-9_-]{0,63})\]\s*", re.I)


def ask_tag_project(text):
    """The project a leading [project:<id>] tag names (lowercased), or ""."""
    m = ASK_PROJECT_TAG.match(text or "") if isinstance(text, str) else None
    return m.group(1).lower() if m else ""


def fold_asks(lines, out=None):
    """{ask_id: record} folded over bus lines, in file order.

    Pass `out` (an earlier result) to CONTINUE a fold over lines appended
    after the ones it saw; stemd's AskIndex folds the bus that way, once.

    A record is {id, project, text, state, opened, changed, src_offset, by?}. The
    fold is the whole state machine: there is no field to set and nothing to
    compare-and-set against, because appending IS the transition and the file
    order IS the serialisation.

    Unknown ids on `ask-acked`/`ask-resolved` are KEPT as records with no text.
    A dismissal for an ask this reader never saw the opening of means the log
    was truncated or the reader started late — and silently dropping it would
    resurrect an ask somebody already closed, which is the one direction that
    must not happen."""
    out = {} if out is None else out
    for line in lines:
        if not is_ask_line(line):
            continue
        ev = parse_event(line)
        if ev is None or ev.get("state") not in ASK_STATES + (ASK_SNOOZED,):
            continue
        payload = ev.get("ask")
        if not isinstance(payload, dict):
            continue
        aid = payload.get("id")
        if not aid:
            continue
        rec = out.get(aid)
        if ev.get("state") == ASK_SNOOZED:
            # Only an ask this fold knows and that is still open can snooze;
            # it never creates a record and never touches state or text.
            until = payload.get("until")
            if rec is not None and rec["state"] != ASK_RESOLVED and \
                    isinstance(until, int) and not isinstance(until, bool) and until >= 0:
                ts = ev.get("ts") if isinstance(ev.get("ts"), int) else 0
                # Capped at the line's ts + SNOOZE_MAX (a review note): stemd's
                # writer refuses more, and a line from any other writer must
                # not hide an ask for longer than the operator themselves could.
                rec["snoozed_until"] = min(until, ts + SNOOZE_MAX) if until > 0 else ts
            continue
        if ev.get("state") == ASK_RESOLVED and advisory_dismissal(payload):
            # AN UNSIGNED "DISMISSED" IS ADVISORY: it closes nothing, changes no
            # text (the card the operator answers stays the card that was asked),
            # and never creates a record. An open ask only gains the label, so
            # it is shown open AND labelled with the unverified dismissal.
            if rec is not None and rec["state"] != ASK_RESOLVED:
                rec["dismissal"] = DISMISSAL_UNVERIFIED
            continue
        if rec is None:
            rec = out[aid] = {"id": aid, "project": payload.get("project") or "",
                              "text": "", "state": ASK_OPEN,
                              "opened": ev.get("ts"), "changed": ev.get("ts"),
                              "src_offset": payload.get("src_offset")}
        if payload.get("text"):
            rec["text"] = payload["text"]
        if ev.get("state") == ASK_OPEN and "by" not in rec:
            # WHO ASKED, from the FIRST opening line only: stem-ask --project's
            # ask.by, else that line's session. A [project:] tag below refiles
            # the ask, so without this the feed could not say where an answer
            # goes back to (ask 20261111-ad47bb). Later lines (an ack,
            # a resolve, a re-open) never change it.
            by = payload.get("by")
            rec["by"] = by if isinstance(by, str) and by else (ev.get("session") or "")
            # WHERE IT WAS MINTED, from the same first line: a mirrored line
            # carries its peer's node name as `origin`, a local one has none.
            # Recorded only when present, so a local record is unchanged. The
            # sweep reads it: a remote ask has no pane here to measure.
            origin = ev.get("origin")
            if isinstance(origin, str) and origin:
                rec["origin"] = origin
            # The gated class, from the same first line, so no later line takes it off. One nobody knows still gates.
            if payload.get("gated"):
                rec["gated"] = payload["gated"] if payload["gated"] in GATED_CLASSES else "hold"
        tagged = ask_tag_project(payload.get("text"))
        if tagged:
            # the tag wins over the minting session, and later lines (an ack
            # or a resolve, which carry the resolver's session) do not undo it
            rec["project"], rec["tagged"] = tagged, True
        elif payload.get("project") and not rec.get("tagged"):
            rec["project"] = payload["project"]
        state = ev.get("state")
        first_close = state == ASK_RESOLVED and rec["state"] != ASK_RESOLVED
        # Monotone: `resolved` absorbs. See ASK_RANK.
        if ASK_RANK[state] >= ASK_RANK[rec["state"]]:
            rec["state"] = state
            rec["changed"] = ev.get("ts")
        if state == ASK_RESOLVED:
            rec.pop("snoozed_until", None)       # a resolve clears a snooze
            # WHO CLOSED IT, from the resolve line's `by` (the first resolve wins,
            # as the state does). A close with no actor stays without the field:
            # absent means "nothing could say", never "nobody".
            if "resolved_by" not in rec and isinstance(payload.get("by"), str) and payload["by"]:
                rec["resolved_by"] = payload["by"]
            if first_close and claims_dismissal(payload):
                # THE OPERATOR SAID "NOT NEEDED" (card dismiss), as a SIGNED
                # close line writes it (an unsigned one never reaches here: it
                # is advisory, above). A display fact, never a verification:
                # its verdict is no; whether the signature verifies is
                # `stem-ask --verify`'s question, not this fold's.
                rec["why"], rec["verdict"] = DISMISS_WHY, DISMISS_VERDICT
                # LABELLED (review follow-up): a signature this fold did not check
                # is "unchecked". Only a signature check (stem-ask --verify, the
                # /api/decided feed) may say "verified" or "unverified".
                rec["dismissal"] = DISMISSAL_UNCHECKED
            elif first_close:
                # an advisory dismissal before a real answer is superseded by it
                rec.pop("dismissal", None)
    return out


def ask_snoozed(rec, now=None):
    """The wake time when the ask is snoozed right now, else 0."""
    until = (rec or {}).get("snoozed_until") or 0
    now = time.time() if now is None else now
    return until if until > now else 0


class _PreadRaw(io.RawIOBase):
    """A raw reader over its OWN descriptor (a dup) with its OWN position, read with
    os.pread. A dup shares the kept descriptor's file offset, so reading it with os.read
    would start where the previous reader stopped and race any other reader; pread never
    touches that offset, so every file KeptFd hands out starts at byte 0 and is
    independent of the others. Closing it closes the dup only."""

    def __init__(self, fd):
        io.RawIOBase.__init__(self)
        self._fd, self._pos = fd, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def fileno(self):
        return self._fd

    def readinto(self, b):
        data = os.pread(self._fd, len(b), self._pos)
        n = len(data)
        b[:n] = data
        self._pos += n
        return n

    def seek(self, offset, whence=os.SEEK_SET):
        if whence == os.SEEK_SET:
            pos = offset
        elif whence == os.SEEK_CUR:
            pos = self._pos + offset
        elif whence == os.SEEK_END:
            pos = os.fstat(self._fd).st_size + offset
        else:
            raise ValueError("whence %r" % (whence,))
        if pos < 0:
            raise ValueError("negative seek position %d" % pos)
        self._pos = pos
        return pos

    def tell(self):
        return self._pos

    def close(self):
        if not self.closed:
            try:
                os.close(self._fd)
            except OSError:
                pass
        io.RawIOBase.close(self)


class KeptFd(object):
    """ONE LONG-LIVED READER'S OPEN HANDLE on a file, kept between reads (2026-12-23, the
    coordinator host's idle CPU: every loop re-opened a 536 MB bus on every pass).

    `open(path)` stats the PATH and hands back a fresh binary file object on a dup of the
    kept descriptor, read with pread from its own position starting at byte 0 (_PreadRaw):
    a dup shares the kept descriptor's file offset, so plain reads would start where the last
    reader stopped. The caller's `with` closes the dup and never the kept one, and no
    read-ahead buffer outlives a call (a buffer kept across calls could serve bytes from
    before an in-place rewrite). The kept descriptor is replaced only when the path names
    another file (device and inode): a rotated or replaced bus is opened afresh, and
    truncation in place is seen through the same descriptor, exactly as through a new one.
    A path that cannot be stat'ed raises OSError, as `open` did, and lets go of the kept
    descriptor, so a deleted bus is never held open. The swap and the dup happen under one
    lock, and each file handed out holds its own dup and position, so readers on one KeptFd
    do not disturb each other.

    WINDOWS KEEPS NOTHING: a file held open there cannot be replaced or renamed by
    another process, so on nt every call opens the path and the caller's `with` closes
    it, which is the behaviour every reader had before."""
    KEEP = os.name != "nt"

    def __init__(self):
        self._lock = threading.Lock()
        self.fd, self.key = None, None
        self.opens = 0              # descriptors opened on a path, for the selftest

    def open(self, path, st=None):
        with self._lock:
            if st is None:
                try:
                    st = os.stat(path)
                except OSError:
                    self._close()
                    raise
            if self.fd is not None and self.key != (path, st.st_dev, st.st_ino):
                self._close()
            if not self.KEEP:
                self.opens += 1
                return open(path, "rb")
            if self.fd is None:
                fd = os.open(path, os.O_RDONLY)
                fst = os.fstat(fd)
                self.fd, self.key = fd, (path, fst.st_dev, fst.st_ino)
                self.opens += 1
            return io.BufferedReader(_PreadRaw(os.dup(self.fd)))

    def _close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
        self.fd, self.key = None, None

    def close(self):
        with self._lock:
            self._close()

    def __del__(self):
        try:
            self._close()
        except Exception:           # noqa: BLE001 - interpreter teardown
            pass


class BusTail(object):
    """The complete lines appended to the bus since the last read, for a reader that keeps a
    fold instead of redoing it. ONE implementation: stemd's AskIndex uses it, and so would any
    other long-lived reader (review N1 on eff9b7e: two copies of these rules had already
    drifted into the same gap).

    It belongs to one file, and a read starts over from byte 0 (calling `on_reset` first) when
    that file is not the one it read before: a different path or inode, a size below the
    offset, different first HEAD bytes, or different TAIL bytes just before the offset. The last
    is the one the first four miss: a bus truncated and regrown PAST the old offset with the
    same head (review N2 on eff9b7e; galaxy-brain's FabIndex rev 2 checks it the same way).
    Byte offset-1 must also be a newline, since the offset only ever stops after one. A
    half-written last line is left for the next read.

    WHAT IT DOES NOT SEE: a same-length edit confined to the middle, past the first HEAD bytes
    and before the last TAIL bytes read. Nothing appends to the bus that way, and hashing the
    whole prefix on every read is the full scan this class exists to avoid (review N1 on
    90db0c0). stemd's `bus-rewritten` check reads size and head too, so it would not see one
    either. Raises OSError when the bus cannot be
    opened; a missing bus is not an empty one.

    AN UNTOUCHED FILE IS NOT READ AT ALL (2026-12-23, idle CPU). The descriptor is kept
    between reads (KeptFd), and a read whose `stat` of the path shows the same file, size
    and mtime as the end of the last read returns at once, without the head read or the two
    hashes. It is remembered only when that last read began at least RACY_NS after the
    file's mtime (git's racy-stat rule): a write in the same timestamp tick as the read
    could otherwise hide behind an unchanged mtime. Any write moves the size or the mtime,
    so the checks above still run on the first read after one."""
    HEAD = 4096
    TAIL = 4096
    RACY_NS = 2 * 10 ** 9

    def __init__(self):
        self._forget(None, None)
        self._kept = KeptFd()
        self._seen = None           # (path, dev, ino, size, mtime_ns) a read may skip on
        self.skips = 0              # reads answered by the stat alone, for the selftest

    def _forget(self, path, ino):
        self.path, self.ino, self.offset, self.head, self.tail = path, ino, 0, b"", ""

    @staticmethod
    def _sha(f, start, length):
        f.seek(start)
        return hashlib.sha256(f.read(length)).hexdigest()

    def _same_file(self, f, path, st, head):
        if self.path is None or path != self.path or st.st_ino != self.ino:
            return False
        if st.st_size < self.offset or head[:len(self.head)] != self.head:
            return False
        if self.offset:
            f.seek(self.offset - 1)
            if f.read(1) != b"\n":
                return False
            start = max(0, self.offset - self.TAIL)
            if self._sha(f, start, self.offset - start) != self.tail:
                return False
        return True

    def read(self, path, on_line, on_reset=None):
        """Call on_line(bytes) for each complete line past the offset, in order, after
        on_reset() if the file is not the one read before. Returns True on a reset."""
        try:
            pst = os.stat(path)
        except OSError:
            self._kept.close()
            raise
        if self._seen is not None and self._seen == (path, pst.st_dev, pst.st_ino,
                                                     pst.st_size, pst.st_mtime_ns):
            self.skips += 1
            return False
        self._seen = None
        began = time.time_ns()
        with self._kept.open(path, pst) as f:
            reset = self._read(f, path, on_line, on_reset)
            fst = os.fstat(f.fileno())
        if fst.st_mtime_ns + self.RACY_NS <= began:
            self._seen = (path, fst.st_dev, fst.st_ino, fst.st_size, fst.st_mtime_ns)
        return reset

    def _read(self, f, path, on_line, on_reset):
        """The checks and the fold of one read, on an open `f` (the body `read` always had)."""
        st = os.fstat(f.fileno())
        head = f.read(self.HEAD)
        reset = not self._same_file(f, path, st, head)
        if reset:
            self._forget(path, st.st_ino)
            if on_reset:
                on_reset()
        f.seek(self.offset)
        for line in f:
            if not line.endswith(b"\n"):
                break
            self.offset += len(line)
            on_line(line)
        # Only bytes already read are remembered: those are the ones an append-only log
        # can never change.
        self.head = head[:min(len(head), self.offset)]
        start = max(0, self.offset - self.TAIL)
        self.tail = self._sha(f, start, self.offset - start)
        return reset


def ask_lines(path=None, extra=()):
    """The bus lines an ask fold needs, streamed: those carrying ASK_LINE_MARK,
    plus any line carrying one of `extra` (str marks). Never the whole bus.

    STEMD WAS OOM-KILLED ON 2026-11-04 (14:03, then 22:08), and every reader
    that wanted the asks read them as `f.readlines()` of the whole bus: 358 MB
    of text, as some 600,000 str objects, about 450 MB a call measured on the
    live daemon (an overview answer click at 22:14:26 and another at 22:15:30,
    against RSS spikes of 485 and 430 MB), and Python kept much of it. Ask
    lines are 1 in 700 of the bus; the filter runs on bytes before decoding,
    so a call holds the asks and nothing else."""
    mark = ASK_LINE_MARK.encode()
    more = re.compile(b"|".join(re.escape(m.encode()) for m in extra)) if extra else None
    out = []
    try:
        with open(path or events_path(), "rb") as f:
            for line in f:
                if mark in line or (more is not None and more.search(line)):
                    out.append(line.decode("utf-8", "replace"))
    except OSError:
        return []
    return out


def open_asks(lines=None, asks=None):
    """The asks actually waiting on the operator, oldest first — what a ledger panel
    should have been showing all along. `asks` is an already-folded
    fold_asks() result, used instead of reading the bus."""
    if asks is not None:
        lines = ()
    elif lines is None:
        lines = ask_lines()
    if asks is None:
        asks = fold_asks(lines)
    recs = [r for r in asks.values() if r["state"] != ASK_RESOLVED]
    recs.sort(key=lambda r: (r.get("opened") or 0, r["id"]))
    return recs


# The manual's notification-worthy shapes, as literal patterns. THE AUDITOR'S
# WHOLE JOB is to catch a conductor turn that surfaces one of these to the operator
# without minting an ask for it — the failure D-4 exists to make impossible.
# Deliberately broad: a false audit-fail costs one bus line, and a miss costs
# the thing the operator complained about.
# {who} is the operator's name from operator.json ("operator" when it is absent
# or unsafe), read once per process: the patterns name the human, not a constant.
ASK_SHAPED_TEMPLATES = (
    r"\bwaiting on (?:you|{who})\b", r"\bneeds? (?:your|{who}'s)\b",
    r"\byour call\b", r"\bdecision needed\b", r"\bneeds a (?:yes|no|decision)\b",
    r"\basking (?:whether|if|which|what)\b", r"\bblocked on (?:you|{who}|a human)\b",
    r"\brequires? (?:your|{who}'s) (?:hands|approval|input)\b",
    r"\bpermission\b.{0,40}\b(?:needed|required)\b",
)
_ASK_SHAPED = {}


def ask_shaped_patterns(who=None):
    """ASK_SHAPED_TEMPLATES compiled for `who` (default: operator.json's name)."""
    if who is None:
        who = _ASK_SHAPED.get(None)
        if who is None:
            try:
                import _stem_operator as O
                who = O.display_name()
            except Exception:                  # noqa: BLE001 — a heuristic never fails a caller
                who = "operator"
            _ASK_SHAPED[None] = who
    pats = _ASK_SHAPED.get(who)
    if pats is None:
        w = re.escape(who)
        pats = _ASK_SHAPED[who] = tuple(re.compile(t.replace("{who}", w), re.I)
                                        for t in ASK_SHAPED_TEMPLATES)
    return pats


def ask_shaped(text, who=None):
    """The pattern that matched, or None. Named rather than boolean for the
    same reason `event_noise` is: an audit finding nobody can trace is one
    nobody will act on."""
    for pat in ask_shaped_patterns(who):
        m = pat.search(text or "")
        if m:
            return m.group(0)
    return None


# ----- the eye's acts (eye plan decision 10, SC-09; the ruling of 2026-12-23, Q3) -----------
#
# Every accepted eye write (an answer, an unlock, a send through the eye door) is one `eye-act`
# line, written by stemd (_stem_eyewrite), never by the eye. Identifiers only: never text, a
# label or an option. UNTIL S1 AND S2 CLOSE EVERY ONE WAKES: the quiet case (the port door, not
# protected, not attached) is kept behind EYE_ACT_QUIET_ALLOWED, so closing them is a one-line
# change made by the security reviewer, with its selftest already written. A line whose `door`
# is anything but "port", or is missing, is loud for good.
EYE_ACT = "eye-act"
EYE_ACT_QUIET_ALLOWED = False


def eye_act_event(device, verb, session="", host="", mid="", request="", protected=False, attached=False,
                  via=None, door="port", now=None, kid=None, delivery=None, gated=None):
    """One eye-act line: {door, device, verb, protected, attached} and, when given, session, host,
    mid, request, via, kid (the key that signed it), delivery (a send's: immediate or queued) and gated (an ask's).
    No session at the top: the act is the device's, not the target's turn."""
    eye = {"door": door, "device": device, "verb": verb, "protected": bool(protected),
           "attached": bool(attached)}
    for k, v in (("session", session), ("host", host), ("mid", mid), ("request", request), ("via", via),
                 ("kid", kid), ("delivery", delivery), ("gated", gated)):
        if v:
            eye[k] = v
    what = mid or request or session or "-"
    return {"ts": int(time.time() if now is None else now), "session": "", "window": "", "state": EYE_ACT,
            "msg": "eye %s by %s (%s%s)" % (verb, device, what, ", protected" if protected else ""),
            "cwd": "", "ntype": "", "source": "stemd", "mid": "", "last_msg": "", "eye": eye}


def eye_act_quiet(e, allowed=None):
    """"eye-act-unprotected" when an eye-act line may be quiet, else "". Only with the constant (or
    `allowed`, for its selftest) true, and only for the port door, not protected, not attached."""
    allowed = EYE_ACT_QUIET_ALLOWED if allowed is None else allowed
    if not allowed or not isinstance(e, dict) or e.get("state") != EYE_ACT:
        return ""
    eye = e.get("eye")
    if not isinstance(eye, dict):
        return ""
    if eye.get("door") == "port" and eye.get("protected") is False and eye.get("attached") is False:
        return "eye-act-unprotected"
    return ""


def eye_read_quiet(e):
    """"eye-read" for stemd's own line that a chat was opened to a device or that this ended, else ""."""
    eye = e.get("eye")
    if e.get("source") != "stemd" or "origin" in e or e.get("session") or not isinstance(eye, dict):
        return ""
    if eye.get("door") != "port" or eye.get("verb") != "read":
        return ""
    n = {"opened": eye.get("until"), "ended": eye.get("pages")}.get(eye.get("change")) \
        if isinstance(eye.get("change"), str) else None
    return EYE_READ if type(n) is int and n >= 0 else ""


def quiet_info(e, conductor=CONDUCTOR_NAME):
    """The QUIET_STATES rule a bus line matches, or "" when it is not quiet.

    Quiet means "news that needs no act": it stays on the bus and in every
    reader, but it does not buy the Conductor a turn by itself (stemd's nudge
    gate). The tests are on the whole line, never the state alone; see
    QUIET_STATES for why each one is there. Anything malformed or unnamed is
    NOT quiet, so every ambiguity still fails toward nudging."""
    if not isinstance(e, dict):
        return ""
    state = e.get("state")
    if state == EYE_ACT:
        return eye_act_quiet(e)
    if never_skip_own(e, conductor):
        return ""                       # who may write, under the Conductor's own name: never quiet
    if state not in QUIET_STATES:
        return ""
    prose = "%s %s" % (e.get("last_msg") or "", e.get("msg") or "")
    if ask_shaped(prose):
        return ""                       # it reads as a question: never quiet
    if state in QUIET_JOB_PROGRESS or state in QUIET_SELF_REPORTS:
        return state
    if state in QUIET_JOB_CANCELS:
        return "job-cancel"
    if state == DAEMON_START:
        return "clean-restart" if e.get("after") == CLEAN_STOP else ""
    if state == FYI_STATE:
        return "fyi"
    if state in QUIET_LANE_ROTATE:
        return "lane-rotate" if e.get("source") == "stemd" else ""
    if state in QUIET_BOARD_FEED:
        return "board-feed-dropped" if e.get("source") == BOARD_FEED_SOURCE else ""
    if state in QUIET_ROTATE_MARKER:
        return "rotate-marker" if e.get("source") == "stemd" \
            and e.get("session") == conductor else ""
    if state in QUIET_KEY_LEDGER:
        return "key-ledger" if e.get("source") == KEY_LEDGER_SOURCE and "origin" not in e else ""
    if state == CLAUDE_VERSION_STATE:
        cv = e.get("claude_version")
        if not isinstance(cv, dict):
            return ""
        b = cv.get("behind")
        ok = isinstance(b, int) and not isinstance(b, bool) and b in CLAUDE_VERSION_QUIET_BEHIND
        return "claude-version-current" if ok else ""
    if state in QUIET_HOST_READ:
        lv = e.get("liveness")
        if e.get("source") != WORKER_PANES_SOURCE or "origin" in e or not isinstance(lv, dict):
            return ""
        host, fails = lv.get("host"), lv.get("fails")
        ok = (isinstance(host, str) and host != "" and type(fails) is int and fails >= 1)
        return state if ok else ""
    if state in QUIET_GATE_RUNS:
        return gate_run_quiet(e)
    if state in QUIET_PLACEMENT:
        return "placement-changed" if isinstance(e.get("place_change"), dict) else ""
    if state in QUIET_SUPERSEDED:
        ok = (e.get("source") == "stemd" and e.get("superseded_by") == SUPERSEDED_BY
              and e.get("session") != conductor)
        return "superseded-by-session-state" if ok else ""
    if state in QUIET_LIVENESS:
        lv = e.get("liveness")
        if not isinstance(lv, dict):
            return ""
        if state in ("session-state", "host-pass", "session-unobservable"):
            return state
        return "working-stale" if lv.get("stuck") == "working-stale" else ""
    if state in QUIET_LEDGER:
        p = e.get("lease" if state.startswith("lease-") else "task")
        if not isinstance(p, dict):
            return ""
        if state == "task-late":
            return "task-late-rung%d" % p["rung"] if p.get("rung") in (1, 2) \
                and not isinstance(p.get("rung"), bool) else ""
        return "ledger"
    if state in QUIET_FABRIC_OPS:
        return "fabric-ops"
    if state == EYE_READ:
        return eye_read_quiet(e)
    if state in QUIET_EYE_DOOR:
        return eye_door_route_repeat(e)
    job = e.get("job") if isinstance(e.get("job"), dict) else {}
    if state == "job-done":
        clean = job.get("outcome") == "done" and str(job.get("exit_code")) == "0"
        return "job-done-clean" if clean else ""
    return ""


def eye_door_route_repeat(e):
    """quiet_info's answer for eye-door-refused (QUIET_EYE_DOOR): "eye-door-route-repeat"
    for stemd's own local repeat of a GET `route` refusal on an EYE_DOOR_POLL_SHAPES shape,
    counting at most EYE_DOOR_QUIET_COUNT_MAX, inside that shape's waking hour, else "" (it
    wakes). Every field is checked on the line itself; a field missing,
    of the wrong type or with any other value wakes."""
    d = e.get("door")
    if e.get("source") != "stemd" or "origin" in e or e.get("session") != "" \
            or not isinstance(d, dict):
        return ""
    route, count = d.get("route"), d.get("count")
    ok = (d.get("method") == "GET" and d.get("reason") == "route" and d.get("repeat") is True
          and "keys" not in d and isinstance(route, str) and route in EYE_DOOR_POLL_SHAPES
          and isinstance(count, int) and not isinstance(count, bool)
          and 1 <= count <= EYE_DOOR_QUIET_COUNT_MAX)
    return "eye-door-route-repeat" if ok else ""


def gate_run_quiet(e):
    """quiet_info's answer for run-started / run-ended (QUIET_GATE_RUNS)."""
    if e.get("source") != GATE_RUNS_SOURCE or not isinstance(e.get("gate"), dict):
        return ""
    if e.get("state") == "run-started":
        return "gate-run-started"
    g = e["gate"]

    def num(k):
        v = g.get(k)
        return v if isinstance(v, int) and not isinstance(v, bool) else None
    rc, out, secs, exp = num("rc"), num("output_bytes"), num("secs"), num("expected_secs")
    clean = (g.get("outcome") == "ended" and rc == 0 and out is not None and out > 0
             and secs is not None and exp is not None and 0 <= secs <= exp)
    return "gate-run-ended-clean" if clean else ""


def audit_turn(text, now=None, session=None):
    """The event for a turn that surfaces an ask without referencing one, or
    None when the turn is clean.

    ORDERING IS SAFE BY CONSTRUCTION and that is the design's own argument: a
    reply can only carry an id a successful mint returned, so a crash between
    mint and reply loses the CHAT MENTION and never the ask. This checks the
    other direction — prose that asks without a mint behind it."""
    if ASK_ID_RE.search(text or ""):
        return None
    hit = ask_shaped(text)
    if hit is None:
        return None
    return {"ts": int(now or time.time()), "session": session or CONDUCTOR_NAME,
            "window": "", "state": ASK_AUDIT_FAIL,
            "msg": "ask-shaped turn with no [ask:<id>] — matched %r" % hit,
            "cwd": "", "ntype": "", "source": "stem-ask", "last_msg": ""}


# ----- the board: what the Conductor pins where the operator can see it -------------
#
# THE SAME FOUNDING COMPLAINT, ONE STEP FURTHER. The ask inbox fixed things only
# the operator's hands can do. It does nothing for the other half of what scrolls away:
# the ANSWER to a question they just asked. They ask "which disc is episode 40 on",
# gets a correct answer, and ninety seconds of drain chatter later the answer is
# above the fold and they ask again. An answer that has to be asked for twice was
# not delivered, however good it was.
#
# So the Conductor PINS. A pin is a line it wants standing in front of the operator
# until it says otherwise: an alert, an answer to a direct question, a todo.
# The TUI beside the chat renders the open ones, and the chat scroll stops being
# the only place either of them can look.
#
# WHY A SEPARATE LOG AND NOT THE BUS, which is the interesting decision here.
# Every other durable thing in this file is a fold over `events.jsonl`, and the
# board deliberately is not. The bus is the Conductor's MAIL: every line on it
# is something a drain has to read and classify, and the noise filter exists
# because most of them are not worth a turn. A pin is the Conductor talking to
# THE OPERATOR, not to itself — routing it through the mailbox would mean every pin
# arrives as one more line to classify as noise, paying the exact tax the filter
# was built to remove. `board.jsonl` is the same MECHANISM aimed at a different
# reader: append-only ops, and the open set is a fold.
#
# THE SHAPE, and it is the ask inbox's on purpose:
#
#   {"op": "pin", "id": ..., "ts": ..., "kind": "alert"|"answer"|"todo",
#    "text": ..., "priority": 0}
#   {"op": "dismiss", "id": ..., "ts": ...}
#   {"op": "decide", "id": ..., "ts": ..., "text": ..., "options": [...],
#    "priority": 0}
#   {"op": "answer", "id": ..., "ts": ..., "choice": <index into options>}
#
# There is no field anybody mutates. A pin cannot go stale (dismissing removes
# it by construction), cannot be lost to a crash (the append IS the pin), and
# cannot be paraphrased away (every layer above carries the id). If that reads
# like the asks section, that is the point — the pattern is the load-bearing
# part and reinventing it here would be a second store to disagree with.
#
# PRIORITY, NOT THE HASH. The first cut put the pin id in front of the operator on
# every row and they said what it was worth: "the hash doesn't provide any value
# to me, maybe a priority field for sorting would be better". They were right on
# both halves. The id is the CONDUCTOR's handle — `--list`, `--json`, `dismiss`
# — and the operator takes a pin down by clicking the `✕`, so they never type one. What
# they actually needed from those columns was ORDER: an integer the Conductor
# sets, higher meaning more urgent, sorted above the plain newest-first rule.
# The readers render it as an urgency MARK rather than a number, because "!!"
# is a glance and "3" is an invitation to ask what 3 means.
#
# DECISIONS ARE THE OTHER HALF OF THE SAME COMPLAINT. A pin is the Conductor
# talking; a decision is the Conductor asking, with the answers already
# enumerated — "if you create optional multiple choice options i could address
# them right from there by clicking on them in the panel". It is deliberately
# NOT an ask: an ask is a thing only the operator's hands can do out in the world and
# it closes when they have done it, while a decision closes the moment they pick,
# and the pick is one click in a pane they already have open.
#
# THE CLICK IS TWO WRITES, IN THIS ORDER AND NO OTHER: the `answer` op onto
# this log — which IS the ruling, durable before anything else is attempted —
# and then exactly one `board-answer` line onto the BUS so the Conductor wakes
# and reads it. That bus line is the only place the board ever touches the
# mailbox, and it earns it: a ruling nobody is woken for is a ruling that sat
# in a pane until the operator repeated themselves, which is the founding complaint
# wearing a new hat. See `board_answer_event` for why it is not sent under the
# Conductor's own session name.
#
# THE BOARD IS CURATION, NOT A SECOND CHAT. Ten items is the working ceiling and
# it is not enforced here, because a refusal at write time would drop the
# eleventh thing the operator needed rather than the first thing they did not. `BOARD_MAX`
# is what the readers count against so the excess is VISIBLE — a board nobody
# prunes is a notification that cried wolf with a nicer font.

BOARD_FILE = "board.jsonl"
BOARD_PIN, BOARD_DISMISS = "pin", "dismiss"
BOARD_DECIDE, BOARD_ANSWERED = "decide", "answer"
BOARD_OPS = (BOARD_PIN, BOARD_DISMISS, BOARD_DECIDE, BOARD_ANSWERED)

# THREE PINNED KINDS AND NO MORE. `alert` is something wrong that the operator has not
# been told about yet; `answer` is the reply to a question they actually asked;
# `todo` is a standing item they agreed to do. A fourth kind has to earn itself
# against the reason the palette is capped at eight colours: a tag nobody can
# tell apart at a glance is decoration.
BOARD_ALERT, BOARD_ANSWER, BOARD_TODO = "alert", "answer", "todo"
BOARD_KINDS = (BOARD_ALERT, BOARD_ANSWER, BOARD_TODO)

# `decision` IS A KIND THE `--kind` FLAG CANNOT SET, and that is the point. It
# is not a label on a pin; it is what the `decide` op mints, and it carries a
# field — `options` — that no pin has. Letting `--kind decision` through would
# produce an optionless decision, which is a question with nothing to click.
BOARD_DECISION = "decision"
BOARD_ALL_KINDS = BOARD_KINDS + (BOARD_DECISION,)

# TWO TO SIX OPTIONS. One is not a choice, it is a pin with a button. Seven is
# a menu: the pane is one column of a workspace and the number keys 1-6 are the
# keyboard fallback, so the ceiling is the width of the fallback, not a taste.
BOARD_MIN_OPTIONS, BOARD_MAX_OPTIONS = 2, 6

# THE RESERVED FINAL OPTION ON EVERY CARD (card dismiss, the security ruling of
# 2026-12-23). The operator once clicked a real option on a stale card just to
# get rid of it, and a reader could take that click for a grant. So every card
# kind carries one more answer, always last, with exactly this label, and it
# means "not needed": the ask resolves with why=dismissed, verdict=no, and it
# never satisfies a gate, a grant or a yes. It is an ANSWER, signed like any
# click (docs/INTERACTION-REQUESTS.md, "Dismiss / not needed"). An asker can
# never supply this label as one of its own options: `reserved_option_in`.
DISMISS_LABEL = "Dismiss / not needed"
DISMISS_WHY = "dismissed"                 # ask.why on the resolving line
DISMISS_VERDICT = "no"                    # ask.verdict on the resolving line
DISMISS_OUTCOME = "dismissed"             # the signed object's outcome, and ask.outcome
DISMISS_SUMMARY = "dismissed (not needed)"   # what the asking session reads
# How a dismissal's close line is labelled wherever it is shown (`dismissal`):
DISMISSAL_VERIFIED = "verified"          # its signature was checked against the pin
DISMISSAL_UNCHECKED = "unchecked"        # it carries a signature nobody here checked
DISMISSAL_UNVERIFIED = "unverified"      # unsigned, or a signature that does not verify


def claims_dismissal(payload):
    """True for a close line's `ask` payload that SAYS it is a dismissal
    (outcome or why "dismissed"), signed or not. A CLAIM, not a ruling: only a
    dismissal whose signature verifies (_stem_request.verified_answer) is the
    operator's final no. An unverified one is advisory (advisory_dismissal)."""
    return isinstance(payload, dict) and (payload.get("outcome") == DISMISS_OUTCOME
                                          or payload.get("why") == DISMISS_WHY)


def advisory_dismissal(payload):
    """True for a dismissal claim that carries NO signature at all. It is
    ADVISORY ONLY (the security re-read of the card dismiss follow-ups): it
    never closes the ask, never reads as a no or a yes, and the card stays
    open and answerable, labelled with the unverified dismissal. A later
    signed answer or signed dismissal is the one acted on. Any session can
    write such a line, so letting it close the card would let any session
    veto the operator's later signed answer."""
    return claims_dismissal(payload) and not isinstance(payload.get("attest"), dict)


def _option_fold(label):
    return "".join(ch for ch in str(label or "").casefold() if ch.isalnum())


def reserved_option_in(options):
    """The first option that spells the reserved dismiss label (case, spacing
    and punctuation ignored), else None. Callers refuse it: an asker's own
    option must never look like the operator's dismissal."""
    want = _option_fold(DISMISS_LABEL)
    for opt in options or ():
        if _option_fold(opt) == want:
            return opt
    return None

#: How long an ANSWERED decision keeps its place on the board. Long enough that
#: the operator sees their own click land and can read the ruling back; short enough that
#: a decided question stops occupying the surface reserved for undecided ones.
#: Applied at READ time by `open_board` — a fold over what the log says, not a
#: timer anybody has to keep running.
BOARD_ANSWERED_TTL = 3600

#: How far back `answered_board` looks. The Conductor reads this after a
#: `board-answer` wake, so it only has to cover the gap between a click and the
#: next turn; a day is generous for that and keeps the list readable.
BOARD_ANSWER_WINDOW = 86400

#: The working ceiling. Counted, never enforced — see the section note.
BOARD_MAX = 10

# AN ALERT IS SOMEBODY'S JOB, WITH A DEADLINE. A board alert once stood on the
# operator's decision list for 53 days: `pin --kind alert` took no owner and no
# age limit, so it was nobody's, nothing marked it old, and nothing told the lane
# that could have fixed it. So an alert or a todo names its OWNER (the lane that
# fixes it; `operator` only with a stated reason why only the operator's hands can)
# and carries a MAX AGE. Past it, the sweep writes one `board-stale` line under the
# owner's name, once per episode, and `stem-board --check` fails. A pin written
# before owners existed folds as owner `unassigned` and is flagged, so the old
# backlog surfaces instead of hiding. `answer` pins and decisions need no owner:
# an answer is delivered, and a decision is the operator's by construction.
BOARD_OWNED_KINDS = (BOARD_ALERT, BOARD_TODO)
BOARD_OWNER_OPERATOR = "operator"
BOARD_OWNER_UNASSIGNED = "unassigned"
BOARD_MAX_AGE = {BOARD_ALERT: 48 * 3600, BOARD_TODO: 7 * 86400}
#: An owner is a session or lane name: the characters a session name may carry.
BOARD_OWNER_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}\Z")
BOARD_STALE_STATE = "board-stale"

# THE ONE BUS LINE THE BOARD EVER WRITES — see `board_answer_event`. (The sweep
# writes `board-stale` about the board; the board itself writes only this.)
BOARD_ANSWER_STATE = "board-answer"
BOARD_SOURCE = "board"


def board_path():
    return os.path.join(state_home(), BOARD_FILE)


def new_board_id(now=None):
    """`20260819-9f3c1a` — the same shape as an ask id, for the same reasons:
    sortable by day, short enough to read out loud, random rather than
    sequential so two pins racing cannot collide on a counter neither owns.
    See `new_ask_id`; the shapes are deliberately identical so that a human
    reading `[pin:...]` beside `[ask:...]` has nothing new to learn."""
    return new_ask_id(now)


def board_priority(value):
    """An int, clamped to sane, never an exception. Priority is a sort key a
    Conductor types into a flag; a board that refused to pin over a bad one
    would drop the urgent thing for being described urgently."""
    try:
        p = int(value)
    except (TypeError, ValueError):
        return 0
    return max(-99, min(99, p))


def board_pin_op(pin_id, kind, text, priority=0, now=None, owner=None, reason=None,
                 max_age=None):
    """One `pin` line. `kind` falls back to `alert` rather than being refused:
    an unrecognised tag is a typo in a flag, and dropping the pin over it would
    lose the thing that was worth pinning. `owner`, `reason` and `max_age`
    (seconds) are written only when given; the CLI is where an alert without an
    owner is refused, so a log line from before owners existed still folds."""
    op = {"op": BOARD_PIN, "id": pin_id, "ts": int(now or time.time()),
          "kind": kind if kind in BOARD_KINDS else BOARD_ALERT,
          "text": (text or "")[:2000], "priority": board_priority(priority)}
    if owner:
        op["owner"] = str(owner)[:64]
    if reason:
        op["reason"] = str(reason)[:400]
    if max_age:
        op["max_age"] = int(max_age)
    return op


def board_owner(rec):
    """The lane an alert or todo belongs to; `unassigned` for one pinned before
    owners existed; None for a kind that has no owner (answer, decision)."""
    if (rec or {}).get("kind") not in BOARD_OWNED_KINDS:
        return None
    return rec.get("owner") or BOARD_OWNER_UNASSIGNED


def board_max_age(rec):
    """Seconds an owned item may stand: its own `max_age`, else its kind's default."""
    try:
        own = int((rec or {}).get("max_age") or 0)
    except (TypeError, ValueError):
        own = 0
    return own if own > 0 else BOARD_MAX_AGE.get((rec or {}).get("kind"), 0)


def board_stale(rec, now=None):
    """True when an OPEN owned item has stood past its max age, counted from its
    last pin. A fold over two numbers in the log: no timer has to be running."""
    if not rec or not rec.get("open") or board_owner(rec) is None:
        return False
    limit = board_max_age(rec)
    now = time.time() if now is None else now
    return bool(limit) and now - (rec.get("pinned") or now) > limit


def board_label(rec, now=None):
    """`owner media` / `stale · owner media · 3d` / "" for a kind with no owner: the
    one spelling the CLI, the pane and the web readers show."""
    owner = board_owner(rec)
    if owner is None:
        return ""
    if board_stale(rec, now):
        now = time.time() if now is None else now
        return "stale · owner %s · %s" % (owner, fmt_age(rec.get("pinned"), now))
    return "owner %s" % owner


def board_problems(recs, now=None):
    """[(id, problem)] for `stem-board --check`: every standing owned item with no
    owner, or past its age. An empty list is a clean board."""
    out = []
    for r in recs or ():
        owner = board_owner(r)
        if owner is None:
            continue
        if owner == BOARD_OWNER_UNASSIGNED:
            out.append((r["id"], "no owner"))
        if board_stale(r, now):
            out.append((r["id"], "stale: past its %s age limit, owner %s"
                        % (fmt_limit(board_max_age(r)), owner)))
    return out


def fmt_limit(secs):
    """48h, 7d, 90m: the age-limit spelling `--max-age` takes back. (Not fmt_secs,
    which is the held-for spelling every other line on the bus uses.)"""
    secs = int(secs or 0)
    if secs and secs % 86400 == 0:
        return "%dd" % (secs // 86400)
    if secs and secs % 3600 == 0:
        return "%dh" % (secs // 3600)
    return "%dm" % max(1, secs // 60)


def parse_max_age(text):
    """`48h` / `7d` / `90m` / a bare number of seconds -> seconds, or None."""
    m = re.match(r"\A\s*(\d{1,6})\s*([smhd]?)\s*\Z", str(text or ""))
    if not m:
        return None
    n = int(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    return n if 60 <= n <= 400 * 86400 else None


def board_dismiss_op(pin_id, now=None):
    return {"op": BOARD_DISMISS, "id": pin_id, "ts": int(now or time.time())}


def board_options(options):
    """The option labels, cleaned. Blank labels are dropped rather than kept as
    empty rows: an unlabelled button is a coin flip with a mouse."""
    out = []
    for opt in options or ():
        label = " ".join(str(opt or "").split())[:120]
        if label:
            out.append(label)
    return out[:BOARD_MAX_OPTIONS]


def board_decide_op(pin_id, question, options, priority=0, now=None):
    """One `decide` line: a question plus the answers, enumerated.

    The labels are frozen HERE, at mint time, and the answer op records an
    INDEX into them. That is the whole reason an answer is one small line: the
    ruling cannot drift from what was on screen when the operator clicked, because the
    thing they clicked is in the log above it."""
    return {"op": BOARD_DECIDE, "id": pin_id, "ts": int(now or time.time()),
            "kind": BOARD_DECISION, "text": (question or "")[:2000],
            "options": board_options(options),
            "priority": board_priority(priority)}


def board_answer_op(pin_id, choice, now=None):
    """One `answer` line. `choice` is the option's index, not its words."""
    return {"op": BOARD_ANSWERED, "id": pin_id, "ts": int(now or time.time()),
            "choice": int(choice)}


def board_answer_event(pin_id, question, label, choice=None, now=None):
    """The one bus line the board writes: the operator clicked, go read it.

    THE SESSION IS `board`, NOT `conductor`, AND THAT IS LOAD-BEARING. The
    obvious field to put on a line meant for the Conductor is the Conductor's
    own name, and it would silently break the entire feature: stemd's
    `unread_all_noise` skips every unread line whose `session` is the Conductor
    — the self-nudge exemption, added because the Conductor kept waking itself
    on its own turn-end events — so a `board-answer` filed under that name is
    unread bytes nobody is ever told about. The click would land in the log and
    the Conductor would find it whenever something ELSE woke it, which is
    exactly the delay this is built to remove. `board` is a source and a
    session no exemption knows, so both filters fail toward mail, which is the
    direction both of them document as correct.

    `msg` leads with the question, cut to a glance, then the chosen label —
    enough that the digest line alone says what was decided, with the id in the
    payload for the Conductor that wants to dismiss it."""
    q = " ".join((question or "").split())[:80]
    chosen = " ".join(str(label or "").split())[:120]
    payload = {"id": pin_id, "label": chosen}
    if choice is not None:
        payload["choice"] = int(choice)
    return {"ts": int(now or time.time()), "session": BOARD_SOURCE,
            "window": "", "state": BOARD_ANSWER_STATE,
            "msg": ("%s -> %s" % (q, chosen) if q else chosen)[:400],
            "cwd": "", "ntype": "", "source": BOARD_SOURCE,
            "last_msg": "", "board": payload}


# ----- the Conductor's `rotating` marker (the security review's plan, part B, 2026-12-23) ----
#
# A Conductor that runs as a background Claude Code job is woken by a Monitor on
# `stem-events --wait`, not by stemd typing into a composer. So the moment it wrote
# its rotate brief, the next bus line woke it, a new turn ran, and stemd gave the
# rotate up because the brief no longer covered every turn. The marker closes that
# window: stemd sets it when it sees the brief (newer than its rotate ask), and while
# it stands neither stemd's drain nudge nor `--wait` wakes the Conductor, except for
# operator input on the bus (`operator_input`). stemd clears it once the /clear and
# the resume line are sent, or the rotate is given up.
#
# IT FAILS OPEN, AND EVERY READER WORKS THAT OUT ITSELF. The file holds the time it
# was set; a reader counts the marker only while `0 <= now - set_at < ROTATING_MAX`,
# so a stuck rotate, a dead daemon or a clock step backwards mutes the Conductor for
# at most ROTATING_MAX and never longer. Missing, unreadable, malformed, another
# session's, or out of that window: not rotating. Nothing here waits for a cleanup
# loop to delete the file.
#
# THE FILE IS ONLY FOR `--wait`, AND IT IS BOUND TO A REAL ROTATE (the security review,
# condition 1). Any process running as this user can write the file, so a
# file alone proves nothing: an agent rewriting `set_at` every few minutes would mute
# the Conductor for good. `marker_held` therefore honours it only when the bus agrees:
# a stemd `rotate-asked` line carries the same `ask_at`, the FIRST stemd
# `rotate-marker-set` line for that ask carries the same `set_at` (a set_at that moved
# without a new ask is ignored), and no stemd line has ended that ask's marker yet.
# stemd never reads the file for its own nudge; it trusts only its in-memory copy.
ROTATING_DIR = "rotating"            # <state>/rotating/<session>.json
ROTATING_MAX = 600                   # seconds; fail open past this
ROTATE_ASKED = "rotate-asked"        # stemd's rotate ask; its `rotate.ask_at` binds a marker
ROTATE_PAYLOAD = "rotate"            # {ask_at, set_at}: integers, identifiers only
ROTATE_TAIL = 4 * 1024 * 1024        # bytes of bus tail `marker_held` reads for the binding


def rotating_path(session=CONDUCTOR_NAME):
    return os.path.join(state_home(), ROTATING_DIR, session + ".json")


def _int_field(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def write_rotating(session, set_at, ask_at):
    """Write the marker: {"session", "set_at", "ask_at"}, integers, by atomic
    replace. True when written; False leaves wakes as they were (fail open)."""
    path = rotating_path(session)
    body = {"session": session, "set_at": int(set_at), "ask_at": int(ask_at)}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            json.dump(body, f)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def clear_rotating(session=CONDUCTOR_NAME):
    """Remove the marker. True iff a file was removed."""
    try:
        os.remove(rotating_path(session))
        return True
    except OSError:
        return False


def read_rotating(session=CONDUCTOR_NAME):
    """The marker file as {"session", "set_at", "ask_at"} (both ints, ask_at <= set_at),
    or None when it is missing, unreadable, malformed or another session's."""
    try:
        with open(rotating_path(session), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("session") != session:
        return None
    at, ask = _int_field(d.get("set_at")), _int_field(d.get("ask_at"))
    if at is None or ask is None or ask > at:
        return None
    return {"session": session, "set_at": at, "ask_at": ask}


def rotating_since(session=CONDUCTOR_NAME, now=None):
    """The marker's set time (int) while the FILE is fresh, else None. Computed here
    from `set_at`, by every reader, so expiry never depends on anyone deleting it.
    Freshness only: `marker_held` is what decides whether `--wait` honours it."""
    now = time.time() if now is None else now
    d = read_rotating(session)
    if d is None or not 0 <= now - d["set_at"] < ROTATING_MAX:
        return None
    return d["set_at"]


def rotate_payload(e):
    """(ask_at, set_at) from a line's `rotate` payload, each an int or None."""
    r = e.get(ROTATE_PAYLOAD) if isinstance(e, dict) else None
    if not isinstance(r, dict):
        return None, None
    return _int_field(r.get("ask_at")), _int_field(r.get("set_at"))


def rotate_tail(limit=ROTATE_TAIL):
    """(covers_from, [event]) for the bus's last `limit` bytes: only stemd's rotate
    lines are parsed (a substring test first, so 4 MB costs one read). `covers_from`
    is 0 when the whole bus was read, else the ts of the first LOCAL line in the tail
    (a mirrored line carries its origin's clock), or None when none was found."""
    path = events_path()
    try:
        size = os.path.getsize(path)
        start = max(0, size - limit)
        with open(path, "rb") as f:
            f.seek(start)
            raw = f.read(size - start)
    except OSError:
        return None, []
    if start:
        cut = raw.find(b"\n")
        raw = raw[cut + 1:] if cut >= 0 else b""
    covers = 0 if start == 0 else None
    out = []
    for chunk in raw.split(b"\n"):
        if covers is None and chunk.strip():
            e = parse_event(chunk.decode("utf-8", "replace"))
            if isinstance(e, dict) and "origin" not in e and _int_field(e.get("ts")) is not None:
                covers = e["ts"]
        if b'"rotate-' not in chunk:
            continue
        e = parse_event(chunk.decode("utf-8", "replace"))
        if isinstance(e, dict) and e.get("source") == "stemd":
            out.append(e)
    return covers, out


def held_seconds(spans, now, window=ROTATE_HOLD_WINDOW):
    """Seconds of [(start, end)] inside the rolling window ending at `now`. Pure."""
    lo = now - window
    return sum(max(0, min(end, now) - max(start, lo)) for start, end in spans)


def marker_verdict(marker, events, now, session=CONDUCTOR_NAME, covers=0):
    """(held, why) for one marker against stemd's rotate lines, in bus order. Pure.
    Held only if the file is fresh, a stemd `rotate-asked` under `session` carries its
    ask_at, the FIRST stemd `rotate-marker-set` for that ask_at carries its set_at, no
    stemd line has ended that marker, and (condition 2) the markers those lines show
    held less than ROTATE_HOLD_CAP of the last ROTATE_HOLD_WINDOW, with no
    `rotate-marker-overheld` inside it. `covers` is where the lines start (0: the
    whole bus); a tail that does not reach back over the window cannot prove the cap
    and is not held. Anything else is not held (fail open)."""
    if marker is None:
        return False, "no marker"
    ask, at = marker["ask_at"], marker["set_at"]
    if not 0 <= now - at < ROTATING_MAX:
        return False, "lapsed"
    if covers is None or (covers and covers > now - ROTATE_HOLD_WINDOW):
        return False, "the bus tail is shorter than the cap's window"
    asked, first_set, ended, overheld = False, {}, {}, False
    for e in events:
        if not isinstance(e, dict) or e.get("source") != "stemd":
            continue
        state = e.get("state")
        a, s = rotate_payload(e)
        if a is None:
            continue
        if state == ROTATE_ASKED and e.get("session") == session:
            asked = asked or a == ask
        elif state == ROTATE_MARKER_SET and e.get("session") == session:
            if s is not None:
                first_set.setdefault(a, s)
        elif state in ROTATE_MARKER_ENDS:
            ts = _int_field(e.get("ts"))
            ended.setdefault(a, ts if ts is not None else now)
            if state == ROTATE_MARKER_OVERHELD and ts is not None \
                    and now - ROTATE_HOLD_WINDOW <= ts <= now:
                overheld = True
    if not asked:
        return False, "unbound: no rotate-asked for its ask"
    if first_set.get(ask) != at:
        return False, "unbound: set_at is not the first rotate-marker-set for its ask"
    if ask in ended:
        return False, "ended"
    if overheld:
        return False, "overheld"
    spans = [(s, min(ended.get(a, now), s + ROTATING_MAX)) for a, s in first_set.items()]
    if held_seconds(spans, now) >= ROTATE_HOLD_CAP:
        return False, "overheld"
    return True, "held"


def marker_held(now=None, session=CONDUCTOR_NAME, tail=None):
    """(held, why) for `stem-events --wait`: the marker file, bound to the bus. The
    tail is read only when the file is fresh, so a Conductor that is not rotating
    pays one stat. `tail` is (covers_from, events), for a selftest."""
    now = time.time() if now is None else now
    d = read_rotating(session)
    if d is None or not 0 <= now - d["set_at"] < ROTATING_MAX:
        return False, "no marker"
    covers, events = rotate_tail() if tail is None else tail
    return marker_verdict(d, events, now, session, covers=covers)


# OPERATOR INPUT ON THE BUS: what still wakes a rotating Conductor. The bus has no
# authenticated sender, so this is the narrowest set of lines that only the operator's
# own answering paths write, by their own markers:
#   * `board-answer` from source `board` (a board decision clicked: board_answer_event);
#   * `request-responded` from source `stem-request` (an answer through the requests
#     route: _stem_request.RESPONDED / SOURCE, mirrored here and pinned by stemd's selftest);
#   * `ask-resolved` whose `ask.resolver` is `board:<login>` (an ask answered on a card).
# What the operator TYPES (the popup, Remote Control) never passes through the bus or
# stemd's nudge, so the marker cannot hold it back. A forged line here costs only what the
# marker exists to save (the rotate may be given up), so the rule may be wide on that side;
# it is narrow so that lane traffic, which is not the operator's, does not break a rotate.
OPERATOR_REQUEST_STATE = "request-responded"
OPERATOR_REQUEST_SOURCE = "stem-request"
OPERATOR_RESOLVER_PREFIX = "board:"


def operator_input(e):
    """A short rule name when this bus line is operator input, else ""."""
    if not isinstance(e, dict):
        return ""
    state, src = e.get("state"), e.get("source")
    if state == BOARD_ANSWER_STATE and src == BOARD_SOURCE:
        return "board-answer"
    if state == OPERATOR_REQUEST_STATE and src == OPERATOR_REQUEST_SOURCE:
        return "request-responded"
    if state == ASK_RESOLVED:
        a = e.get("ask")
        r = a.get("resolver") if isinstance(a, dict) else None
        if isinstance(r, str) and r.startswith(OPERATOR_RESOLVER_PREFIX) \
                and len(r) > len(OPERATOR_RESOLVER_PREFIX):
            return "ask-answered"
    return ""


# NEVER HELD (security review condition 3): security and operator-facing lines a rotating
# marker must never sit on. Matched on the state alone, from any source and any origin, so a
# forged or mirrored one wakes too: waking is the safe side. The review's names, mapped to
# the states the code and the fabric actually write:
#   key-revoke-failed, key-orphan     -> the same states (galaxy-brain's key ledger, gb-keys)
#   any auth-refused / unauthorized   -> auth-refused, legacy-auth-refused (a runner's 401s),
#                                        address-report-refused (a caller naming another
#                                        node's fingerprint), join-refused, and
#                                        send-request-refused (unsigned, bad-signature,
#                                        not-the-conductor, protected-session, ...)
#   a refused eye write or eye read   -> eye-act-refused, eye-auth-refused, answer-rate-exceeded
#   an accepted eye write             -> eye-act, unless EYE_ACT_HELD_VIA's block below says it may wait
#   rotate-marker-overheld            -> the same state
#   ask-raised for the operator       -> ask-opened (every ask is for the operator's hands)
#   board-feed-refused                -> the same state
NEVER_HOLD_STATES = ("key-revoke-failed", "key-orphan",
                     "auth-refused", "legacy-auth-refused", "address-report-refused",
                     "join-refused", "send-request-refused",
                     ROTATE_MARKER_OVERHELD, ASK_OPEN, "board-feed-refused",
                     "eye-act-refused", "eye-auth-refused", "answer-rate-exceeded")
# The one eye-act a marker may hold: a send through the port door to a session that is not protected, signed
# without a presence check, by an open window or by the device's silent key. It is ordinary traffic, whether or
# not a client is attached (security ruling, 2026-12-24). An answer or an unlock is never held, whatever signed it,
# and anything unreadable goes through.
EYE_ACT_HELD_VIA = ("window", "device")


def never_hold(e):
    """The state when this bus line may never be held by a rotating marker, else ""."""
    if not isinstance(e, dict):
        return ""
    state = e.get("state")
    if state == EYE_ACT:
        eye = e.get("eye")
        held = isinstance(eye, dict) and eye.get("door") == "port" and eye.get("verb") == "send" \
            and eye.get("protected") is False and eye.get("via") in EYE_ACT_HELD_VIA
        return "" if held else state
    return state if state in NEVER_HOLD_STATES else ""


def marker_wakes(e):
    """A short rule name when this line wakes a Conductor whose rotating marker holds:
    operator input (operator_input) or a never-hold line (never_hold). Else ""."""
    return operator_input(e) or never_hold(e)


def append_board(op):
    """Append one op to the board log. Same single O_APPEND write as the bus,
    and the same contract: a full disk is a reason to report failure, never to
    crash the thing that was trying to pin."""
    line = json.dumps(op, ensure_ascii=False) + "\n"
    return append_bytes(board_path(), line.encode("utf-8"))


def board_lines(path=None):
    """The raw log, or [] when there is none. A board that has never been
    written is 'nothing pinned', never an error — the readers run before the
    first pin exists."""
    try:
        with open(path or board_path(), encoding="utf-8", errors="replace") as f:
            return f.readlines()
    except OSError:
        return []


def fold_board(lines):
    """{pin_id: record} folded over board lines, in file order.

    A record is {id, kind, text, priority, options, choice, answered, pinned,
    changed, open, seq}. `seq` is the line number the pin arrived on, and it is
    not decoration: two pins minted in the same second carry the same `ts`, and
    ordering them by id would put an alphabetical accident in front of the operator.
    The file order IS the serialisation — the same argument the asks fold rests
    on — so it is what breaks the tie.

    Same discipline as `fold_asks`, including the three rules that matter:

      DISMISSED IS ABSORBING. A `pin` op replaying after a `dismiss` — a
      duplicated line, a log concatenated onto itself — must not put a
      dismissed item back on the board, or what the operator sees would depend on
      arrival order rather than on what happened.

      ANSWERED IS ABSORBING TOO, and for a sharper reason: an answer is the operator's
      RULING. A second `answer` op — a double-click, a replayed line, a log
      concatenated onto itself — must not change what they decided. The first one
      wins and the rest are echoes of it.

      AN UNKNOWN ID IS KEPT, not dropped. A dismiss for a pin this reader never
      saw the opening of means a truncated log, and silently ignoring it would
      resurrect something already dismissed the moment the log rotates.

    An out-of-range `choice` is IGNORED rather than stored: a decision whose
    ruling points at an option that is not there is worse than an undecided
    one, because it renders as an answer nobody can read.

    Garbage lines are skipped. A reader that dies on one bad byte takes the
    board with it, which is the failure mode the pane exists to prevent."""
    out = {}
    for seq, line in enumerate(lines):
        op = parse_event(line)
        if op is None or op.get("op") not in BOARD_OPS:
            continue
        pid = op.get("id")
        if not pid or not isinstance(pid, str):
            continue
        verb = op["op"]
        rec = out.get(pid)
        if rec is None:
            if verb == BOARD_ANSWERED:
                # AN ANSWER TO A QUESTION THIS READER NEVER SAW ASKED is
                # dropped, and it is the one op that is. Minting a record for
                # it would put a blank, optionless, permanently-open row on
                # the operator's board — the opposite of what an unknown `dismiss`
                # does, which is to record that something is DOWN.
                continue
            rec = out[pid] = {"id": pid, "kind": BOARD_ALERT, "text": "",
                              "priority": 0, "options": [], "choice": None,
                              "answered": None,
                              "pinned": op.get("ts"), "changed": op.get("ts"),
                              "open": True, "seq": seq}
        if verb in (BOARD_PIN, BOARD_DECIDE):
            if verb == BOARD_DECIDE:
                rec["kind"] = BOARD_DECISION
                opts = op.get("options")
                if isinstance(opts, list):
                    rec["options"] = board_options(opts)
            elif op.get("kind") in BOARD_KINDS:
                rec["kind"] = op["kind"]
            if op.get("text"):
                rec["text"] = op["text"]
            for k in ("owner", "reason", "max_age"):
                if op.get(k):
                    rec[k] = op[k]
            if "priority" in op:
                rec["priority"] = board_priority(op.get("priority"))
            if isinstance(op.get("priority_obj"), dict):
                rec["priority_obj"] = op["priority_obj"]     # the contract object, beside the integer
            if rec["open"]:
                rec["pinned"] = op.get("ts") or rec["pinned"]
                rec["changed"] = op.get("ts") or rec["changed"]
                rec["seq"] = seq
        elif verb == BOARD_ANSWERED:
            if rec["choice"] is not None or not rec["open"]:
                continue                       # the first ruling is the ruling
            try:
                choice = int(op.get("choice"))
            except (TypeError, ValueError):
                continue
            if not (0 <= choice < len(rec["options"])):
                continue
            rec["choice"] = choice
            rec["answered"] = op.get("ts") or rec["changed"]
            rec["changed"] = rec["answered"]
        else:
            rec["open"] = False
            rec["changed"] = op.get("ts") or rec["changed"]
    return out


def board_order(rec):
    """The sort key every reader uses: PRIORITY first, then newest.

    One function so the pane and the CLI cannot describe the same board in two
    orders — the identical argument the TUI's docstring makes for importing the
    folds instead of re-deriving them."""
    return (-(rec.get("priority") or 0), -(rec.get("pinned") or 0),
            -(rec.get("seq") or 0))


def open_board(lines=None, now=None):
    """What is actually standing: PRIORITY FIRST, then NEWEST FIRST.

    Newest-first is the opposite order to `open_asks`, and the difference is
    not an oversight. An ask is overdue: the oldest one is the one that has
    been ignored longest, so it leads. A pin is current: the Conductor pinned
    it because it is what the operator should be looking at now, and burying today's
    answer under a three-day-old todo would be the chat scroll again with extra
    steps. Priority sits above that because "newest" is a proxy for "most
    urgent" and the Conductor sometimes knows better.

    AN ANSWERED DECISION DROPS OFF BY ITSELF once it has been answered for
    longer than `BOARD_ANSWERED_TTL`. It stays until then so the operator sees their own
    click land, and it can always be dismissed sooner. This is a FOLD over
    timestamps in the log, not a timer: nothing has to be running for a decided
    question to stop taking up the surface, and the answer is the same in every
    reader because they all compute it from the same two numbers."""
    if lines is None:
        lines = board_lines()
    now = time.time() if now is None else now
    recs = []
    for r in fold_board(lines).values():
        if not r["open"]:
            continue
        if r.get("answered") and now - r["answered"] > BOARD_ANSWERED_TTL:
            continue
        # SAID BY THE FOLD, so every reader (the CLI, the pane, /api/board) shows the
        # same owner and the same stale verdict from the same two numbers.
        owner = board_owner(r)
        if owner is not None:
            r["owner"] = owner
            r["stale"] = board_stale(r, now)
        recs.append(r)
    recs.sort(key=board_order)
    return recs


def split_board(recs):
    """(decisions, pins) — the pane's two sections, split HERE so it and the
    CLI cannot disagree about what counts as a decision."""
    decisions = [r for r in recs if r.get("kind") == BOARD_DECISION]
    pins = [r for r in recs if r.get("kind") != BOARD_DECISION]
    return decisions, pins


def answered_board(lines=None, now=None, window=None):
    """Recently answered decisions, MOST RECENTLY ANSWERED FIRST.

    Dismissed ones are included: the question the Conductor most wants to read
    back is the one the operator answered and then cleared off their board, and dropping
    it here would mean the ruling exists only in a bus line that has scrolled.
    """
    if lines is None:
        lines = board_lines()
    now = time.time() if now is None else now
    window = BOARD_ANSWER_WINDOW if window is None else window
    recs = [r for r in fold_board(lines).values()
            if r.get("choice") is not None
            and now - (r.get("answered") or 0) <= window]
    recs.sort(key=lambda r: (-(r.get("answered") or 0), -(r.get("seq") or 0)))
    return recs


def board_chosen(rec):
    """The label the operator clicked, or "" if this one is still open."""
    idx, opts = rec.get("choice"), rec.get("options") or []
    if idx is None or not (0 <= idx < len(opts)):
        return ""
    return opts[idx]


def decided_history(board=None, bus=None, asks=None):
    """What has been DECIDED, most recent first: every answered board decision
    (dismissed ones included, for the reason `answered_board` gives) and every
    resolved ask, as one list. The overview's "Decided" page reads this; the
    "Needs you" page reads open_board/open_asks, so the two cannot disagree
    about which side of the line an item is on.

    Both halves are the existing folds, not a re-derivation. A resolved ask
    says only that it was CLOSED — `stem-ask --resolve` records no answer —
    so it carries no `label`, and a reader must not invent one. `asks` is an
    already-folded fold_asks() result, used instead of reading the bus."""
    if board is None:
        board = board_lines()
    if asks is None and bus is None:
        bus = ask_lines()
    out = []
    for r in answered_board(board, window=float("inf")):
        out.append({"type": "board-answer", "id": r["id"], "text": r.get("text") or "",
                    "options": list(r.get("options") or []), "choice": r["choice"],
                    "label": board_chosen(r), "asked_at": r.get("pinned"),
                    "decided_at": r.get("answered"), "dismissed": not r.get("open")})
    for r in (fold_asks(bus) if asks is None else asks).values():
        if r["state"] == ASK_RESOLVED:
            item = {"type": "ask-resolved", "id": r["id"], "text": r.get("text") or "",
                    "project": r.get("project") or "", "asked_at": r.get("opened"),
                    "decided_at": r.get("changed")}
            if r.get("why") == DISMISS_WHY:
                # dismissed, not answered: verdict no, never a label or a yes
                item["why"], item["verdict"] = DISMISS_WHY, DISMISS_VERDICT
                item["dismissal"] = r.get("dismissal") or DISMISSAL_UNVERIFIED
            out.append(item)
    out.sort(key=lambda d: (-(d.get("decided_at") or 0), d["id"]))
    return out


# ----- finding the Conductor's composer --------------------------------------
#
# WRITING TO THE CONDUCTOR IS UNGUARDED KEYSTROKE IPC. There is no channel: it
# is `send-keys` into its composer, indistinguishable from the operator typing. The
# old event-time doorbell cut them off mid-sentence in the popup and once
# answered a dialog by supplying the Enter, which is why it is gone (D-1) and
# why exactly one writer is left — stemd's drain loop, which enqueues the
# contentless nudge and passes it through gate() and the echo grace.
#
# Deferring is free. The event is already on the bus, and the cursor means the
# Conductor drains everything un-acked the next time it wakes for any reason.


def conductor_pane():
    """The pane_id of the Conductor's chat, or None.

    THE LABEL IS LOOKED UP FLEET-WIDE FIRST, and that ordering is the whole
    point: resolution has to follow the PANE, not the session it started in. On
    2026-08-19 perch began borrowing the Director's pane out of `=conductor`
    with `join-pane`, leaving a zsh placeholder behind in the emptied session.
    A tmux pane option travels with the pane through that move; the session
    name does not. So every `-t =conductor` search below honestly answered
    None, and a doorbell that answers None rings nothing — the quiet failure,
    with nothing on screen to say the Conductor had simply moved house.

    Everything after the fleet-wide pass is the older cc-flag.sh order, kept
    for a conductor session that has not been borrowed from. The label is not
    optional there either: a session attached inside the Conductor's own window
    makes `pane_current_command` match the wrong pane, which once typed a
    `stem-event:` line into whatever project the nested attach happened to
    be showing (reproduced 2026-08-11)."""
    rc, out = tmux(["list-panes", "-a", "-F", "#{pane_id} #{@cc_role}"])
    for line in out.splitlines():
        bits = line.split()
        if len(bits) >= 2 and bits[1] == "conductor":
            return bits[0]
    # Past here the label is nowhere on the server, so the rest is the
    # session-scoped search — and it starts by giving up entirely when there is
    # no `=conductor` at all.
    rc, out = tmux(["has-session", "-t", "=conductor"])
    if rc != 0:
        return None
    rc, out = tmux(["list-panes", "-s", "-t", "=conductor", "-F",
                    "#{pane_id} #{@cc_role}"])
    for line in out.splitlines():
        bits = line.split()
        if len(bits) >= 2 and bits[1] == "conductor":
            return bits[0]
    # Fallbacks for a session predating the home layout (no labels at all).
    rc, out = tmux(["list-windows", "-t", "=conductor", "-F",
                    "#{window_id} #{window_name}"])
    rows = [l.split() for l in out.splitlines() if l.split()]
    win = next((r[0] for r in rows if len(r) > 1 and r[1] == AGENT_WINDOW), None)
    if win is None:
        win = rows[0][0] if rows else None
    if win is None:
        return None
    rc, out = tmux(["list-panes", "-t", win, "-F",
                    "#{pane_id} #{pane_current_command}"])
    rows = [l.split() for l in out.splitlines() if l.split()]
    for r in rows:
        if len(r) > 1 and (r[1][:1].isdigit() or r[1] in ("claude", "node")):
            return r[0]
    # NO BLIND FALLBACK. This used to `return rows[0][0]` — some pane, any pane,
    # whichever tmux happened to list first — and that is precisely the
    # 2026-08-11 bug the docstring above warns about, recurring on 2026-08-18
    # under the sett layout.
    #
    # What happened: the conductor session had been reduced to a SINGLE pane
    # running the cockpit TUI (`@cc_role=main`, `pane_current_command=Python`).
    # No pane carried the `conductor` label, and a Python TUI matches neither
    # the digit test nor claude/node — so every check failed and the guess
    # handed back the TUI. stemd then typed `stem-event: drain` into it
    # once a minute. The TUI relays keystrokes to whichever session it is
    # mirroring, so the doorbell landed in a PROJECT session, which has no
    # cursor to advance and therefore cannot clear the condition that caused
    # the nudge. It rang ~350 times, and each reply appended to the same bus it
    # was measuring, so the backlog it complained about was mostly its own echo.
    #
    # None is the honest answer to "which pane is the Director's composer" when
    # none of them is, and `nudge_once` already treats None as "nobody to tell"
    # and stays silent. A doorbell that waits for a Director to exist is
    # strictly better than one that rings a stranger's house forever.
    return None


# Claude Code paints its autosuggestion and placeholder in SGR 2 (faint), and
# Codex 0.149.0 was measured doing the same for its placeholder on 2026-08-25.
# Stripped of colour, that ghost is byte-identical to something the operator typed, so
# a guard reading `capture-pane -p` sees a busy composer and skips.
# Observed 2026-08-15 on a conductor whose composer was EMPTY: the shipped
# doorbell said `skip` because a suggestion happened to be on screen. That is
# the guard's other failure mode — not typing over them, but never ringing at
# all — and it is the quieter and therefore worse one.
# SGR is a STATE MACHINE, not a pair of delimiters, and reading it as a pair is
# how this went wrong. The first version matched `\x1b[2m` literally and closed
# on `\x1b[0m` or `\x1b[22m`, which is one spelling out of several legal ones:
# a terminal is free to open faint as `\x1b[0;2m` or fold it into a colour as
# `\x1b[2;38;5;244m`, and to reset with a parameterless `\x1b[m`. Every one of
# those defeated the literal match, the ghost survived stripping, and an EMPTY
# composer read as "the operator is typing" — the 2026-08-15 silence, which is the
# failure this whole path exists to prevent. So track the faint bit the way the
# terminal does: left to right, parameter by parameter. The reader, strip_ghost(), is in
# _stem_classify.py, because classify() asks the same question and that file stands alone.
_RULE = re.compile(r"^\s*[─━]{8,}")


def composer_start(plain, harness="claude"):
    """The index of the composer's prompt line in `plain` (rows with their colour off), or None.

    Claude Code draws its composer between two rules, the prompt at column 0. The LAST prompt-like row is
    not always it: with a slash command typed, the menu BELOW the lower rule has a row that starts with the
    same prompt and the same command, indented (`  \u276f /clear   Start a new session...`, captured on 2.1.357,
    2026-12-24). So the last row with a rule right above it and a rule somewhere below it wins; a screen with
    no such row (Codex, an older box, a capture cut above the upper rule) keeps the last prompt-like row."""
    composer_any = _CODEX_COMPOSER_ANY if harness == "codex" else _COMPOSER_ANY
    last, rule_below = None, False
    for i in range(len(plain) - 1, -1, -1):
        if composer_any.match(plain[i]):
            if last is None:
                last = i
            if harness != "codex" and rule_below and plain[i][:1] in ("\u276f", ">") \
                    and i and _RULE.match(plain[i - 1]):
                return i
        elif _RULE.match(plain[i]):
            rule_below = True
    return last


def composer_state(rows, harness="claude", klass="unknown"):
    """('clear' | 'typed' | 'absent', why) — is there a human's line in there?

    ONE COPY, ON PURPOSE. This used to live only inside gate(), which meant the
    queued path was guarded and `stem-send --no-daemon` — the override, the one
    that types directly — had no composer check at ALL. It refused a dialog and
    a shell and then typed over anything else, so the exact accident the queue
    guard was built to prevent ("it was built because a doorbell fused onto their
    sentence") was unguarded on the path most likely to be reached in a hurry.

    The fix is not a second copy of the test. `bin/stemd` already records what
    that costs — "the ghost-suggestion bug lived in one copy and was nearly
    shipped into another" — so the test moved here and both callers ask it.

    `klass` is only used to make "absent" say something useful; pass the footer
    classification when you have it."""
    composer_bare = _CODEX_COMPOSER_BARE if harness == "codex" else _COMPOSER_BARE
    start = composer_start([strip_sgr(r) for r in (rows or [])], harness)
    composer = None if start is None else rows[start]
    if composer is None:
        # NAME THE GRAMMAR, because the bare sentence sends the reader to the
        # wrong layer. "no composer visible" reads as a RENDERING problem —
        # the pane is mid-repaint, the capture was short, the window is
        # zero-height — and on 2026-08-24 it was a LABELLING one every time:
        # the pane paints `❯` perfectly well and we were looking for `›`,
        # because a stale `@stem_harness` said codex. A minute was spent
        # chasing the render before anyone suspected the stamp.
        return "absent", "no %s composer on a pane classified %s" % (
            harness, klass)
    typed = strip_ghost(composer)
    if not composer_bare.match(typed):
        if harness != "codex" and chip_only(composer_text(rows, harness)):
            # Still `typed` (nothing may be typed onto it), but say what it is:
            # an unsubmitted paste, quite possibly stemd's own long send.
            return "typed", "an unsubmitted paste chip is in the composer: %r" % (
                strip_sgr(typed).strip()[:60])
        return "typed", "the operator is typing: %r" % typed.strip()[:60]
    return "clear", "composer is clear"


# ----- did it SUBMIT? ----------------------------------------------------------
#
# `sent` used to mean "tmux accepted the keystrokes", and on 2026-10-23 that
# was not the same thing three times in one day: the text sat UNSUBMITTED in
# the target's composer while the bus said `sent` (operator-b-commercial-steward
# twice, web-lab once). Measured on operator-b's pane: the whole 731-char
# message in the composer, scrolled one line down, which is what an Enter
# taken as a NEWLINE leaves behind. A fast burst of typed characters reads to
# the TUI as a paste, and an Enter that lands inside the paste window is
# inserted rather than acted on.
#
# So delivery now looks: it waits for the text to RENDER before pressing Enter,
# and afterwards reads the composer back. These are the readers.



def composer_text(rows, harness="claude"):
    """The text in the composer box, ghosts and colour removed and every
    run of whitespace collapsed, or None when no composer is visible.

    The box starts at the LAST prompt line (`❯`, or `›` for Codex) and runs to
    the next horizontal rule (Claude) or the first blank line (Codex)."""
    plain = [strip_sgr(strip_ghost(r)) for r in (rows or [])]
    start = composer_start(plain, harness)
    if start is None:
        return None
    body = []
    for j, line in enumerate(plain[start:]):
        if j and (_RULE.match(line) or (harness == "codex" and not line.strip())):
            break
        body.append(line)
    text = " ".join(body)
    text = re.sub(r"^\s*[│┃]?\s*[❯>›]", "", text, count=1)
    text = text.replace("│", " ").replace("┃", " ")
    return re.sub(r"\s+", " ", text).strip()


def without_composer(rows, harness="claude"):
    """`rows` with the composer box's body taken out, its prompt line left
    bare. For classifying a pane whose composer holds a long message.

    classify() reads the last CAPTURE_FOOTER rows, and a message Claude Code
    has QUEUED behind a running turn sits in the composer, five or more rows
    of it for a long send. That pushes the spinner out of the window, the pane
    reads `unknown`, and a running turn looks like a composer nobody
    submitted: the bulk of 2026-11-04's send-unsubmitted false alarms (S1).
    Rows without a composer come back unchanged."""
    plain = [strip_sgr(strip_ghost(r)) for r in (rows or [])]
    start = composer_start(plain, harness)
    if start is None:
        return list(rows or [])
    end = len(plain)
    for j in range(start + 1, len(plain)):
        if _RULE.match(plain[j]) or (harness == "codex" and not plain[j].strip()):
            end = j
            break
    bare = "\u203a " if harness == "codex" else "\u276f "
    return list(rows[:start]) + [bare] + list(rows[end:])


def _squash(text):
    return re.sub(r"\s+", "", text or "")


SUBMIT_TAIL = 32                # trailing non-space chars that identify our text
SUBMIT_TAIL_LONG = 64           # ...for a long text, where a shared sign-off is likelier
SUBMIT_LONG_AT = 256


# A PASTE CHIP IS OUR TEXT, COLLAPSED (harbor, 2026-11-10). Claude Code
# folds a long or multi-line burst into one token in the composer,
# `[Pasted text #27 +16 lines]`, so the text itself never renders there. Every
# reader below compared the composer with the text's tail and found nothing:
# _type_and_enter timed out waiting and pressed Enter before the chip had
# formed, the Enter was lost, the verifier read the still-empty composer as
# "accepted (composer cleared)", the chip then appeared, and the gate read it
# as the operator typing and held every later send behind it until a human pressed
# Enter. So a composer holding ONLY chips counts as holding a paste-sized
# text. The chip's line count is not compared with the text's: what Claude
# Code counts there (raw or wrapped lines) is not measured.
_PASTE_CHIP = re.compile(r"\[Pasted text #\d+(?: \+\d+ lines?)?\]")


def paste_sized(text):
    """True when Claude Code may fold `text` into a paste chip: more than one
    line, or long (SUBMIT_LONG_AT). Short one-line text is never a chip, so a
    chip in its composer is somebody else's paste."""
    t = (text or "").strip()
    return "\n" in t or len(t) >= SUBMIT_LONG_AT


def chip_only(composer):
    """True when composer text (as composer_text returns it) is one or more
    paste chips and nothing else."""
    c = composer or ""
    return bool(_PASTE_CHIP.search(c)) and not _PASTE_CHIP.sub("", c).strip()


def composer_holds(rows, text, harness="claude"):
    """True when the composer ENDS with `text` — our message is still sitting
    there, unsubmitted. Whitespace-blind, because the TUI wraps and indents.

    Only the tail is compared: a long message scrolls its head out of a small
    composer box (operator-b's did), but the cursor, and so the tail, stays in view.
    A composer holding only paste chips holds a paste-sized text (_PASTE_CHIP)."""
    got = composer_text(rows, harness)
    if harness != "codex" and chip_only(got) and paste_sized(text):
        return True
    squashed = _squash(text)
    # A longer tail for a long message (review nit N1): two dispatches ending
    # in the same 32-character sign-off must not be taken for each other.
    want = squashed[-(SUBMIT_TAIL_LONG if len(squashed) >= SUBMIT_LONG_AT else SUBMIT_TAIL):]
    return bool(got) and bool(want) and _squash(got).endswith(want)


# ----- typed, and before Enter: what every sender looks at ------------------------
#
# Shared by stemd's queue and stem-send's direct path, so "may Enter follow what was
# just typed" is decided by one piece of code.

# SUBMISSION IS VERIFIED (2026-10-23). See composer_holds for the incident.
RENDER_WAIT = 2.0       # most seconds to wait for typed text to show before Enter
# ...for a paste-sized text (paste_sized), which Claude Code folds into a
# paste chip only once the whole burst has arrived (measured 2026-11-10: not
# visible 2 s after typing, nor 1.5 s after the Enter).
RENDER_WAIT_PASTE = 8.0
RENDER_POLL = 0.15
ENTER_SETTLE = 0.3      # after the text shows, before Enter: past the paste window
VERIFY_ROWS = 40        # a long message wraps into a tall composer

HELD_UNREADABLE = "the pane could not be read after typing"
HELD_DIALOG = "a dialog appeared while it was typed"
HELD_NOT_SHOWN = "the typed text did not show in the composer"
HELD_NO_COMPOSER = "no composer was on the screen after typing"


def composer_is_only_sent(composer, sent):
    """True when EVERYTHING visible in the composer belongs to the sent text:
    the composer is a tail of it (a long send scrolls its head out). Stricter
    than composer_holds, which is true for a draft followed by our text,
    and that draft is exactly what must be masked (fabric review on 5323337)."""
    if chip_only(composer) and paste_sized(sent):
        return True                    # our paste, folded into a chip
    got = _squash(composer or "")
    return bool(got) and _squash(sent or "").endswith(got)


def composer_fit(rows, text, harness="claude"):
    """How the composer compares with `text`, just typed into it:

      exact    everything in it is ours: composer_is_only_sent (a long send
               may scroll its head out; a paste-sized one may be a chip)
      partial  a strict prefix of it: still rendering
      empty    nothing in it, or no composer could be read
      extra    anything else: more than ours, or not ours. Somebody typed.

    Whitespace-blind, as composer_holds is, because the TUI wraps and indents.
    Codex has no chip, so a chip-shaped Codex composer is not exact."""
    got = composer_text(rows, harness)
    if got is None or not _squash(got):
        return "empty"
    if harness == "codex" and chip_only(got):
        return "extra"
    if composer_is_only_sent(got, text):
        return "exact"
    if _squash(text).startswith(_squash(got)):
        return "partial"
    return "extra"


def enter_hold(rows, text, harness="claude"):
    """Why Enter must NOT follow `text`, just typed into the pane that reads as
    `rows`: HELD_UNREADABLE, HELD_DIALOG, or "" when neither applies.

    Nothing to read (tmux too slow, or gone) holds: an Enter nobody can see
    could submit someone's half line or take a dialog's first option. Then a
    dialog, BEFORE the composer is compared: its "❯ 1. Yes" row reads as a
    composer to composer_text, and that is a dialog to answer, not a
    collision. Whole rows count only when the composer is not exactly ours:
    our own words ("(y/n)") must not read as a dialog."""
    if not rows or not any((r or "").strip() for r in rows):
        return HELD_UNREADABLE
    if classify(without_composer(rows, harness), harness).state == "dialog" \
            or (composer_fit(rows, text, harness) != "exact"
                and classify(rows, harness).state == "dialog"):
        return HELD_DIALOG
    return ""


def withheld_ask_text(session, mid, why, who="stemd"):
    """The ask for a line typed by `who` whose Enter was withheld. A FIXED
    template: `why` is one of the HELD_* phrases or the like, never the message
    and never anything read off the pane."""
    return ("A message %s typed into %s (id %s) was NOT submitted: %s. "
            "The line is still in that composer. Open the pane, deal with whatever "
            "is on screen yourself, then send or clear that line."
            % (who, session, mid or "?", why))


def safe_to_resubmit(rows, harness="claude"):
    """(ok, why): may a SECOND Enter be pressed on this pane? The review's condition
    C1 on e1c58e2, and a standing rule: never press a key that could answer
    another agent's dialog.

    _COMPOSER_ANY matches a dialog's "❯ 1. Yes" row as readily as a composer,
    and after the first Enter the pane may BE a dialog. So the answer is an
    allowlist, not "not obviously a dialog":
      * the footer is prompt-idle, or unknown (a composer holding text has no
        class of its own: it is not bare, so it is not prompt-idle);
      * composer_state reads "typed": there is a line in the composer;
      * no dialog marker anywhere in the rows: a choice row, an option row,
        a "do you want" question, a y/n.
    Anything else is a no."""
    footer = classify(rows, harness)
    if footer.state not in ("prompt-idle", "unknown"):
        return False, "pane reads %s" % footer.state
    if composer_state(rows, harness, footer.state)[0] != "typed":
        return False, "no typed composer"
    plain = [strip_sgr(r) for r in rows or []]
    for line in plain:
        if _CHOICE.search(line) or _OPTION.search(line) or _YN.search(line) or _ASK.search(line):
            return False, "a dialog marker is on screen"
    return True, "a composer holding our text, no dialog"


# THE MOST BYTES ONE LITERAL WRITE MAY CARRY (katra 2026-08-28, the 1024-byte
# task). Measured 2026-11-28 on tmux 3.4 over a private -L socket into a RAW-mode
# reader (what a Claude Code or Codex composer is): one `send-keys -l` of 1100,
# 4096, 9000 and 16300 bytes arrived byte-exact; 16350 bytes failed rc 1
# ("failed to send command"), 16400 "command too long", NOTHING typed. The
# 1024-byte loss in the task was a CANONICAL-mode `cat` (MAX_CANON), which no
# composer runs (a9f3be2 on the 2026-09-02 branch has the full re-measure). So
# there is no 1024-byte buffer to chunk below; what was left was this ceiling,
# which tmux enforces on the whole command (target included). Over it, the text
# is REFUSED, loudly, with the byte count, and nothing is typed: never a partial.
TYPE_BYTES_MAX = 16000


def type_size(text):
    """The bytes `text` puts on tmux's command line (UTF-8, never raises)."""
    return len((text or "").encode("utf-8", "surrogatepass"))


def type_text(target, text):
    """Literal text, no Enter. (ok, why). The first half of send_keys, for a
    caller that wants to look at the pane before it submits. Over
    TYPE_BYTES_MAX bytes nothing is typed and the refusal names the count."""
    size = type_size(text)
    if size > TYPE_BYTES_MAX:
        return False, ("refused: the text is %d bytes and one literal write carries at "
                       "most %d — nothing was typed" % (size, TYPE_BYTES_MAX))
    rc, _ = tmux(["send-keys", "-t", target, "-l", "--", text])
    if rc != 0:
        return False, "send-keys failed (rc %d) — nothing was typed" % rc
    return True, "typed into %s" % target


def press_enter(target):
    """One Enter. (ok, why). Stamps the send like every other write."""
    rc, _ = tmux(["send-keys", "-t", target, "Enter"])
    if rc != 0:
        return False, "Enter failed (rc %d)" % rc
    stamp_send(target)
    return True, "Enter pressed on %s" % target


def gate(rows, allow_dead=False, harness="claude"):
    """('send' | 'hold' | 'refuse', why) for typing into a footer.

    THE one decision about whether a pane may be typed into. Three answers, not
    two, because "not now" and "not ever" are different: a running turn is a
    reason to WAIT, a dialog is a reason to STOP.

      refuse  dialog (the Enter would ANSWER it), or no Claude in the pane at
              all (the text would be RUN by a shell). Never retried.
      hold    a turn is running, the pane is unreadable, or the composer holds
              text the operator actually typed. Retried; the message stays queued.
      send    a live composer with nothing on it.

    `rows` should come from capture(..., esc=True); plain rows still work and
    simply lose the ability to tell a dim autosuggestion from a sentence.

    allow_dead: a pane that DIED has a live composer, and typing into it is the
    restart. The doorbell does not want that (nobody is reading a dead pane);
    a dispatch does."""
    if not rows or not any(l.strip() for l in rows):
        return "hold", "cannot see the pane"
    # Dialog detection reads every character, ghost included: a dim option row
    # is still an option row, and guessing wrong here is the expensive way.
    f = classify([strip_sgr(l) for l in rows], harness)
    if f.state == "dialog":
        return "refuse", "a dialog is on screen: %s" % f.why
    if f.state == "never-started":
        return "refuse", "never-started: no Claude in that pane, the text would be RUN"
    if f.state == "dead" and not allow_dead:
        # A doorbell left sitting in a dead composer ambushes whoever restarts
        # the session, and nobody is reading it meanwhile.
        return "refuse", "the pane is dead: %s" % f.why
    if f.state in ("working", "stalled"):
        return "hold", "a turn is running (%s)" % f.state
    state, why = composer_state(rows, harness, f.state)
    if state != "clear":
        return "hold", why
    return "send", why


# ----- when a usage limit resets ---------------------------------------------
#
# A LANE THAT HIT ITS 5-HOUR LIMIT OVERNIGHT HELD ITS MAIL PAST THE RESET, AND
# THE HELD SENDS EXPIRED. The classifier reads the limit banner as `dead`, and
# after the reset NOTHING ON SCREEN CHANGES: the banner and a bare composer stay
# exactly as they were, so the pane reads dead until somebody types. The banner
# itself says when it ends, and this reads it:
#   You've hit your 5-hour limit · resets 5:50am (America/Chicago)
#   You've hit your weekly limit · resets Nov 13, 6am (America/Chicago)
# A wall-clock time, in the named IANA zone or else the local one, with an
# optional month and day. Read through zoneinfo (the system's tzdata), never a
# fixed offset, so a reset across a DST change lands on the right hour. Pure:
# the clock is an argument. Lives here and not in _stem_classify, whose sha256
# is a fleet pin.
_LIMIT_RESET = re.compile(
    r"You[’']ve hit your [\w\- ]*limit\b.*?\bresets\s+"
    r"(?:(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+"
    r"(?P<day>\d{1,2}),?\s+)?(?:at\s+)?"
    r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>[ap])\.?m\.?"
    r"(?:\s*\((?P<tz>[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+)*)\))?",
    re.I)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun",
           "jul", "aug", "sep", "oct", "nov", "dec")


def limit_reset(why, first_seen, tz_default=None):
    """Epoch seconds when the usage limit named in `why` resets, or None.

    None when `why` is not a limit banner, or names a time, date or zone that
    does not parse: the caller then keeps today's behaviour. `first_seen` is
    when the banner was first seen (epoch). With a month and day, that date in
    the next year it falls on or after first_seen's date; without, the first
    occurrence of the wall time strictly after first_seen. `tz_default` (an
    IANA name, a tzinfo, or None for the local zone) applies when the banner
    names no zone."""
    import datetime as _dt
    m = _LIMIT_RESET.search(why or "")
    if not m:
        return None
    hour, minute = int(m.group("h")), int(m.group("m") or 0)
    if not 1 <= hour <= 12 or minute > 59:
        return None
    hour = hour % 12 + (12 if m.group("ap").lower() == "p" else 0)
    zone = m.group("tz") or tz_default
    if isinstance(zone, str):
        try:
            try:
                from zoneinfo import ZoneInfo
            except ImportError:       # Python 3.8: backports.zoneinfo (docs/INSTALL.md)
                from backports.zoneinfo import ZoneInfo
            zone = ZoneInfo(zone)
        except Exception:             # unknown name, or no tzdata on this host
            return None

    def wall(day):
        # fold=0: a time the fall-back repeats is its first instance; a time
        # the spring-forward skips lands an hour on, which is still "after".
        if zone is None:
            return time.mktime((day.year, day.month, day.day, hour, minute, 0, 0, 0, -1))
        return _dt.datetime(day.year, day.month, day.day, hour, minute,
                            tzinfo=zone).timestamp()

    seen = (_dt.datetime.fromtimestamp(first_seen, zone) if zone is not None
            else _dt.datetime.fromtimestamp(first_seen)).date()
    try:
        if m.group("mon"):
            mon, day = _MONTHS.index(m.group("mon").lower()[:3]) + 1, int(m.group("day"))
            when = _dt.date(seen.year, mon, day)
            if when < seen:
                when = _dt.date(seen.year + 1, mon, day)
            return int(wall(when))
        for n in range(3):
            at = wall(seen + _dt.timedelta(days=n))
            if at > first_seen:
                return int(at)
    except (ValueError, OverflowError):
        return None
    return None


# ----- the human key channel -------------------------------------------------
#
# SEPARATE FROM THE WRITE QUEUE ON PURPOSE, and separate in the code rather than
# by convention. The queue's guard is untouched by everything below.
#
# The guard exists to stop AUTOMATION typing over the operator — it was built because a
# doorbell fused onto their sentence. A human deliberately pressing a key in the
# GUI is not automation typing over them: it is them typing. Two different acts
# that happen to reach the same pane.
#
# So this is NOT gate() with a flag. A flag would be exactly the "type anyway"
# door the design forbids, and one day something automated would set it. It is a
# different question with the OPPOSITE polarity:
#
#     gate()      "is this composer clear enough to type a SENTENCE into?"
#                  -> refuses when a dialog is up
#     key_gate()  "is there a dialog on screen for this KEYPRESS to answer?"
#                  -> refuses when one is NOT
#
# The two can never be confused, because a pane that satisfies one fails the
# other. And the channel is structurally incapable of the thing the queue exists
# to control: it takes a key TOKEN from the whitelist below and has no parameter
# that can carry text. There is no string a caller can pass that becomes typed
# characters, so this cannot be used to dispatch work — only to answer.

# GUI token -> tmux key name. A closed set: the keys a Claude Code dialog
# actually offers. No literal-text path, no passthrough, no "other".
HUMAN_KEYS = {
    "1": "1", "2": "2", "3": "3", "4": "4", "5": "5",
    "6": "6", "7": "7", "8": "8", "9": "9",
    "up": "Up", "down": "Down",
    "enter": "Enter",
    "esc": "Escape",
}

# `›` is Codex's selector (2026-11-05): without it the SELECTED row of a
# Codex dialog ("› 1. Yes, continue") was not parsed, only the rows below it.
_OPT_ROW = re.compile(r"^[\s│┃|╎]*(?P<sel>[❯>›])?\s*(?P<n>[1-9])[.)]\s+(?P<label>\S.*?)\s*[│┃|]?\s*$")


def dialog_options(rows):
    """The numbered choices visible in a dialog, as [{key, label, selected}].

    Cosmetic only — it labels the buttons. The key sent is the digit itself, so
    a mis-parsed label cannot send the wrong key, and the GUI shows the live
    pane beside the buttons so the real dialog is always the source of truth.
    Empty list is a fine answer; the caller falls back to bare digits."""
    out, seen = [], set()
    for line in (rows or [])[-CAPTURE_FOOTER:]:
        m = _OPT_ROW.match(strip_sgr(line))
        if not m:
            continue
        n = m.group("n")
        if n in seen:
            continue
        label = m.group("label").strip()
        if not label or len(label) > 80:
            continue
        seen.add(n)
        out.append({"key": n, "label": label, "selected": bool(m.group("sel"))})
    return sorted(out, key=lambda o: o["key"])


def key_gate(rows, key, harness="claude"):
    """('press' | 'refuse', why) — may a HUMAN keypress reach this pane?

    See the block comment above: this is the inverse of gate(), not a variant of
    it. Two states accept a keypress and nothing else does.

      dialog            every whitelisted key. This is the moment a human is
                        definitionally required, and answering is the whole
                        point of the channel.
      working/stalled   Escape ONLY — the interrupt. No digit, no Enter: there
                        is no dialog for them to mean anything against, and
                        Enter into a running turn is a blank submission.
      anything else     refuse. On a bare composer a digit is text and Enter
                        submits whatever is sitting there; that is the write
                        queue's job and it must go through gate() to get it.

    No echo-grace recapture here, and that is deliberate rather than an
    omission. Echo grace exists because an AGENT write can land on a sentence
    the operator is mid-way through typing. The operator cannot collide with themselves, a dialog
    repaints its own spinner constantly, and re-reading until the pane holds
    still would make dialogs unanswerable. The capture that produced `rows` is
    taken immediately before the press and a dialog that has already been
    answered fails this gate, which is the check that actually matters."""
    if key not in HUMAN_KEYS:
        return "refuse", "%r is not one of the keys this channel can send" % (key,)
    if not rows or not any(l.strip() for l in rows):
        return "refuse", "cannot see the pane"
    f = classify([strip_sgr(l) for l in rows], harness)
    # `press` ON A DIALOG IS DELIBERATE AND IS NOT A STOP AUTHORISATION. A human
    # looking at a permission prompt may legitimately press esc to cancel it —
    # that is what this channel is for. Automation may not: esc into a dialog
    # ANSWERS the dialog. So `stem-stop` refuses `dialog` ITSELF, before asking
    # here, and "never bypass key_gate" is necessary but not sufficient for it.
    if f.state == "dialog":
        return "press", "answering the dialog: %s" % f.why
    # `stalled` CANNOT REACH HERE — classify() never returns it (survey() writes
    # it onto a row dict after the freeze probe). The stalled case is safe
    # regardless, because a stalled pane's footer still says working and so
    # classifies `working`. Left standing, and the reasoning is in
    # docs/PROBES.md under "A constant that can only fire at exact equality".
    if f.state in ("working", "stalled") and key == "esc":
        return "press", "interrupting a %s turn" % f.state
    if f.state in ("working", "stalled"):
        return "refuse", ("a turn is running and there is no dialog — only esc "
                          "means anything here")
    return "refuse", ("no dialog on screen (pane reads %s) — a keypress would be "
                      "text, and text goes through the write queue" % f.state)


# ----- the focused terminal --------------------------------------------------
#
# THE INPUT MODEL, CORRECTED. press_key() below was built for one job: answer a
# dialog. That made the GUI a viewer with a message box, and answering a prompt
# meant clicking a rendered multiple-choice widget instead of pressing 1. The
# widget was never a feature — it was a workaround for not having keystrokes.
#
# type_keys() is the general form: a human at a keyboard, every key going to the
# pane as they press it. It replaces the composer, not the write queue.
#
# WHAT THIS COSTS, SAID PLAINLY. press_key() could not carry text — a closed
# whitelist of thirteen tokens — and that was load-bearing in the argument that
# the human channel could not be used to dispatch work. THIS CAN CARRY TEXT, so
# that particular argument is gone. What stands in its place is the fact that
# was always true: the sessions run as the operator with bypass-permissions and have
# `tmux send-keys` already. A general human key path grants local automation
# nothing it did not have. The guard's real job — stopping automation from
# landing a message on the operator's half-typed sentence — lives in the write queue
# and is untouched by any of this.

# Named keys we will pass through to tmux. Anything not here must arrive as
# literal text instead, so a caller can never invent a tmux key expression.
_TMUX_KEYS = {
    "Enter", "Escape", "Tab", "BTab", "Space", "BSpace", "DC", "IC",
    "Up", "Down", "Left", "Right", "Home", "End", "PPage", "NPage",
    "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
}
# C-a … C-z, C-c, M-x and friends: one modifier, one plain character.
_MOD_KEY = re.compile(r"^(?:C|M|S|C-M|M-C)-[A-Za-z0-9\[\]\\/,.;'`~!@#$%^&*()_+=-]$")

MAX_KEY_ITEMS = 256          # one request is a burst of typing, not a script
MAX_LITERAL = 8192           # a pasted path or a pasted paragraph, not a file


def key_arg(item):
    """One {k: name} or {t: text} -> ('key'|'literal', value), or (None, why)."""
    if not isinstance(item, dict):
        return None, "each item must be an object"
    if "t" in item:
        text = item.get("t")
        if not isinstance(text, str):
            return None, "t must be a string"
        if len(text) > MAX_LITERAL:
            return None, "literal too long (%d > %d)" % (len(text), MAX_LITERAL)
        return "literal", text
    name = item.get("k")
    if not isinstance(name, str):
        return None, "each item needs k or t"
    if name in _TMUX_KEYS or _MOD_KEY.match(name):
        return "key", name
    return None, "%r is not a key name this channel will send" % (name,)


def type_keys(target, items):
    """Send an ordered burst of keystrokes to a pane. (ok, why, n).

    Ordering is the whole point: a browser firing one request per keystroke can
    deliver them out of order and scramble what was typed. The client batches,
    and this sends the batch in sequence within a single request.

    Consecutive items of the same kind are coalesced into one send-keys call —
    tmux takes several key names at once, and several literals at once, but not
    a mixture, so the runs are the natural unit.

    No Enter is ever appended. If the operator wants a newline they press one."""
    if not isinstance(items, list) or not items:
        return False, "nothing to type", 0
    if len(items) > MAX_KEY_ITEMS:
        return False, "too many items (%d > %d)" % (len(items), MAX_KEY_ITEMS), 0
    runs, sent = [], 0
    for item in items:
        kind, val = key_arg(item)
        if kind is None:
            return False, val, 0
        if runs and runs[-1][0] == kind:
            runs[-1][1].append(val)
        else:
            runs.append((kind, [val]))
    for kind, vals in runs:
        args = ["send-keys", "-t", target]
        args += (["-l", "--"] if kind == "literal" else [])
        rc, _ = tmux(args + vals)
        if rc != 0:
            return False, ("send-keys failed (rc %d) after %d of %d keys"
                           % (rc, sent, len(items))), sent
        sent += len(vals)
    stamp_send(target)
    return True, "typed %d" % sent, sent


def press_key(target, key):
    """Send ONE whitelisted key to a pane. (ok, why).

    Not send_keys(): no literal text, and no Enter appended. send_keys types a
    sentence and then submits it — that is the agent's path. This puts a single
    keystroke on the pane and stops.

    The send stamp is written even though nothing was typed, so the write
    queue's spacing counts from the human's keypress too and an agent message
    cannot land on top of a dialog the operator has just answered."""
    name = HUMAN_KEYS.get(key)
    if name is None:
        return False, "%r is not one of the keys this channel can send" % (key,)
    rc, _ = tmux(["send-keys", "-t", target, name])
    if rc != 0:
        return False, "send-keys %s failed (rc %d) — nothing was pressed" % (name, rc)
    stamp_send(target)
    return True, "pressed %s" % name


# ----- typing into a pane at all ---------------------------------------------


def _stamp_path(target):
    safe = "".join(c if c.isalnum() else "_" for c in str(target))
    return os.path.join(state_home(), "sends", safe + ".ts")


def since_last_send(target, now=None):
    """Seconds since anything last typed into this pane, or None if never.

    A stamp per target rather than one shared file: two panes are not competing
    for each other's TUI, and a lost stamp costs one extra send rather than a
    missed one."""
    import time as _t
    try:
        with open(_stamp_path(target), "r", encoding="utf-8") as f:
            last = float(f.read().strip())
    except (OSError, ValueError):
        return None
    return max(0.0, (now if now is not None else _t.time()) - last)


def stamp_send(target, now=None):
    import time as _t
    path = _stamp_path(target)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("%.3f\n" % (now if now is not None else _t.time()))
    except OSError:
        pass                      # a stamp we could not write costs one extra send


def space_sends(target, gap=SEND_GAP, sleep=None):
    """Wait out the remainder of the minimum interval since the last send.

    Back-to-back writes jam a TUI: the second lands while the first is still
    being consumed and the two fuse into one line. Enforced here rather than
    left to each caller's good intentions, because the callers are a hook, a
    CLI, a sweep and (soon) a GUI, and only one of them is watching. Returns
    the seconds actually waited."""
    import time as _t
    if gap <= 0:
        return 0.0
    since = since_last_send(target)
    if since is None or since >= gap:
        return 0.0
    wait = gap - since
    (sleep or _t.sleep)(wait)
    return wait


# LONG TEXT IS SPILLED, NOT TYPED. A review measured the head of a >1 KB message
# arriving missing, 4 of 4, in a busy laptop pane (short ones, ~72 B, were
# whole); the steward saw the same on a bare stem-send. It was NOT reproduced
# here on 2026-10-20 — a real `claude` pane in a private tmux server, busy
# mid-essay, took 1.9 KB and 800 B (multi-paragraph) sends whole, head first,
# four times out of four — so the cause is somewhere this rig does not reach
# (the laptop's tmux/psmux, or Claude's composer under a heavier redraw). What
# IS certain is that nothing here could notice: send-keys returns 0 whether or
# not the TUI kept what it was given, and `sent` was reported either way.
# So above SPILL_BYTES the message goes to a file (0600, under the state home)
# and what is typed is a short pointer plus a preview. That cannot lose a head,
# and the whole text is on disk for whoever reads it. 0 disables it.
SPILL_BYTES = 1000
SPILL_PREVIEW = 300
SPILL_KEEP_DAYS = 7


def spill_limit():
    try:
        return int(os.environ.get("STEM_SEND_SPILL_BYTES", SPILL_BYTES))
    except ValueError:
        return SPILL_BYTES


def spill_text(text, now=None):
    """Write `text` to <state>/spill/ and return (typed_pointer, path), or
    (text, None) when it is short enough to type as it is. Slash commands are
    never spilled: they are short, and a pointer would not be one."""
    import hashlib
    import time as _t
    limit = spill_limit()
    raw = text.encode("utf-8", "replace")
    if limit <= 0 or len(raw) <= limit or text.lstrip().startswith("/"):
        return text, None
    d = os.path.join(state_home(), "spill")
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)             # makedirs leaves an EXISTING directory's mode alone
    t = now if now is not None else _t.time()
    path = os.path.join(d, "%s-%s.txt" % (_t.strftime("%Y%m%d-%H%M%S", _t.localtime(t)),
                                          hashlib.sha256(raw).hexdigest()[:8]))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:                           # O_CREAT's mode is ignored for a file that already exists.
        if hasattr(os, "fchmod"):  # fd-first keeps it tight before any bytes land; native
            os.fchmod(fd, 0o600)   # Windows only has fchmod from Python 3.13, so fall back.
        else:
            os.chmod(path, 0o600)
    except OSError:
        os.close(fd)
        raise
    if os.name == "nt":
        # Windows: the mode bits mean nothing and a new file INHERITS its folder's ACL (a Windows re-measure, 2026-12-01:
        # a local group and an unresolved SID could read and modify a spill). Make it owner-only BEFORE any bytes land;
        # if that cannot be done, the message is not written at all.
        import _stem_winacl as _WACL
        if not _WACL.restrict(path):
            os.close(fd)
            try:
                os.unlink(path)
            except OSError:
                pass
            raise OSError("could not make the spill file owner-only; the message was not written")
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    # PRUNING RUNS ONLY WHEN ANOTHER SPILL HAPPENS, so SPILL_KEEP_DAYS is a
    # minimum, not a promise: a quiet fleet leaves old files where they are.
    # (The bus keeps the text longer in any case.)
    for name in os.listdir(d):                      # keep the directory from growing forever
        fp = os.path.join(d, name)
        try:
            if t - os.path.getmtime(fp) > SPILL_KEEP_DAYS * 86400:
                os.remove(fp)
        except OSError:
            pass
    preview = " ".join(text.split())[:SPILL_PREVIEW]
    return ("[a %d-byte message, too long to type reliably; read it IN FULL at %s "
            "before acting. It begins: %s ...]" % (len(raw), path, preview)), path


def send_keys(target, text, settle=0.2, sleep=None):
    """Literal text, then a SEPARATE Enter. (ok, why). Text over SPILL_BYTES is
    written to a file and a pointer is typed instead (see spill_text).

    Two calls on purpose: one send-keys carrying both would re-interpret the
    text as tmux key names. BOTH return codes are checked, and the half-written
    case is reported as itself — text typed with no Enter leaves an unsent line
    sitting in the composer, which is the state that ambushes whoever looks at
    that pane next. Silence about it would be worse than the failure."""
    import time as _t
    try:
        text, spilled = spill_text(text)
    except OSError:
        spilled = None                 # cannot spill: type it, as before, rather than drop it
    rc, _ = tmux(["send-keys", "-t", target, "-l", "--", text])
    if rc != 0:
        return False, "send-keys failed (rc %d) — nothing was typed" % rc
    (sleep or _t.sleep)(settle)
    rc, _ = tmux(["send-keys", "-t", target, "Enter"])
    if rc != 0:
        return False, ("text typed into %s but Enter failed (rc %d) — an unsent "
                       "line is sitting in that composer" % (target, rc))
    stamp_send(target)
    return True, "sent to %s" % target + (" (full text spilled to %s)" % spilled if spilled else "")


# ----- the silent classes: who reports them ----------------------------------
#
# `dead`, `stalled` and `never-started` are the states no hook can report,
# because reaching one stops the process that would have run the hook. Somebody
# has to look, and for a while TWO things did: stem-sweep on a 5-minute
# launchd timer, and stemd on its 2-second survey loop. Two detectors of the
# same fact on different schedules is how a fleet gets reported twice.
#
# So the decision lives here, once, and both callers use it. Which of them is
# RUNNING is what decides who reports: stem-sweep stands down when stemd
# answers, and they share one state file so a handover in either direction
# cannot re-announce a session that was already announced.

SILENT = ("dead", "stalled", "never-started")

# HOW LONG THE SILENCE MUST LAST BEFORE IT IS A DECISION ANYBODY OWES, which is
# a different question from how long before it is worth MEASURING, and
# conflating the two is what made this alarm one the reader had learned to
# discount.
#
# THE THRESHOLD WAS NEVER THE BUG, and this number is not a retune. Every
# `stalled` that ends emits its own `recovered` saying how long it held, so the
# bus scores this detector against itself. Counted 2026-08-27 over the whole
# bus: 205 `stalled`, 117 retracted by their own `recovered` — 57% of all alarms
# provably false at 10s. Raising the bar does not fix that, it just charges more
# for it:
#
#     fire at   known-false alarms still firing   share of alarms that are false
#     10s       117                               57%
#     60s        31                               26%
#     5m         16                               15%
#     10m         8                                8%
#
# and the longest self-retracted stall on this bus ran 47m32s. The two causes —
# a render loop that stopped for good, and one that stopped for now — overlap
# end to end, so NO value here is clean and anyone who finds one has measured
# something else. (The 8% is also flattering: the 88 that never retracted are an
# upper bound on true positives, since a session that simply ended never
# retracts either.)
#
# So 5 minutes, chosen for what it costs rather than for being right: it
# suppresses 101 of the 117 known false alarms, and a genuinely wedged session
# is still surfaced five minutes in — far inside the failure this exists to
# prevent, which was orchard sitting unnoticed from 13:50 to 16:30.
#
# Below this the reading still happens and still reaches the bus. It is routed
# informational rather than suppressed, because a silence nobody can see is how
# the NEXT reader ends up re-deriving all of the above.
STALL_ESCALATE = 300.0

# A session still booting looks exactly like one that never started — no
# composer frame yet. `dead` and `stalled` get no grace HERE, and for `stalled`
# that is not because it is unambiguous — an earlier version of this comment
# claimed exactly that, and it was wrong. `stalled` is a duration measured
# against a threshold (stemd's STALL_QUIET), so its grace is already spent
# before the row reaches this function; a second one here would be two knobs
# for one fact. What no threshold can fix is a call that was right when it was
# made and wrong ten seconds later — that is what RECOVERY below is for.
SILENT_GRACE = {"never-started": 120}

# Classes that PROVE the pane came back: each of them is a rendered composer
# frame, so the pane has repainted. `unknown` and `-` prove nothing — they are
# the classifier declining to answer — and announcing a recovery off them would
# be the same cried-wolf failure pointed the other way.
ALIVE = ("working", "prompt-idle", "dialog")


def sweep_state_path():
    return os.path.join(state_home(), "sweep.json")


def load_sweep_state():
    """{session: {pane, since, rung, why}}. Unreadable means 'no memory' — one
    duplicate report is cheaper than a detector that refuses to run."""
    try:
        with open(sweep_state_path(), "r", encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def save_sweep_state(state):
    path = sweep_state_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def silent_evidence(row):
    """The one line a human would quote. For `dead` that is the error itself,
    which is what tells a network blip from an expired login."""
    return (row.get("note") or row.get("why") or row.get("pane") or "").strip()


def silent_event(row, now, source):
    """Same shape cc-flag.sh writes, so nothing downstream needs a special
    case; `source` is the only thing that says which detector found it.

    A `stalled` row also carries `quiet_for` AS A NUMBER. It was always in the
    prose — "no output for 11s" — and prose is not a field: every consumer that
    wanted to weigh a stall by its age had to parse the sentence, so none did,
    and all 205 stalls on this bus reached the Director as the same claim
    whether the silence was eleven seconds or forty minutes.

    ABSENT, NEVER ZERO, and the distinction decides how a reader must treat it.
    `stem-sweep` measures a stall by capturing a pane three times, not from a
    byte clock, so it has no such number and must not appear to be reporting a
    short one — see the router, where a missing `quiet_for` escalates."""
    ev = {"ts": int(now), "session": row["session"], "window": row.get("wid") or "",
          "state": row["pane"], "msg": silent_evidence(row)[:400],
          "cwd": "", "ntype": "", "source": source, "last_msg": ""}
    if row.get("viewer"):
        ev["viewer"] = True
    if row.get("superseded") and row["pane"] == "stalled":
        ev["superseded_by"] = SUPERSEDED_BY          # E-3: see QUIET_SUPERSEDED
    q = row.get("quiet_for")
    if row["pane"] == "stalled" and isinstance(q, (int, float)):
        ev["quiet_for"] = round(float(q), 1)
    return ev


def recovery_event(row, prev, now, source):
    """The event a silent class writes on its way OUT.

    Carries the one number that separates a real wedge from a latency spike:
    how long it held. `stalled for 8s` is an API blip; `stalled for 21m` is a
    turn that will never end. Without this the bus said only that a stall
    STARTED, and a consumer had to decide by hand — which is the crying-wolf
    failure with an extra step, because hand-classifying is exactly the labour
    the detector exists to remove."""
    held = max(0, int(now) - int(prev.get("since") or now))
    was = "%s for %s" % (prev.get("pane"), fmt_secs(held))
    why = (prev.get("why") or "").strip()
    ev = {"ts": int(now), "session": row["session"],
          "window": row.get("wid") or "", "state": "recovered",
          "msg": ("%s — %s" % (was, why) if why else was)[:400],
          "cwd": "", "ntype": "", "source": source,
          "last_msg": row.get("pane") or ""}
    if row.get("viewer") or prev.get("viewer"):
        ev["viewer"] = True
    if row.get("superseded") and prev.get("pane") == "stalled":
        ev["superseded_by"] = SUPERSEDED_BY          # E-3: see QUIET_SUPERSEDED
    return ev


def silent_findings(rows, state, now, source="sweep", dry=False):
    """Rows newly in a silent class. Mutates `state` in place.

    THE BUS FIRST: a finding that failed to reach events.jsonl is not recorded
    as seen, so the next pass retries it. ONCE PER FINDING: only a *transition*
    counts, so a session still dead five minutes later is not news. Recovery
    clears the record, so die/restart/die is news twice, correctly — and now
    SAYS so on the way out, because a signal that stops being true silently is
    one the reader has to keep re-checking by hand.

    Recovery is written to the bus and deliberately NOT returned in `found`:
    `found` is what reaches `silent_notice`, and a second desktop notification
    per incident is how the crying-wolf disease comes back. A recovered
    Conductor reads its own recovery on its next drain, which is the right
    place for it to land."""
    found = []
    for row in rows:
        name, cls = row["session"], row.get("pane")
        if cls not in SILENT:
            prev = state.get(name)
            if prev and cls in ALIVE and not dry:
                # Popped either way. If the bus write fails, re-announcing a
                # standing stall later is the cheap error; suppressing the next
                # real one is not.
                append_event(recovery_event(row, prev, now, source))
            state.pop(name, None)                  # recovered: news again later
            continue
        grace = SILENT_GRACE.get(cls)
        if grace and (now - (row.get("activity") or 0)) < grace:
            state.pop(name, None)                  # too fresh to call
            continue
        prev = state.get(name)
        if prev and prev.get("pane") == cls:
            # STILL DEAD IS NOT NEWS — with one exception, and it is the whole
            # escalation. A stall announced at ten seconds is a reading nobody
            # owes a decision on; the same stall still silent five minutes later
            # is a different claim, and under the old rule it was never made,
            # because the only announcement had already happened at the moment
            # of least information.
            #
            # So exactly ONE more line per streak, when the silence crosses
            # STALL_ESCALATE. Not one per pass — that is the cried-wolf failure
            # this file is full of warnings about — and never a third.
            q = row.get("quiet_for")
            if (cls == "stalled" and not prev.get("escalated")
                    and isinstance(q, (int, float)) and q >= STALL_ESCALATE):
                if dry or append_event(silent_event(row, now, source)):
                    prev["escalated"] = True
                    found.append(row)
            continue
        if not dry and not append_event(silent_event(row, now, source)):
            state.pop(name, None)
            continue
        # A STALL CAN BE BORN PAST THE LINE. The daemon polls every ten
        # seconds and a pane may have been silent for an hour before anyone
        # looked — a daemon restart is the ordinary way. That onset event
        # already escalates on its own `quiet_for`, so recording it as
        # not-yet-escalated would buy a second, identical announcement one poll
        # later. Caught by stemd's own selftest, which stalls a pane for 600s
        # and asserts that the next poll is silent.
        q0 = row.get("quiet_for")
        born_past = (cls == "stalled" and isinstance(q0, (int, float))
                     and q0 >= STALL_ESCALATE)
        state[name] = {"pane": cls, "since": int(now), "rung": False,
                       # Written explicitly rather than left to default-falsey,
                       # so a reader of sweep.json can tell "not yet" from "this
                       # record predates escalation existing".
                       "escalated": born_past,
                       "why": silent_evidence(row)[:200]}
        found.append(row)
    return found


# ----- grooming: the inbox and the board do not tidy themselves --------------
#
# THE GAP, CAUGHT LIVE ON 2026-08-20. An ask is minted from a CONDITION — a
# dialog on screen, a credential missing, a decision pending — and the
# condition can go away without anything telling the inbox. The only thing that
# ever re-checks an ask is the Conductor happening to notice, so a job-search
# proxy ask sat open for two days after the fabric-VM move had already made it
# moot. A pin rots the same way: "disk at 91%" stands in front of the operator long
# after the disk is at 63%.
#
# The sweep already walks the fleet every five minutes. So it re-checks the
# open items whose condition it can actually MEASURE, and says so on the bus.
#
# IT FLAGS. IT NEVER RESOLVES. That is the whole design, and it is why the
# rules below are narrow rather than clever. Auto-resolution by pattern-match
# is how a real ask gets eaten, and an ask eaten by a regex is strictly worse
# than an ask that rots — the rot is at least visible in `--list`, while the
# meal leaves nothing behind to notice. Every rule here produces one bus line
# carrying the id, the RULE that fired and the EVIDENCE that fired it; the
# Conductor reads it, peeks if it wants, and resolves. Nothing in this section
# calls `ask_event(..., ASK_RESOLVED)` or writes a `dismiss` op, and nothing
# added to it may.
#
# WHAT "MEASURABLE" MEANS, exactly. Three questions this code can answer from
# the machine in front of it, and no others:
#
#   - is the session that ask names still in the fleet at all?
#   - is the text the item QUOTES still on that session's pane?
#   - is the disk still as full as that pin says it is?
#
# Anything softer — "this reads like it is probably done" — is a hunch, and
# minting a hunch is the crying-wolf disease with an id attached, which is the
# same sentence `stem-ask` refuses an empty ask with.
#
# AGING IS THE FLOOR UNDER ALL OF IT. None of those three rules would have
# caught the job-search ask, because the fabric-VM move left the session up and
# the pane unremarkable; what was wrong with it was simply that it was two days
# old and nobody had looked. So every open ask past a day gets one line saying
# how old it is, once per day it survives. That rule needs no fleet, no pane
# and no filesystem, and it is the one that would actually have fired.

GROOM_ASK_STALE = "ask-stale"
GROOM_ASK_AGING = "ask-aging"
GROOM_PIN_STALE = "pin-stale"
GROOM_BOARD_STALE = BOARD_STALE_STATE
GROOM_STATES = (GROOM_ASK_STALE, GROOM_ASK_AGING, GROOM_PIN_STALE, GROOM_BOARD_STALE)


def moot_groom(e, asks):
    """The ask id an `ask-aging`/`ask-stale` line is about, when `asks` (a
    fold_asks result, THIS reader's fold) has that ask resolved; else None.

    A FINDING ABOUT A CLOSED ASK IS MOOT, and it happens across hosts by
    construction (ask 20261104-ef0b64, 2026-11-12): an ask opened on a peer and
    resolved on the Conductor's machine is closed in the Conductor's fold, but
    the resolve never reaches the peer (the mirror runs one way), so the peer's
    sweep keeps aging it and the line is mirrored back in daily. The bus keeps
    every such line; only the reading side files it as moot. A pin finding and
    a line naming an ask this fold has never closed are never moot."""
    if not asks or not isinstance(e, dict) \
            or e.get("state") not in (GROOM_ASK_STALE, GROOM_ASK_AGING):
        return None
    g = e.get("groom")
    if not isinstance(g, dict) or g.get("target") != "ask":
        return None
    aid = g.get("id")
    rec = asks.get(aid) if isinstance(aid, str) else None
    if isinstance(rec, dict) and rec.get("state") == ASK_RESOLVED:
        return aid
    return None

#: Where the once-per-finding memory lives. A file of its own rather than a
#: corner of sweep.json, because that one is `{session: ...}` and every reader
#: of it assumes so — a key that is not a session name would be a trap laid for
#: the next person to iterate it.
GROOM_FILE = "groom.json"

#: Nothing is called stale until it has had time to be true. An ask minted
#: forty seconds ago from a dialog the Conductor is still looking at must not
#: come back flagged on the next pass, and the mint itself races the sweep.
#: Three sweep intervals, the same "too fresh to call" idea as `SILENT_GRACE`.
GROOM_GRACE = 900

#: One line per day an ask survives, starting at a day old. Not a single line
#: ever: the complaint was a two-day rot, and a signal that fires once and then
#: goes quiet for good is how the second day passes unremarked. Each line is
#: genuinely new information — it says a bigger number.
GROOM_AGING_AFTER = 86400

#: Shorter than this, a quoted fragment is not evidence of anything. Twelve
#: characters of exact pane text is specific enough to be worth matching on;
#: "yes" is not.
GROOM_QUOTE_MIN = 12

# Straight and curly, because the operator's asks are typed by a model that produces
# both — and SINGLE quotes too, guarded. The first live inbox this ran against
# held `click '1. Yes, I trust this folder'`, which is about as quotable as a
# fragment gets and which a double-quotes-only rule threw away, falling back to
# the weaker dialog-vocabulary rule for an ask that had the exact pane text
# sitting right there. The guard is what keeps English prose out: an apostrophe
# preceded by a letter or digit is a contraction or a possessive, never the
# start of a quotation, so `don't ... isn't` cannot pair up into one.
GROOM_QUOTE_RE = re.compile(u'["“]([^"“”]+)["”]' + u"|(?<![A-Za-z0-9])'([^']+)'")

# "Is this item about a permission dialog?" Kept tight on purpose: this is the
# one rule with no literal quotation behind it, so it leans entirely on the
# vocabulary, and a loose list here would flag every ask that contains the word
# "allow".
GROOM_DIALOG_RE = tuple(re.compile(p, re.I) for p in (
    r"\bdialog\b", r"\bpermission prompt\b", r"\bwants permission\b",
    r"\bpermission to\b", r"\bdo you want to proceed\b", r"\bproceed\?",
    r"\by/n\b", r"\byes/no\b", r"\bwaiting (?:for|on) (?:an )?approval\b",
    r"\bneeds? a (?:yes|no)\b",
))

# A pin makes a checkable claim about the disk only if it says so in words AND
# names a number. "cpu at 91%" is not a disk claim and "the disk is filling up"
# is not a number.
GROOM_DISK_WORDS = re.compile(
    r"\b(disk|volume|filesystem|file system|storage|free space|full)\b", re.I)
GROOM_DISK_PCT = re.compile(r"(\d{1,3})\s*%")


def groom_state_path():
    return os.path.join(state_home(), GROOM_FILE)


def load_groom_state(report=False):
    """{finding_key: {ts, rule}}. Unreadable still means no memory: a groomer
    that refuses to run is worse than one that starts over.

    BUT IT IS NO LONGER A CHEAP LOSS (review C1 on 9bdbb64). Since
    session-gone needs a session-seen mark, an emptied memory hides every open
    ask whose session is already gone: it is not in the fleet, so it is never
    marked again, so it is never flagged. So `report=True` returns
    `(state, lost)` where `lost` names the failure (the exception class) when
    an EXISTING file could not be read or parsed, else "". A missing file is a
    first run, not lost memory. The default return is unchanged for every
    other caller."""
    lost = ""
    try:
        with open(groom_state_path(), "r", encoding="utf-8") as f:
            obj = json.load(f)
        if isinstance(obj, dict):
            state = obj
        else:
            state, lost = {}, "not-a-mapping"
    except FileNotFoundError:
        state = {}
    except (OSError, ValueError) as e:
        state, lost = {}, type(e).__name__
    return (state, lost) if report else state


#: The sweep's announcement that groom.json existed and could not be read
#: (review C1 on 9bdbb64). One line per pass that finds it so; a fixed
#: template with the path and the exception class, never file or ask text.
GROOM_MEMORY_LOST = "groom-memory-lost"


def groom_memory_lost_event(lost, now, source="sweep"):
    path = groom_state_path()
    return {"ts": int(now), "session": "", "window": "", "state": GROOM_MEMORY_LOST,
            "msg": "groom memory lost: %s was unreadable (%s); session-seen marks "
                   "are gone, so session-gone runs without the seen gate this pass"
                   % (path, lost),
            "cwd": "", "ntype": "", "source": source, "last_msg": "",
            "groom_memory": {"path": path, "error": lost}}


def save_groom_state(state):
    path = groom_state_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def groom_squash(text):
    """Whitespace removed ENTIRELY, for matching a quoted fragment against a
    pane that may have wrapped it.

    A terminal breaks a long dialog line at whatever column the pane happens to
    be, and the break can land mid-word, so a whitespace-COLLAPSING comparison
    would report a fragment gone that is plainly on screen — a false "this ask
    is moot" about a dialog still waiting for the operator, which is the one direction
    this must not fail in. Twelve characters of exact text is specific enough
    that deleting the spaces cannot make two different lines match.

    Takes a pane the way `capture` actually returns one — a LIST of rows — as
    well as a plain string. That is not politeness: the first live run of this
    code crashed here because the rule had only ever been tested against a
    string, and joining at the boundary would have left the same trap set for
    the next caller that passes rows straight through."""
    if not isinstance(text, str):
        text = "\n".join(str(t) for t in (text or ()))
    return "".join(text.split())


def groom_quotes(text):
    """The literal fragments this item quotes, longest first.

    Longest first because the longest quotation is the most specific one, and
    it is the one whose absence is worth reporting as evidence."""
    out = []
    for m in GROOM_QUOTE_RE.finditer(text or ""):
        frag = (m.group(1) or m.group(2) or "").strip()
        if len(frag) >= GROOM_QUOTE_MIN:
            out.append(frag)
    out.sort(key=len, reverse=True)
    return out


def groom_dialog_shaped(text):
    """True if this item reads as being about a permission dialog."""
    return any(p.search(text or "") for p in GROOM_DIALOG_RE)


def groom_disk_claim(text, isdir=None):
    """(path, pct) if this text makes a claim about disk fullness that can be
    measured, else None.

    The path is whichever `/`-rooted token in the text actually exists as a
    directory — so "/Volumes/media is 95% full" checks that volume and "disk at
    91%" checks `/`. A path that is quoted but no longer mounted returns no
    claim at all rather than silently falling back to `/`: a pin about a volume
    that is not there is not a pin this code can call satisfied."""
    if not GROOM_DISK_WORDS.search(text or ""):
        return None
    m = GROOM_DISK_PCT.search(text or "")
    if not m:
        return None
    pct = int(m.group(1))
    if not 0 < pct <= 100:
        return None
    isdir = isdir or os.path.isdir
    named = [t.rstrip(".,;:)") for t in re.findall(r"/[^\s\"',;()]+", text or "")]
    if named:
        for tok in named:
            if isdir(tok):
                return tok, pct
        return None                  # it named a path and the path is not there
    return "/", pct


def groom_named_session(text, fleet):
    """The fleet session this text is about, or "".

    Longest name first, so a pin about `agent-fabric` is not credited to a
    session called `agent`. Word-bounded, so `fitness` in "fitnessing" is not a
    session reference."""
    for name in sorted(fleet or (), key=len, reverse=True):
        if re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(name), text or ""):
            return name
    return ""


def groom_pane_verdict(text, sess, fleet, panes):
    """(rule, evidence) if the pane no longer shows what `text` describes.

    THE QUOTATION OUTRANKS THE VOCABULARY, and the order matters. If the item
    quotes something and that something is still on the pane, this returns None
    and stops — it must not fall through to the dialog rule and flag an item
    whose evidence is visibly still true."""
    cls = (fleet or {}).get(sess)
    quotes = groom_quotes(text)
    if quotes and sess in (panes or {}):
        hay = groom_squash(panes[sess])
        if any(groom_squash(q) in hay for q in quotes):
            return None                  # still on screen: nothing to say
        return ("quote-gone",
                "quoted %r — not on %s's pane now (%s)"
                % (quotes[0][:80], sess, cls or "?"))
    if groom_dialog_shaped(text) and cls and cls not in ("-", "dialog"):
        return ("dialog-gone", "reads as a dialog; %s is %s now" % (sess, cls))
    return None


def groom_ask_session(rec):
    """The LOCAL pane session this ask's stale rules may measure, or "".

    THE STALE RULES MEASURE A PANE, so they apply only to an ask whose session
    is the local agent pane that minted it (katra task 2026-11-12: three false
    ask-stale flags in one day, bea159, 1b812d, 19640e). Two shapes have no
    such pane and answer "" here, which skips session-gone and quote-gone;
    ask-aging still covers both:

      A REMOTE ASK. Its opening line was mirrored from a peer (`origin`), so
      its session lives on another machine and this machine's tmux says
      nothing about it (the known remote session-gone false positive).

      AN ASK FILED UNDER A PROJECT. `stem-ask --project`, or a `[project:]`
      tag, files it under a name its minter (`by`) is not. No pane is named
      for the project, and the minter's pane is the wrong one to read: it
      holds the stem-ask command the minter typed, so the quote would be
      "seen" there and then "go" when it scrolled. Conservative by choice:
      the minter's pane is never substituted for the project's.

    The third shape, the Conductor running `stem-ask PROJECT` without
    --project, leaves no `by` to tell it apart. It is caught by the session
    sighting in `groom_findings` instead: a session never seen in the local
    fleet cannot have gone from it."""
    if rec.get("origin"):
        return ""
    project, by = rec.get("project") or "", rec.get("by") or ""
    if by and by != project:
        return ""
    return project


def groom_session_seen_key(iid):
    return "%s:%s:session-seen" % (GROOM_ASK_STALE, iid)


def groom_ask_verdict(rec, fleet, panes, now, grace=GROOM_GRACE):
    """(rule, evidence) if this ask's condition is measurably gone, else None."""
    if now - (rec.get("opened") or 0) < grace:
        return None                      # too fresh to call
    sess, text = groom_ask_session(rec), rec.get("text") or ""
    if not sess:
        return None
    if fleet and sess not in fleet:
        # THE STRONGEST EVIDENCE THERE IS, and the only rule that fires on an
        # ask with no quotable text. Guarded on a non-empty fleet because an
        # empty one means the survey found no tmux server, not that twelve
        # sessions vanished at once.
        return ("session-gone",
                "session %r is not in the fleet (%d surveyed)" % (sess, len(fleet)))
    return groom_pane_verdict(text, sess, fleet, panes)


def groom_pin_verdict(rec, fleet, panes, now, usage=None, grace=GROOM_GRACE,
                      isdir=None, local_names=(), fleet_hosts=()):
    """(rule, evidence) if this pin's condition is measurably gone, else None.

    A pin is not owned by a session the way an ask is, so the session it is
    about has to be read out of its text — and a pin that names no session and
    makes no disk claim is simply not checkable, which is the common case and
    is answered with None rather than a guess.

    A DECISION IS NOT GROOMED, and it is the one board kind that is exempt.
    There is no rot to catch: it closes the moment the operator clicks and drops off
    by itself at `BOARD_ANSWERED_TTL` whether they click or not, so it is
    already self-limiting in a way a pin is not. Flagging one would put a
    second thing on the bus about a question that was going to clear itself,
    and the question a decision asks is the operator's to answer, not this code's to
    call moot.

    THE DISK RULE IS LOCAL: `usage` measures this machine only. A disk claim
    whose text names, as a whole word in any case, one of `fleet_hosts` that is
    not one of `local_names` is about another box, so it is not measured."""
    if rec.get("kind") == BOARD_DECISION:
        return None
    if now - (rec.get("pinned") or 0) < grace:
        return None
    text = rec.get("text") or ""
    claim = groom_disk_claim(text, isdir=isdir)
    if claim:
        mine = {n.lower() for n in local_names}
        if any(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(h), text, re.I)
               for h in fleet_hosts if h and h.lower() not in mine):
            return None                  # another box's disk
        path, pct = claim
        try:
            u = (usage or shutil.disk_usage)(path)
        except OSError:
            return None                  # cannot measure it, so say nothing
        total = getattr(u, "total", 0) or 0
        if total <= 0:
            return None
        now_pct = int(round(100.0 * (getattr(u, "used", 0) or 0) / total))
        if now_pct < pct:
            return ("disk-ok",
                    "pinned at %d%% of %s; it is %d%% now" % (pct, path, now_pct))
        return None
    sess = groom_named_session(text, fleet)
    if not sess:
        return None
    return groom_pane_verdict(text, sess, fleet, panes)


def groom_event(state, rec, target, rule, evidence, now, source="sweep"):
    """One bus line. The ten base keys plus a `groom` payload, the same shape
    `ask` and `job` use, so nothing downstream needs a special case to read
    past it.

    `msg` is written to be read in `stem-events --pretty` without opening
    the payload: what kind of thing, which id, which rule, and the evidence."""
    text = (rec.get("text") or "").strip()
    msg = "%s %s%s — %s: %s" % (
        target, rec.get("id") or "?",
        " (%s)" % rec["project"] if rec.get("project") else "",
        rule, evidence)
    if text:
        msg += " · %s" % text[:160]
    return {"ts": int(now), "session": rec.get("project") or "", "window": "",
            "state": state, "msg": msg[:400], "cwd": "", "ntype": "",
            "source": source, "last_msg": "",
            "groom": {"id": rec.get("id") or "", "target": target, "rule": rule,
                      "evidence": evidence[:400], "text": text[:400]}}


# `quote-gone` MUST MEAN "IT WAS THERE AND NOW IT IS NOT", and until 2026-08-25
# it meant "I cannot find it", which is a different sentence and is true of
# almost everything. Measured over the whole bus:
#
#   ask-stale / quote-gone   n=3    all TRUE
#   pin-stale / quote-gone   n=12   over 6 distinct pins, ZERO true
#
# The split is not luck. An ask is extracted FROM a pane — `stem-ask` refuses an
# empty one and the charter says to quote the actual question — so all three ask
# flags quoted real dialog rows ("Do you trust the files in this folder?"), and a
# vanished trust dialog really is a resolved ask. A pin is CURATION, and every
# one of the twelve quoted something no terminal ever showed: a sentence from
# AUTONOMY-CHARTER.md, three shell commands, and two string literals out of THIS
# FILE — 'no composer visible' and 'the operator is typing' — flagged because a pin
# ABOUT those strings was searched for them on a pane. The session was guessed
# too: one was credited to total-connect-client because the pin listed it among
# three affected sessions.
#
# The fix is not to exempt pins. `groom_pin_verdict` has a designed and tested
# case — a pin quoting a dialog that is genuinely on screen — and deleting it
# would trade a measured false positive for an untested silence. The fix is to
# require the EVIDENCE the rule was always implying: a sighting. A quote is
# marked once a pass actually sees it on that session's pane, and only a marked
# quote can later go missing. Text that was never on a pane can no longer become
# stale, because it was never fresh.
#
# The cost is recall, and it is the right direction: a condition that appears and
# vanishes entirely between two sweeps is never flagged. The alternative — what
# shipped — is a flag with no observed precision pointed at the one surface that
# has to stay trustworthy, where the only thing between it and a TRUE pin being
# dismissed is somebody re-checking by hand every time.
#
# Keyed in the same `kind:id:rule` shape as every other memory entry so the
# prune at the bottom of groom_findings() collects it with the rest.
def groom_quote_seen_key(kind, iid):
    return "%s:%s:quote-seen" % (kind, iid)


def groom_mark_quote(kind, iid, text, sess, panes, state, now, dry=False):
    """Record that this item's quote was ACTUALLY on its pane this pass."""
    if dry or not sess or sess not in (panes or {}):
        return
    quotes = groom_quotes(text)
    if not quotes:
        return
    hay = groom_squash(panes[sess])
    if any(groom_squash(q) in hay for q in quotes):
        state.setdefault(groom_quote_seen_key(kind, iid),
                         {"ts": int(now), "rule": "quote-seen"})


def groom_findings(asks, pins, fleet, panes, state, now, source="sweep",
                   dry=False, usage=None, isdir=None, grace=GROOM_GRACE, snoozed=None,
                   memory_lost=False, local_names=(), fleet_hosts=()):
    """Re-check the open inbox and board against the machine. Mutates `state`.

    Returns the list of events written, newest last. Three rules it shares with
    `silent_findings`, for the same reasons:

      THE BUS FIRST. A finding that failed to reach events.jsonl is not
      recorded as seen, so the next pass retries it.

      ONCE PER FINDING. The memory key is the id AND the rule, so a condition
      that is still gone five minutes later is not news a second time — and an
      item that goes stale by one rule can still be flagged later by another,
      which is right, because that is a different thing to have noticed.

      IT DECIDES NOTHING. No ask is resolved here and no pin is dismissed. The
      output is bus lines; the Conductor is the actor.

    SNOOZED PROJECTS (project snooze, step 2). `snoozed(rec, target)` returns
    the snoozed project an item belongs to, or None (and always None for a
    safety item). A finding for such an item is still written, once, exactly
    as before, with `snoozed: <project>` added. The router files those as
    quiet, and a wake folds them into what it brings back. Nothing about
    staleness is lost by a snooze; only who is woken by it.

    And one rule of its own: THE MEMORY IS PRUNED TO WHAT IS STILL OPEN. When
    an ask is resolved its keys go, so the file cannot grow without bound and a
    genuinely new id can never inherit a silence from a dead one.

    `memory_lost` (review C1 on 9bdbb64): the caller found groom.json present
    but unreadable, so every session-seen mark is gone. For this pass only,
    session-gone runs under the OLD rule, with no seen gate: an ask past the
    grace period whose session is absent from a non-empty fleet is flagged.
    That trades back the false positives the gate removed for one pass, which
    is the loud direction; the alternative hides every real gone session."""
    out = []

    def emit(key, kind, rec, target, verdict):
        rule, evidence = verdict
        if state.get(key):
            return                       # already said, and still true
        ev = groom_event(kind, rec, target, rule, evidence, now, source)
        quiet = snoozed(rec, target) if snoozed else None
        if quiet:
            ev["snoozed"] = quiet
        if dry:
            out.append(ev)
            return
        if not append_event(ev):
            return                       # the bus first: not recorded, retried
        state[key] = {"ts": int(now), "rule": rule}
        out.append(ev)

    for rec in asks or ():
        aid = rec.get("id")
        if not aid:
            continue
        sess = groom_ask_session(rec)
        # SESSION-GONE MUST MEAN "IT WAS HERE AND NOW IT IS NOT", on the same
        # terms as quote-gone below (katra task 2026-11-12): a session is
        # marked once a pass sees it in the local fleet, and only a marked
        # session can later be gone. A project name no pane ever carried, or
        # a peer's lane, was never here. Marked before the snooze check, so a
        # session that ends during a snooze is still news once it wakes.
        if not dry and sess and sess in (fleet or ()):
            state.setdefault(groom_session_seen_key(aid),
                             {"ts": int(now), "rule": "session-seen"})
        if ask_snoozed(rec, now):
            continue                     # the operator snoozed it: no stale, no aging
        groom_mark_quote(GROOM_ASK_STALE, aid, rec.get("text") or "",
                         sess, panes, state, now, dry)
        verdict = groom_ask_verdict(rec, fleet, panes, now, grace=grace)
        if verdict and verdict[0] == "quote-gone" and \
                not state.get(groom_quote_seen_key(GROOM_ASK_STALE, aid)):
            verdict = None               # never seen there: it cannot have gone
        if verdict and verdict[0] == "session-gone" and not memory_lost and \
                not state.get(groom_session_seen_key(aid)):
            verdict = None               # never seen here: it cannot have gone
        if verdict:
            emit("%s:%s:%s" % (GROOM_ASK_STALE, aid, verdict[0]),
                 GROOM_ASK_STALE, rec, "ask", verdict)
        # AGING IS INDEPENDENT of staleness, and both can fire on one ask in
        # one pass. They say different things: one is "this may be moot", the
        # other is "this has been ignored for two days", and an ask can very
        # well be both.
        # From the WAKE when it was snoozed, so a week's snooze does not
        # come back already six days "ignored".
        since = max(rec.get("opened") or now, rec.get("snoozed_until") or 0)
        days = int(max(0, now - since) // GROOM_AGING_AFTER)
        # The WAKE is in the key once an ask has been snoozed (review S1):
        # aging recounts from the wake, so "1d" after a wake is new news and
        # must not be silenced by the "1d" said before the snooze.
        wake = rec.get("snoozed_until")
        key = ("%s:%s:w%d:%dd" % (GROOM_ASK_AGING, aid, int(wake), days)) if wake \
            else ("%s:%s:%dd" % (GROOM_ASK_AGING, aid, days))
        if days >= 1:
            emit(key, GROOM_ASK_AGING,
                 rec, "ask",
                 ("aging", "open %d day%s with no answer"
                  % (days, "" if days == 1 else "s")))

    for rec in pins or ():
        pid = rec.get("id")
        if not pid:
            continue
        groom_mark_quote(GROOM_PIN_STALE, pid, rec.get("text") or "",
                         groom_named_session(rec.get("text") or "", fleet),
                         panes, state, now, dry)
        verdict = groom_pin_verdict(rec, fleet, panes, now, usage=usage,
                                    grace=grace, isdir=isdir,
                                    local_names=local_names,
                                    fleet_hosts=fleet_hosts)
        if verdict and verdict[0] == "quote-gone" and \
                not state.get(groom_quote_seen_key(GROOM_PIN_STALE, pid)):
            verdict = None               # never seen there: it cannot have gone
        if verdict:
            emit("%s:%s:%s" % (GROOM_PIN_STALE, pid, verdict[0]),
                 GROOM_PIN_STALE, rec, "pin", verdict)
        # PAST ITS AGE: one `board-stale` line per EPISODE, filed under the OWNER so
        # it wakes the lane that fixes it. The episode is the pin's last `pinned`
        # time: a re-pin (the owner restating it) starts a new one.
        if board_stale(rec, now):
            owner = board_owner(rec)
            emit("%s:%s:%d" % (GROOM_BOARD_STALE, pid, int(rec.get("pinned") or 0)),
                 GROOM_BOARD_STALE, dict(rec, project=owner), "pin",
                 ("past-age", "standing %s, past its %s limit; owner %s"
                  % (fmt_secs(now - (rec.get("pinned") or now)),
                     fmt_limit(board_max_age(rec)), owner)))

    if not dry:
        alive = {r.get("id") for r in (asks or ())} | \
                {r.get("id") for r in (pins or ())}
        for key in list(state):
            parts = key.split(":")
            if len(parts) >= 2 and parts[1] not in alive:
                state.pop(key, None)
    return out


# ----- D-21: the one desktop notification in the system ----------------------
#
# WHOEVER DETECTS, NOTIFIES — and there is one implementation of "notifies", so
# the two detectors cannot drift into disagreeing about who gets told what.
# Same shape as classify()/gate(): one guard, two transports. stem-sweep had
# these first (T1.2); they live here now because in production the sweep stands
# down whenever stemd answers a health check, so the detector that is
# actually running was the one detector that could not fire this.
#
# Every other finding reaches the operator, if it reaches them at all, through the
# Conductor: the detector writes the bus, stemd's drain nudge wakes the
# Conductor at its own `prompt-idle`, the Conductor reads and decides. That path
# has one structural hole, and it is not a bug to be fixed — it follows from the
# two rules that make the rest of the system safe:
#
#   - the nudge is enqueued and released only when the CONDUCTOR's composer is
#     free. A Conductor wedged `working`, or dead in its own composer, never
#     reaches that state, so the nudge waits forever.
#   - typing into a wedged Conductor is forbidden outright, and a heartbeat that
#     went around the idle gate would be a second writer to the one pane this
#     whole design exists to keep single-writer.
#
# So when the judge itself is the thing that stopped, nothing automated can tell
# it, wake it, or restart it. The only remaining channel is the operator's own eyes.
#
# THE CEILING, PLAINLY (PLAN.md §4 risk 1, D-21): a wedged Conductor means the
# fleet is unattended until the operator acts. This notification does not mitigate that
# — it converts silent unattendedness into announced unattendedness. There is no
# automated recovery below this line and there is not meant to be.

CONDUCTOR = "conductor"

NOTIFY_STATES = ("stalled", "dead")
NOTIFY_TITLE = "cockpit: conductor"
NOTIFY_MAX = 200        # pane text; a notification body is not a log line


def osa_string(s):
    """A string body safe to paste inside an AppleScript double-quoted literal.

    The message carries arbitrary pane text — a Claude error line, whatever was
    on screen. An unescaped quote would close the literal and the remainder
    would be parsed as AppleScript, so this is a correctness requirement, not
    tidiness. terminal-notifier takes argv and needs none of it."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def notify_argv(title, message, which=None):
    """The exact command a desktop notification is — chosen, not run.

    Split from running it so both detectors' selftests can assert both branches
    and the AppleScript escaping without a notification ever appearing on
    the operator's screen. `which` is the seam for "is terminal-notifier installed".
    Both patterns are CLAUDE.md's, verbatim."""
    if (which or shutil.which)("terminal-notifier"):
        return ["terminal-notifier", "-title", title, "-message", message,
                "-sound", "default"]
    return ["osascript", "-e", 'display notification "%s" with title "%s"'
            % (osa_string(message), osa_string(title))]


#: Where the transports are configured. `$CC_COCKPIT_STATE/notify.json`:
#:
#:     {"discord_webhook": "https://discord.com/api/webhooks/...", "desktop": true}
#:
#: A FILE AND NOT AN ENV VAR, because the readers are a daemon thread and a
#: timer that nobody exports a shell into, and because the webhook URL is a
#: CREDENTIAL — anyone holding it can post to that channel. It belongs in a
#: 0600 file beside the token, not in a process environment that `ps` and every
#: child inherit. Nothing in this module ever prints it: `stem-notify --status`
#: says *configured*, never the value.
NOTIFY_CONFIG = "notify.json"


def notify_config(home=None):
    """The configured transports, or `{}`. Never raises.

    Absent, unreadable and malformed all mean the same thing — no transport was
    configured — because this is read on the notify path and that path must not
    be able to take the detector down. A typo in the JSON costs the
    notification, and `stem-notify --status` is where you find out."""
    path = os.path.join(home or state_home(), NOTIFY_CONFIG)
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def discord_payload(title, message):
    """One notification as Discord's webhook body. PURE.

    `content` and nothing else: no embeds, no username override, no avatar. The
    body is the thing the operator reads on a phone, and a two-line plain message is
    already the whole of it — an embed would add colour and a card and would
    still be the same sentence.

    `allowed_mentions` is emptied EXPLICITLY. A quoted ask carries arbitrary
    pane text, and pane text can contain `@everyone` — an agent's own output
    being able to ping a server is the shape of mistake that gets a bot
    removed. Discord's default is to honour mentions in content, so silence
    here would be the permissive choice."""
    body = "**%s**\n%s" % (title, message)
    return {"content": body[:1900],
            "allowed_mentions": {"parse": []}}


def notify_plan(title, message, which=None, config=None):
    """The deliveries one notification IS — chosen, not run. PURE.

    Same split as `notify_argv`, one layer up, and for the same reason: a test
    can assert every branch without a notification reaching a screen or a
    channel.

    THE DESKTOP BRANCH STAYS, AND IS STILL FIRST. `notify_argv` is correct on
    the Mac this was written on, and removing it to "clean up" would break the
    one platform where it works. What was wrong is that it was the ONLY branch:
    its two commands are `terminal-notifier` and `osascript`, both macOS-only,
    so on Linux and Windows `notify()` produced an argv that cannot run and
    `except OSError: pass` swallowed it. Measured 2026-09-25 on host-a
    (Windows) and fabric (Linux): both returned an `osascript` command with no
    `osascript` present. The rule AGENTS.md calls the one that justifies this
    project's existence had been silently dead on both machines the operator runs.

    `"desktop": false` opts the local notification out where a webhook already
    covers it, so a Mac does not get told twice for one ask."""
    cfg = notify_config() if config is None else (config or {})
    out = []
    if cfg.get("desktop", True):
        out.append(("argv", notify_argv(title, message, which=which)))
    hook = (cfg.get("discord_webhook") or "").strip()
    if hook:
        out.append(("webhook", hook, discord_payload(title, message)))
    return out


def post_json(url, payload, opener=None):
    """POST one JSON body. Returns True on a 2xx. NEVER RAISES.

    `opener` is the injection seam, so a selftest exercises this without a
    network: it is called with `(url, data, headers, timeout)`.

    Imported locally rather than at module scope because `_stem` is imported by
    every tool in `bin/`, including ones that never notify, and `urllib.request`
    pulls in ssl and http.client behind it. `stemd` already does the same for
    its own health probes."""
    import urllib.request
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "brainstem"}
    try:
        if opener is not None:
            return bool(opener(url, data, headers, 10))
        req = urllib.request.Request(url, data=data, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception:
        # Deliberately broader than the argv branch's `OSError`. urllib raises
        # URLError, HTTPError, ssl.SSLError, socket.timeout and http.client
        # exceptions, and enumerating them is a list that goes stale. The
        # finding is already on the bus by the time we get here, so the worst a
        # swallowed failure costs is the notification — and `--status` is how a
        # human sees that it is not arriving.
        return False


def notify(title, message, which=None, config=None, opener=None):
    """Fire one notification down every configured transport. Returns the argv.

    THE ONLY SIDE EFFECTS ON THIS PATH. Everything above it is pure, so a test
    that injects a recorder in place of this function cannot reach a real
    notification or a real channel by any route.

    Never raises: this runs unattended — on a timer in the sweep, on a daemon
    thread in stemd — and a missing notifier, a wedged one, or a Discord outage
    must not take the detector down with it. The finding is already on the bus
    by the time we get here (bus first, always).

    Still returns the argv rather than the plan: `stem-sweep` and `stemd` have
    asserted that shape since before there was a second transport, and widening
    the return value to make this docstring tidier would be a change to two
    callers' contracts for no caller's benefit."""
    argv = notify_argv(title, message, which=which)
    for delivery in notify_plan(title, message, which=which, config=config):
        if delivery[0] == "argv":
            try:
                subprocess.run(delivery[1], timeout=10,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,
                               **_hidden_win_kwargs())
            except (OSError, subprocess.SubprocessError):
                pass
        elif delivery[0] == "webhook":
            post_json(delivery[1], delivery[2], opener=opener)
    return argv


def silent_notice(row):
    """A finding row -> the (title, message) to notify, or None for silence.

    THE WHOLE DECISION, and PURE — no subprocess, no clock, no state. Both
    detectors call this on their own findings and act on the same answer, which
    is what makes "whoever detects, notifies" one rule rather than two
    implementations that agree today.

    CONDUCTOR-ONLY, by construction rather than by convention. Every other
    session's death is the Conductor's to judge, and the operator hears about it only
    if the Conductor decides they should. Widening NOTIFY_STATES, or this test, is
    how the crying-wolf disease comes back.

    Note this says nothing about *once*. That is `silent_findings`' transition
    record, which both detectors share through one state file — so a finding
    only ever reaches here on the pass that first saw it, no matter which
    detector was running at the time."""
    if row.get("session") != CONDUCTOR or row.get("pane") not in NOTIFY_STATES:
        return None
    # The MEASURED state leads, because that is the part the operator cannot get any
    # other way — `stalled` is a two-frame measurement, not a guess, and it
    # reads identically to `working` on screen.
    return NOTIFY_TITLE, ("%s: %s" % (row["pane"],
                                      silent_evidence(row) or "no detail"))[:NOTIFY_MAX]


# ----- rendered screen -> html -----------------------------------------------
#
# tmux has ALREADY run a terminal emulator over the pane. `capture-pane -pe`
# hands back the rendered screen with its SGR attributes intact, so turning it
# into HTML is a translation, not an emulation — no cursor addressing, no
# scroll regions, no resize protocol. See docs/history/web-README.md for why this
# is the right surface and xterm.js over the raw pipe-pane stream is not.

_ANSI16 = ["#414868", "#f7768e", "#9ece6a", "#e0af68", "#7aa2f7", "#bb9af7",
           "#7dcfff", "#a9b1d6", "#565f89", "#ff899d", "#b9f27c", "#ffc777",
           "#8db0ff", "#caa9fa", "#b4f9f8", "#c0caf5"]
_SGR_SPLIT = re.compile(r"(\x1b\[[0-9;]*m)")
_CSI_OTHER = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b.")


def _xterm256(n):
    if n < 16:
        return _ANSI16[n]
    if n < 232:
        n -= 16
        r, g, b = n // 36, (n % 36) // 6, n % 6
        lvl = [0, 95, 135, 175, 215, 255]
        return "#%02x%02x%02x" % (lvl[r], lvl[g], lvl[b])
    v = 8 + (n - 232) * 10
    return "#%02x%02x%02x" % (v, v, v)


def ansi_to_text(lines):
    """Rendered pane lines -> one string that keeps ONLY the SGR escapes.

    The same screen as ansi_to_html, for a page that builds its own DOM from it
    (the cockpit draws each run as a span whose text is textContent and whose
    colour is set through the CSSOM, so its Content-Security-Policy needs no
    inline style). Every escape that is not SGR is dropped, as there."""
    out = []
    for raw in lines:
        out.append("".join(part if part.startswith("\x1b[") and part.endswith("m")
                           else _CSI_OTHER.sub("", part)
                           for part in _SGR_SPLIT.split(raw or "")))
    return "\n".join(out)


def ansi_to_html(lines):
    """Rendered pane lines (with SGR escapes) -> one HTML string.

    Only SGR is honoured; every other escape is dropped, because the screen is
    already laid out and nothing else can change what it says."""
    out = []
    for raw in lines:
        fg = bg = None
        bold = dim = ital = under = rev = False
        open_span = False
        buf = []
        for part in _SGR_SPLIT.split(raw or ""):
            if part.startswith("\x1b[") and part.endswith("m"):
                codes = [c for c in part[2:-1].split(";")]
                i = 0
                while i < len(codes):
                    c = codes[i] or "0"
                    try:
                        n = int(c)
                    except ValueError:
                        i += 1
                        continue
                    if n == 0:
                        fg = bg = None
                        bold = dim = ital = under = rev = False
                    elif n == 1:
                        bold = True
                    elif n == 2:
                        dim = True
                    elif n == 3:
                        ital = True
                    elif n == 4:
                        under = True
                    elif n == 7:
                        rev = True
                    elif n == 22:
                        bold = dim = False
                    elif n == 23:
                        ital = False
                    elif n == 24:
                        under = False
                    elif n == 27:
                        rev = False
                    elif 30 <= n <= 37:
                        fg = _ANSI16[n - 30]
                    elif n == 39:
                        fg = None
                    elif 40 <= n <= 47:
                        bg = _ANSI16[n - 40]
                    elif n == 49:
                        bg = None
                    elif 90 <= n <= 97:
                        fg = _ANSI16[n - 90 + 8]
                    elif 100 <= n <= 107:
                        bg = _ANSI16[n - 100 + 8]
                    elif n in (38, 48) and i + 2 < len(codes) and codes[i + 1] == "5":
                        col = _xterm256(int(codes[i + 2] or 0))
                        if n == 38:
                            fg = col
                        else:
                            bg = col
                        i += 2
                    elif n in (38, 48) and i + 4 < len(codes) and codes[i + 1] == "2":
                        col = "#%02x%02x%02x" % tuple(int(codes[i + j] or 0)
                                                      for j in (2, 3, 4))
                        if n == 38:
                            fg = col
                        else:
                            bg = col
                        i += 4
                    i += 1
                if open_span:
                    buf.append("</span>")
                    open_span = False
                style = []
                f, b = (bg, fg) if rev else (fg, bg)
                if f:
                    style.append("color:%s" % f)
                if b:
                    style.append("background:%s" % b)
                if bold:
                    style.append("font-weight:600")
                if dim:
                    style.append("opacity:.55")
                if ital:
                    style.append("font-style:italic")
                if under:
                    style.append("text-decoration:underline")
                if style:
                    buf.append('<span style="%s">' % ";".join(style))
                    open_span = True
            else:
                text = _CSI_OTHER.sub("", part)
                buf.append(text.replace("&", "&amp;").replace("<", "&lt;")
                           .replace(">", "&gt;"))
        if open_span:
            buf.append("</span>")
        out.append("".join(buf))
    return "\n".join(out)


# ----- plans: session_autonomy and what a session is for ---------------------
#
# `plans/<session>.yml` is the durable state and the sessions' own files; the
# GUI is a view and an editor over exactly what the Conductor reads, not a
# parallel store. There is no yaml in the stdlib, so: a deliberately minimal
# reader for the shape CLAUDE.md documents, and a writer that only
# ever rewrites ONE scalar line in place. Reserialising a file the Conductor
# authors would be a good way to lose its notes.

AUTONOMY = ("dispatch", "confirm", "watch")
# THE PLAN VOCABULARY, NAMED ONCE. `schema/plan.schema.json` is the published
# contract and `read_plan` is the only thing that reads a plan, and until
# 2026-08-25 the two agreed by coincidence: the keys were string literals
# scattered through the parser, so adding one to the schema would have been
# silently ignored and adding one to the parser would have been forbidden by the
# schema's `additionalProperties: false` with nothing to say so. Declared here
# so `stemd --selftest` can compare the two, and so the parser cannot grow a key
# the contract has never heard of.
PLAN_TEXT_KEYS = ("goal", "notes")
# THE STATUS KEYS (2026-11-10, ruling S1): what is LIVE and IN PROGRESS
# for the project, read by Overview's status-cards.py every 5 min. Written ONLY
# by `stem-status set`, always as one JSON flow line each (JSON is YAML), so the
# minimal reader below can read them back exactly and nothing else is touched.
# The waiting-on section is not here: Overview computes it from the open asks.
STATUS_KEYS = ("live", "in_progress", "status_updated")
STATUS_LINE_MAX = 160
STATUS_ITEMS_MAX = 20
PLAN_KEYS = PLAN_TEXT_KEYS + ("on_deck", "autonomy") + STATUS_KEYS
_PLAN_SCALAR = re.compile(r"^(\s*)([a-z_]+)\s*:\s*(.*?)\s*$")


def _plan_scalar_text(val):
    """A plain or quoted YAML scalar, its inline comment removed. Autonomy
    only (read_plan and the observer); goal/notes keep their whole text.

    `autonomy: dispatch   # dispatch | confirm | watch` is the charter's own
    example, and it read as watch until katra 2026-09-27: the comment was part
    of the value. YAML's rule is that `#` opens a comment only after whitespace,
    and never inside quotes, so a quoted value keeps its `#` and a plain one
    loses everything from ` #` on. Anything left unrecognised still fails safe
    to watch in the caller."""
    val = val.strip()
    if val[:1] in ("'", '"'):
        # Malformed quoting fails closed (review G5-1): an unterminated quote,
        # or anything after the closing quote but whitespace + `#`, returns
        # the raw text, which is outside the vocabulary and so reads as watch.
        end = val.find(val[0], 1)
        if end < 0:
            return val
        rest = val[end + 1:]
        if rest and not re.match(r"\s+#", rest):
            return val
        return val[1:end]
    return re.split(r"\s#", val, 1)[0].strip()


def plan_path(session):
    return os.path.join(state_home(), "plans", "%s.yml" % session)


def read_plan(session):
    """{goal, notes, session_autonomy, on_deck[]} — absent file included.

    A deliberately small YAML subset, but it must handle what the Conductor
    ACTUALLY writes, which includes block scalars:

        on_deck:
          - |
            THE OPERATOR ANSWERED BOTH OPEN QUESTIONS...
            (several indented lines)
        notes: >
          folded text

    An earlier version read the `|` as the item and returned ["|", "|"], which
    is worse than failing — the GUI showed a plan that looked parsed and said
    nothing. Block scalars are the normal case here, not an edge one: the
    Conductor writes paragraphs into on_deck.

    `session_autonomy` is named in full on purpose. Three unrelated things in
    this codebase are called "autonomy" and exactly one of them is this one;
    see docs/history/OUTSIDE-THE-TERMINAL.md §4.1."""
    plan = {"session": session, "goal": "", "notes": "", "on_deck": [],
            "session_autonomy": "watch", "exists": False,
            "live": [], "in_progress": [], "status_updated": ""}
    try:
        with open(plan_path(session), "r", encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return plan                      # no plan file means watch. Never invent
    plan["exists"] = True                # autonomy a plan did not grant.

    lines = raw.splitlines()
    i, key = 0, None
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())

        def block(at, base):
            """Collect the lines indented deeper than `base`, dedented."""
            body, j = [], at
            while j < len(lines):
                nxt = lines[j]
                if not nxt.strip():
                    body.append("")
                    j += 1
                    continue
                if (len(nxt) - len(nxt.lstrip())) <= base:
                    break
                body.append(nxt.strip())
                j += 1
            while body and not body[-1]:
                body.pop()
            return " ".join(x for x in body if x), j

        m = re.match(r"^\s*-\s*(.*)$", line)
        if m and key == "on_deck":
            val = m.group(1).strip()
            if val in ("|", ">", "|-", ">-"):
                text, i = block(i + 1, indent)
                plan["on_deck"].append(text)
            else:
                plan["on_deck"].append(val.strip('"\''))
                i += 1
            continue

        m = _PLAN_SCALAR.match(line)
        if m:
            _, key, val = m.groups()
            val = val.strip()
            if key in STATUS_KEYS and indent == 0:
                # stem-status set writes one JSON flow line; anything else (a
                # hand-written block) reads as absent rather than guessed at.
                try:
                    got = json.loads(val)
                    plan[key] = status_value(key, got)
                except ValueError:
                    pass
                i += 1
                continue
            if val in ("|", ">", "|-", ">-"):
                text, i = block(i + 1, indent)
                if key in PLAN_TEXT_KEYS:
                    plan[key] = text
                continue
            if key in PLAN_TEXT_KEYS:
                # goal/notes are hand-written prose: `land PR #12 today` is the
                # whole text, so the comment rule stops at autonomy (review G5-2)
                plan[key] = val.strip('"\'')
            elif key == "autonomy":
                val = _plan_scalar_text(val)
                if val in AUTONOMY:
                    plan["session_autonomy"] = val
        i += 1
    return plan


def _status_line(text, what):
    if not isinstance(text, str):
        raise ValueError("%s must be text" % what)
    t = text.strip()
    if not t:
        raise ValueError("%s is empty" % what)
    if len(t) > STATUS_LINE_MAX:
        raise ValueError("%s is over %d characters" % (what, STATUS_LINE_MAX))
    if any(ord(c) < 32 or ord(c) == 127 for c in t):
        raise ValueError("%s must be one line with no control characters" % what)
    if any(0xD800 <= ord(c) <= 0xDFFF for c in t):
        raise ValueError("%s is not valid text (a byte that is not UTF-8)" % what)
    return t


def parse_progress(text):
    """`3/7` -> {done: 3, total: 7}; `40%` -> {pct: 40}. ValueError otherwise."""
    t = (text or "").strip()
    m = re.match(r"^(\d{1,6})\s*/\s*(\d{1,6})$", t)
    if m:
        done, total = int(m.group(1)), int(m.group(2))
        if total < 1 or done > total:
            raise ValueError("progress %s: need 0 <= done <= total and total >= 1" % t)
        return {"done": done, "total": total}
    m = re.match(r"^(\d{1,3})\s*%$", t)
    if m and int(m.group(1)) <= 100:
        return {"pct": int(m.group(1))}
    raise ValueError("progress must be N/M or P%% (0-100), not %r" % t)


def status_value(key, value):
    """Validate one status key's value into the exact shape Overview reads
    (review S1): live = [str]; in_progress = [{text, progress?}] with progress
    {done, total} or {pct}; status_updated = ISO-8601 UTC. ValueError if not."""
    if key == "status_updated":
        if not isinstance(value, str) or \
                not re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", value):
            raise ValueError("status_updated must be ISO-8601 UTC")
        return value
    if not isinstance(value, list) or len(value) > STATUS_ITEMS_MAX:
        raise ValueError("%s must be a list of at most %d" % (key, STATUS_ITEMS_MAX))
    if key == "live":
        return [_status_line(v, "a live line") for v in value]
    out = []
    for v in value:
        if not isinstance(v, dict) or set(v) - {"text", "progress"}:
            raise ValueError("an in_progress item is {text, progress?}")
        item = {"text": _status_line(v.get("text"), "an in_progress line")}
        pr = v.get("progress")
        if pr is not None:
            if isinstance(pr, dict) and set(pr) == {"done", "total"} \
                    and all(type(pr[k]) is int for k in pr):
                item["progress"] = parse_progress("%d/%d" % (pr["done"], pr["total"]))
            elif isinstance(pr, dict) and set(pr) == {"pct"} and type(pr["pct"]) is int:
                item["progress"] = parse_progress("%d%%" % pr["pct"])
            else:
                raise ValueError("progress is {done, total} or {pct}")
        out.append(item)
    return out


def write_plan_status(session, live=None, in_progress=None, now=None):
    """Set the status keys in plans/<session>.yml and stamp status_updated.

    `live` / `in_progress` of None leave that key exactly as it is. ONLY the
    top-level blocks of the keys being written are replaced; every other line —
    the Conductor's goal, notes, on_deck and autonomy — is kept byte for byte.
    Validated first, so a refusal writes nothing. Returns the written values."""
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", session or ""):
        raise ValueError("bad session name %r" % session)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now or time.time()))
    new = {"status_updated": stamp}
    if live is not None:
        new["live"] = status_value("live", live)
    if in_progress is not None:
        new["in_progress"] = status_value("in_progress", in_progress)
    path = plan_path(session)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "a", encoding="utf-8", newline="") as lk:
        _flock.lock_ex(lk)
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
            mode = os.stat(path).st_mode & 0o777
        except FileNotFoundError:
            lines, mode = [], None
        kept, i = [], 0
        head = re.compile(r"^(%s)\s*:" % "|".join(new))
        while i < len(lines):
            if head.match(lines[i]):                 # a top-level key we replace
                i += 1
                while i < len(lines) and (lines[i][:1] in (" ", "\t", "-") or not lines[i].strip()):
                    if not lines[i].strip():         # a blank line ends the block only
                        j = i                        # if what follows is not part of it
                        while j < len(lines) and not lines[j].strip():
                            j += 1
                        if j >= len(lines) or lines[j][:1] not in (" ", "\t", "-"):
                            break
                    i += 1
                continue
            kept.append(lines[i])
            i += 1
        while kept and not kept[-1].strip():
            kept.pop()
        for k in STATUS_KEYS:
            if k in new:
                # ensure_ascii (review R1): a C1 control or a noncharacter
                # written raw makes PyYAML refuse the WHOLE plan; \uXXXX
                # escapes are valid YAML double-quoted escapes and round-trip.
                kept.append("%s: %s" % (k, json.dumps(new[k], ensure_ascii=True)))
        tmp = path + ".tmp.%d" % os.getpid()
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(kept) + "\n")
            if mode is not None:
                os.chmod(tmp, mode)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)          # a failed write leaves no .tmp behind
    return new


def write_session_autonomy(session, value):
    """Set ONLY the `autonomy:` line. (ok, why).

    A targeted line edit rather than a reserialise: everything else in that
    file was written by the Conductor and is not ours to reformat."""
    if value not in AUTONOMY:
        return False, "autonomy must be one of %s" % ", ".join(AUTONOMY)
    path = plan_path(session)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError:
            lines = []
        done = False
        for i, line in enumerate(lines):
            m = _PLAN_SCALAR.match(line)
            if m and m.group(2) == "autonomy":
                lines[i] = "%sautonomy: %s" % (m.group(1), value)
                done = True
                break
        if not done:
            lines.append("autonomy: %s" % value)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(lines).rstrip("\n") + "\n")
        os.replace(tmp, path)
        return True, "session_autonomy = %s" % value
    except OSError as e:
        return False, str(e)


def ledger_text():
    """The Conductor's `what is waiting on the operator` file, verbatim. READ ONLY —
    deciding what belongs in here is the Conductor's job and the GUI does not
    get to have an opinion about it."""
    try:
        with open(os.path.join(state_home(), "ledger.md"), "r",
                  encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


# ----- the conversation, from where it actually lives -------------------------
#
# THE PANE IS THE WRONG SOURCE FOR HISTORY, and not by a little. Claude Code
# runs in the terminal's ALTERNATE SCREEN BUFFER, and tmux keeps no scrollback
# for that buffer at all — `history_size` is 0, permanently, by design. So
# `capture-pane -S -2000` returns exactly the rows that are on screen and not
# one line more: measured 2026-08-16 as 52 lines against a 52-row pane. The
# cockpit's "scroll back through the conversation" was never going to work, and
# no depth argument was ever going to fix it. That is a property of where we
# were reading, not a bug in how much we asked for.
#
# The conversation itself is written, structured and complete, to
# ~/.claude/projects/<slug>/<session-uuid>.jsonl — every turn, with prose,
# thinking, tool calls and results as separate records. That is the source.
#
# The cost, stated: this is an undocumented file format with a `version` field
# and no compatibility promise (2.1.233 today). So everything below reads
# defensively — unknown record types are skipped rather than guessed at, a
# malformed line is skipped rather than fatal, and the rendered pane view stays
# exactly where it was as the always-true fallback. If Anthropic reshapes the
# file the conversation view degrades; the cockpit does not.

CLAUDE_PROJECTS = "~/.claude/projects"

# Records that are not conversation: editor bookkeeping, mode flips, the
# generated title. Listed rather than inferred, so a new type shows up as
# "unknown" and gets looked at instead of being silently rendered.
TRANSCRIPT_SKIP = {"file-history-snapshot", "file-history-delta", "mode",
                   "permission-mode", "last-prompt", "ai-title",
                   "queue-operation", "attachment", "summary"}


def project_slug(cwd):
    """`/Users/you/workspace/getvect` -> `-Users-you-workspace-getvect`.

    Verified against the real directory names rather than assumed: Claude Code
    replaces every `/` with `-`, leading slash included."""
    return (cwd or "").rstrip("/").replace("/", "-") or "-"


def transcript_dir(cwd):
    return os.path.join(os.path.expanduser(CLAUDE_PROJECTS), project_slug(cwd))


def session_cwd(session, wins=None, panes=None):
    """The directory this tmux session's AGENT is in, which is the one Claude
    Code was started in and therefore the one its slug is built from.

    Through `agent_target`, so the lookup follows the pane. A session whose
    composer perch borrowed away still has its windows, and asking one of those
    reads the cwd of the shell left standing in it — the same hollowed-out
    answer 0ffc2d5 fixed everywhere else and flagged here."""
    wins = wins if wins is not None else list_windows()
    tgt = agent_target(session, wins, panes) if wins else None
    if tgt is None:
        return ""
    rc, out = tmux(["display-message", "-p", "-t", tgt, "#{pane_current_path}"])
    return out.strip() if rc == 0 else ""


def session_uuid(session, wins=None, panes=None):
    """The Claude session id stamped on the window by cc-flag.sh, or "".

    EXACTNESS, WHEN IT IS AVAILABLE. A project directory holds one JSONL per
    session ever run in that cwd, and more than one can be live at once — the
    conductor and a working session frequently share a repo. Picking the newest
    file would then show the WRONG conversation, confidently, which is worse
    than showing none. The stamp removes the guess; the fallback below is used
    only until a session's next hook fires, and says so.

    Through `agent_target` for the same reason as `session_cwd`, and the change
    of window is the POINT, not a side effect: `-w` resolves a pane target to
    the window the pane is in NOW, which is the hosting window while perch has
    it — and that is where cc-flag.sh stamps, since it reads `#{window_id}`
    off `$TMUX_PANE` and sets the option there. Following the pane and
    following the stamp are the same move.

    A caveat the stamp cannot answer, recorded here rather than papered over:
    these are WINDOW options, and perch composes several borrowed panes into
    ONE window. Two agents hosted side by side therefore write this option over
    each other, and nothing in a window option says which of them won. It is
    exact when a window holds one agent, which is every case except a composed
    workspace."""
    wins = wins if wins is not None else list_windows()
    tgt = agent_target(session, wins, panes) if wins else None
    if tgt is None:
        return ""
    rc, out = tmux(["show-options", "-wqv", "-t", tgt, "@cc_session_id"])
    return out.strip() if rc == 0 else ""


def _agent_pids(session, wins=None, panes=None):
    """The agent pane's pid, then its direct children, as strings; [] when
    the pane cannot be found. Linux /proc for the children only."""
    wins = wins if wins is not None else list_windows()
    tgt = agent_target(session, wins, panes) if wins else None
    if tgt is None:
        return []
    rc, out = tmux(["display-message", "-p", "-t", tgt, "#{pane_pid}"])
    pid = out.strip() if rc == 0 else ""
    if not pid.isdigit():
        return []
    pids = [pid]
    try:
        for task in os.listdir("/proc/%s/task" % pid):
            with open("/proc/%s/task/%s/children" % (pid, task)) as f:
                pids += f.read().split()
    except OSError:
        pass
    return pids


def _session_uuid_by_pid(session, wins=None, panes=None):
    """The sessionId Claude Code records for the agent pane's process, or "".

    The pane's own pid first (claude launched as the pane command), then its
    direct children (claude started from a shell). Linux /proc only; anywhere
    else this is "" and the caller falls back as before."""
    pids = _agent_pids(session, wins, panes)
    return uuid_from_session_dirs(pids, account_config_dirs()) if pids else ""


def account_config_dirs():
    """The Claude config folders a lane may run from: the default ~/.claude
    first, then each account's config_dir from accounts.json, in its order.
    ONLY the map, never a glob such as ~/.claude* (review L1): a folder no
    account names is never read. No usable map = the default folder alone."""
    out = [os.path.join(os.path.expanduser("~"), ".claude")]
    try:
        import _stem_accounts as A
        cfg, _ = A.load_config(state_home())
    except Exception:  # noqa: BLE001 -- attribution must never break a view
        cfg = None
    for d in ((cfg or {}).get("dirs") or {}).values():
        if d not in out:
            out.append(d)
    return out


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _proc_start_windows(pid, k32=None):
    """Windows: the process CREATION TIME as the decimal string of its 64-bit FILETIME (100 ns ticks since 1601-01-01), from
    GetProcessTimes. MEASURED on a real Windows machine as exactly what Claude Code writes as `procStart` (tools/procstart_probe.py,
    gb d6f5b86: a decimal string, equal to the creation FILETIME; not epoch ms or seconds, which `startedAt` is). Compared as an
    exact string. "" when the process cannot be opened or its times cannot be read. `k32` is kernel32 (injected by the tests off Windows)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid <= 0:
        return ""
    import ctypes
    from ctypes import wintypes
    if k32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
            return ""
        return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        k32.CloseHandle(handle)


def proc_start(pid):
    """The process's start time as the string Claude Code records as procStart. Linux: /proc/<pid>/stat field 22, clock ticks since
    boot (measured equal on fabric 2026-11-09). Windows: the creation FILETIME (see _proc_start_windows). macOS: not measured, so "":
    nothing is guessed there. "" when unreadable. Not cmdline, not environ."""
    if os.name == "nt":
        return _proc_start_windows(pid)
    try:
        with open("/proc/%s/stat" % pid) as f:
            st = f.read()
        return st[st.rindex(")") + 2:].split()[19]
    except (OSError, ValueError, IndexError):
        return ""


def uuid_from_session_dirs(pids, dirs, start=proc_start):
    """The sessionId for the first of PIDS that has a record in a config
    folder's sessions/, or "". pids are unique at any one moment, so the first
    hit is the right one. Per review L2: only `<pid>.json` is opened (never a
    sibling *.key), only sessionId is taken and it must be a uuid; L3: the
    record's procStart must equal the live process's start time, so a reused
    pid cannot misattribute. A record with no procStart is no match."""
    for p in pids:
        if not str(p).isdigit():
            continue
        live = None
        for d in dirs:
            try:
                # O_NOFOLLOW: a <pid>.json that is a symlink (to a *.key, say)
                # is never followed (L2)
                fd = os.open(os.path.join(d, "sessions", "%s.json" % p),
                             os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                with os.fdopen(fd, encoding="utf-8") as f:
                    rec = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(rec, dict):
                continue
            if live is None:
                live = start(p)
            ps = rec.get("procStart")
            if not live or not isinstance(ps, (str, int)) or str(ps) != live:
                continue
            uid = str(rec.get("sessionId") or "")
            if re.match(r"^[0-9a-fA-F-]{36}$", uid):
                return uid
    return ""


_UUID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PID_JSON_RE = re.compile(r"^[0-9]{1,10}\.json$")


def _read_session_record(d, name):
    """One sessions/<pid>.json as a dict, or None. O_NOFOLLOW, as in
    uuid_from_session_dirs (review L2): a symlinked record is never read."""
    try:
        fd = os.open(os.path.join(d, "sessions", name),
                     os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def _record_is_live(rec, pid, start):
    """L3: the record's procStart equals the live process's start, so a dead
    pid (start "") or a reused one never matches."""
    live = start(pid)
    ps = rec.get("procStart")
    return bool(live) and isinstance(ps, (str, int)) and not isinstance(ps, bool) \
        and str(ps) == live


def parked_job_from_session_dirs(pids, dirs, start=proc_start):
    """(jobId, sessionId, config dir) of the LIVE background job that the
    first of PIDS fronts, or None.

    A Claude Code interactive client can be PARKED on a background job: its
    sessions/<pid>.json carries `parkedJobId: X`, and the job's own record
    (`kind: "bg"`, `jobId: X`) carries the sessionId the conversation is
    really written to. Typing into the pane reaches the job (measured on
    2026-11-30: the pane took a turn while only the job's transcript
    grew), so the job's transcript IS this pane's conversation, and the
    client's own sessionId and @cc_session_id stamp are stale.

    Same reading rules as uuid_from_session_dirs: only `<digits>.json`, never
    a symlink, only the id fields, and both records must pass the procStart
    check, so a dead or reused job pid is no match (the caller then falls
    back unchanged)."""
    front = None
    for p in pids:
        if not str(p).isdigit():
            continue
        for d in dirs:
            rec = _read_session_record(d, "%s.json" % p)
            if rec is not None and _record_is_live(rec, str(p), start):
                front = rec
                break
        if front is not None:
            break
    if front is None:
        return None
    job = front.get("parkedJobId")
    if not isinstance(job, str) or not _JOB_ID_RE.match(job):
        return None
    for d in dirs:
        try:
            names = sorted(os.listdir(os.path.join(d, "sessions")))
        except OSError:
            continue
        for name in names:
            if not _PID_JSON_RE.match(name):
                continue
            rec = _read_session_record(d, name)
            if rec is None or rec.get("kind") != "bg" or rec.get("jobId") != job:
                continue
            pid = name[:-len(".json")]
            if str(rec.get("pid")) != pid or not _record_is_live(rec, pid, start):
                continue
            uid = str(rec.get("sessionId") or "")
            if _UUID_RE.match(uid):
                return job, uid, d
    return None


def parked_job(session, wins=None, panes=None):
    """parked_job_from_session_dirs for a session's agent pane, or None."""
    pids = _agent_pids(session, wins, panes)
    return parked_job_from_session_dirs(pids, account_config_dirs()) if pids else None


def transcript_path(session, wins=None, panes=None):
    """(path, how) — how is 'parked', 'stamp' or 'pid' (exact), 'newest' (a
    guess) or ''.

    The caller is told WHICH, because a guess that cannot be distinguished from
    a measurement is the failure this repo keeps rediscovering."""
    wins = wins if wins is not None else list_windows()
    panes = panes if panes is not None else (list_panes() if wins else [])
    cwd = session_cwd(session, wins, panes)
    if not cwd:
        return "", ""
    d = transcript_dir(cwd)
    # PARKED FIRST, BEFORE THE STAMP: a client parked on a background job
    # still carries its own (stale) @cc_session_id stamp, and the live
    # conversation is in the job's transcript. On 2026-11-30 the Cockpit
    # showed the Conductor's stale a2a00566 while the turns went to the job.
    job = parked_job(session, wins, panes)
    if job:
        _, juid, jdir = job
        for base in (d, os.path.join(jdir, "projects", project_slug(cwd))):
            p = os.path.join(base, juid + ".jsonl")
            if os.path.exists(p):
                return p, "parked"
    uid = session_uuid(session, wins, panes)
    if uid:
        p = os.path.join(d, uid + ".jsonl")
        if os.path.exists(p):
            return p, "stamp"
    # NO STAMP: ASK CLAUDE CODE WHICH CONVERSATION THAT PROCESS IS IN. It keeps
    # <config dir>/sessions/<pid>.json with the live sessionId (it follows a
    # /clear). The stamp comes from a hook, and a machine with no hooks
    # installed — fabric, 2026-10-06 — had every window on the directory
    # guess, which showed the Conductor's chat as whichever other session last
    # wrote in the same cwd. That is a different conversation, not a stale one.
    uid = _session_uuid_by_pid(session, wins, panes)
    if uid:
        p = os.path.join(d, uid + ".jsonl")
        if os.path.exists(p):
            return p, "pid"
    try:
        names = [n for n in os.listdir(d) if n.endswith(".jsonl")]
    except OSError:
        return "", ""
    if not names:
        return "", ""
    newest = max(names, key=lambda n: os.path.getmtime(os.path.join(d, n)))
    return os.path.join(d, newest), "newest"


# THE CONTEXT SIZE OF A SESSION (fix A on the operator's card 20261111-691dc3). Every
# Conductor turn re-reads its whole context, and on 2026-11-11 that drifted to
# ~560k. stemd rotates the Conductor past ROTATE_AT, so it has to know the
# size. It comes from the LAST assistant record's `usage` in the transcript
# tail: integers only, never prose, and only from a transcript located
# exactly (the pane's stamp, or Claude Code's sessions/<pid>.json). A
# directory guess ('newest') may be another session's chat, so it measures
# nothing. Sidechain (subagent) records are not the session's own context.
# The review's conditions (REVIEW-brainstem-conductor-cost-A-B-C-design-2026-11-12):
# the Conductor only, through the unchanged locator, a BOUNDED read (CTX_TAIL
# lines and at most CTX_READ_MAX bytes, so one huge line cannot stall stemd),
# only the integer leaves, and every failure is None (no rotate).
CTX_TAIL = 60
# The locator results that name a transcript exactly. 'newest' is a guess.
EXACT_HOWS = ("parked", "stamp", "pid")
CTX_READ_MAX = 4 * 1024 * 1024
CTX_USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def _ctx_tail(path, limit=CTX_TAIL, cap=None):
    """The last `limit` COMPLETE lines within the last `cap` bytes of `path`
    (CTX_READ_MAX, read at call time). A line that starts before the cap is
    cut off, never read whole."""
    cap = CTX_READ_MAX if cap is None else cap
    try:
        with open(path, "rb") as f:
            end = f.seek(0, os.SEEK_END)
            start = max(0, end - cap)
            f.seek(start)
            data = f.read(end - start)
    except OSError:
        return []
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]           # the first piece began before the cap
    return [l for l in lines if l.strip()][-limit:]


def context_tokens(session, wins=None, panes=None, locate=None):
    """The session's context in tokens, or None when it cannot be measured."""
    path, how = (locate or transcript_path)(session, wins, panes)
    if not path or how not in EXACT_HOWS:
        return None
    lines = _ctx_tail(path)
    for raw in reversed(lines):
        try:
            r = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(r, dict) or r.get("type") != "assistant" \
                or r.get("isSidechain"):
            continue
        m = r.get("message")
        u = m.get("usage") if isinstance(m, dict) else None
        if not isinstance(u, dict):
            continue
        n = 0
        for k in CTX_USAGE_KEYS:
            v = u.get(k)
            if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                n += v
        return n
    return None


def _tail_lines(path, limit, before=None):
    """The last `limit` lines ending before byte offset `before`.

    Read BACKWARDS in chunks. These files reach 85MB — the largest on this
    machine today — and the conversation view asks for the tail on every open,
    so reading the whole file to take the end of it is not an option."""
    out, buf = [], b""
    try:
        with open(path, "rb") as f:
            end = f.seek(0, os.SEEK_END) if before is None else before
            end = max(0, min(end, os.path.getsize(path)))
            pos = end
            while pos > 0 and len(out) <= limit:
                step = min(65536, pos)
                pos -= step
                f.seek(pos)
                buf = f.read(step) + buf
                parts = buf.split(b"\n")
                buf = parts.pop(0)          # may be a partial line; keep it
                out = parts + out
                if pos == 0:
                    out = [buf] + out
                    buf = b""
    except OSError:
        return [], 0
    out = [l for l in out if l.strip()]
    kept = out[-limit:] if limit else out
    # Where a caller should ask from next to page further back: the offset of
    # the first line we returned.
    consumed = sum(len(l) + 1 for l in out[len(out) - len(kept):])
    return kept, max(0, end - consumed)


def _parts(content):
    """Claude's message content -> a flat list this GUI can render."""
    if isinstance(content, str):
        return [{"kind": "text", "text": content}] if content.strip() else []
    if not isinstance(content, list):
        return []
    out = []
    for p in content:
        if not isinstance(p, dict):
            continue
        t = p.get("type")
        if t == "text" and (p.get("text") or "").strip():
            out.append({"kind": "text", "text": p["text"]})
        elif t == "thinking" and (p.get("thinking") or "").strip():
            out.append({"kind": "thinking", "text": p["thinking"]})
        elif t == "tool_use":
            inp = p.get("input") or {}
            # One line that says what it DID — a command, a path, a pattern —
            # rather than the whole argument blob.
            gist = ""
            for k in ("command", "file_path", "pattern", "path", "url",
                      "description", "prompt", "query"):
                if isinstance(inp.get(k), str) and inp[k].strip():
                    gist = inp[k]
                    break
            out.append({"kind": "tool", "name": p.get("name") or "tool",
                        "text": gist[:400]})
        elif t == "tool_result":
            c = p.get("content")
            if isinstance(c, list):
                c = " ".join(x.get("text", "") for x in c
                             if isinstance(x, dict) and x.get("type") == "text")
            txt = (c if isinstance(c, str) else "")
            out.append({"kind": "result", "text": txt[:2000],
                        "error": bool(p.get("is_error"))})
    return out


def read_transcript(session, limit=120, before=None, wins=None):
    """The conversation, newest last, as records a renderer can lay out.

    Sidechains (subagent conversations, `isSidechain: true`) are left out: they
    are a different conversation that happens to share a file, and interleaving
    them reads as the main thread saying things it never said."""
    path, how = transcript_path(session, wins)
    if not path:
        return {"session": session, "turns": [], "source": "", "how": "",
                "why": "no transcript found for this session's directory"}
    lines, nxt = _tail_lines(path, max(1, min(2000, int(limit or 120))), before)
    turns, skipped = [], 0
    for raw in lines:
        try:
            d = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            skipped += 1
            continue
        if not isinstance(d, dict):
            skipped += 1
            continue
        t = d.get("type")
        if t in TRANSCRIPT_SKIP:
            continue
        if d.get("isSidechain"):
            continue
        if t not in ("user", "assistant", "system"):
            skipped += 1
            continue
        m = d.get("message")
        if t == "system":
            body = d.get("content") or d.get("message") or ""
            if not isinstance(body, str) or not body.strip():
                continue
            turns.append({"role": "system", "ts": d.get("timestamp") or "",
                          "parts": [{"kind": "text", "text": body[:2000]}]})
            continue
        if not isinstance(m, dict):
            skipped += 1
            continue
        parts = _parts(m.get("content"))
        if not parts:
            continue
        turns.append({"role": m.get("role") or t, "ts": d.get("timestamp") or "",
                      "parts": parts})
    # The job a parked front end delivers to, named so a page can say so. Only
    # the jobId (an id, never a path or prose); "" when not parked.
    job = ""
    if how == "parked":
        pj = parked_job(session, wins)
        job = pj[0] if pj else ""
    return {"session": session, "turns": turns, "source": path, "how": how,
            "job": job, "more": nxt if nxt > 0 else 0, "skipped": skipped,
            "why": ("this pane is a front end parked on a background job; resolved "
                    "to the job's own transcript through its sessions/ record"
                    if how == "parked" else
                    "resolved by the @cc_session_id stamp" if how == "stamp" else
                    "resolved by the pane's process in its config folder's sessions/"
                    if how == "pid" else
                    "NO @cc_session_id stamp on this window yet — this is the "
                    "newest transcript in that directory, which is a guess when "
                    "more than one session shares a cwd. It becomes exact after "
                    "this session's next hook fires.")}


# ----- katra: the work axis, READ ONLY ---------------------------------------
#
# TWO AXES, AND THEY ANSWER DIFFERENT QUESTIONS. `stem-status` and /api/fleet
# report what the PROCESSES are doing — working, idle, wedged, asking. That is a
# measurement of a tmux pane and it says nothing about whether the work is
# progressing. katra is the other axis: what the work MEANS and where it stands,
# per repo, committed, written by the session that did it.
#
# THE COCKPIT IS A KATRA CLIENT AND NEVER A KATRA AUTHOR. Nothing in this
# module writes: no task creation, no reconcile, no append, no stamp. katra is a
# project's committed record of itself, and the cockpit authoring it would make
# the attention layer the author of the work's history. Where a task needs
# creating, the Conductor dispatches an instruction to the session and the
# session writes it in its own repo. See docs/history/KATRA.md.
#
# ABSENT IS NOT ZERO. A session with no katra reports `present: false` with a
# reason. Rendering it as "0 tasks, 0 drafts" would put a confident measurement
# where there is no instrument at all — the same class of error as a fabricated
# fleet reading, and this repo has paid for that one twice.

KATRA_REGISTRY = "~/.config/katra/registry.yml"
KATRA_TTL = 20.0                 # seconds; the work axis moves in minutes
_KATRA_CACHE = {}


def katra_registry():
    """The katra directories katra itself knows about.

    READ FROM ITS REGISTRY, NOT GUESSED FROM THE REPO. The directory is called
    `katra/` in twelve of the fourteen registered projects and `devlog/` in
    gta-vr and skyhawk, so a hardcoded `<repo>/katra` would silently report
    those two as having no katra at all. This is a flat YAML list of paths, so
    it is read as one rather than parsed as YAML."""
    out = []
    try:
        with open(os.path.expanduser(KATRA_REGISTRY), "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("- "):
                    p = line[2:].strip().strip('"\'')
                    if p:
                        out.append(p)
    except OSError:
        return []
    return out


def katra_for(cwd, registry=None):
    """The registered katra dir belonging to this working directory, or "".

    Matches the katra whose parent is a prefix of `cwd`, longest first, so a
    session sitting in a subdirectory of a repo still finds it and a nested repo
    prefers its own."""
    if not cwd:
        return ""
    cwd = os.path.realpath(cwd)
    best = ""
    for k in (registry if registry is not None else katra_registry()):
        repo = os.path.dirname(os.path.realpath(k))
        if cwd == repo or cwd.startswith(repo + os.sep):
            if len(repo) > len(best or ""):
                best = repo
                found = k
    return found if best else ""


def _front_matter(path, keys):
    """The `--- … ---` head of a katra markdown file, for a few known keys.

    A deliberately small reader: `key: value` at the top level, quotes stripped,
    everything else ignored. It is not a YAML parser and must not become one —
    see KATRA.md on why reading these files at all is a compromise."""
    out = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            if f.readline().strip() != "---":
                return out
            for _ in range(60):
                line = f.readline()
                if not line or line.strip() == "---":
                    break
                if line.startswith((" ", "\t", "-")) or ":" not in line:
                    continue
                k, _, v = line.partition(":")
                k = k.strip()
                if k in keys:
                    out[k] = v.strip().strip("'\"")
    except OSError:
        return out
    return out


def katra_hub(timeout=8.0, ttl=KATRA_TTL, now=None):
    """katra's OWN counts, per registered project: {katra_path: {...}}.

    USE KATRA'S AGGREGATION, DO NOT REBUILD IT. `katra hub list` already walks
    every registered project and prints entries/drafts/doing per line, and its
    numbers are the definition — anything computed here is at best a second
    implementation that agrees until it doesn't.

    It did not agree, within an hour of being written: counting a draft as "an
    entry with no `hash:`" reported 10 drafts for getvect where katra reported
    0, because an entry stamped with SEVERAL commits carries `hashes:` as a
    list instead. The rule was right for single-commit entries and silently
    wrong for the rest. That is the whole argument for this function.

    One subprocess for the whole fleet rather than one per session."""
    now = now or time.time()
    hit = _KATRA_CACHE.get("::hub")
    if hit and now - hit[0] < ttl:
        return hit[1]
    out = {}
    exe = shutil.which("katra")
    if exe:
        try:
            p = subprocess.run([exe, "hub", "list"], capture_output=True,
                               text=True, timeout=timeout,
                               **_hidden_win_kwargs())
            for line in (p.stdout or "").splitlines():
                m = re.match(r"^(.*?)\s+(/\S+)\s+\((\d+)\s+entries,\s*(\d+)\s+drafts,"
                             r"\s*(\d+)\s+doing\)\s*$", line)
                if m:
                    out[os.path.realpath(m.group(2))] = {
                        "name": m.group(1).strip(), "entries": int(m.group(3)),
                        "drafts": int(m.group(4)), "doing": int(m.group(5))}
        except (OSError, subprocess.SubprocessError):
            out = {}
    _KATRA_CACHE["::hub"] = (now, out)
    return out


def katra_check(repo, timeout=4.0):
    """Would katra's own commit gate refuse right now? (verdict, detail)

    KATRA'S IMPLEMENTATION, NOT A COPY OF ITS RULE. `katra check` exits non-zero
    when code is staged with no active draft, and its exit code is the only
    machine-readable interface katra exposes — no subcommand takes --json. So
    this shells out and reads the status rather than recomputing "is code staged
    and is there a draft", which would be a second implementation of a rule the
    cockpit does not own and could not keep in step."""
    exe = shutil.which("katra")
    if not exe:
        return "unknown", "katra is not on PATH"
    try:
        p = subprocess.run([exe, "check"], cwd=repo, capture_output=True,
                           text=True, timeout=timeout,
                           **_hidden_win_kwargs())
    except (OSError, subprocess.SubprocessError) as e:
        return "unknown", str(e)
    detail = (p.stdout or p.stderr or "").strip().splitlines()
    return ("ok" if p.returncode == 0 else "would-fail"), (detail[0] if detail else "")


def read_work(session, cwd=None, wins=None, now=None, ttl=KATRA_TTL):
    """The work axis for one session. Read-only, cached, never fatal."""
    now = now or time.time()
    hit = _KATRA_CACHE.get(session)
    if hit and now - hit[0] < ttl:
        return hit[1]
    out = _read_work_uncached(session, cwd=cwd, wins=wins)
    _KATRA_CACHE[session] = (now, out)
    return out


def _read_work_uncached(session, cwd=None, wins=None):
    blank = {"session": session, "present": False, "katra": "", "name": "",
             "tasks": {"doing": [], "todo": 0, "done": 0, "total": 0},
             "drafts": [], "entries": 0, "reconcile": None, "gate": "unknown",
             "why": ""}
    cwd = cwd if cwd is not None else session_cwd(session, wins)
    if not cwd:
        return dict(blank, why="no working directory for this session")
    kdir = katra_for(cwd)
    if not kdir or not os.path.isdir(kdir):
        return dict(blank, why="no katra registered for %s" % cwd)
    repo = os.path.dirname(kdir)
    out = dict(blank, present=True, katra=kdir)
    out["name"] = _front_matter(os.path.join(kdir, "config.yml"),
                                {"name", "title"}).get("name", "") \
        or os.path.basename(repo)

    # -- tasks. `status` is todo | doing | done.
    tdir = os.path.join(kdir, "tasks")
    doing, todo, done = [], 0, 0
    try:
        names = sorted(os.listdir(tdir))
    except OSError:
        names = []
    for n in names:
        if not n.endswith(".md"):
            continue
        fm = _front_matter(os.path.join(tdir, n),
                           {"title", "status", "epic", "effort", "summary"})
        st = (fm.get("status") or "").lower()
        if st == "doing":
            doing.append({"slug": n[:-3], "title": fm.get("title", n[:-3]),
                          "epic": fm.get("epic", ""), "effort": fm.get("effort", "")})
        elif st == "done":
            done += 1
        else:
            todo += 1
    out["tasks"] = {"doing": doing, "todo": todo, "done": done,
                    "total": len(doing) + todo + done}

    # -- entries and drafts. THE COUNTS ARE KATRA'S; only the titles are ours.
    #    A draft is an entry that has not been stamped with its commit, which in
    #    the file means no `hash:` AND no `hashes:` — the second key exists
    #    because an entry stamped across several commits carries a list, and
    #    missing it is what made this reader report 10 drafts where katra
    #    reported 0. The list below is a convenience for rendering titles; where
    #    it disagrees with `katra hub list`, katra is right and the reply says
    #    so rather than quietly picking one.
    edir = os.path.join(kdir, "entries")
    drafts, entries = [], 0
    try:
        enames = sorted(os.listdir(edir), reverse=True)
    except OSError:
        enames = []
    for n in enames:
        if not n.endswith(".md"):
            continue
        entries += 1
        fm = _front_matter(os.path.join(edir, n),
                           {"title", "hash", "hashes", "date"})
        if not fm.get("hash") and "hashes" not in fm:
            drafts.append({"slug": n[:-3], "title": fm.get("title", n[:-3]),
                           "date": fm.get("date", "")})
    hub = katra_hub().get(os.path.realpath(kdir)) or {}
    out["entries"] = hub.get("entries", entries)
    out["drafts"] = drafts
    out["drafts_n"] = hub.get("drafts", len(drafts))
    # An honest seam rather than a silent reconciliation: if our titles and
    # katra's count disagree, both numbers are reported and katra's is the one
    # rendered. A disagreement here means this reader has drifted from katra's
    # model and wants looking at, which it cannot do if it is papered over.
    out["drafts_disagree"] = (hub.get("drafts") is not None
                              and hub["drafts"] != len(drafts))
    if hub.get("name"):
        out["name"] = hub["name"]

    # -- the reconcile receipt: the session's own declaration of how its last
    #    unit of work related to a task. STRUCTURED, unlike everything else here
    #    — a versioned JSON file — which is why it is read directly.
    rpath = os.path.join(kdir, ".state", "reconcile-receipts.json")
    try:
        with open(rpath, "r", encoding="utf-8") as f:
            doc = json.load(f)
        recs = doc.get("receipts") or []
        if recs:
            last = recs[-1]
            t = last.get("task") or {}
            out["reconcile"] = {
                "kind": t.get("kind", ""),          # advance | close | none
                "slug": t.get("slug", ""),
                "reason": t.get("reason", ""),
                "at": last.get("createdAt", ""),
                "count": len(recs),
            }
    except (OSError, ValueError):
        out["reconcile"] = None

    out["gate"], out["gate_why"] = katra_check(repo)
    return out


def read_work_all(wins=None, now=None):
    """The work axis for every session. One registry read, one pass."""
    wins = wins if wins is not None else list_windows()
    return [read_work(s, wins=wins, now=now) for s in sessions(wins)]


# ----- talking to stemd, when it is there ---------------------------------
#
# The daemon owns tmux so that one process decides what a pane is doing and
# (Phase 2) whether it is safe to type into. The CLIs become clients of it —
# but a daemon that is down must never be the thing that stops the Conductor
# working, so every client call reports a reason instead of raising and every
# caller has a direct-tmux path behind it.
#
# This is two transports over one guard, which is a different thing from
# today's problem: four different guards. classify() and gate() live here and
# both paths import them.


SOCK_MAX = 100          # AF_UNIX sun_path is ~104 bytes on macOS/BSD, 108 on Linux


# Daemon names this socket has ever been published under, newest FIRST. The
# socket is a RENDEZVOUS, not history — but a rename moves the meeting point,
# and on 2026-08-21 that stranded every client: the running daemon was still
# listening on `cockpitd.sock` while freshly-renamed clients knocked on
# `stemd.sock` and got "NO ANSWER". Nothing had crashed; the two halves had
# simply stopped agreeing where to meet, which is the one failure a rename can
# cause that looks exactly like an outage.
#
# So clients try every name here in order and the daemon publishes an alias at
# each older one. An upgrade in either direction — new client to old daemon,
# old client to new daemon — finds a socket. A future rename PREPENDS a name.
SOCK_NAMES = ("stemd", "cockpitd")


def daemon_sock(name=None):
    """Where stemd listens. Both the daemon and every client derive it here,
    so they cannot disagree.

    Normally `$CC_COCKPIT_STATE/stemd.sock`. A unix socket path is capped at
    around 104 bytes by the kernel — not by us — and a long state home
    (a temp dir under a sandbox, say) blows that cap and fails at bind() with
    an error nobody would connect to path length. So past the cap this derives
    a short, stable name from a hash of the state home: same input, same socket,
    no configuration to keep in sync."""
    name = name or SOCK_NAMES[0]
    path = os.path.join(state_home(), "%s.sock" % name)
    if len(path.encode("utf-8")) <= SOCK_MAX:
        return path
    import hashlib
    import tempfile as _tf
    digest = hashlib.sha1(state_home().encode("utf-8")).hexdigest()[:12]
    return os.path.join(_tf.gettempdir(), "%s-%s.sock" % (name, digest))


def daemon_socks():
    """Every path a daemon might be listening on, newest name first."""
    return [daemon_sock(n) for n in SOCK_NAMES]


# ----- the control transport: a unix socket where one exists, else TCP ------
#
# WINDOWS HAS NO socket.AF_UNIX, and main's stemd reached it unconditionally, so
# stemd died before serving anything there (katra task
# stemd-cannot-run-on-windows-from-main; host-b ran an unpacked fork
# instead). This is the one seam: every client and the daemon ask it which
# transport this platform uses.
#
# THE TCP FALLBACK MUST NOT WIDEN WHO CAN ASK. The unix socket is 0600, so only
# this user can type into sessions through it. A loopback TCP port is
# reachable by every local user, so the daemon writes a random KEY beside the
# port, into the state home, created 0600, and refuses any request that does
# not carry it. On Windows the file's protection is the state home's ACL (it
# lives under the user profile); os.open's mode bits are not an ACL there,
# and that is stated rather than assumed.
TRANSPORT_ENV = "STEM_TRANSPORT"       # "tcp" forces the Windows path (CI, tests)
CONTROL_HOST = "127.0.0.1"


def control_transport():
    """'unix' or 'tcp' for this process."""
    import socket as _s
    forced = (os.environ.get(TRANSPORT_ENV) or "").strip().lower()
    has_unix = hasattr(_s, "AF_UNIX")
    if forced == "tcp" or not has_unix:
        return "tcp"
    return "unix"


def control_files():
    """(port file, key file) the TCP daemon publishes in the state home."""
    return (os.path.join(state_home(), "stemd.port"),
            os.path.join(state_home(), "stemd.key"))


def _tcp_request(req, timeout):
    import socket as _s
    port_file, key_file = control_files()
    try:
        with open(port_file, encoding="utf-8") as f:
            port = int(f.read().strip())
        with open(key_file, encoding="utf-8") as f:
            key = f.read().strip()
    except (OSError, ValueError) as e:
        return None, "no tcp control endpoint (%s)" % (str(e) or e.__class__.__name__)
    sent = False
    try:
        c = _s.create_connection((CONTROL_HOST, port), timeout=timeout)
        c.sendall((json.dumps(dict(req, key=key)) + "\n").encode("utf-8"))
        sent = True
        buf = b""
        while b"\n" not in buf:
            chunk = c.recv(65536)
            if not chunk:
                break
            buf += chunk
        c.close()
        if not buf.strip():
            return None, "%s: empty reply" % SENT_NO_REPLY
        obj = json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
        return (obj, None) if isinstance(obj, dict) else \
            (None, "%s: bad reply" % SENT_NO_REPLY)
    except (OSError, ValueError) as e:
        why = str(e) or e.__class__.__name__
        return None, ("%s: %s" % (SENT_NO_REPLY, why)) if sent else why


# A request that reached a daemon and got no answer. NOT "no daemon": it may
# well have been acted on, so a caller must not retry it or take the fallback.
SENT_NO_REPLY = "sent, no reply"


def daemon(req, timeout=4.0, path=None):
    """(reply, None) when stemd answered; (None, reason) otherwise.

    $COCKPIT_NO_DAEMON=1 forces the fallback — for a CLI that must not depend
    on the daemon, and for testing the fallback path itself.

    THE NEXT SOCKET NAME IS TRIED ONLY IF THIS ONE COULD NOT BE REACHED. Every
    published name is the same daemon (cockpitd.sock is a symlink to
    stemd.sock), so retrying on a timeout AFTER the request went out asked the
    same daemon twice. Measured on the laptop 2026-10-21: with stemd slow to
    answer, one enqueue became two `queued` ids, and stem-send then typed the
    text a THIRD time down its no-daemon path. A 13:00Z message reached
    its recipient three times that way (d83540.38, .39 and a --no-daemon `sent`).
    So once the request is sent, a failure is reported as SENT_NO_REPLY and
    nothing is retried; aliases of one socket are tried once."""
    if os.environ.get("COCKPIT_NO_DAEMON") == "1":
        return None, "disabled by $COCKPIT_NO_DAEMON"
    if control_transport() == "tcp":
        return _tcp_request(req, timeout)
    import socket as _s
    # Try every published name, newest first, and report the LAST failure —
    # which is the oldest name, and the least informative, so the reason is
    # taken from the newest attempt instead.
    tries, seen = [], set()
    for p in ([path] if path else daemon_socks()):
        real = os.path.realpath(p)
        if real not in seen:
            seen.add(real)
            tries.append(p)
    first_err = None
    for path in tries:
      sent = False
      try:
        c = _s.socket(_s.AF_UNIX, _s.SOCK_STREAM)
        c.settimeout(timeout)
        c.connect(path)
        c.sendall((json.dumps(req) + "\n").encode("utf-8"))
        sent = True
        buf = b""
        while b"\n" not in buf:
            chunk = c.recv(65536)
            if not chunk:
                break
            buf += chunk
        c.close()
        if not buf.strip():
            return None, "%s: empty reply" % SENT_NO_REPLY
        obj = json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
        return (obj, None) if isinstance(obj, dict) else \
            (None, "%s: bad reply" % SENT_NO_REPLY)
      except (OSError, ValueError) as e:
        if sent:
            return None, "%s: %s" % (SENT_NO_REPLY, str(e) or e.__class__.__name__)
        if first_err is None:
            first_err = (str(e) or e.__class__.__name__)
        continue
    return None, (first_err or "no daemon socket")


# ----- small formatting helpers ---------------------------------------------


def fmt_age(epoch, now=None):
    """window_activity -> '12s' / '5m' / '3h' / '2d'. '-' when unknown."""
    import time as _t
    if not epoch:
        return "-"
    delta = int((now if now is not None else _t.time()) - epoch)
    if delta < 0:
        delta = 0
    if delta < 60:
        return "%ds" % delta
    if delta < 3600:
        return "%dm" % (delta // 60)
    if delta < 86400:
        return "%dh" % (delta // 3600)
    return "%dd" % (delta // 86400)


def die(prog, msg, code=1):
    sys.stderr.write("%s: %s\n" % (prog, msg))
    raise SystemExit(code)


# ----- selftest support: a fake stemd, on this platform's transport ----------
#
# Selftests that need "a daemon answered" used to bind an AF_UNIX socket by
# hand, which is an AttributeError on Windows before the test even starts. So
# `./run-tests.sh` could not reach the end there (katra:
# stemd-cannot-run-on-windows-from-main, piece (a)). This serves on whatever
# `control_transport()` chooses. That is the unix path the client derives, or
# keyed loopback TCP with the same stemd.port / stemd.key files the real
# daemon writes, refusing a wrong key exactly as it does. So one test body
# exercises either transport, and STEM_TRANSPORT=tcp runs the Windows path on
# Linux.
def serve_fake_daemon(home, reply, stop, once=False):
    """Serve `reply` (a dict, or a function of the request dict) until `stop`
    is set (or after one request, with once=True). Returns a cleanup
    function. `home` is the state home the client under test will use."""
    import socket as _s
    import threading as _t
    prev = os.environ.get("CC_COCKPIT_STATE")
    os.environ["CC_COCKPIT_STATE"] = home
    try:
        os.makedirs(home, exist_ok=True)
        transport = control_transport()
        key = None
        if transport == "tcp":
            import secrets as _secrets
            srv = _s.socket(_s.AF_INET, _s.SOCK_STREAM)
            srv.bind((CONTROL_HOST, 0))
            key = _secrets.token_hex(16)
            port_file, key_file = control_files()
            with open(port_file, "w", encoding="utf-8") as f:
                f.write("%d\n" % srv.getsockname()[1])
            fd = os.open(key_file, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(key + "\n")
            paths = [port_file, key_file]
        else:
            path = daemon_sock()
            try:
                os.unlink(path)
            except OSError:
                pass
            srv = _s.socket(_s.AF_UNIX, _s.SOCK_STREAM)
            srv.bind(path)
            paths = [path]
    finally:
        if prev is None:
            os.environ.pop("CC_COCKPIT_STATE", None)
        else:
            os.environ["CC_COCKPIT_STATE"] = prev
    srv.listen(4)
    srv.settimeout(0.3)

    def loop():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except (OSError, _s.timeout):
                continue
            try:
                conn.settimeout(5)
                buf = b""
                while b"\n" not in buf:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                try:
                    req = json.loads(buf.split(b"\n", 1)[0].decode("utf-8") or "{}")
                except ValueError:
                    req = {}
                if key is not None and req.pop("key", None) != key:
                    out = {"ok": False, "error": "unauthorised"}
                else:
                    out = reply(req) if callable(reply) else reply
                conn.sendall((json.dumps(out) + "\n").encode("utf-8"))
            except OSError:
                pass
            finally:
                conn.close()
            if once:
                break
        srv.close()

    t = _t.Thread(target=loop, daemon=True)
    t.start()

    def cleanup():
        stop.set()
        t.join(2)
        try:
            srv.close()
        except OSError:
            pass
        for p_ in paths:
            try:
                os.unlink(p_)
            except OSError:
                pass
    return cleanup


# ----- selftest support: a fake tmux ----------------------------------------
#
# Every helper's --selftest drives THIS shim instead of a live server. It logs
# every invocation as a JSON argv line and answers list-windows / capture-pane
# from flat files, so a test can assert on exactly what was sent.

_SHIM = r'''#!/usr/bin/env python3
"""fake tmux for cockpit-* selftests. Reads $COCKPIT_FAKE_DIR:
  windows            list-windows -F output, verbatim
  panes              list-panes -F output, verbatim
  pane_<id>.txt      capture-pane output; '\n@@@\n' splits successive frames
  log                every invocation, one JSON argv array per line
Layout commands (split-window, set, respawn-pane, break-pane, join-pane) are
logged and succeed; split-window -P prints a fixed new pane id (%99).
$COCKPIT_FAKE_FAIL=1 makes every call fail like a dead server.
$COCKPIT_FAKE_FAIL_CMD=<cmd> fails just that subcommand, after
$COCKPIT_FAKE_FAIL_AFTER of them have succeeded — which is how a send-keys
whose Enter half fails gets exercised.
$COCKPIT_FAKE_ECHO=1 shows literal text in the composer line once it is typed, until
Enter, as a real composer does. While typed text is there a capture advances no
frame, and after_<id> (a body) or gone_<id> (no answer) says what it shows instead."""
import json, os, re, sys

# UTF-8 on every stream and file (fork, for Windows): the console code page
# there is not UTF-8, and the pane text this fake serves is full of footer
# glyphs that cp1252 cannot encode.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

d = os.environ["COCKPIT_FAKE_DIR"]
argv = sys.argv[1:]
with open(os.path.join(d, "log"), "a", encoding="utf-8") as f:
    f.write(json.dumps(argv) + "\n")
if os.environ.get("COCKPIT_FAKE_FAIL") == "1":
    sys.stderr.write("no server running on /tmp/tmux-501/default\n")
    sys.exit(1)
fail_cmd = os.environ.get("COCKPIT_FAKE_FAIL_CMD") or ""
if fail_cmd and argv and argv[0] == fail_cmd:
    seen = sum(1 for l in open(os.path.join(d, "log"), encoding="utf-8")
               if l.strip() and json.loads(l)[:1] == [fail_cmd])
    if seen > int(os.environ.get("COCKPIT_FAKE_FAIL_AFTER") or 0):
        sys.stderr.write("fake: %s refused\n" % fail_cmd)
        sys.exit(1)
if not argv:
    sys.exit(0)


def slurp(name):
    try:
        with open(os.path.join(d, name), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


cmd = argv[0]
echo = os.environ.get("COCKPIT_FAKE_ECHO") == "1"
if cmd == "list-windows":
    # two different questions share this command: the session inventory, and
    # stem-home asking how wide a window is. Answer by what -F asked for.
    if any("window_width" in a for a in argv):
        sys.stdout.write(slurp("widths") or "")
    else:
        sys.stdout.write(slurp("windows") or "")
elif cmd == "list-panes":
    sys.stdout.write(slurp("panes") or "")
elif cmd == "list-sessions":
    # the psmux attached guard's question (WN-04a/04b, asked on Windows only):
    # every session the fake knows is DETACHED, so a selftest's ordinary send is
    # typed there as it is elsewhere. A guard case that wants attached/unknown
    # answers that question itself. Other formats keep the old empty answer.
    if any("session_attached" in a for a in argv):
        known = []
        for row in (slurp("windows") or "").splitlines():
            name = row.split("|", 1)[0]
            if name and name not in known:
                known.append(name)
        sys.stdout.write("".join("%s\t0\n" % n for n in known))
elif cmd == "split-window":
    if "-P" in argv:
        sys.stdout.write("%99\n")
elif cmd == "display-message":
    # -p queries (window_width and friends) answer from the `display` file;
    # a bare display-message is operator-facing feedback, logged and swallowed
    if "-p" in argv:
        sys.stdout.write(slurp("display") or "")
elif cmd == "capture-pane":
    tgt = argv[argv.index("-t") + 1] if "-t" in argv else ""
    safe = "".join(c if c.isalnum() else "_" for c in tgt)
    typed = slurp("typed_" + safe) if echo else None
    if typed and slurp("gone_" + safe) is not None:
        sys.exit(1)
    if typed and slurp("after_" + safe) is not None:
        sys.stdout.write(slurp("after_" + safe))
        sys.exit(0)
    body = slurp("pane_" + safe)
    if body is None:
        sys.stderr.write("can't find pane: %s\n" % tgt)
        sys.exit(1)
    frames = body.split("\n@@@\n")
    cf = os.path.join(d, "frame_" + safe)
    n = int(slurp("frame_" + safe) or 0)
    if typed:
        rows = frames[min(max(n - 1, 0), len(frames) - 1)].split("\n")
        for i in range(len(rows) - 1, -1, -1):
            if re.match(r"(?:\x1b\[[0-9;]*m)*\s*❯", rows[i]):
                rows[i] = "❯ " + typed
                break
        sys.stdout.write("\n".join(rows))
        sys.exit(0)
    sys.stdout.write(frames[min(n, len(frames) - 1)])
    with open(cf, "w") as f:
        f.write(str(n + 1))
elif cmd == "send-keys" and echo:
    tgt = argv[argv.index("-t") + 1] if "-t" in argv else ""
    tf = "typed_" + "".join(c if c.isalnum() else "_" for c in tgt)
    if "-l" in argv:
        text = (slurp(tf) or "") + argv[-1]
    else:
        text = "" if argv[-1] == "Enter" else (slurp(tf) or "")
    with open(os.path.join(d, tf), "w", encoding="utf-8") as f:
        f.write(text)
elif cmd == "new-session":
    # REAL TMUX CREATES A WINDOW HERE AND THE FAKE USED NOT TO, which made a
    # whole class of check untestable: a tool that verifies what it just created
    # had nothing to look at, so the honest branch was the only reachable one.
    # Appending the row is what real tmux does; `new_pane` is what the new
    # window paints, absent meaning a pane that answers nothing -- which is a
    # shell, and is the case worth testing.
    nm = argv[argv.index("-s") + 1] if "-s" in argv else ""
    wn = argv[argv.index("-n") + 1] if "-n" in argv else "agent"
    if nm:
        with open(os.path.join(d, "windows"), "a") as f:
            f.write("%s|1|@100|%s|idle|1700000000\n" % (nm, wn))
        nb = slurp("new_pane")
        if nb is not None:
            with open(os.path.join(d, "pane__100"), "w") as f:
                f.write(nb)
sys.exit(0)
'''


def fake_tmux(dirpath, windows=(), panes=None, fail=False, pane_rows=None,
              display=None, widths=None, fail_cmd=None, fail_after=0,
              new_pane=None, echo=False, after=None):
    """Write the shim + its canned answers into dirpath; return an env dict
    (a copy of os.environ) pointing $COCKPIT_TMUX at it.

    windows:   iterable of (session, index, window_id, name, cc_state, activity)
    panes:     {window_id: text} or {window_id: [frame1, frame2, ...]}
    pane_rows: iterable of pre-formatted list-panes lines (stem-home)
    display:   what `display-message -p …` answers
    widths:    what `list-windows -F '…#{window_width}'` answers, e.g.
               "@1 120" (stem-home reads the window width through it)
    new_pane:  what a window CREATED during the run paints. Omitted means it
               paints nothing, which is what a pane whose agent never started
               looks like
    echo:      literal text shows in the composer line from the moment it is
               typed until Enter, as in a real pane. Off by default: the pane
               then paints nothing for a keystroke
    after:     {window_id: text or None}, with echo: what the pane shows while
               typed text is in it, in place of that echo. None is a capture
               that gets no answer"""
    os.makedirs(dirpath, exist_ok=True)
    # POSIX can execute the shebang script directly.  Windows cannot; give
    # subprocess a real .cmd entry point which invokes the same Python that is
    # running the selftest.  Keeping the Python body separate also avoids cmd's
    # quoting and metacharacter rules changing the fake tmux argv — and tmux()
    # runs `tmux.py` itself under $COCKPIT_FAKE_DIR on nt, so the .cmd is what
    # $COCKPIT_TMUX names (keeping the WezTerm backend off) rather than what
    # runs. Ported from the host-b fork's _stem.py (job
    # 20260928-022737-e7e79e, sha256-verified).
    shim_script = os.path.join(dirpath, "tmux.py" if os.name == "nt" else "tmux")
    with open(shim_script, "w", encoding="utf-8") as f:
        f.write(_SHIM)
    os.chmod(shim_script, 0o755)
    if os.name == "nt":
        shim = os.path.join(dirpath, "tmux.cmd")
        with open(shim, "w", encoding="utf-8") as f:
            f.write('@echo off\r\n"%s" "%s" %%*\r\n' %
                    (sys.executable.replace('"', '""'),
                     shim_script.replace('"', '""')))
    else:
        shim = shim_script
    with open(os.path.join(dirpath, "windows"), "w", encoding="utf-8") as f:
        for row in windows:
            f.write("|".join(str(c) for c in row) + "\n")
    with open(os.path.join(dirpath, "panes"), "w", encoding="utf-8") as f:
        for row in (pane_rows or ()):
            f.write(str(row) + "\n")
    if new_pane is not None:
        with open(os.path.join(dirpath, "new_pane"), "w", encoding="utf-8") as f:
            f.write(new_pane)
    if display is not None:
        with open(os.path.join(dirpath, "display"), "w", encoding="utf-8") as f:
            f.write(str(display) + "\n")
    if widths is not None:
        with open(os.path.join(dirpath, "widths"), "w", encoding="utf-8") as f:
            f.write(str(widths) + "\n")
    for wid, body in (panes or {}).items():
        safe = "".join(c if c.isalnum() else "_" for c in wid)
        if not isinstance(body, str):
            body = "\n@@@\n".join(body)
        with open(os.path.join(dirpath, "pane_" + safe), "w", encoding="utf-8") as f:
            f.write(body)
    for wid, body in (after or {}).items():
        safe = "".join(c if c.isalnum() else "_" for c in wid)
        with open(os.path.join(dirpath, ("gone_" if body is None else "after_") + safe), "w",
                  encoding="utf-8") as f:
            f.write(body or "")
    env = dict(os.environ)
    env["COCKPIT_TMUX"] = shim
    env["COCKPIT_FAKE_DIR"] = dirpath
    env["COCKPIT_FAKE_FAIL"] = "1" if fail else "0"
    env["COCKPIT_FAKE_FAIL_CMD"] = fail_cmd or ""
    env["COCKPIT_FAKE_FAIL_AFTER"] = str(fail_after)
    env["COCKPIT_FAKE_ECHO"] = "1" if echo else "0"
    return env


def fake_log(dirpath):
    """Every tmux invocation the shim saw, as a list of argv lists."""
    try:
        with open(os.path.join(dirpath, "log"), "r", encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]
    except OSError:
        return []


def run_tool(path, args, env):
    """Run one of the helpers as a subprocess; return (rc, stdout, stderr).
    Selftests go through the real CLI so exit codes are part of the contract.

    BOTH SIDES OF THE PIPE ARE PINNED TO UTF-8, and they have to be. `text=True`
    alone decodes with the PARENT's preferred encoding while the child picks its
    own, so the two disagreed the moment a tool's own message carried a
    non-ASCII character — and every message in this project does, because the
    house style writes em dashes. On Windows the child emitted cp1252 (`—` as
    0x97), the parent decoded UTF-8, and `run_tool` raised
    `UnicodeDecodeError` from inside the subprocess plumbing. The selftest that
    triggered it then failed with `argument of type 'NoneType' is not iterable`,
    which names the symptom three layers from the cause.

    `errors="replace"` on top, because a test harness that dies on a byte is
    worse than one that shows a replacement character: the assertion it was
    about to make is the thing under test, not the encoding of the diagnostic.

    Found 2026-09-25 on host-a while adding `stem-notify`. It is not that
    tool's bug — it is every tool's selftest on any machine whose console
    encoding is not UTF-8."""
    child = dict(env)
    child.setdefault("PYTHONUTF8", "1")
    child.setdefault("PYTHONIOENCODING", "utf-8")
    p = subprocess.run([sys.executable, path, *args], capture_output=True,
                       encoding="utf-8", errors="replace", env=child,
                       **_hidden_win_kwargs())
    return p.returncode, p.stdout, p.stderr


if __name__ == "__main__":
    sys.stderr.write(__doc__.split("\n")[0] + "\n"
                     "not a CLI — run stem-status / -peek / -send / -events\n")
    raise SystemExit(2)
