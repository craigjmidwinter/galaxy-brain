"""test_sessions_fake_tmux.py: gb sessions against a FAKE tmux, so the Windows cell can run them.

WINDOWS.md row 9 ("Sessions: gb session/sessions/attach") says psmux sessions are proven by hand only,
because CI on Windows installs no psmux and tests/test_sessions.py needs a real tmux. This file is the
psmux-free layer: `GB_TMUX` points at a launcher that runs a small Python script, which keeps its
sessions in a JSON file and records every call. It runs on EVERY platform (Linux, macOS and the Windows
cell), uses no tmux, no psmux and no network, and never touches a real server, because there is none.

What it proves, with the module's own code on the real `os.name`:

  * backend selection: `GB_TMUX` is honoured, a bad path degrades to "no backend" with the variable named
    in the message, and the Windows install hint appears when the OS says nt;
  * `create` hands tmux (or psmux) exactly one `new-session -d -s <name> [-c cwd] <command>` whose command
    is `_session_command(command)`, quoted for the platform (POSIX shlex, or the PowerShell call form on
    Windows); argv elements with spaces and quotes survive;
  * EVERY later call targets the session EXACTLY (`-t =<name>`) or by pane id, never by a bare name that
    tmux would prefix-match; with `GB_TMUX_SOCKET` every call carries `-L <label>`;
  * no call anywhere is a verb that types into a pane (the read-only boundary, on the wire this time);
  * `get_session`, `list_sessions` and `end` follow the fake's state; `end` refuses a session the fabric has
    no record of and never calls `kill-session` for it, and refuses a recorded name whose creation stamp no
    longer matches (a reused name is not the same session);
  * `attach_hint` prints the literal command a human runs, with `-L` when a socket label is set, and refuses
    a name or runner that could carry a shell metacharacter.

What it does NOT prove, said so the row can stay honest: that psmux itself answers these calls the way the
fake does, that `cat >> file` works as a pipe-pane command on Windows (it does not: row 35), or anything
about a real pane. Those stay measured by hand on a Windows host.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

from galaxybrain import sessions

FAKE = r'''
import json, os, sys, time
state_path = os.environ["FAKE_TMUX_STATE"]
log_path = os.environ["FAKE_TMUX_LOG"]
argv = sys.argv[1:]
with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps(argv) + "\n")
try:
    with open(state_path, encoding="utf-8") as f:
        st = json.load(f)
except (OSError, ValueError):
    st = {"next": 1, "sessions": {}}
if argv[:1] == ["-L"]:
    argv = argv[2:]
verb, rest = (argv[0] if argv else ""), argv[1:]

def target():
    t = rest[rest.index("-t") + 1]
    return t[1:] if t.startswith("=") else t        # an exact-match target, as real tmux reads it

def save():
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(st, f)

def by_pane(p):
    for n, s in st["sessions"].items():
        if s["pane"] == p:
            return n, s
    return None, None

if verb == "new-session":
    name = rest[rest.index("-s") + 1]
    if name in st["sessions"]:
        sys.stderr.write("duplicate session: %s\n" % name); sys.exit(1)
    cwd = rest[rest.index("-c") + 1] if "-c" in rest else ""
    cmd = rest[-1] if rest[-1] not in (name, cwd) and not rest[-1].startswith("-") else ""
    st["sessions"][name] = {"pane": "%%%d" % st["next"], "created": str(1790000000 + st["next"]),
                            "cwd": cwd, "command": cmd, "env": {}, "pipe": "", "w": 120, "h": 40,
                            "screen": "hello from the fake pane\nsecond row"}
    st["next"] += 1
    save(); sys.exit(0)
if verb in ("has-session", "list-panes", "set-environment", "kill-session"):
    name = target()
    if name not in st["sessions"]:
        sys.stderr.write("can't find session: %s\n" % name); sys.exit(1)
    s = st["sessions"][name]
    if verb == "list-panes":
        fmt = rest[rest.index("-F") + 1]
        for k, v in (("#{pane_id}", s["pane"]), ("#{session_name}", name),
                     ("#{session_created}", s["created"]), ("#{pane_width}", str(s["w"])),
                     ("#{pane_height}", str(s["h"]))):
            fmt = fmt.replace(k, v)
        print(fmt)
    elif verb == "set-environment":
        s["env"][rest[-2]] = rest[-1]; save()
    elif verb == "kill-session":
        del st["sessions"][name]; save()
    sys.exit(0)
if verb == "pipe-pane":
    n, s = by_pane(rest[rest.index("-t") + 1])
    if s is None:
        sys.stderr.write("can't find pane\n"); sys.exit(1)
    s["pipe"] = rest[-1] if len(rest) > 2 else ""
    save(); sys.exit(0)
if verb == "capture-pane":
    n, s = by_pane(rest[rest.index("-t") + 1])
    if s is None:
        sys.stderr.write("can't find pane\n"); sys.exit(1)
    sys.stdout.write(s["screen"] + "\n"); sys.exit(0)
sys.stderr.write("fake tmux: unsupported verb %r\n" % verb)
sys.exit(2)
'''

FORBIDDEN = ("send-keys", "send-prefix", "paste-buffer", "set-buffer", "load-buffer", "run-shell",
             "respawn-pane", "attach-session", "attach", "source-file")


class FakeTmuxTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gbfake-")
        self.addCleanup(shutil.rmtree, self.root, True)
        script = os.path.join(self.root, "fake_tmux.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(FAKE)
        if os.name == "nt":
            self.launcher = os.path.join(self.root, "tmux.cmd")
            with open(self.launcher, "w") as f:
                f.write('@echo off\r\n"%s" "%s" %%*\r\n' % (sys.executable, script))
        else:
            self.launcher = os.path.join(self.root, "tmux")
            with open(self.launcher, "w") as f:
                f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, script))
            os.chmod(self.launcher, os.stat(self.launcher).st_mode | stat.S_IXUSR)
        self.log = os.path.join(self.root, "calls.log")
        self.state_dir = os.path.join(self.root, "state")
        os.makedirs(self.state_dir)
        env = {"GB_STATE": self.state_dir, "FABRIC_STATE": self.state_dir,
               "GB_BUS": os.path.join(self.root, "bus.jsonl"),
               "FABRIC_BUS": os.path.join(self.root, "bus.jsonl"),
               "GB_TMUX": self.launcher, "FAKE_TMUX_STATE": os.path.join(self.root, "fake.json"),
               "FAKE_TMUX_LOG": self.log}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("FABRIC_TMUX", "GB_TMUX_SOCKET", "FABRIC_TMUX_SOCKET", "GB_SESSION_BACKEND",
                     "FABRIC_SESSION_BACKEND"):
            os.environ.pop(name, None)

    def calls(self):
        try:
            with open(self.log, encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []

    def spec(self, command=None, **kw):
        s = {"kind": "pinned", "command": command or ["python", "-c", "print(1)"], "cwd": self.root}
        s.update(kw)
        return s

    # ---- backend selection --------------------------------------------------------

    def test_gb_tmux_selects_the_tmux_backend(self):
        self.assertTrue(sessions.tmux_available())
        self.assertEqual(sessions.backend_name(), "tmux")
        self.assertTrue(sessions.sessions_available())

    def test_a_bad_gb_tmux_is_no_backend_and_the_message_names_the_variable(self):
        os.environ["GB_TMUX"] = os.path.join(self.root, "does-not-exist")
        self.assertFalse(sessions.tmux_available())
        self.assertEqual(sessions.backend_name(), "")
        with self.assertRaises(sessions.SessionError) as cm:
            sessions._require_tmux("list sessions")
        self.assertIn("GB_TMUX", str(cm.exception))

    def test_the_windows_install_hint_appears_when_the_os_says_nt(self):
        os.environ["GB_TMUX"] = os.path.join(self.root, "does-not-exist")
        with mock.patch.object(sessions.os, "name", "nt"):
            with self.assertRaises(sessions.SessionError) as cm:
                sessions._require_tmux("list sessions")
        self.assertIn("winget", str(cm.exception))
        self.assertIn("psmux", str(cm.exception))

    # ---- quoting the session's command, per platform -------------------------------

    def test_session_command_quoting_posix_and_powershell(self):
        cmd = ["python", "-c", "print('it''s', \"a b\")", "arg with space"]
        with mock.patch.object(sessions.os, "name", "posix"):
            posix = sessions._session_command(cmd)
        with mock.patch.object(sessions.os, "name", "nt"):
            nt = sessions._session_command(cmd)
        import shlex
        self.assertEqual(shlex.split(posix), cmd, "POSIX: shlex round-trips every element")
        self.assertTrue(nt.startswith("& 'python' '-c' '"), nt)
        self.assertIn("''", nt, "PowerShell doubles a single quote inside single quotes")
        self.assertTrue(nt.endswith("'arg with space'"), nt)
        # a PowerShell single-quoted string has no escape but '' : undoing it must give the element back
        parts, i, out = nt[2:], 0, []
        while i < len(parts):
            self.assertEqual(parts[i], "'")
            j = i + 1
            val = ""
            while True:
                if parts[j] == "'" and j + 1 < len(parts) and parts[j + 1] == "'":
                    val += "'"
                    j += 2
                elif parts[j] == "'":
                    break
                else:
                    val += parts[j]
                    j += 1
            out.append(val)
            i = j + 2
        self.assertEqual(out, cmd)

    # ---- create, get, list, end ----------------------------------------------------

    def test_create_hands_the_backend_one_new_session_with_the_quoted_command(self):
        cmd = ["python", "-c", "print('hello world')", "two words"]
        rec = sessions.create("runner1", "fakesess", self.spec(cmd))
        self.assertEqual(rec["name"], "fakesess")
        news = [c for c in self.calls() if "new-session" in c]
        self.assertEqual(len(news), 1, self.calls())
        argv = news[0]
        self.assertEqual(argv[:4], ["new-session", "-d", "-s", "fakesess"])
        self.assertEqual(argv[4:6], ["-c", self.root])
        self.assertEqual(argv[-1], sessions._session_command(cmd))
        with open(os.path.join(self.root, "fake.json"), encoding="utf-8") as f:
            st = json.load(f)
        self.assertIn("fakesess", st["sessions"])
        self.assertEqual(st["sessions"]["fakesess"]["command"], sessions._session_command(cmd))
        self.assertIn("FABRIC_SESSION", st["sessions"]["fakesess"]["env"])
        self.assertIn("FABRIC_SPEC_SHA", st["sessions"]["fakesess"]["env"])
        # POSIX pipes with `cat >> ring`; Windows with this Python's binary copier through PowerShell
        # (sessions._pipe_command, row 35): either way the pipe names the session's ring.
        self.assertIn(">>" if os.name != "nt" else "& ", st["sessions"]["fakesess"]["pipe"],
                      "the output pipe was attached")

    def test_every_call_after_the_create_targets_exactly_and_nothing_types_into_a_pane(self):
        sessions.create("runner1", "fakesess", self.spec())
        sessions.list_sessions()
        sessions.get_session("fakesess")
        sessions.end("fakesess", "test")
        for argv in self.calls():
            verb = argv[0]
            self.assertNotIn(verb, FORBIDDEN, argv)
            self.assertFalse(any(a in FORBIDDEN for a in argv), argv)
            if verb in ("has-session", "list-panes", "set-environment", "kill-session"):
                t = argv[argv.index("-t") + 1]
                self.assertTrue(t.startswith("="), "a session target must be exact-match: %r" % (argv,))
            if verb in ("pipe-pane", "capture-pane"):
                t = argv[argv.index("-t") + 1]
                self.assertRegex(t, r"^%[0-9]+$", "a pane target is a pane id: %r" % (argv,))

    def test_a_socket_label_puts_dash_L_on_every_call(self):
        os.environ["GB_TMUX_SOCKET"] = "fabtest-win-1"
        sessions.create("runner1", "fakesess", self.spec())
        sessions.end("fakesess", "test")
        calls = self.calls()
        self.assertTrue(calls)
        for argv in calls:
            self.assertEqual(argv[:2], ["-L", "fabtest-win-1"], argv)

    def test_get_list_and_end_follow_the_backend(self):
        sessions.create("runner1", "fakesess", self.spec())
        self.assertEqual(sessions.get_session("fakesess")["name"], "fakesess")
        self.assertIn("fakesess", [s["name"] for s in sessions.list_sessions()])
        ended = sessions.end("fakesess", "done in a test")
        self.assertTrue(ended.get("ended_at"))
        kills = [c for c in self.calls() if c[0] == "kill-session"]
        self.assertEqual(kills, [["kill-session", "-t", "=fakesess"]])
        n = len(self.calls())
        sessions.end("fakesess", "again")                # idempotent: no second kill
        self.assertEqual([c for c in self.calls() if c[0] == "kill-session"], kills)
        self.assertGreaterEqual(len(self.calls()), n)

    def test_end_refuses_a_session_the_fabric_has_no_record_of(self):
        with open(os.path.join(self.root, "fake.json"), "w", encoding="utf-8") as f:
            json.dump({"next": 9, "sessions": {"someones-work": {
                "pane": "%8", "created": "1", "cwd": "", "command": "", "env": {}, "pipe": "",
                "w": 80, "h": 24, "screen": ""}}}, f)
        with self.assertRaises(sessions.SessionError):
            sessions.end("someones-work", "test")
        self.assertEqual([c for c in self.calls() if c[0] == "kill-session"], [],
                         "the fabric never kills a session it did not create")

    def test_end_refuses_a_reused_name(self):
        sessions.create("runner1", "fakesess", self.spec())
        with open(os.path.join(self.root, "fake.json"), encoding="utf-8") as f:
            st = json.load(f)
        st["sessions"]["fakesess"]["created"] = "999"    # the same name, a different session
        with open(os.path.join(self.root, "fake.json"), "w", encoding="utf-8") as f:
            json.dump(st, f)
        with self.assertRaises(sessions.SessionError):
            sessions.end("fakesess", "test")
        self.assertEqual([c for c in self.calls() if c[0] == "kill-session"], [])

    def test_create_refuses_a_name_a_human_already_has(self):
        with open(os.path.join(self.root, "fake.json"), "w", encoding="utf-8") as f:
            json.dump({"next": 3, "sessions": {"humans": {
                "pane": "%2", "created": "5", "cwd": "", "command": "", "env": {}, "pipe": "",
                "w": 80, "h": 24, "screen": ""}}}, f)
        with self.assertRaises(sessions.SessionError):
            sessions.create("runner1", "humans", self.spec())
        self.assertEqual([c for c in self.calls() if "new-session" in c], [],
                         "no new-session is attempted over a session the fabric did not create")

    def test_the_screen_is_read_by_pane_id(self):
        sessions.create("runner1", "fakesess", self.spec())
        shot = sessions.capture_screen("fakesess")
        text = json.dumps(shot, default=str)
        self.assertIn("hello from the fake pane", text)
        caps = [c for c in self.calls() if c[0] == "capture-pane"]
        self.assertTrue(caps and caps[0][-2] == "-t" and caps[0][-1].startswith("%"), caps)

    # ---- attach -------------------------------------------------------------------

    def test_attach_hint_is_the_literal_a_human_runs(self):
        sessions.create("runner1", "fakesess", self.spec())
        self.assertEqual(sessions.attach_hint("runner1", "fakesess"),
                         "ssh -t runner1 tmux attach -t fakesess")
        os.environ["GB_TMUX_SOCKET"] = "fabtest-win-1"
        self.assertEqual(sessions.attach_hint("runner1", "fakesess"),
                         "ssh -t runner1 tmux -L fabtest-win-1 attach -t fakesess")
        self.assertFalse([c for c in self.calls() if c[0].startswith("attach")],
                         "the module never runs an attach itself")

    def test_attach_hint_refuses_anything_a_shell_would_read(self):
        for bad_name in ("a;b", "x y", "$(id)", "../x", ""):
            with self.assertRaises(sessions.SessionError):
                sessions.attach_hint("runner1", bad_name)
        for bad_runner in ("r;1", "a b", "$(id)", ""):
            with self.assertRaises(sessions.SessionError):
                sessions.attach_hint(bad_runner, "fakesess")


if __name__ == "__main__":
    unittest.main()
