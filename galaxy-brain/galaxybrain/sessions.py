"""Attachable gb sessions — tmux, and a read-only tail of what they print.

WHY THIS MODULE HAS NO WAY TO TYPE INTO A SESSION. Read this before adding anything.

The operator needs the cockpit to attach to and detach from sessions running in the fabric
(CONTRACT §7, §11). The standing security boundary is that **no runner exposes keystroke
entry off-box** (README "Security boundary", CONTRACT §0 rule 7). Both hold only because
attach is split in two, and this module is deliberately only the first half:

* **Cockpit attach is READ-ONLY.** tmux pipes a pane's output into a bounded ring-buffer
  file; `read_stream(name, offset)` serves that file by byte offset with the same semantics
  as `bus.read_from` — a half-written trailing line is left for the next call — so a cockpit
  that reconnects resumes exactly where it stopped. Attach is a reader opening the stream;
  detach is that reader closing it, and `session-attached`/`session-detached` describe
  *someone started or stopped reading*, nothing more (docs/EVENTS.md: "observer lifecycle
  only"). **This module emits neither.** CONTRACT §16.17 makes `api.py` the single emitter,
  because the thing an observer actually opens and closes is the HTTP stream, so that is the
  only place the lifecycle is really known. This module hands out bytes by offset and stays
  silent; there is deliberately no reader object here to be the second emitter of an event
  that would then be counted twice.
* **Human interactive attach is `ssh -t <runner> tmux attach -t <name>`** — the operator's own
  credentialed hands over the tailnet, not an exposed route. `attach_hint()` returns that
  string as text for a human to run. It does not execute it. The daemon never types into
  anything.

**Therefore no function here accepts input destined for a session.** There is no send, no
keys, no `input=`, no write_stream — not even unused, not even disabled, and not "for later".
A parameter that already exists is a parameter someone wires up: writing into a fabric
session over the network *is* keystroke entry off-box, so if the operator ever wants it, it gets its
own decision and its own gate (D-17's loopback-only shape), never a field that was already
sitting here. The absence below is a design, not an oversight. For the same reason this file
invokes no tmux verb that types into a pane, and never uses pipe-pane's input direction
(`-I`) — only its default, output-to-a-command direction. `tests/test_sessions.py` enumerates
the forbidden verbs and fails if one appears in this source, so the boundary is checked
mechanically rather than remembered.

WHAT THE BUFFER CONTAINS, STATED HONESTLY. A session's output is whatever the agent printed,
and an agent that was handed a credential can print it. The buffer file is therefore created
0600 inside `state_home()/sessions/` (0700). This is the same honest exception CONTRACT §4.3
already makes for a job's log: the fabric keeps secret *values* off the bus, but it cannot
un-print what a child wrote to its own terminal. Nothing here ever copies buffer content into
a bus event.

THE BUFFER IS BOUNDED — IT IS A LIVE TAIL, NOT HISTORY. GROUND-UP §5.3 (PLAN WS8) shrank the
cockpit's pane capture to exactly this, for exactly this reason: unbounded pane logs are a
disk-eating credential store nobody reads. `RING_BYTES` is the high-water mark and
`trim_stream()` drops the oldest bytes down to `RING_KEEP_BYTES`. Offsets stay honest across
that because they are *logical*: the count of bytes ever served, with the number already
dropped recorded in a cursor file beside the buffer. A reader whose offset is older than what
survives does not get misaligned bytes — `read_stream` compares its offset against the base
and returns a one-line `[fabric] stream gap:` notice naming how many bytes it missed, then
resumes at the oldest surviving byte. See `read_stream` for the exact rules.

A TMUX NAME IS NOT AN IDENTITY, exactly as a bare pid is not one (`proc.py`). tmux resolves a
target by exact match, then fnmatch, then *prefix* — so `kill-session -t chess` will happily
kill `orchard`. Every target here uses tmux's exact-match form (`-t =<name>`), verified
against tmux 3.6a on 2026-08-17, and `end()` additionally requires the live session's
`#{session_created}` to equal the value recorded at creation, so a recycled name cannot be
killed by mistake. The fabric refuses to kill or modify any tmux session it did not create,
and it never enumerates the tmux server to find sessions: `list_sessions()` iterates the
fabric's own records. A human's live fleet is not the fabric's to touch.

TMUX MAY BE ABSENT. The Windows runner is a jobs-only shape (OQ9) and a headless Linux runner
may simply not have tmux installed. Every function here degrades with a stated behaviour and
a message naming tmux, never a traceback: `create()` refuses with an actionable install line,
`list_sessions()` is an empty list, and reads still answer from whatever is on disk.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from . import ensure_dir, state_home
from . import bus, events, proc
from . import screen as screen_mod
from . import wezterm as wezterm_mod
from .ids import now, spec_sha256

try:                      # POSIX only; a runner without fcntl has no sessions either (OQ9)
    import fcntl
except ImportError:       # pragma: no cover - exercised only on Windows
    fcntl = None


#: High-water mark for one session's ring buffer, and the size a trim leaves behind.
#: 256 KiB is a few thousand lines of plain output, or roughly twenty full redraws of a
#: dense 200x50 pane — enough that a cockpit which reconnects a minute later has not missed
#: anything, and deliberately far too little to be a transcript. History lives in the bus and
#: in a job's log (§4.3), not here. Trimming down to 192 KiB rather than to the high-water
#: mark means a chatty session is trimmed occasionally rather than on every tick.
RING_BYTES = 256 * 1024
RING_KEEP_BYTES = 192 * 1024

#: The only value `sess.mode` ever takes. The field exists so a future *gated* write mode
#: could not be confused with the present one — not because one is planned (docs/EVENTS.md).
#: Nothing here uses it, and that is the point: `api.py` is the single emitter of the observer
#: lifecycle (CONTRACT §16.17), so this module names the vocabulary without speaking it.
MODE_READ_ONLY = "read-only"

#: Prefix of the in-band line `read_stream` emits when a reader's offset no longer exists in
#: the buffer. In-band because the contract fixes the return shape at (text, new_offset), and
#: a silent jump is the one outcome that must never happen.
GAP_NOTICE_PREFIX = "[fabric] stream gap: "

#: Session and runner names. Both end up in file paths, in a tmux target and in the ssh line
#: `attach_hint` hands a human, so both are restricted to characters that cannot traverse a
#: directory, confuse a tmux target, or mean anything to a shell. tmux additionally forbids
#: `.` and `:` in a session name. A runner name may carry dots because it is used as an ssh
#: destination and may be a hostname.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
RUNNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
SOCKET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

#: Session kinds, matching `sess.kind` in docs/EVENTS.md.
SESSION_KINDS = ("pinned", "job")

#: `dispatch.HARNESSES`, restated on the runner side under the same rule as SESSION_KINDS
#: above: two copies, pinned equal by a test, because the two validators must agree or one
#: side accepts a spec the other refuses — the partial-rollout hazard named in
#: docs/HARNESS-PARITY-NOTES.md. ABSENT means `claude`; a present value must be known.
HARNESSES = ("claude", "codex")
DEFAULT_HARNESS = "claude"

#: tmux is a local, non-blocking command; anything slower than this is a wedged server and
#: waiting longer only makes the caller look hung too.
TMUX_TIMEOUT_S = 10


class SessionError(Exception):
    """Any refusal from this module. Carries a sentence a human can act on.

    `code` is a closed slug for a caller that must not repeat the sentence (a bus line, LN-04's
    `sessionend`): `"no-record"`, `"identity-mismatch"`, `"kill-failed"`, set only at those three
    checks in `end`; everything else is `"error"`.
    """

    code = "error"

    def __init__(self, *args, code="error"):
        Exception.__init__(self, *args)
        self.code = code


class TmuxMissing(SessionError):
    """tmux is not installed or not on the daemon's PATH. Raised, never swallowed silently."""


class SessionBackendMissing(SessionError):
    """No supported interactive session backend is available on this runner."""


class NoSuchSession(SessionError):
    """No record for this name (or the name is not a usable one). The screen route's 404."""


class NoPane(SessionError):
    """The session has a record but no live pane that is provably the one it created: tmux
    lists none, or the pane under that name belongs to a different tmux session (a recycled
    name). The screen route's `409 {code: "no-pane"}`."""


# ----- where things live -----------------------------------------------------
#
# CONTRACT §2's layout predates sessions.py and does not name these paths; they are added
# here under state_home() rather than under ~/.cockpit, per §16 ruling 8 (a runner has no
# cockpit at all). One directory, three files per session, no database:
#
#   sessions/<name>.json     the session record (runner, kind, tmux identity, spec hash)
#   sessions/<name>.stream   the ring buffer tmux pipes the pane's output into, 0600
#   sessions/<name>.offset   how many bytes have been dropped off the front of that buffer
#   sessions/<name>.lock     advisory lock, held while a trim rewrites the pair above
#
# The offset lives in its own file, written with bus.write_cursor, because that is already
# the fabric's atomic "record a position" primitive (temp + rename) and a torn base offset
# would misalign every reader at once.


def sessions_dir():
    """`state_home()/sessions` — computed, never created (CONTRACT §16.27).

    This helper used to be `ensure_dir(join(...))`, which made `list_sessions()` — the read
    behind `GET /api/sessions` and `gb sessions` — provision the machine it was only
    being asked to describe. `create()` is the write site, and it creates the directory
    through `_reset_stream` and `_write_record`, both of which `ensure_dir` the file's own
    parent before writing it. Readers create nothing: `os.listdir` on an absent directory
    raises OSError, and `list_sessions()` already answers that with `[]`, which is true.
    """
    return os.path.join(state_home(), "sessions")


def ensure_sessions_dir():
    """`sessions_dir()`, created 0700. For write sites only."""
    return ensure_dir(sessions_dir())


def _session_file(name, suffix):
    return os.path.join(sessions_dir(), "%s%s" % (_checked_name(name), suffix))


def record_path(name):
    """The session's own record. Not a log: it is rewritten only by create() and end()."""
    return _session_file(name, ".json")


def stream_path(name):
    """The ring-buffer file tmux pipe-pane writes (CONTRACT §11).

    Needs no tmux to compute, and deliberately so: `api.py` calls this to answer a stream
    request, and a path that raised on a machine without tmux would turn a missing optional
    tool into a 500 on a route that has a perfectly good empty answer.
    """
    return _session_file(name, ".stream")


def base_offset_path(name):
    """Cursor file holding the logical offset of the buffer's first surviving byte."""
    return _session_file(name, ".offset")


def lock_path(name):
    return _session_file(name, ".lock")


# ----- tmux plumbing ---------------------------------------------------------


def tmux_path():
    """The tmux binary, or "" when there is none.

    `GB_TMUX` wins (falling back to `FABRIC_TMUX`) because a daemon started by launchd or
    systemd inherits a minimal PATH that routinely lacks `/opt/homebrew/bin` — the runner
    must be able to be told where tmux is instead of failing in a way that looks like "tmux
    is not installed".
    """
    explicit = os.environ.get("GB_TMUX") or os.environ.get("FABRIC_TMUX")
    if explicit:
        # A configured path that is not an executable is the same situation as no tmux at
        # all, and must degrade identically — otherwise a typo in GB_TMUX/FABRIC_TMUX turns
        # every session call into an exec failure instead of the one clear "tmux is not
        # available" message the operator can act on.
        return explicit if os.access(explicit, os.X_OK) else ""
    return shutil.which("tmux") or ""


def tmux_socket():
    """Optional tmux server label (`tmux -L <label>`), or "".

    Set `GB_TMUX_SOCKET` (or `FABRIC_TMUX_SOCKET`) and this package's sessions live on their
    own tmux server, where the daemon physically cannot see — let alone kill — a session a
    human started on the default server. That is the strongest available form of "the daemon
    never touches a session it did not create", so it is a supported deployment choice and
    not merely a test seam. Unset (the default) means the default server, which is what makes
    `ssh -t <runner> tmux attach` work with no extra flags.
    """
    label = os.environ.get("GB_TMUX_SOCKET") or os.environ.get("FABRIC_TMUX_SOCKET") or ""
    if label and not SOCKET_RE.match(label):
        raise SessionError("GB_TMUX_SOCKET/FABRIC_TMUX_SOCKET is not a plain label: %r" % (label,))
    return label


# ----- one psmux server per gb session ----------------------------------------
#
# ON PSMUX, A SERVER HOLDING TWO SESSIONS IS A MISROUTING HAZARD. psmux numbers windows and panes
# from the start in every session, so a bare `@N` or `%N` names a different pane in each one and
# resolves to only one of them (docs/WINDOWS.md, "Several psmux sessions"). The protection is one
# session per server. `create()` used to put every gb session on the DEFAULT psmux server, beside
# the operator's own session there, which broke that rule, and a send path that checks it (exactly
# one session on the target server) then refused every send to that server.
#
# So on psmux, with no operator label set, each gb session gets its OWN server, `-L gb-<name>`.
# The label is derived from the name, validated, and RECORDED (`tmux_server` in the session
# record); every later call for that session reads it back from the record and never re-derives
# it. A name too long to make a valid label is refused, never placed on the default server.
#
# The interaction with GB_TMUX_SOCKET, decided: AN EXPLICIT OPERATOR LABEL STILL WINS, on every
# platform. It is a deliberate opt-in to one named server (the private-server deployment, and every
# real-tmux test, which sets one and kills only that server on teardown), and changing where it
# puts sessions would strand those sessions where the operator does not look. With a label set
# the one-session-per-server rule is the operator's to keep. Linux and macOS are unchanged: tmux
# numbers panes server-wide, so pane ids never repeat there and the default server is safe.
#
# Old records carry no `tmux_server` and keep working exactly as before: the default server, or
# GB_TMUX_SOCKET when it is set.

#: The record field naming a session's own server. Present only on per-session servers.
SERVER_FIELD = "tmux_server"

#: Prefix of the per-session psmux server label: `-L gb-<name>`.
SESSION_SERVER_PREFIX = "gb-"

#: "Use the environment's label" (`tmux_socket()`): the default for a call not tied to a record.
_ENV_SERVER = object()


#: `is_psmux()`'s answer, once per process. None means not asked yet.
_is_psmux_answer = None


def _reset_is_psmux():
    """Forget `is_psmux()`'s cached answer. For tests."""
    global _is_psmux_answer
    _is_psmux_answer = None


def _probe_is_psmux():
    """What `<tmux_path()> -V` says. The platform default when it cannot say: no binary, it
    cannot run, it fails, or it does not answer within 2 s."""
    path = tmux_path()
    if path:
        try:
            done = subprocess.run([path, "-V"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  stdin=subprocess.DEVNULL, timeout=2)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        else:
            if done.returncode == 0:
                return b"psmux" in (done.stdout + done.stderr).lower()
    return os.name == "nt"


def is_psmux():
    """True when the tmux-protocol backend here is psmux, the Windows tmux.

    Asked of the binary itself (`-V`), not of its name: psmux can be installed as `tmux.exe`.
    Asked once per process. A function so tests can say "psmux" without pretending the whole
    OS is Windows.
    """
    global _is_psmux_answer
    if _is_psmux_answer is None:
        _is_psmux_answer = _probe_is_psmux()
    return _is_psmux_answer


def session_server_label(name):
    """`gb-<name>`: the per-session psmux server label for `name`. Raises SessionError when the
    name cannot make a valid label (too long for SOCKET_RE), rather than falling back to the
    default server."""
    label = SESSION_SERVER_PREFIX + _checked_name(name)
    if not SOCKET_RE.match(label):
        raise SessionError(
            "session name %r cannot make a psmux server label (%r is not a valid `-L` label: at "
            "most 64 characters). On psmux each gb session runs on its own server, so pick a "
            "name of at most %d characters" % (name, label, 64 - len(SESSION_SERVER_PREFIX)))
    return label


def _new_session_server(name):
    """The per-session label a NEW session gets, or "" when it uses the environment's server.

    Per-session only on psmux with no operator label set (the decision above)."""
    if tmux_socket():
        return ""
    if is_psmux():
        return session_server_label(name)
    return ""


def record_server(rec):
    """The `-L` label a recorded session lives on: the record's own `tmux_server` when it carries
    one, else the environment's (`tmux_socket()`), which is how a record older than the field was
    always addressed. Raises SessionError on a recorded label that is not a plain label."""
    server = _server_of(rec)
    return tmux_socket() if server is _ENV_SERVER else server


def _own_server(rec):
    """True when the record names the session's own server (one session on it)."""
    return bool(isinstance(rec, dict) and rec.get(SERVER_FIELD))


def recorded_servers():
    """The per-session server labels of every gb session on this machine that has not ended.
    Never raises, never runs tmux: a census (observed.py, the TUI) adds these to the servers it
    polls, because on psmux a gb session is not on the default server any more."""
    try:
        names = sorted(os.listdir(sessions_dir()))
    except OSError:
        return []
    out = []
    for entry in names:
        if not entry.endswith(".json") or entry.startswith("."):
            continue
        name = entry[:-len(".json")]
        if not NAME_RE.match(name):
            continue
        rec = _read_record(name)
        if not rec or rec.get("ended_at"):
            continue
        label = rec.get(SERVER_FIELD)
        if isinstance(label, str) and SOCKET_RE.match(label) and label not in out:
            out.append(label)
    return out


def tmux_available():
    return bool(tmux_path())


def backend_name():
    """The native interactive session backend selected for this runner.

    ``GB_SESSION_BACKEND`` can pin the choice. psmux exposes tmux's protocol
    natively on Windows, so tmux is the default on every platform. WezTerm is
    retained only as an explicitly selected legacy backend.
    """
    requested = (os.environ.get("GB_SESSION_BACKEND") or
                 os.environ.get("FABRIC_SESSION_BACKEND") or "").strip().lower()
    if requested:
        if requested == "tmux":
            return "tmux" if tmux_available() else ""
        if requested == "wezterm":
            return "wezterm" if wezterm_mod.available() else ""
        return ""
    if tmux_available():
        return "tmux"
    return ""


def sessions_available():
    return bool(backend_name())


def _require_backend(what):
    requested = (os.environ.get("GB_SESSION_BACKEND") or
                 os.environ.get("FABRIC_SESSION_BACKEND") or "").strip().lower()
    if requested == "tmux":
        _require_tmux(what)
        return "tmux"
    backend = backend_name()
    if backend:
        return backend
    detail = " Requested backend %r is unavailable." % requested if requested else ""
    raise SessionBackendMissing(
        "cannot %s: no interactive session backend is available.%s Install tmux on "
        "Linux/macOS or psmux on Windows; GB_SESSION_BACKEND may explicitly select "
        "tmux or wezterm." % (what, detail))


def _require_tmux(what):
    if not tmux_available():
        # NAME THE VARIABLE THAT IS ACTUALLY IN EFFECT. This read `FABRIC_TMUX` only, while
        # `tmux_path()` above resolves `GB_TMUX` FIRST — so a user who set `GB_TMUX` to a bad
        # path got no clue which variable was wrong, and was then told to set `FABRIC_TMUX`,
        # which LOSES to the one they had already set. Following the remedy could not fix the
        # problem. Fixed 2026-08-25.
        for name in ("GB_TMUX", "FABRIC_TMUX"):
            configured = os.environ.get(name)
            if configured:
                break
        else:
            name, configured = "GB_TMUX", ""
        detail = (" %s is set to %r, which is not an executable." % (name, configured)
                  if configured else "")
        windows_hint = "`winget install --id marlocarlo.psmux --exact`" if os.name == "nt" else \
            ("`brew install tmux`" if sys.platform == "darwin" else
             "`apt install tmux`, `dnf install tmux`, `pacman -S tmux` or `apk add tmux`")
        raise TmuxMissing(
            "cannot %s: tmux/psmux is not installed or not on this daemon's PATH.%s "
            "Install tmux/psmux "
            "(%s) or set GB_TMUX to its full path "
            "(FABRIC_TMUX is still read as a fallback). A runner without tmux can still run "
            "jobs; it cannot host gb sessions." % (what, detail, windows_hint))


def _tmux(args, timeout=TMUX_TIMEOUT_S, server=_ENV_SERVER):
    """(returncode, stdout_text, stderr_text). Never raises for a non-zero exit.

    A non-zero exit is usually an answer ("can't find session"), not a failure, so callers
    read the code. Only a missing binary or a wedged server is an exception.

    `server` is the `-L` label: a call about a recorded session passes `record_server(rec)`;
    `""` is the default server; omitted means the environment's label (`tmux_socket()`).
    """
    _require_tmux("run tmux")
    argv = [tmux_path()]
    label = tmux_socket() if server is _ENV_SERVER else server
    if label:
        argv += ["-L", label]
    argv += [str(a) for a in args]
    try:
        proc = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, timeout=timeout)
    except OSError as exc:
        raise TmuxMissing("could not execute %r: %s. Set GB_TMUX to tmux's full path "
                          "(FABRIC_TMUX is still read as a fallback)."
                          % (argv[0], exc))
    except subprocess.SubprocessError:
        raise SessionError("tmux did not answer within %ss (`%s`); the tmux server may be "
                           "wedged — check it by hand over ssh"
                           % (TMUX_TIMEOUT_S, " ".join(argv[1:])))
    return (proc.returncode,
            proc.stdout.decode("utf-8", "replace"),
            proc.stderr.decode("utf-8", "replace"))


def _tmux_at(server, args):
    """`_tmux(args)` on `server`. The environment's server (`_ENV_SERVER`) is the plain call,
    byte for byte what every call was before per-session servers existed; any other value
    adds `-L <server>` (or none for `""`, the default server)."""
    if server is _ENV_SERVER:
        return _tmux(args)
    return _tmux(args, server=server)


def _server_of(rec):
    """The server argument for calls about a recorded session: the record's own `tmux_server`
    when it names one, else `_ENV_SERVER` (the environment's label, exactly as before). Raises
    SessionError on a recorded label that is not a plain label."""
    label = rec.get(SERVER_FIELD) if isinstance(rec, dict) else None
    if label:
        if not isinstance(label, str) or not SOCKET_RE.match(label):
            raise SessionError("session record names an unusable tmux server: %r" % (label,))
        return label
    return _ENV_SERVER


def _target(name):
    """`["-t", "=<name>"]` — tmux's EXACT-match target form, as argv.

    Without the `=`, tmux falls back to fnmatch and then to a PREFIX match, so `-t chess`
    resolves to `orchard` and kills it. Every target in this module goes through here; that
    is the one thing standing between a session-name typo and somebody's running work.
    Verified against tmux 3.6a on 2026-08-17: `has-session -t =fabtest-alph` fails while
    `has-session -t fabtest-alph` matches `fabtest-alpha`.
    """
    return ["-t", "=%s" % name]


def _probe_session(name, server=_ENV_SERVER, own=False):
    """Identity of the live tmux session called `name`, or None if there is none.

    Returns `{"pane": "%3", "session_name": ..., "created": "1786979563"}`. One call answers
    every question the rest of the module has: whether the session exists, which pane to pipe
    (a pane id is unambiguous — it can never prefix-match another pane), and the creation
    stamp that makes the name an identity rather than a label.

    `own` (the session has its own psmux server) also asks for `#{window_index}`, returned as
    `"window"`, so pane-addressed calls can use `=<name>:<index>` instead of a bare `%N`.
    """
    fmt = "#{pane_id} #{session_name} #{session_created}" + (" #{window_index}" if own else "")
    code, out, _ = _tmux_at(server, ["list-panes", "-s"] + _target(name) + ["-F", fmt])
    if code != 0:
        return None                      # "can't find session", or no server running at all
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1] == name:
            probe = {"pane": parts[0], "session_name": parts[1], "created": parts[2]}
            if own and len(parts) >= 4:
                probe["window"] = parts[3]
            return probe
    return None


def _pane_target(name, probe, own):
    """The `-t` value for a pane-addressed call (pipe-pane, capture-pane).

    On a session's own psmux server: `=<name>:<window_index>`, the qualified form measured to
    reach the named session on psmux (docs/WINDOWS.md, "Several psmux sessions"); never a bare
    `%N`. Elsewhere: the pane id, unchanged (tmux pane ids are unique per server)."""
    if own:
        window = str(probe.get("window") or "")
        if not window.isdigit():
            raise NoPane("tmux reported no usable window index for %s" % name)
        return "=%s:%s" % (name, window)
    return probe["pane"]


def _has_session(name, server=_ENV_SERVER):
    code, _, _ = _tmux_at(server, ["has-session"] + _target(name))
    return code == 0


def _pipe_pane_on(pane, path, server=_ENV_SERVER):
    """Start piping a pane's output into the ring buffer.

    Output direction only. pipe-pane's other direction feeds a command's output *into* the
    pane, which is keystroke entry by another name and is never used here (module docstring).
    """
    return _tmux_at(server, ["pipe-pane", "-t", pane, _pipe_command(path)])


#: The ring's writer on Windows: stdin to the file, appended, unbuffered, as each chunk arrives
#: (the raw stream's read() returns what is there; a buffered read would wait for 64 KiB).
_RING_COPIER = ("import sys;f=open(sys.argv[1],'ab',0);r=sys.stdin.buffer.raw;"
                "[f.write(b) for b in iter(lambda:r.read(65536),b'')]")


def _pipe_command(path):
    """The shell command tmux pipe-pane runs to append a pane's output to `path`.

    POSIX: `cat >> <path>` under sh. Windows (row 35): psmux runs a pipe-pane command under
    PowerShell, where `cat` is Get-Content: it never reads stdin, so the ring stayed at 0 bytes
    (`stream_end` 0 on every psmux session) and POSIX quoting of a Windows path is wrong there
    too. So on Windows this runs this Python with a one-line copier, built as one PowerShell
    `&` call by `_session_command`, the same quoting the session's own command uses.
    """
    if os.name == "nt":
        return _session_command([sys.executable, "-c", _RING_COPIER, path])
    return "cat >> %s" % shlex.quote(path)


def _pipe_pane_off(pane, server=_ENV_SERVER):
    """Stop piping. `pipe-pane` with no command detaches the pipe and leaves the pane alone."""
    return _tmux_at(server, ["pipe-pane", "-t", pane])


def _session_command(command):
    """One shell command preserving argv semantics for tmux or native psmux."""
    if os.name == "nt":
        quote = lambda value: "'" + str(value).replace("'", "''") + "'"
        return "& " + " ".join(quote(arg) for arg in command)
    return " ".join(shlex.quote(arg) for arg in command)


# ----- records ---------------------------------------------------------------


def _checked_name(name):
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise SessionError(
            "not a usable session name: %r. Use letters, digits, '-' and '_' only (a session "
            "name becomes a filename, a tmux target and part of an ssh command line, and "
            "tmux itself forbids '.' and ':')" % (name,))
    return name


def _checked_runner(runner):
    if not isinstance(runner, str) or not RUNNER_RE.match(runner):
        raise SessionError("not a usable runner name: %r. Letters, digits, '.', '-' and '_' "
                           "only — it is used as an ssh destination" % (runner,))
    return runner


def _read_record(name):
    try:
        with open(record_path(name), "r", encoding="utf-8") as f:
            obj = json.load(f)
    except (OSError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def _write_record(rec):
    """Atomically replace a session record. 0600, temp + rename.

    Never an in-place rewrite: a crash mid-write would leave a session whose tmux identity
    cannot be read, and `end()` refuses to kill what it cannot identify — which would turn a
    torn file into a session nobody may ever shut down.
    """
    path = record_path(rec["name"])
    parent = os.path.dirname(path)
    ensure_dir(parent)
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".session-")
    try:
        # WINDOWS: the record carries the session's command argv, which can hold a token, exactly
        # like a job's spec (runner.py restricts that one). A mode means nothing there, so the temp
        # file is made private BEFORE the record is written into it; the rename keeps that ACL.
        if os.name == "nt" and not proc.restrict_windows_acl(tmp):
            os.close(fd)
            raise OSError("could not make the session record %s private (Windows ACL)" % path)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rec, f, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def get_session(name):
    """The record for one session, enriched like `list_sessions()`, or None. Never raises.

    Exists for `api.py`: a route handler wants one session's shape without deciding what a
    malformed record or an absent tmux means.
    """
    try:
        rec = _read_record(name)
    except SessionError:
        return None
    if rec is None:
        return None
    return _enrich(rec)


def _enrich(rec):
    """A record plus everything that is true only right now: liveness and buffer bounds."""
    out = dict(rec)
    name = rec.get("name") or ""
    backend = rec.get("backend") or "tmux"  # old records predate this field
    out["backend"] = backend
    live = None                     # None means "not known", not "no" — tmux may be absent
    if backend == "tmux" and tmux_available() and name:
        try:
            probe = _probe_session(name, server=_server_of(rec))
        except SessionError:
            probe = None
            live = None
        else:
            live = probe is not None
            if probe is not None:
                out["tmux_pane"] = probe["pane"]
                out["tmux_identity_matches"] = (
                    probe["created"] == (rec.get("tmux_created") or ""))
    elif backend == "wezterm" and wezterm_mod.available() and name:
        try:
            probe = wezterm_mod.probe(rec.get("wezterm_identity"))
        except wezterm_mod.WezTermError:
            probe = None
            live = None
        else:
            live = probe is not None
            if probe is not None:
                out["pane_id"] = str(probe.get("pane_id"))
                out["workspace"] = str(probe.get("workspace") or "")
                out["wezterm_identity_matches"] = True
    out["live"] = live
    try:
        base, end_offset = stream_bounds(name)
    except SessionError:
        base, end_offset = 0, 0
    out["stream"] = stream_path(name) if name else ""
    out["stream_base"] = base
    out["stream_end"] = end_offset
    out["ring_bytes"] = RING_BYTES
    return out


# ----- the ring buffer -------------------------------------------------------


class _Lock(object):
    """Advisory flock around the (buffer, base-offset) pair.

    Readers take it shared, `trim_stream` takes it exclusive. Without it there is no safe
    order for a trim: write the base first and a reader maps its offset onto bytes that have
    not been dropped yet; write the buffer first and a reader maps its offset past the bytes
    that just went. Both produce *misaligned* output, which is the one failure this module is
    not allowed to have. On a platform with no fcntl the lock is a no-op and that window
    reopens — acceptable, because such a platform is a jobs-only runner with no sessions.
    """

    def __init__(self, path, exclusive):
        self.path = path
        self.exclusive = exclusive
        self.fd = None

    def __enter__(self):
        if fcntl is None:
            return self
        try:
            ensure_dir(os.path.dirname(self.path))
            self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(self.fd, fcntl.LOCK_EX if self.exclusive else fcntl.LOCK_SH)
        except OSError:
            self._close()               # an unlockable lock file must not block a read
        return self

    def _close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None

    def __exit__(self, *exc):
        if self.fd is not None and fcntl is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            except OSError:
                pass
        self._close()
        return False


def _read_base(name):
    offset, _extra = bus.read_cursor(base_offset_path(name))
    return offset


def stream_bounds(name):
    """(base, end) logical byte offsets of the buffer: first surviving byte, and one past EOF.

    `api.py` can use this to report a gap structurally instead of parsing the notice line
    `read_stream` returns. Cheap and lock-free on purpose — it is advisory, and a caller that
    needs the pair to be consistent should just call `read_stream`, which takes the lock.
    """
    _checked_name(name)
    base = _read_base(name)
    try:
        size = os.path.getsize(stream_path(name))
    except OSError:
        size = 0
    return base, base + size


def read_stream(name, offset):
    """(text, new_offset) for a session's output past logical `offset` — CONTRACT §11.

    Byte-offset semantics copied from `bus.read_from`, so a cockpit that reconnects resumes
    exactly and detach is therefore cheap:

    * a **half-written trailing line is left for the next call** rather than handed over in
      pieces — the writer is a tmux pipe appending as we read;
    * offsets are **raw byte counts**, never lengths of decoded text. Pane output is
      arbitrary bytes (a pane can print anything), and `bytes.decode(errors="replace")` turns
      one bad byte into a three-byte replacement character, so counting the decoded string
      would drift the reader's cursor permanently;
    * the returned `new_offset` is authoritative. It counts buffer bytes only and does NOT
      include the gap notice below, so a caller must trust it rather than computing
      `offset + len(text)` — the same rule §16 ruling 3 imposes on `/api/bus`.

    WHEN THE BUFFER HAS WRAPPED PAST YOUR OFFSET, which is a bounded live tail's normal
    behaviour and not an error: the returned text begins with one line

        [fabric] stream gap: N bytes dropped before offset X; resuming at X

    and reading continues from the oldest surviving byte. A reader therefore learns, in band
    and by exact byte count, that it missed something. It never receives bytes from one place
    labelled as another, which is the whole reason the base offset is tracked at all. The
    same notice covers the rarer case of an offset *ahead* of the buffer's end — a session
    recreated under the same name starts a fresh buffer, and replaying it silently would show
    old content at new offsets.

    A session with no record raises `SessionError`. A record whose buffer file does not exist
    yet (tmux absent, or nothing printed) is `("", offset)` — an empty answer, not an error.
    """
    _checked_name(name)
    try:
        offset = int(offset)
    except (TypeError, ValueError):
        raise SessionError("offset must be an integer byte offset, got %r" % (offset,))
    if _read_record(name) is None:
        raise SessionError("no such gb session: %r (nothing in %s). Galaxy Brain sessions are "
                           "the ones this runner created; it does not read tmux sessions it "
                           "did not start." % (name, sessions_dir()))
    if offset < 0:
        offset = 0
    path = stream_path(name)
    with _Lock(lock_path(name), exclusive=False):
        base = _read_base(name)
        try:
            size = os.path.getsize(path)
        except OSError:
            return "", offset
        end_offset = base + size
        notice = ""
        if offset < base:
            notice = "%s%d bytes dropped before offset %d; resuming at %d\n" % (
                GAP_NOTICE_PREFIX, base - offset, offset, base)
            offset = base
        elif offset > end_offset:
            notice = "%sbuffer holds %d..%d, past requested offset %d; resuming at %d\n" % (
                GAP_NOTICE_PREFIX, base, end_offset, offset, base)
            offset = base
        try:
            with open(path, "rb") as f:
                f.seek(offset - base)
                raw = f.read()
        except OSError:
            return notice, offset
    if raw and not raw.endswith(b"\n"):
        cut = raw.rfind(b"\n")
        raw = raw[:cut + 1] if cut >= 0 else b""
    return notice + raw.decode("utf-8", "replace"), offset + len(raw)


def trim_stream(name, high_water=None, keep=None):
    """Drop the oldest bytes so the buffer stays a live tail. Returns a dict of what happened.

    Called by the runner on its tick — **one owner**. A reader never trims: readers are
    plural, and a reader that dropped bytes would manufacture gaps for every other reader.

    The trim stops the pipe first, rewrites the file while nothing else holds it open, and
    only then restarts the pipe. That ordering is why offsets survive: the alternative — an
    in-place rewrite underneath a live appender — loses whatever is appended between reading
    the tail and truncating, mid-line and unaccounted for. Output produced during the stopped
    window *is* lost, but it is lost without ever having been counted, so no reader's offset
    means anything different afterwards. That is the honest cost of a bounded buffer, and it
    is why this is a live tail and not history.

    The cut is advanced to just after a newline, so the oldest surviving line is whole.
    """
    _checked_name(name)
    high_water = RING_BYTES if high_water is None else int(high_water)
    keep = RING_KEEP_BYTES if keep is None else int(keep)
    if keep >= high_water:
        raise SessionError("keep (%d) must be smaller than the high-water mark (%d)"
                           % (keep, high_water))
    path = stream_path(name)
    rec = _read_record(name)
    try:
        size = os.path.getsize(path)
    except OSError:
        return {"name": name, "trimmed": False, "reason": "no buffer", "dropped": 0}
    if size <= high_water:
        return {"name": name, "trimmed": False, "reason": "under high-water", "dropped": 0,
                "size": size}
    pane = None
    if rec is not None and tmux_available():
        try:
            probe = _probe_session(name)
        except SessionError:
            probe = None
        if probe is not None and probe["created"] == (rec.get("tmux_created") or ""):
            pane = probe["pane"]        # only ever a pane of the session we created
    if pane is not None:
        _pipe_pane_off(pane)
    dropped = 0
    with _Lock(lock_path(name), exclusive=True):
        base = _read_base(name)
        try:
            with open(path, "r+b") as f:
                raw = f.read()
                tail = raw[-keep:] if keep < len(raw) else raw
                nl = tail.find(b"\n")
                if nl >= 0:
                    tail = tail[nl + 1:]
                dropped = len(raw) - len(tail)
                f.seek(0)
                f.write(tail)
                f.truncate(len(tail))
                f.flush()
                os.fsync(f.fileno())
            bus.write_cursor(base_offset_path(name), base + dropped,
                             {"dropped_total": _dropped_total(name) + dropped,
                              "trimmed_at": now()})
        except OSError as exc:
            raise SessionError("could not trim %s: %s" % (path, exc))
        finally:
            if pane is not None:
                _pipe_pane_on(pane, path)
    return {"name": name, "trimmed": True, "dropped": dropped, "size": size - dropped,
            "base": base + dropped}


def _dropped_total(name):
    _offset, extra = bus.read_cursor(base_offset_path(name))
    try:
        return int(extra.get("dropped_total") or 0)
    except (TypeError, ValueError):
        return 0


def _reset_stream(name):
    """Create (or empty) a session's buffer, 0600, and put its base offset back to zero.

    0600 from creation, before tmux is told to append to it: the buffer holds whatever the
    agent printed, and an agent that was handed a credential can print it (CONTRACT §4.3
    makes the same exception for a job's log). A pre-existing file is re-chmodded rather than
    trusted.
    """
    path = stream_path(name)
    ensure_dir(os.path.dirname(path))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        # os.fchmod is absent on win32 (AttributeError, not OSError), so it is looked up.
        fchmod = getattr(os, "fchmod", None)
        if fchmod is not None:
            fchmod(fd, 0o600)
    except OSError:
        pass
    finally:
        os.close(fd)
    # WINDOWS (sessions run there on psmux, row 9): a mode means nothing, so the buffer would inherit
    # whatever its directory grants. It gets the job log's treatment (runner.py, CONTRACT section 4.3):
    # an owner/SYSTEM/Administrators ACL, and a buffer that cannot be made private is refused, before
    # tmux is told to append anything to it.
    if os.name == "nt" and not proc.restrict_windows_acl(path):
        raise SessionError("could not make the session buffer %s private (Windows ACL)" % path)
    bus.write_cursor(base_offset_path(name), 0, {"dropped_total": 0, "reset_at": now()})
    return path


# ----- the six signatures of CONTRACT §11 ------------------------------------


def _spec_problems(spec):
    problems = []
    if not isinstance(spec, dict):
        return ["spec must be a dict"]
    kind = spec.get("kind", "pinned")
    if kind not in SESSION_KINDS:
        problems.append("kind must be one of %s, got %r" % (list(SESSION_KINDS), kind))
    command = spec.get("command")
    if command is not None:
        if not isinstance(command, (list, tuple)) or not command:
            problems.append(
                "command must be a non-empty list of argv strings, not %r. A pulled spec is "
                "remote text: accepting one shell string would let it inject a command line "
                "through tmux's /bin/sh" % (type(command).__name__,))
        elif not all(isinstance(a, str) and a for a in command):
            problems.append("every element of command must be a non-empty string")
    # An EMPTY cwd means "unspecified — use the runner's default dir", exactly as `dispatch`
    # treats it (its own validator uses this same shape) and as `create()` below already does
    # (`spec.get("cwd") or ""`). Rejecting "" here was stricter than either, so every session
    # requested without `--cwd` was refused before it could start — the defect the first real
    # session exercise (the orchard pilot's step 1) surfaced. None and "" are both "not given";
    # a non-empty string must be a real directory on this runner.
    cwd = spec.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        problems.append("cwd must be a string when given, not %s" % type(cwd).__name__)
    elif isinstance(cwd, str) and cwd and not os.path.isdir(os.path.expanduser(cwd)):
        problems.append("cwd does not exist on this runner: %s" % cwd)
    labels = spec.get("labels")
    if labels is not None and not isinstance(labels, dict):
        problems.append("labels must be a dict of k=v strings")
    needs = spec.get("needs")
    if needs is not None:
        if not isinstance(needs, (list, tuple)):
            problems.append("needs must be a list of credential NAMES")
        elif not all(isinstance(n, str) and n for n in needs):
            problems.append("every element of needs must be a non-empty name")
    # Absent is legal and means `claude`; a present value must be one this runner knows. The
    # conductor checks the same thing (dispatch.session_spec_problems) — deliberately both,
    # because a spec can reach `create()` from a bus written by any peer, and "the conductor
    # already validated it" is an assumption about someone else's install.
    if "harness" in spec and spec.get("harness") not in HARNESSES:
        problems.append(
            "harness must be one of %s, got %r. Omit the key for %r — absent means %r"
            % (list(HARNESSES), spec.get("harness"), DEFAULT_HARNESS, DEFAULT_HARNESS))
    if "env" in spec:
        problems.append(
            "a session spec may not carry env values. Credential VALUES never travel in a "
            "spec: a spec arrives over the bus, and the bus is replayed forever in front of "
            "anyone (CONTRACT §0 rule 5). Name what is needed in `needs` and let the runner "
            "resolve it from runner.env (creds.py, §6)")
    return problems


def create(runner, name, spec):
    """Start a gb session on this machine from a pulled spec. Returns its record.

    Sessions arrive the same way jobs do — **by pull**, never by an inbound route (§10.1: a
    runner's whole inbound surface is GET-only), so `spec` is a dict the runner read off the
    bus and this function is the only thing that acts on it.

    The tmux session's name IS the gb session's name, deterministically: the bus subject
    is `fsession/<runner>/<name>` (§3.2), the buffer is `<name>.stream`, and the human's
    attach line is `tmux attach -t <name>`. One name, traceable from a bus line to a running
    pane with no lookup table. `spec_sha256` and the fabric subject are also written into the
    tmux session's own environment, so `tmux show-environment` on the box answers "what spec
    is this?" without trusting the daemon.

    Refusals, all of them deliberate:

    * a **tmux session of that name already exists but the fabric has no record of it** — the
      fabric does not adopt, modify or reuse a session a human started. That session may be
      somebody's running work.
    * a live gb session of that name already exists — end it first; `create` is not a
      restart.
    * `env` in the spec (see `_spec_problems`), a command that is not an argv list, a cwd
      that does not exist.

    THE BUFFER BEGINS AT ABOUT NOW, NOT AT THE PANE'S FIRST BYTE. tmux starts the pane's
    command as the session is created, and the pipe is attached on the next command, so a
    line printed in that gap is never captured. Measured, not theoretical: a loop printing
    immediately loses its first line or two. There is no fix available that keeps the boundary
    intact — the alternative is to start an idle shell and then type the command into it,
    which is exactly the input path this module refuses to have. So it is stated instead: a
    session's stream is a live tail from approximately session start. A *job*'s log has no
    such gap, because `proc.spawn_to_file` opens the file before the fork (§4.3); if something
    needs the first byte, it is a job, not a session.

    A record whose tmux session is gone (the runner rebooted, the pane exited) is replaced,
    and the buffer is reset to a fresh, empty one. A reader still holding an old offset is
    told so by `read_stream`'s gap notice rather than shown the new session's bytes at the old
    session's offsets.
    """
    # ORDER MATTERS, and it used to be the other way round. `_require_tmux` ran first, so on
    # a machine without tmux EVERY malformed spec was reported as "tmux is not installed" —
    # including a spec carrying `env` credentials, which is the CONTRACT §0 rule 5 leak guard.
    # This function's own docstring already claimed it "validates before it touches tmux";
    # it did not. Measured 2026-08-31 in a Linux container with no tmux, where four refusal
    # tests failed for this reason and nobody had noticed because every machine that ran them
    # had tmux. A jobs-only runner (OQ9, the Windows shape) is a SUPPORTED configuration, so
    # the suite was red on a shape the repo advertises.
    #
    # `_spec_problems` is pure — it reads the dict and returns strings — so running it first
    # has no side effect, and a malformed spec is now reported as malformed on every platform.
    # A VALID spec on a tmux-less box still gets the tmux refusal, unchanged.
    _checked_runner(runner)
    _checked_name(name)
    problems = _spec_problems(spec)
    if problems:
        raise SessionError("session spec is not usable: %s" % "; ".join(problems))
    backend = _require_backend("create session %r" % (name,))

    existing = _read_record(name)
    # Where the new session goes: its own psmux server (`gb-<name>`, refused if the name cannot
    # make one) or the environment's server, as before. Decided once, recorded, never re-derived.
    own_server = _new_session_server(name) if backend == "tmux" else ""
    server = own_server or _ENV_SERVER
    probe = _probe_session(name, server=server) if backend == "tmux" else None
    if probe is None and backend == "tmux" and existing is not None:
        # The previous session under this name may still be running on the server ITS record
        # names (an older record on the default server, say). Ask there too, so a live session
        # is never replaced just because the new one would go somewhere else.
        old_server = _server_of(existing)
        if old_server != server:
            probe = _probe_session(name, server=old_server)
    wezterm_rows = wezterm_mod.find_for_name(name) if backend == "wezterm" else []
    if probe is not None:
        if existing is None:
            raise SessionError(
                "refusing to touch tmux session %r: it exists on this machine but the fabric "
                "did not create it. The fabric never adopts, modifies or kills a session it "
                "did not start — that session may be somebody's running work. Pick another "
                "name." % (name,))
        raise SessionError("gb session %r is already running; end() it before creating a "
                           "new one (create is not a restart)" % (name,))
    stale_workspace = ""
    if wezterm_rows:
        identity = existing.get("wezterm_identity") if existing else None
        owned = wezterm_mod.probe(identity) if identity else None
        if owned is not None:
            raise SessionError("gb session %r is already running; end() it before creating a "
                               "new one (create is not a restart)" % (name,))
        # Panes in the namespace but not the recorded pane. Two readings, and they must be
        # told apart or a dead conductor can never come back:
        #
        #   * They sit in the workspace THE FABRIC ITSELF recorded for the previous session,
        #     whose pane is now gone. On the native Windows shape this is the normal state
        #     after the conductor exits: Mind's Eye composes its board/hop panels by
        #     splitting INTO the conductor's workspace, so the workspace outlives the pane it
        #     was made for. Measured 2026-09-15 on host-b: pane 1 (codex) had exited,
        #     panes 2 and 3 ("Mind's Eye · hop/board") kept gb-conductor-3edaab989743 alive,
        #     and this branch refused for nine hours while the supervisor retried every five
        #     minutes. Those panes are left exactly as they are — CONTRACT §2 still holds —
        #     and the new session is spawned into a fresh workspace beside them.
        #   * They sit in a namespace workspace the fabric has NO record of. That is
        #     somebody's work under our prefix and the refusal stands.
        recorded_ws = str((identity or {}).get("workspace") or "")
        foreign = [row for row in wezterm_rows
                   if str(row.get("workspace") or "") != recorded_ws]
        if not recorded_ws or foreign:
            raise SessionError(
                "refusing to touch WezTerm workspace for %r: it exists but does not match the "
                "fabric's recorded identity. It may hold somebody's running work." % name)
        stale_workspace = recorded_ws

    if existing is not None and not existing.get("ended_at"):
        # The previous session under this name died without anyone recording it (the runner
        # rebooted, the pane exited, somebody killed it by hand). Close its books on the bus
        # before opening a new one, or the event stream shows two `session-started` for the
        # same subject with nothing between them and a cockpit rendering session rows can
        # never settle. The reason states what was actually observed — that it was not
        # running now — and not a guess about when it stopped.
        prev_runner = existing.get("runner") or runner
        bus.append(events.session_event(
            "session-ended", prev_runner, name,
            {"kind": existing.get("kind") or "", "reason": "not running when a new session "
                                                           "was created under this name"},
            "session %s ended on %s" % (name, prev_runner),
            events.runner_subject(prev_runner)))

    kind = spec.get("kind", "pinned")
    command = list(spec.get("command") or [])
    cwd = spec.get("cwd") or ""
    labels = dict(spec.get("labels") or {})
    needs = list(spec.get("needs") or [])
    harness = spec.get("harness") or DEFAULT_HARNESS

    stream = _reset_stream(name)

    wezterm_identity = None
    if backend == "tmux":
        argv = ["new-session", "-d", "-s", name]
        if cwd:
            argv += ["-c", os.path.expanduser(cwd)]
        if command:
            # Quoted element by element and handed to tmux as ONE shell-command, which tmux runs
            # through /bin/sh. Quoting each element is what preserves argv semantics; refusing a
            # bare string upstream is what makes the quoting sufficient.
            argv += [_session_command(command)]
        code, _out, err = _tmux_at(server, argv)
        if code != 0:
            raise SessionError("tmux refused to create session %r: %s"
                               % (name, err.strip() or "exit %d" % code))
        probe = _probe_session(name, server=server, own=bool(own_server))
    else:
        try:
            wezterm_identity = wezterm_mod.create(name, cwd=cwd, command=command,
                                                  stale_workspace=stale_workspace)
            probe = wezterm_mod.probe(wezterm_identity)
        except wezterm_mod.WezTermError as exc:
            raise SessionError(str(exc))
    if probe is None:
        # Almost always means the command exited at once, so there is nothing left to clean
        # up. The rare other reading — the session lives but tmux would not describe it — is
        # named too, because no record was written and `end()` refuses to kill what the fabric
        # has no record of creating. That refusal is deliberate (see `end`), so the honest
        # instruction is the human one.
        raise SessionError("tmux created session %r and it was gone immediately after; the "
                           "command probably exited at once — check %s. If the session does "
                           "in fact exist, the fabric has no record of it and end() will "
                           "refuse to kill it; remove it by hand over ssh."
                           % (name, stream))
    if backend == "tmux":
        _pipe_pane_on(_pane_target(name, probe, bool(own_server)), stream, server=server)
    sha = spec_sha256(spec if isinstance(spec, dict) else {})
    # Best effort: old tmux builds differ here, and traceability is not worth failing a
    # create over. Never fatal, never retried.
    if backend == "tmux":
        _tmux_at(server, ["set-environment"] + _target(name) +
              ["FABRIC_SESSION", events.session_subject(runner, name)])
        _tmux_at(server, ["set-environment"] + _target(name) + ["FABRIC_SPEC_SHA", sha])

    rec = {
        "name": name,
        "runner": runner,
        "kind": kind,
        "subject": events.session_subject(runner, name),
        "backend": backend,
        "tmux": name,
        "tmux_created": probe["created"] if backend == "tmux" else "",
        # The pane id tmux gave this session. `capture_screen` requires the live pane to be this
        # one, so the screen route reads the pane gbd created and nothing named in a URL.
        "tmux_pane": probe["pane"] if backend == "tmux" else "",
        # The server it was created on (`-L` label, "" for the default), stated for readers.
        "tmux_socket": (own_server or tmux_socket()) if backend == "tmux" else "",
        "wezterm_identity": wezterm_identity,
        "command": command,
        "cwd": cwd,
        "labels": labels,
        "needs": needs,                 # NAMES only; this module never resolves them
        "harness": harness,
        "spec_sha256": sha,
        "created": now(),
        "ended_at": 0,
        "reason": "",
    }
    if own_server:
        # The session's OWN server: every later call for it (list, screen, end, attach, the
        # fleet view) reads this back. Absent on every other record, which keeps them addressed
        # exactly as before.
        rec[SERVER_FIELD] = own_server
    _write_record(rec)
    bus.append(events.session_event(
        "session-started", runner, name,
        {"kind": kind, "backend": backend, "tmux": name if backend == "tmux" else "",
         "workspace": (wezterm_identity or {}).get("workspace", ""),
         "labels": labels, "needs": needs,
         "spec_sha256": sha, "stream": stream},
        "session %s started on %s" % (name, runner),
        events.runner_subject(runner)))
    return _enrich(rec)


def list_sessions():
    """Every gb session this runner knows about, newest first. Never raises.

    Reads the fabric's OWN records — it does not enumerate the tmux server. Two reasons, and
    the second is the important one: a session with no record is not a gb session, and a
    daemon that lists a human's tmux fleet is one careless line away from acting on it.

    On a machine without tmux this is `[]` rather than an exception, because `GET
    /api/sessions` must answer on a jobs-only runner (OQ9) and "none" is the true answer.
    Liveness is `None` — not `False` — when tmux cannot be asked; a runner that has lost tmux
    is not evidence that the sessions died.
    """
    try:
        directory = sessions_dir()
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    out = []
    for entry in names:
        if not entry.endswith(".json") or entry.startswith("."):
            continue
        name = entry[:-len(".json")]
        if not NAME_RE.match(name):
            continue
        rec = _read_record(name)
        if rec is None or not rec.get("name"):
            continue
        try:
            out.append(_enrich(rec))
        except SessionError:
            continue
    out.sort(key=lambda r: (r.get("created") or 0, r.get("name") or ""), reverse=True)
    return out


def _unrecorded_on_own_server(name):
    """On psmux, whether a session of this name lives on the server its name would get. Only
    used to word a refusal; never a reason to act."""
    if tmux_socket() or not is_psmux():
        return False
    try:
        return _has_session(name, server=session_server_label(name))
    except SessionError:
        return False


def _end_own_server(name, server):
    """After the kill-session of a session on its OWN psmux server, end that server too.

    psmux 3.3.8 keeps a server (and its shells) running after the kill-session of its only
    session, with `list-sessions` empty, until `kill-server` on that label (measured on the
    Windows gate box; tmux exits the server by itself). So the per-session server leaked one
    server per ended session. The server is killed only when all of these hold:
    the label is the one this session's name derives (`gb-<name>`: one session per server by
    construction), and `list-sessions` on it answers with no session at all. A server that is
    already gone (tmux, or psmux exiting by itself) answers non-zero and nothing is done.
    Never raises: the session is already ended; a leftover server is reported by the probes.
    """
    try:
        if not server or server is _ENV_SERVER or server != session_server_label(name):
            return
        code, out, _err = _tmux_at(server, ["list-sessions", "-F", "#{session_name}"])
        if code != 0 or out.strip():
            return
        _tmux_at(server, ["kill-server"])
    except (SessionError, TmuxMissing, OSError, subprocess.SubprocessError):
        return


def end(name, reason):
    """Shut a gb session down. Idempotent. Returns the closing record.

    **This is the only thing in the module that kills a tmux session** — which is the point of
    sessions being tmux at all: they survive detach, so a reader closing a stream, a daemon
    restart, or the operator's ssh session dying must all leave the work running. Nothing else here
    calls kill.

    Two identity checks stand between this and somebody's running work:

    1. there must be a fabric record for the name — the fabric never kills a session it did
       not create, and a live tmux session with no record is a loud refusal;
    2. the live session's `#{session_created}` must equal the value recorded at creation. A
       tmux name is not an identity any more than a bare pid is (`proc.py`): a name can be
       recycled by an entirely different session. A mismatch — or a record with no recorded
       stamp, which cannot be verified at all — refuses. Refusing to kill is the conservative
       failure; killing the wrong session destroys running work, and a human with ssh can
       always finish the job by hand.

    Idempotent by keeping the record: a second call finds `ended_at` set, appends no second
    `session-ended`, and reports `already_ended`. An unknown name raises, because silently
    succeeding on a typo would report a shutdown that never happened.
    """
    _checked_name(name)
    rec = _read_record(name)
    if rec is None:
        if tmux_available() and (_has_session(name) or _unrecorded_on_own_server(name)):
            raise SessionError(
                "refusing to kill tmux session %r: the fabric has no record of creating it. "
                "It may be somebody's running work. Kill it by hand if that is what you "
                "want." % (name,), code="no-record")
        raise SessionError("no such gb session: %r (nothing in %s)"
                           % (name, sessions_dir()), code="no-record")
    runner = rec.get("runner") or ""
    already = bool(rec.get("ended_at"))
    result = dict(rec)
    backend = rec.get("backend") or "tmux"
    result["already_ended"] = already
    result["backend_absent"] = ((backend == "tmux" and not tmux_available()) or
                                (backend == "wezterm" and not wezterm_mod.available()))
    result["tmux_absent"] = backend == "tmux" and not tmux_available()
    result["killed"] = False

    probe = None
    server = _server_of(rec) if backend == "tmux" else _ENV_SERVER
    own = _own_server(rec)
    if backend == "tmux" and tmux_available():
        probe = _probe_session(name, server=server, own=own)
    if probe is not None:
        recorded = rec.get("tmux_created") or ""
        if not recorded or probe["created"] != recorded:
            raise SessionError(
                "refusing to kill tmux session %r: it was created at %r but the fabric's "
                "record says %r, so this is not the session the fabric started. Nothing was "
                "killed." % (name, probe["created"], recorded or "(unrecorded)"),
                code="identity-mismatch")
        _pipe_pane_off(_pane_target(name, probe, own), server=server)
        code, _out, err = _tmux_at(server, ["kill-session"] + _target(name))
        if code != 0 and _has_session(name, server=server):
            raise SessionError("tmux would not kill session %r: %s"
                               % (name, err.strip() or "exit %d" % code), code="kill-failed")
        result["killed"] = True
        if own:
            _end_own_server(name, server)
    elif backend == "wezterm" and wezterm_mod.available():
        try:
            probe = wezterm_mod.probe(rec.get("wezterm_identity"))
            if probe is not None:
                result["killed"] = wezterm_mod.kill(rec.get("wezterm_identity"))
        except wezterm_mod.WezTermError as exc:
            raise SessionError(str(exc))

    if already:
        return _enrich(result)          # no second bus event; the books are already closed
    rec["ended_at"] = now()
    rec["reason"] = str(reason or "")
    _write_record(rec)
    result.update(rec)
    bus.append(events.session_event(
        "session-ended", runner, name,
        {"kind": rec.get("kind") or "", "reason": rec["reason"]},
        "session %s ended on %s" % (name, runner or "this runner"),
        events.runner_subject(runner)))
    return _enrich(result)


# ----- the rendered screen (GET /api/sessions/<name>/screen) -------------------

#: A tmux pane id. The only target `capture_screen` ever hands to capture-pane.
PANE_ID_RE = re.compile(r"^%[0-9]+$")


def has_record(name):
    """True when `name` is a usable session name with a record on disk. Never raises, never
    forks, never writes: it is what the screen route asks before it spends a capture."""
    try:
        return _read_record(_checked_name(name)) is not None
    except SessionError:
        return False


def capture_screen(name):
    """What the session's pane SHOWS right now, rendered by tmux. A read; nothing is sent.

    Returns `{name, cols, rows, captured_at, text, truncated, bytes}`. `text` is the VISIBLE
    screen only (`capture-pane -p -e -N`, deliberately with no `-S`/`-E`, so no scrollback is
    ever read: security review C1), filtered to SGR colour plus `\n`/`\t` (`screen.sanitize`, C2) and
    capped at 256 KiB JSON-encoded (`screen.cap_json_bytes`).

    THE TARGET COMES FROM THE RECORD, NEVER FROM THE CALLER (C3). `name` is checked against
    `NAME_RE` and must have a record; tmux is asked for that session by its exact-match target;
    the live session's creation stamp must equal the record's `tmux_created`, and when the record
    carries `tmux_pane` the live pane must be that pane. Only then is the pane id (validated as
    `%<digits>`) passed to capture-pane, as one argv element: `_tmux` never builds a shell line.

    Raises `NoSuchSession` (404), `NoPane` (409), `TmuxMissing`/`SessionBackendMissing` (503),
    or `SessionError` for a wedged or empty capture (503). Never returns an empty text.
    """
    try:
        _checked_name(name)
    except SessionError:
        raise NoSuchSession("no such session: not a usable session name")
    rec = _read_record(name)
    if rec is None:
        raise NoSuchSession("no such session: %s" % name)
    backend = rec.get("backend") or "tmux"
    if backend != "tmux":
        raise SessionBackendMissing("screen capture serves tmux/psmux sessions only; %s is a "
                                    "%s session" % (name, backend))
    _require_tmux("capture a session screen")
    server = _server_of(rec)
    own = _own_server(rec)
    code, out, _err = _tmux_at(server, ["list-panes", "-s"] + _target(name) +
                               ["-F", "#{pane_id} #{session_name} #{session_created} "
                                      "#{pane_width} #{pane_height}" +
                                      (" #{window_index}" if own else "")])
    found = None
    if code == 0:
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1] == name:
                found = parts
                break
    if found is None:
        raise NoPane("session %s has no live pane" % name)
    pane, created = found[0], found[2]
    if created != (rec.get("tmux_created") or ""):
        raise NoPane("the tmux session now called %s is not the one gbd created" % name)
    recorded = rec.get("tmux_pane") or ""
    if recorded and recorded != pane:
        raise NoPane("session %s's recorded pane is gone" % name)
    if not PANE_ID_RE.match(pane):
        raise NoPane("tmux reported an unusable pane id for %s" % name)

    def _dim(i):
        try:
            return int(found[i])
        except (IndexError, ValueError):
            return None

    # On its own psmux server the capture is addressed `=<name>:<window_index>`, never a bare
    # `%N`; the pane it reaches was just proved to be the recorded one, above.
    target = _pane_target(name, {"pane": pane, "window": found[5] if len(found) > 5 else ""}, own)
    # C1: no -S, no -E. The visible screen and nothing above it.
    code, out, _err = _tmux_at(server, ["capture-pane", "-p", "-e", "-N", "-t", target])
    if code != 0:
        raise NoPane("session %s's pane went away during the capture" % name)
    text, truncated = screen_mod.cap_json_bytes(screen_mod.sanitize(out))
    if not text:
        raise SessionError("tmux returned an empty capture for %s" % name)
    return {"name": name, "cols": _dim(3), "rows": _dim(4), "captured_at": now(),
            "text": text, "truncated": truncated, "bytes": len(text.encode("utf-8"))}


def attach_hint(runner, name):
    """The literal command a HUMAN runs to attach interactively. Returns a string.

    ```
    ssh -t <runner> tmux attach -t <name>
    ```

    **It does not execute it, and nothing in this module ever will.** Human interactive
    attach is the operator's own credentialed hands over the tailnet — their ssh keys, their terminal,
    their machine's identity — which is categorically different from a route on a daemon that
    types into a pane. That difference is the entire security boundary (CONTRACT §7): the
    fabric hands a human a line of text; the human's own credentials do the rest. The CLI
    prints this; the daemon never runs it.

    Both names are validated first, so the string handed to a human's shell cannot carry a
    `;` or a `$(...)` that arrived in a spec off the bus.

    When `FABRIC_TMUX_SOCKET` is set the hint includes `-L <label>`, because the fabric's
    sessions then live on a non-default tmux server and §11's bare literal would send the operator
    to an empty one. A hint that does not work is worse than a hint that differs from the
    contract by four characters. A session on its own psmux server (`tmux_server` in its record)
    gets that server's label, read from the record on this machine.
    """
    _checked_runner(runner)
    _checked_name(name)
    rec = _read_record(name)
    if rec and rec.get("backend") == "wezterm":
        identity = rec.get("wezterm_identity") or {}
        workspace = identity.get("workspace") or ""
        if workspace:
            return "wezterm connect local --workspace %s" % workspace
    # The record's own server when it names one (one psmux server per session); otherwise the
    # environment's label, exactly as before.
    label = record_server(rec) if rec else tmux_socket()
    tmux_cmd = "tmux -L %s attach -t %s" % (label, name) if label else \
        "tmux attach -t %s" % name
    return "ssh -t %s %s" % (runner, tmux_cmd)
