"""Small tmux-shaped adapter over WezTerm for Brainstem on Windows.

Brainstem's policy, classification and web UI are intentionally left unchanged.
This module translates the narrow terminal operations they use into WezTerm mux
operations and keeps tmux-style metadata in a private JSON sidecar.

WHERE THIS CAME FROM, because main never wrote it. It is the fork's own file,
from the unpacked tree host-a ran stemd from
(`workspace/brainstem-download/brainstem-main`, cut from main at 374d873). The
bytes came off host-a through job 20260928-022737-e7e79e and were checked
by sha256 against host-a's own listing (1cf1ad0bf6756f70…; the fork's
inventory receipt, a dated record). Ported ADOPT-AND-
UPSTREAM under a maintainer's ruling on bar item 8. The only changes from those bytes
are CRLF -> LF, this paragraph, and `selftest()` at the bottom — the adapter's
behaviour is the fork's, deliberately, so what ran on host-a is what main
now carries.

WHO SELECTS IT is `_stem.terminal_backend()`, not this module: WezTerm on
native Windows when a wezterm binary is found and $COCKPIT_TMUX is unset. Note
the naming it assumes — sessions are WezTerm workspaces called
`gb-<session>-<12 hex>`, which is galaxy-brain's spawn convention; a WezTerm
window under any other workspace name is invisible here by design.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from urllib.parse import unquote, urlparse


_WORKSPACE = re.compile(r"^gb-(.+)-([0-9a-f]{12})$")
_ACTIVITY = {}
_SCREEN_HASH = {}


def wezterm_bin():
    explicit = os.environ.get("COCKPIT_WEZTERM") or os.environ.get("GB_WEZTERM")
    if explicit and os.path.isfile(explicit):
        return explicit
    found = shutil.which("wezterm") or shutil.which("wezterm.exe")
    if found:
        return found
    for candidate in (
            os.path.join(os.environ.get("ProgramFiles") or "", "WezTerm", "wezterm.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA") or "", "Programs", "WezTerm",
                         "wezterm.exe")):
        if os.path.isfile(candidate):
            return candidate
    return ""


def available():
    return bool(wezterm_bin())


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


def _cli(args, text=None, timeout=10):
    exe = wezterm_bin()
    if not exe:
        return 127, ""
    try:
        payload = text.encode("utf-8") if isinstance(text, str) else text
        proc = subprocess.run(
            [exe, "cli", "--prefer-mux"] + list(args),
            input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, **_hidden_win_kwargs())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 127, ""
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def _rows():
    rc, out = _cli(["list", "--format", "json"])
    if rc:
        return []
    try:
        rows = json.loads(out or "[]")
    except ValueError:
        return []
    return [r for r in rows if isinstance(r, dict) and _session(r)]


def _session(row):
    match = _WORKSPACE.match(str(row.get("workspace") or ""))
    return match.group(1) if match else ""


def _pane(row):
    return "%%%s" % row.get("pane_id")


def _window(row):
    return "@%s" % row.get("window_id")


def _cwd(row):
    value = str(row.get("cwd") or "")
    parsed = urlparse(value)
    path = unquote(parsed.path or value)
    if os.name == "nt" and re.match(r"^/[A-Za-z]:/", path):
        path = path[1:]
    return path.replace("/", os.sep)


def _target(value, rows=None):
    rows = _rows() if rows is None else rows
    value = str(value or "")
    if value.startswith("="):
        value = value[1:]
    if value.startswith("%"):
        return next((r for r in rows if _pane(r) == value), None)
    if value.startswith("@"):
        return next((r for r in rows if _window(r) == value), None)
    return next((r for r in rows if _session(r) == value), None)


def _state_home():
    return os.environ.get("CC_COCKPIT_STATE") or os.path.expanduser("~/.cockpit")


def _meta_path():
    return os.path.join(_state_home(), "wezterm-metadata.json")


def _load_meta():
    try:
        with open(_meta_path(), "r", encoding="utf-8") as source:
            value = json.load(source)
    except (OSError, ValueError):
        return {"panes": {}, "windows": {}}
    return value if isinstance(value, dict) else {"panes": {}, "windows": {}}


def _save_meta(value):
    path = _meta_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".wezterm-meta-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as dest:
            json.dump(value, dest, sort_keys=True)
            dest.write("\n")
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _options(row, meta=None):
    meta = _load_meta() if meta is None else meta
    pane = meta.get("panes", {}).get(_pane(row), {})
    window = meta.get("windows", {}).get(_window(row), {})
    out = dict(window)
    out.update(pane)
    # Galaxy Brain records the harness at creation.  It is a safe fallback for
    # the pane option before the first lifecycle hook stamps it.
    if "@stem_harness" not in out:
        state = os.environ.get("GB_STATE") or os.environ.get("FABRIC_STATE") or \
            os.path.expanduser("~/.fabric")
        record = os.path.join(state, "sessions", "%s.json" % _session(row))
        try:
            with open(record, "r", encoding="utf-8") as source:
                rec = json.load(source)
            identity = rec.get("wezterm_identity") or {}
            if (str(identity.get("workspace") or "") == str(row.get("workspace") or "") and
                    rec.get("harness")):
                out["@stem_harness"] = rec["harness"]
        except (OSError, ValueError, AttributeError):
            pass
    return out


def _capture(row, escapes=False):
    args = ["get-text", "--pane-id", str(row.get("pane_id")),
            "--start-line", "-400"]
    if escapes:
        args.append("--escapes")
    rc, out = _cli(args)
    if rc:
        return rc, ""
    out = out.replace("\r\n", "\n").replace("\r", "\n")
    # WezTerm emits ISO-2022 charset selection escapes alongside SGR when
    # --escapes is requested. tmux capture-pane -e does not, and Brainstem's
    # anchored footer grammar correctly treats unknown leading bytes as unsafe.
    out = out.replace("\x1b(B", "").replace("\x1b)0", "")
    key = _pane(row)
    marker = hash(out)
    if _SCREEN_HASH.get(key) != marker:
        _SCREEN_HASH[key] = marker
        _ACTIVITY[key] = int(time.time())
    return 0, out


def _format(row, fmt):
    opts = _options(row)
    harness = opts.get("@stem_harness") or ""
    title = str(row.get("title") or "")
    command = harness if harness in ("claude", "codex") else os.path.basename(
        title.split("|", 1)[0].strip())
    command = command.replace("|", "").replace("\r", "").replace("\n", "")
    values = {
        "session_name": _session(row), "window_index": "1",
        "window_id": _window(row), "window_name": "agent",
        "window_activity": str(_ACTIVITY.get(_pane(row), 0)),
        "pane_id": _pane(row), "pane_current_command": command,
        "pane_current_path": _cwd(row), "pane_pipe": "1",
        "pane_in_mode": "0", "window_width": str((row.get("size") or {}).get("cols") or 80),
        "window_height": str((row.get("size") or {}).get("rows") or 24),
    }
    out = str(fmt)
    for name, value in values.items():
        out = out.replace("#{%s}" % name, value)
    for name in re.findall(r"#\{(@[^}]+)\}", out):
        out = out.replace("#{%s}" % name, str(opts.get(name) or ""))
    return out


def _arg_after(args, flag, default=""):
    try:
        return args[args.index(flag) + 1]
    except (ValueError, IndexError):
        return default


def _spawn(args):
    name = _arg_after(args, "-s") or _arg_after(args, "-t")
    name = str(name).lstrip("=").split(":", 1)[0]
    if not name:
        return 1, ""
    workspace = "gb-%s-%s" % (name, uuid.uuid4().hex[:12])
    cmd = ["spawn", "--new-window", "--workspace", workspace]
    cwd = _arg_after(args, "-c")
    if cwd:
        cmd += ["--cwd", os.path.expanduser(cwd)]
    # tmux receives one shell command at the tail.  On Windows run it through
    # cmd so existing Brainstem command construction retains its semantics.
    tail = args[-1] if args and not str(args[-1]).startswith("-") else ""
    if tail and tail not in (name, cwd) and tail not in ("new-session", "new-window"):
        cmd += ["--", "cmd.exe", "/d", "/s", "/c", tail]
    return _cli(cmd)


_KEYS = {
    "Enter": "\r", "Escape": "\x1b", "Esc": "\x1b", "Space": " ",
    "BSpace": "\x08", "Tab": "\t", "C-c": "\x03", "C-u": "\x15",
    "C-r": "\x12", "C-e": "\x05", "C-a": "\x01", "Up": "\x1b[A",
    "Down": "\x1b[B", "Left": "\x1b[D", "Right": "\x1b[C",
}


def run(args, timeout=10):
    """Return the ``(rc, stdout)`` shape of ``_stem.tmux``."""
    if not args:
        return 1, ""
    verb = args[0]
    rows = _rows()
    if verb == "list-windows":
        fmt = _arg_after(args, "-F")
        return 0, "".join(_format(r, fmt) + "\n" for r in rows)
    if verb in ("list-panes", "list-sessions"):
        target = _arg_after(args, "-t")
        selected = [r for r in rows if not target or _target(target, [r]) is not None]
        fmt = _arg_after(args, "-F")
        if verb == "list-sessions":
            selected = list({str(r.get("workspace")): r for r in selected}.values())
        return 0, "".join(_format(r, fmt) + "\n" for r in selected)
    if verb == "has-session":
        return (0 if _target(_arg_after(args, "-t"), rows) else 1), ""
    if verb == "capture-pane":
        row = _target(_arg_after(args, "-t"), rows)
        return _capture(row, "-e" in args) if row else (1, "")
    if verb == "display-message":
        row = _target(_arg_after(args, "-t"), rows)
        fmt = args[-1] if args else ""
        return (0, _format(row, fmt) + "\n") if row else (1, "")
    if verb in ("set-option", "set"):
        row = _target(_arg_after(args, "-t"), rows)
        if row is None:
            return 1, ""
        items = [a for a in args[1:] if a not in ("-p", "-w", "-q", "-u", "-g")]
        target = _arg_after(args, "-t")
        if target in items:
            items.remove(target)
        if "-t" in items:
            items.remove("-t")
        key = next((a for a in items if str(a).startswith("@")), "")
        if key:
            meta = _load_meta()
            bucket = "panes" if "-p" in args else "windows"
            ident = _pane(row) if bucket == "panes" else _window(row)
            store = meta.setdefault(bucket, {}).setdefault(ident, {})
            if "-u" in args:
                store.pop(key, None)
            else:
                try:
                    store[key] = args[args.index(key) + 1]
                except IndexError:
                    store[key] = ""
            _save_meta(meta)
        return 0, ""
    if verb == "show-options":
        row = _target(_arg_after(args, "-t"), rows)
        key = next((a for a in args if str(a).startswith("@")), "")
        return (0, str(_options(row).get(key) or "") + "\n") if row else (1, "")
    if verb == "send-keys":
        row = _target(_arg_after(args, "-t"), rows)
        if row is None:
            return 1, ""
        target = _arg_after(args, "-t")
        start = args.index(target) + 1
        values = [a for a in args[start:] if a not in ("-l", "--")]
        payload = "".join(str(a) if "-l" in args else _KEYS.get(str(a), str(a))
                          for a in values)
        return _cli(["send-text", "--no-paste", "--pane-id",
                     str(row.get("pane_id"))], text=payload)
    if verb == "pipe-pane":
        # WezTerm has no pipe-pane.  Capture polling supplies the rendered-screen
        # activity signal; reporting success keeps the daemon on that path.
        return 0, ""
    if verb in ("new-session", "new-window"):
        return _spawn(args)
    if verb in ("kill-pane", "kill-session"):
        row = _target(_arg_after(args, "-t"), rows)
        return _cli(["kill-pane", "--pane-id", str(row.get("pane_id"))]) \
            if row else (1, "")
    # Layout-only verbs are handled by the web composer on Windows.  Returning
    # unsupported is safer than claiming an arrangement was changed.
    return 1, ""


# ----- selftest --------------------------------------------------------------
#
# bin/*.py is not discovered by run-tests.sh, so this is CALLED from stemd's
# selftest rather than run on its own. It drives the adapter against a fake
# `wezterm` executable (a logging Python script) so it runs on Linux with no
# WezTerm installed — which is the only way main can keep this file honest,
# since no CI machine runs WezTerm. What it pins is the tmux-shaped contract
# `_stem` relies on, not WezTerm itself: a real `wezterm cli` changing its JSON
# would pass here and fail on host-b, and that is stated rather than hidden.

_FAKE_WEZTERM = r'''#!%(python)s
import json, os, sys
d = os.environ["FAKE_WEZ_DIR"]
argv = sys.argv[1:]
data = sys.stdin.buffer.read().decode("utf-8") if argv[2:3] == ["send-text"] else ""
with open(os.path.join(d, "log"), "a", encoding="utf-8") as f:
    f.write(json.dumps([argv, data]) + "\n")
verb = argv[2] if len(argv) > 2 else ""
def slurp(name):
    try:
        with open(os.path.join(d, name), encoding="utf-8", newline="") as f:
            return f.read()
    except OSError:
        return None
if verb == "list":
    sys.stdout.write(slurp("list.json") or "[]")
elif verb == "get-text":
    body = slurp("text_" + argv[argv.index("--pane-id") + 1])
    if body is None:
        sys.exit(1)
    sys.stdout.write(body)
elif verb == "spawn":
    sys.stdout.write("9\n")
sys.exit(0)
'''


def _fake_log(tmp):
    with open(os.path.join(tmp, "log"), encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def selftest():
    """Raise AssertionError on the first broken contract; return a summary.
    Restores every environment variable and module cache it touches."""
    import sys
    saved = {k: os.environ.get(k) for k in (
        "COCKPIT_WEZTERM", "GB_WEZTERM", "PATH", "ProgramFiles", "LOCALAPPDATA",
        "CC_COCKPIT_STATE", "GB_STATE", "FABRIC_STATE", "FAKE_WEZ_DIR")}
    tmp = tempfile.mkdtemp(prefix="stem-wezterm-")
    try:
        empty = os.path.join(tmp, "empty")
        os.makedirs(empty)
        for k in ("COCKPIT_WEZTERM", "GB_WEZTERM", "FABRIC_STATE"):
            os.environ.pop(k, None)
        os.environ["PATH"] = empty
        os.environ["ProgramFiles"] = empty
        os.environ["LOCALAPPDATA"] = empty
        os.environ["CC_COCKPIT_STATE"] = os.path.join(tmp, "home")
        # Never ~/.fabric: _options() reads galaxy-brain's session records.
        os.environ["GB_STATE"] = os.path.join(tmp, "gb-state")
        os.environ["FAKE_WEZ_DIR"] = tmp

        # 1) NO BINARY, NO BACKEND. The negative control for everything below:
        #    with nothing on PATH or in the install locations it is unavailable
        #    and the inventory degrades to an empty fleet rather than raising.
        assert not available(), wezterm_bin()
        assert run(["list-windows", "-F", "#{session_name}"]) == (0, ""), \
            "no wezterm must read as an empty fleet, not raise"
        assert _cli(["list"]) == (127, "")
        os.environ["COCKPIT_WEZTERM"] = os.path.join(tmp, "missing.exe")
        assert not available(), "an explicit path to nothing is not a binary"

        #    The per-user installer's location is found with no PATH entry and
        #    no override.
        del os.environ["COCKPIT_WEZTERM"]
        per_user = os.path.join(tmp, "lad", "Programs", "WezTerm")
        os.makedirs(per_user)
        with open(os.path.join(per_user, "wezterm.exe"), "w", encoding="utf-8") as f:
            f.write("")
        os.environ["LOCALAPPDATA"] = os.path.join(tmp, "lad")
        assert wezterm_bin() == os.path.join(per_user, "wezterm.exe"), wezterm_bin()
        os.environ["LOCALAPPDATA"] = empty

        # NATIVE WINDOWS STOPS HERE, said rather than failed: the fake wezterm
        # below is a shebang script, which CreateProcess cannot execute. The
        # contracts after this point are pure argv translation and run on
        # every POSIX host, which is where this suite runs today.
        if os.name == "nt":
            return "wezterm adapter: 1 contract (fake-binary contracts skipped on nt)"

        exe = os.path.join(tmp, "wezterm")
        with open(exe, "w", encoding="utf-8") as f:
            f.write(_FAKE_WEZTERM % {"python": sys.executable})
        os.chmod(exe, 0o755)
        os.environ["COCKPIT_WEZTERM"] = exe
        assert available() and wezterm_bin() == exe

        rows = [
            {"workspace": "gb-alpha-0123456789ab", "pane_id": 3, "window_id": 2,
             "title": "claude | x", "cwd": "file:///home/you/alpha",
             "size": {"cols": 120, "rows": 40}},
            {"workspace": "gb-beta-ba9876543210", "pane_id": 5, "window_id": 4,
             "title": "pwsh", "cwd": "file:///C:/Users/you/beta"},
            # Not galaxy-brain's naming, so not sessions: the negative controls
            # for the workspace filter.
            {"workspace": "default", "pane_id": 7, "window_id": 6, "title": "x"},
            {"workspace": "gb-alpha-nothex", "pane_id": 8, "window_id": 8},
        ]
        with open(os.path.join(tmp, "list.json"), "w", encoding="utf-8") as f:
            json.dump(rows, f)

        # 2) THE INVENTORY SPEAKS tmux's -F grammar, restricted to gb-* rows.
        fmt = ("#{session_name}|#{window_index}|#{window_id}|#{window_name}|"
               "#{@cc_state}|#{pane_id}|#{window_width}")
        rc, out = run(["list-windows", "-a", "-F", fmt])
        assert rc == 0 and out.splitlines() == [
            "alpha|1|@2|agent||%3|120", "beta|1|@4|agent||%5|80"], out
        assert run(["has-session", "-t", "=alpha"])[0] == 0
        assert run(["has-session", "-t", "default"])[0] == 1, \
            "a non-gb workspace must not be addressable as a session"
        assert run(["list-panes", "-t", "%5", "-F", "#{pane_current_command}"]) \
            == (0, "pwsh\n")

        # 3) OPTIONS persist in the sidecar, per pane (-p) or per window, and
        #    -u removes them. That sidecar is the only place @cc_state lives on
        #    this backend, so it has to outlive the process that wrote it.
        assert run(["set-option", "-w", "-t", "@2", "@cc_state", "working"]) == (0, "")
        assert run(["set-option", "-p", "-t", "%3", "@stem_harness", "codex"]) == (0, "")
        assert run(["list-windows", "-F", "#{@cc_state}"])[1].splitlines() == ["working", ""]
        assert run(["show-options", "-t", "%3", "@stem_harness"]) == (0, "codex\n")
        assert run(["list-windows", "-F", "#{pane_current_command}"])[1] \
            .splitlines()[0] == "codex", "a stamped harness names the command"
        assert os.path.isfile(_meta_path())
        run(["set-option", "-w", "-u", "-t", "@2", "@cc_state"])
        assert run(["list-windows", "-F", "#{@cc_state}"])[1].splitlines() == ["", ""]
        assert run(["set-option", "-t", "@404", "@cc_state", "x"])[0] == 1, \
            "an option on a window that does not exist must fail, not succeed"

        #    The harness falls back to galaxy-brain's session record, but only
        #    when that record names THIS workspace — a stale record for a
        #    recycled name must not stamp a harness on a stranger.
        rec = os.path.join(tmp, "gb-state", "sessions", "beta.json")
        os.makedirs(os.path.dirname(rec))
        with open(rec, "w", encoding="utf-8") as f:
            json.dump({"harness": "claude", "wezterm_identity":
                       {"workspace": "gb-beta-ba9876543210"}}, f)
        assert run(["show-options", "-t", "%5", "@stem_harness"]) == (0, "claude\n")
        with open(rec, "w", encoding="utf-8") as f:
            json.dump({"harness": "claude", "wezterm_identity":
                       {"workspace": "gb-beta-000000000000"}}, f)
        assert run(["show-options", "-t", "%5", "@stem_harness"]) == (0, "\n")

        # 4) CAPTURE normalises what WezTerm adds and tmux never emits: CRLF,
        #    and the ISO-2022 charset escapes that would otherwise sit in front
        #    of the footer and make the anchored grammar read it as unsafe.
        with open(os.path.join(tmp, "text_3"), "w", encoding="utf-8", newline="") as f:
            f.write("\x1b(Bline one\r\n\x1b[1m\u276f\x1b[0m \r\n")
        rc, out = run(["capture-pane", "-p", "-e", "-t", "%3"])
        assert (rc, out) == (0, "line one\n\x1b[1m\u276f\x1b[0m \n"), repr(out)
        assert "--escapes" in _fake_log(tmp)[-1][0], "-e must ask for escapes"
        assert run(["capture-pane", "-p", "-t", "%5"])[0] == 1, \
            "a pane get-text cannot read is a failed capture"
        assert run(["list-windows", "-F", "#{window_activity}"])[1] \
            .splitlines()[0] != "0", "a changed screen is activity"

        # 5) KEYS: tmux key names become bytes, -l stays literal, and nothing
        #    goes through bracketed paste (a paste would not submit).
        open(os.path.join(tmp, "log"), "w", encoding="utf-8").close()
        assert run(["send-keys", "-t", "%3", "-l", "--", "Enter"])[0] == 0
        assert run(["send-keys", "-t", "%3", "Enter"])[0] == 0
        assert run(["send-keys", "-t", "%404", "Enter"])[0] == 1
        sends = [(a, d) for a, d in _fake_log(tmp) if a[2:3] == ["send-text"]]
        assert [d for _a, d in sends] == ["Enter", "\r"], sends
        assert all("--no-paste" in a and a[a.index("--pane-id") + 1] == "3"
                   for a, _d in sends), sends

        # 6) WHAT IT CANNOT DO IT SAYS. pipe-pane "succeeds" (stemd polls
        #    snapshots instead); layout verbs fail rather than claim a layout.
        assert run(["pipe-pane", "-O", "-t", "%3", "cat"]) == (0, "")
        assert run(["split-window", "-t", "%3"])[0] == 1
        assert run([]) == (1, "")

        # 7) new-session becomes a spawn into a fresh gb-* workspace, with the
        #    tail command run through cmd.exe as tmux would run it in a shell.
        open(os.path.join(tmp, "log"), "w", encoding="utf-8").close()
        assert run(["new-session", "-d", "-s", "gamma", "-c", "/w/g", "claude"])[0] == 0
        spawn = next(a for a, _d in _fake_log(tmp) if a[2:3] == ["spawn"])
        ws = spawn[spawn.index("--workspace") + 1]
        assert _WORKSPACE.match(ws) and _WORKSPACE.match(ws).group(1) == "gamma", ws
        assert spawn[spawn.index("--cwd") + 1] == "/w/g", spawn
        assert spawn[-6:] == ["--", "cmd.exe", "/d", "/s", "/c", "claude"], spawn
        assert run(["new-session", "-d"]) == (1, ""), "no name, no spawn"

        # 8) A Windows cwd URL loses the slash before its drive letter — only
        #    when os.name says Windows. os.name is flipped for one call, not
        #    around anything that might consult it for real.
        row = {"cwd": "file:///C:/Users/you"}
        real_name = os.name
        try:
            os.name = "nt"
            nt_cwd = _cwd(row)
        finally:
            os.name = real_name
        assert nt_cwd.replace(os.sep, "/") == "C:/Users/you", nt_cwd
        assert _cwd(row) == "/C:/Users/you", "POSIX keeps the path as given"
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        _ACTIVITY.clear()
        _SCREEN_HASH.clear()
        shutil.rmtree(tmp, ignore_errors=True)
    return "wezterm adapter: 8 contracts"
