"""test_sessions_psmux_servers.py: on psmux, one gb session per psmux server, addressed from its record.

THE DEFECT. `gb session request` on Windows put every gb session on the DEFAULT psmux server, beside the
operator's own session there. psmux numbers windows and panes from the start in every session, so a server
holding two sessions is a misrouting hazard (docs/WINDOWS.md, "Several psmux sessions"), and a send path
that checks "exactly one session on the target server" refused every send.

THE FIX, proved here against a FAKE tmux that behaves like psmux in the one way that matters (each `-L`
label is its own server, and pane ids start again at %1 on every server):

  * on psmux with no operator label, each session is created on its own server, `-L gb-<name>`, and that
    label is recorded in the session record (`tmux_server`); nothing lands on the default server;
  * every later call for a session (probe, pipe, set-environment, list, screen, end, the attach hint)
    carries THAT session's `-L`, read from the record, and pane-addressed calls use `=<name>:<index>`,
    never a bare `%N`;
  * readers find both by record (`list_sessions`, `recorded_servers`, the observed census);
  * a record without the field keeps the old path (default server, or GB_TMUX_SOCKET when set);
  * an explicit GB_TMUX_SOCKET still wins on psmux; Linux/macOS are unchanged;
  * a name that cannot make a valid label is refused, never placed on the default server;
  * a planted fault (the `-L` dropped) is caught by the same check the real tests use.

No real tmux or psmux runs: `GB_TMUX` points at a launcher for the fake below.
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

from galaxybrain import observed, sessions

FAKE = r'''
import json, os, sys
state_path = os.environ["FAKE_TMUX_STATE"]
log_path = os.environ["FAKE_TMUX_LOG"]
argv = sys.argv[1:]
with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps(argv) + "\n")
try:
    with open(state_path, encoding="utf-8") as f:
        st = json.load(f)
except (OSError, ValueError):
    st = {"servers": {}}
label = ""
if argv[:1] == ["-L"]:
    label, argv = argv[1], argv[2:]
verb, rest = (argv[0] if argv else ""), argv[1:]
srv = st["servers"].get(label)

def save():
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(st, f)

def resolve(t):
    """psmux-like: `=name[:index]` is that session; a bare %N/@N is the NEWEST session on the server."""
    if srv is None:
        return None, None
    if t.startswith("="):
        n = t[1:].split(":", 1)[0]
        return (n, srv["sessions"][n]) if n in srv["sessions"] else (None, None)
    if srv["sessions"]:
        n = sorted(srv["sessions"], key=lambda k: srv["sessions"][k]["created"])[-1]
        return n, srv["sessions"][n]
    return None, None

if verb == "new-session":
    if srv is None:
        srv = st["servers"][label] = {"next": 1, "sessions": {}}
    name = rest[rest.index("-s") + 1]
    if name in srv["sessions"]:
        sys.stderr.write("duplicate session: %s\n" % name); sys.exit(1)
    srv["sessions"][name] = {"pane": "%%%d" % srv["next"], "window": "0",
                             "created": str(1790000000 + len(st["servers"]) * 10 + srv["next"]),
                             "env": {}, "pipe": "", "w": 120, "h": 40,
                             "screen": "screen of %s on [%s]" % (name, label)}
    srv["next"] += 1
    save(); sys.exit(0)
if verb in ("has-session", "list-panes", "set-environment", "kill-session", "pipe-pane", "capture-pane"):
    n, s = resolve(rest[rest.index("-t") + 1])
    if s is None:
        sys.stderr.write("can't find session\n"); sys.exit(1)
    if verb == "list-panes":
        fmt = rest[rest.index("-F") + 1]
        for k, v in (("#{pane_id}", s["pane"]), ("#{session_name}", n), ("#{session_created}", s["created"]),
                     ("#{pane_width}", str(s["w"])), ("#{pane_height}", str(s["h"])),
                     ("#{window_index}", s["window"])):
            fmt = fmt.replace(k, v)
        print(fmt)
    elif verb == "set-environment":
        s["env"][rest[-2]] = rest[-1]; save()
    elif verb == "kill-session":
        del srv["sessions"][n]
        if not srv["sessions"] and not os.environ.get("FAKE_PSMUX_KEEPS_SERVER"):
            del st["servers"][label]                   # tmux: the last session takes the server
        save()                                         # psmux 3.3.8 keeps it (FAKE_PSMUX_KEEPS_SERVER)
    elif verb == "pipe-pane":
        s["pipe"] = rest[-1] if len(rest) > 2 else ""; save()
    elif verb == "capture-pane":
        sys.stdout.write(s["screen"] + "\n")
    sys.exit(0)
if verb == "list-sessions":
    if srv is None:
        sys.stderr.write("no server running\n"); sys.exit(1)
    for n in sorted(srv["sessions"]):
        print(n)
    sys.exit(0)
if verb == "kill-server":
    if srv is None:
        sys.stderr.write("no server running\n"); sys.exit(1)
    del st["servers"][label]
    save(); sys.exit(0)
sys.stderr.write("fake tmux: unsupported verb %r\n" % verb)
sys.exit(2)
'''


def label_of(argv):
    """The `-L` label a logged call carried, or None for the default server."""
    return argv[1] if argv[:1] == ["-L"] else None


def verb_of(argv):
    return argv[2] if argv[:1] == ["-L"] else argv[0]


def misaddressed(calls, expected):
    """[finding] for every logged call about a session that did not carry that session's own server.

    `expected` is {session name: label}. A call is about a session when its target names it
    (`=name...`); a pane-addressed call must never be a bare `%N`/`@N`. This is the check the planted
    fault must trip.
    """
    out = []
    for argv in calls:
        rest = argv[2:] if argv[:1] == ["-L"] else argv
        verb = rest[0]
        if verb == "new-session":
            name = rest[rest.index("-s") + 1]
        elif "-t" in rest:
            t = rest[rest.index("-t") + 1]
            if t[:1] in ("%", "@"):
                out.append("bare id target %r in %r" % (t, argv))
                continue
            name = t.lstrip("=").split(":", 1)[0]
        else:
            continue
        if name in expected and label_of(argv) != expected[name]:
            out.append("%s for %s went to %r, not %r" % (verb, name, label_of(argv), expected[name]))
    return out


class PsmuxServersTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gbpsmux-")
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
        self.fake_state = os.path.join(self.root, "fake.json")
        self.state_dir = os.path.join(self.root, "state")
        os.makedirs(self.state_dir)
        env = {"GB_STATE": self.state_dir, "FABRIC_STATE": self.state_dir,
               "GB_BUS": os.path.join(self.root, "bus.jsonl"),
               "FABRIC_BUS": os.path.join(self.root, "bus.jsonl"),
               "GB_TMUX": self.launcher, "FAKE_TMUX_STATE": self.fake_state, "FAKE_TMUX_LOG": self.log}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("FABRIC_TMUX", "GB_TMUX_SOCKET", "FABRIC_TMUX_SOCKET", "GB_SESSION_BACKEND",
                     "FABRIC_SESSION_BACKEND"):
            os.environ.pop(name, None)

    # ---- helpers --------------------------------------------------------------------

    def psmux(self, on=True):
        patcher = mock.patch.object(sessions, "is_psmux", return_value=on)
        patcher.start()
        self.addCleanup(patcher.stop)

    def calls(self):
        try:
            with open(self.log, encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []

    def clear_log(self):
        open(self.log, "w").close()

    def servers(self):
        try:
            with open(self.fake_state, encoding="utf-8") as f:
                st = json.load(f)
        except OSError:
            return {}
        return {label: sorted(srv["sessions"]) for label, srv in st["servers"].items()}

    def spec(self):
        return {"kind": "pinned", "command": ["python", "-c", "print(1)"], "cwd": self.root}

    def record(self, name):
        with open(sessions.record_path(name), encoding="utf-8") as f:
            return json.load(f)

    # ---- two sessions, two servers ------------------------------------------------------

    def test_two_sessions_on_psmux_land_on_two_servers_none_on_the_default(self):
        self.psmux()
        sessions.create("runner1", "a", self.spec())
        sessions.create("runner1", "b", self.spec())
        self.assertEqual(self.servers(), {"gb-a": ["a"], "gb-b": ["b"]})
        news = [c for c in self.calls() if verb_of(c) == "new-session"]
        self.assertEqual([c[:2] for c in news], [["-L", "gb-a"], ["-L", "gb-b"]])
        self.assertFalse([c for c in self.calls() if label_of(c) is None],
                         "no call reached the default server")
        self.assertEqual(self.record("a")["tmux_server"], "gb-a")
        self.assertEqual(self.record("b")["tmux_server"], "gb-b")
        self.assertEqual(self.record("a")["tmux_socket"], "gb-a")

    def test_every_later_call_carries_the_sessions_own_server_from_its_record(self):
        self.psmux()
        sessions.create("runner1", "a", self.spec())
        sessions.create("runner1", "b", self.spec())
        expected = {"a": "gb-a", "b": "gb-b"}
        self.assertEqual(misaddressed(self.calls(), expected), [])
        self.clear_log()
        sessions.list_sessions()
        sessions.get_session("a")
        shot_a = sessions.capture_screen("a")
        shot_b = sessions.capture_screen("b")
        self.assertIn("screen of a on [gb-a]", shot_a["text"])
        self.assertIn("screen of b on [gb-b]", shot_b["text"])
        self.assertEqual(sessions.attach_hint("runner1", "a"), "ssh -t runner1 tmux -L gb-a attach -t a")
        self.assertEqual(sessions.attach_hint("runner1", "b"), "ssh -t runner1 tmux -L gb-b attach -t b")
        sessions.end("a", "test")
        sessions.end("b", "test")
        later = self.calls()
        self.assertTrue([c for c in later if verb_of(c) == "kill-session"])
        self.assertTrue([c for c in later if verb_of(c) == "capture-pane"])
        self.assertEqual(misaddressed(later, expected), [])
        for argv in later:
            if verb_of(argv) in ("pipe-pane", "capture-pane"):
                t = argv[argv.index("-t") + 1]
                self.assertRegex(t, r"^=[ab]:[0-9]+$", "a qualified pane target, never a bare id: %r" % argv)
        self.assertEqual(self.servers(), {})

    def test_a_psmux_server_kept_after_its_last_session_is_killed_at_end(self):
        # psmux 3.3.8 (measured on the Windows gate box): kill-session of the only session leaves the
        # server and its shells running, list-sessions empty, until kill-server on that -L label
        self.psmux()
        os.environ["FAKE_PSMUX_KEEPS_SERVER"] = "1"
        sessions.create("runner1", "a", self.spec())
        sessions.create("runner1", "b", self.spec())
        self.clear_log()
        sessions.end("a", "test")
        self.assertEqual(self.servers(), {"gb-b": ["b"]}, "a's own server ended, b's untouched")
        kills = [c for c in self.calls() if verb_of(c) == "kill-server"]
        self.assertEqual(kills, [["-L", "gb-a", "kill-server"]])
        ended = [c for c in self.calls() if verb_of(c) in ("kill-session", "list-sessions", "kill-server")]
        self.assertEqual([verb_of(c) for c in ended], ["kill-session", "list-sessions", "kill-server"])
        sessions.end("b", "test")
        self.assertEqual(self.servers(), {})
        again = sessions.end("a", "test")
        self.assertTrue(again["already_ended"])

    def test_a_server_still_holding_a_session_is_not_killed_at_end(self):
        self.psmux()
        os.environ["FAKE_PSMUX_KEEPS_SERVER"] = "1"
        sessions.create("runner1", "a", self.spec())
        # someone put a second session on a's server by hand: it is not gb's to end
        with open(self.fake_state, encoding="utf-8") as f:
            st = json.load(f)
        st["servers"]["gb-a"]["sessions"]["handmade"] = dict(st["servers"]["gb-a"]["sessions"]["a"])
        with open(self.fake_state, "w", encoding="utf-8") as f:
            json.dump(st, f)
        sessions.end("a", "test")
        self.assertEqual(self.servers(), {"gb-a": ["handmade"]})
        self.assertEqual([c for c in self.calls() if verb_of(c) == "kill-server"], [])

    def test_tmux_ending_the_server_itself_needs_no_kill_server(self):
        self.psmux()
        sessions.create("runner1", "a", self.spec())
        self.clear_log()
        sessions.end("a", "test")
        self.assertEqual(self.servers(), {})
        self.assertEqual([c for c in self.calls() if verb_of(c) == "kill-server"], [])

    def test_the_environment_server_is_never_killed_at_end(self):
        self.psmux(False)
        os.environ["FAKE_PSMUX_KEEPS_SERVER"] = "1"
        sessions.create("runner1", "a", self.spec())
        sessions.end("a", "test")
        self.assertEqual([c for c in self.calls() if verb_of(c) == "kill-server"], [])

    def test_the_record_wins_over_a_label_set_after_the_create(self):
        self.psmux()
        sessions.create("runner1", "a", self.spec())
        os.environ["GB_TMUX_SOCKET"] = "set-later"
        self.clear_log()
        self.assertTrue(sessions.get_session("a")["live"])
        sessions.capture_screen("a")
        sessions.end("a", "test")
        self.assertEqual(misaddressed(self.calls(), {"a": "gb-a"}), [])

    # ---- readers find both by record -------------------------------------------------

    def test_readers_find_both_sessions_by_record(self):
        self.psmux()
        sessions.create("runner1", "a", self.spec())
        sessions.create("runner1", "b", self.spec())
        listed = {s["name"]: s for s in sessions.list_sessions()}
        self.assertEqual(set(listed), {"a", "b"})
        self.assertTrue(listed["a"]["live"] and listed["b"]["live"])
        self.assertTrue(listed["a"]["tmux_identity_matches"])
        self.assertEqual(listed["a"]["tmux_server"], "gb-a")
        self.assertEqual(sorted(sessions.recorded_servers()), ["gb-a", "gb-b"])

        # The census: the default server alone would show nothing; the records add both servers.
        polled = []

        def panes(sock):
            polled.append(sock)
            if sock in ("gb-a", "gb-b"):
                name = sock[3:]
                return [{"session_id": "$0", "session_name": name, "window_index": "0", "window_name": "w",
                         "pane_pid": "", "command": "claude", "cwd": "", "attached": "0"}]
            return []

        rows = observed.inventory("runner1", list_panes=panes, sockets=lambda: ["default"])
        self.assertEqual(polled, ["default", "gb-a", "gb-b"])
        by_name = {r["session_name"]: r for r in rows}
        self.assertEqual(set(by_name), {"a", "b"})
        self.assertTrue(by_name["a"]["managed"])
        self.assertEqual(by_name["a"]["attach"], {"socket": "gb-a", "target": "a"})
        self.assertEqual(by_name["b"]["fsession"], "fsession/runner1/b")

        sessions.end("a", "test")
        self.assertEqual(sessions.recorded_servers(), ["gb-b"], "an ended session's server is not polled")

    # ---- the old path ------------------------------------------------------------------

    def _old_record_on(self, label):
        """A record written before `tmux_server` existed, its session live on server `label`."""
        st = {"servers": {label: {"next": 2, "sessions": {"old": {
            "pane": "%1", "window": "0", "created": "1700000000", "env": {}, "pipe": "", "w": 80, "h": 24,
            "screen": "old session"}}}}}
        with open(self.fake_state, "w", encoding="utf-8") as f:
            json.dump(st, f)
        os.makedirs(sessions.sessions_dir(), exist_ok=True)
        rec = {"name": "old", "runner": "runner1", "kind": "pinned", "subject": "fsession/runner1/old",
               "backend": "tmux", "tmux": "old", "tmux_created": "1700000000", "tmux_pane": "%1",
               "tmux_socket": "", "command": [], "cwd": "", "labels": {}, "needs": [], "spec_sha256": "x",
               "created": 1, "ended_at": 0, "reason": ""}
        with open(sessions.record_path("old"), "w", encoding="utf-8") as f:
            json.dump(rec, f)

    def test_an_old_record_without_the_field_keeps_the_default_server(self):
        self.psmux()
        self._old_record_on("")
        self.assertTrue(sessions.get_session("old")["live"])
        self.assertIn("old session", sessions.capture_screen("old")["text"])
        self.assertEqual(sessions.attach_hint("runner1", "old"), "ssh -t runner1 tmux attach -t old")
        sessions.end("old", "test")
        calls = self.calls()
        self.assertTrue(calls)
        self.assertEqual([c for c in calls if label_of(c) is not None], [],
                         "an old record is addressed exactly as before: no -L")
        caps = [c for c in calls if verb_of(c) == "capture-pane"]
        self.assertEqual(caps[0][-1], "%1", "the old path's pane-id target is unchanged")

    def test_an_old_record_follows_gb_tmux_socket_as_before(self):
        self.psmux()
        os.environ["GB_TMUX_SOCKET"] = "oplabel"
        self._old_record_on("oplabel")
        self.assertTrue(sessions.get_session("old")["live"])
        sessions.end("old", "test")
        self.assertEqual({label_of(c) for c in self.calls()}, {"oplabel"})

    def test_a_new_session_never_replaces_a_live_one_on_its_old_server(self):
        self.psmux()
        self._old_record_on("")
        with self.assertRaises(sessions.SessionError):
            sessions.create("runner1", "old", self.spec())
        self.assertEqual([c for c in self.calls() if verb_of(c) == "new-session"], [])

    # ---- the GB_TMUX_SOCKET decision, and Linux/macOS --------------------------------

    def test_an_explicit_operator_label_still_wins_on_psmux(self):
        self.psmux()
        os.environ["GB_TMUX_SOCKET"] = "oplabel"
        sessions.create("runner1", "a", self.spec())
        self.assertEqual(self.servers(), {"oplabel": ["a"]})
        self.assertNotIn("tmux_server", self.record("a"))
        self.assertEqual(self.record("a")["tmux_socket"], "oplabel")
        self.assertEqual({label_of(c) for c in self.calls()}, {"oplabel"})

    def test_linux_and_macos_are_unchanged(self):
        self.psmux(False)
        sessions.create("runner1", "a", self.spec())
        sessions.create("runner1", "b", self.spec())
        self.assertEqual(self.servers(), {"": ["a", "b"]})
        self.assertEqual([c for c in self.calls() if label_of(c) is not None], [])
        self.assertNotIn("tmux_server", self.record("a"))
        self.assertEqual(self.record("a")["tmux_socket"], "")
        self.assertEqual(sessions.recorded_servers(), [])
        news = [c for c in self.calls() if verb_of(c) == "new-session"]
        self.assertEqual(news[0][:4], ["new-session", "-d", "-s", "a"])
        pipes = [c for c in self.calls() if verb_of(c) == "pipe-pane"]
        self.assertRegex(pipes[0][pipes[0].index("-t") + 1], r"^%[0-9]+$", "the pane-id target is unchanged")

    # ---- labels ------------------------------------------------------------------------

    def test_the_label_is_derived_validated_and_a_bad_one_refused(self):
        self.assertEqual(sessions.session_server_label("cc-pilot_2"), "gb-cc-pilot_2")
        self.assertTrue(sessions.SOCKET_RE.match(sessions.session_server_label("x" * 61)))
        with self.assertRaises(sessions.SessionError):
            sessions.session_server_label("x" * 62)
        self.psmux()
        with self.assertRaises(sessions.SessionError) as cm:
            sessions.create("runner1", "x" * 62, self.spec())
        self.assertIn("psmux server label", str(cm.exception))
        self.assertEqual([c for c in self.calls() if verb_of(c) == "new-session"], [],
                         "refused, never placed on the default server")

    def test_a_record_with_an_unusable_server_label_is_refused(self):
        self.psmux()
        sessions.create("runner1", "a", self.spec())
        rec = self.record("a")
        rec["tmux_server"] = "bad label;x"
        with open(sessions.record_path("a"), "w", encoding="utf-8") as f:
            json.dump(rec, f)
        with self.assertRaises(sessions.SessionError):
            sessions.end("a", "test")
        with self.assertRaises(sessions.SessionError):
            sessions.attach_hint("runner1", "a")

    # ---- the planted fault -------------------------------------------------------------

    def test_a_planted_fault_dropping_the_dash_L_is_caught(self):
        """With `-L` dropped from every per-session call, the sessions land on the default server and the
        same checks the tests above rely on report it. Proves the checks are not vacuous."""
        self.psmux()
        real = sessions._tmux_at
        with mock.patch.object(sessions, "_tmux_at", lambda server, args: real("", args)):
            sessions.create("runner1", "a", self.spec())
            sessions.create("runner1", "b", self.spec())
        self.assertEqual(self.servers(), {"": ["a", "b"]}, "the fault puts both on the default server")
        self.assertNotEqual(misaddressed(self.calls(), {"a": "gb-a", "b": "gb-b"}), [])
        self.assertTrue([c for c in self.calls() if label_of(c) is None])


class IsPsmuxDetectionTests(unittest.TestCase):
    """`is_psmux()` asks `<tmux_path()> -V`; the platform is only the fallback."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gbdetect-")
        self.addCleanup(shutil.rmtree, self.root, True)
        sessions._reset_is_psmux()
        self.addCleanup(sessions._reset_is_psmux)
        patcher = mock.patch.dict(os.environ, {})
        patcher.start()
        self.addCleanup(patcher.stop)

    def binary(self, output, code=0):
        """Point GB_TMUX at a fake named `tmux` that prints `output` and exits `code`."""
        script = os.path.join(self.root, "v.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write("import sys\nprint(%r)\nsys.exit(%d)\n" % (output, code))
        if os.name == "nt":
            path = os.path.join(self.root, "tmux.cmd")
            with open(path, "w") as f:
                f.write('@echo off\r\n"%s" "%s" %%*\r\n' % (sys.executable, script))
        else:
            path = os.path.join(self.root, "tmux")
            with open(path, "w") as f:
                f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, script))
            os.chmod(path, 0o700)
        os.environ["GB_TMUX"] = path

    def detect(self, platform):
        sessions._reset_is_psmux()
        with mock.patch.object(sessions.os, "name", platform):
            return sessions.is_psmux()

    def test_a_binary_saying_psmux_is_psmux_on_every_os(self):
        for output in ("psmux 3.3.8", "PSMux 3.3.8"):
            self.binary(output)
            self.assertTrue(self.detect("posix"))
            self.assertTrue(self.detect("nt"))

    def test_a_binary_saying_tmux_is_not_psmux_on_every_os(self):
        self.binary("tmux 3.4")
        self.assertFalse(self.detect("posix"))
        self.assertFalse(self.detect("nt"))

    def test_a_failing_binary_falls_back_to_the_platform(self):
        self.binary("psmux 3.3.8", code=1)
        self.assertFalse(self.detect("posix"))
        self.assertTrue(self.detect("nt"))

    def test_no_binary_or_no_answer_falls_back_to_the_platform(self):
        self.binary("tmux 3.4")
        for failure in (OSError("cannot run"), sessions.subprocess.TimeoutExpired("tmux", 2)):
            with mock.patch.object(sessions.subprocess, "run", side_effect=failure):
                self.assertFalse(self.detect("posix"))
                self.assertTrue(self.detect("nt"))
        os.environ["GB_TMUX"] = os.path.join(self.root, "absent")
        self.assertFalse(self.detect("posix"))
        self.assertTrue(self.detect("nt"))

    def test_the_binary_is_asked_once_per_process(self):
        self.binary("psmux 3.3.8")
        with mock.patch.object(sessions.subprocess, "run", wraps=sessions.subprocess.run) as run:
            self.assertTrue(sessions.is_psmux())
            self.assertTrue(sessions.is_psmux())
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args[0][0][1:], ["-V"])
        self.assertEqual(run.call_args[1]["timeout"], 2)


if __name__ == "__main__":
    unittest.main()
