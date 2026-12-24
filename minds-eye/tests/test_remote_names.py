"""A session name or a tmux socket goes into a command for ANOTHER host only when it is plain.

eye's remote panel and jump once QUOTED a bus-supplied session name and sent it. From a Windows
eye the ssh argv passes PowerShell 5.1 and ssh.exe's argument parser before any POSIX shell
sees it, and a `'` in the name reopened the quoting on the far host; a far end whose shell is
cmd.exe ignores single quotes altogether, so `a&b` ran `b`. Now every path that builds such a
command (the remote session slot, the jump, the relay, the remote-prefix ask) refuses a name
that is not letters, digits and `_ @ + -` (a socket may also hold `.`), builds nothing, and
says so without repeating the name. No ssh, no tmux, no network.
"""
from __future__ import annotations

import os
import shlex
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_cli import _quiet  # noqa: E402

from mindseye import cli  # noqa: E402
from mindseye import workspace as ws  # noqa: E402

#: Names a remote command must refuse, as session name and as socket label: each would be more
#: than one word, or an option, to some shell (POSIX, cmd.exe, PowerShell) or to tmux. The same
#: table as `galaxy-brain/tests/test_ssh_target.py`.
HOSTILE = ("a b", " a", "a ", "a;b", "a;touch /tmp/p", "a$(id)", "$(id)", "a`id`", "`id`",
           "a'b", "'", "x'; id; '", "x'$(id)'", 'a"b', '"', "a\nb", "a\n", "\n", "a\tb", "a\rb",
           "-x", "-", "--", "-t", "a|b", "a&b", "a&calc", "a&&b", "a>b", "a<b", "a*", "a?",
           "a\\b", "a%b", "%PATH%", "a,b", "a=b", "=a", "a:b", "a/b", "../a", ".a", "a(b", "a)b",
           "a{b", "a}b", "a[b", "a]b", "a!b", "a#b", "#a", "a~b", "~a", "a^b", "a\x00b",
           "a\x1bb", "f\u00e9lix", "@a", "+a", "x" * 129, "")
#: A `.` is tmux target syntax in a session name (`session:window.pane`); a socket keeps it.
DOTTED = ("a.b", "w_1.a+b-c", "a.", "a.0", "probe.1")
PLAIN = ("probe", "cc-pilot", "A_9", "x@y+z-", "probe@host-b", "w_1a+b-c", "0", "x" * 128)

RELAY = {"via": "falcon", "command": ["/opt/bin/fleet-worker", "ssh", "farm-a", "-tt"]}


def _session(target, socket=""):
    slot = {"kind": ws.SLOT_SESSION, "target": target, "node": "falcon"}
    if socket:
        slot["socket"] = socket
    return slot


class OneRuleTest(unittest.TestCase):

    def test_plain_names_pass_and_hostile_ones_do_not(self):
        for name in PLAIN:
            self.assertEqual(ws.remote_name_problem(name), "", name)
            self.assertEqual(ws.remote_name_problem("probe", name), "", name)
        for name in HOSTILE:
            self.assertTrue(ws.remote_name_problem(name), repr(name))
            if name:
                self.assertTrue(ws.remote_name_problem("probe", name), repr(name))
        for name in (None, 7, b"probe", ["probe"]):
            self.assertTrue(ws.remote_name_problem(name), repr(name))
        for label in (7, b"sk", ["sk"]):               # no label at all is the default server
            self.assertTrue(ws.remote_name_problem("probe", label), repr(label))

    def test_a_dot_is_refused_in_a_session_name_and_kept_in_a_socket(self):
        for name in DOTTED:
            self.assertTrue(ws.remote_name_problem(name), name)
            self.assertEqual(ws.remote_name_problem("probe", name), "", name)

    def test_the_check_is_anchored(self):
        for name in ("probe\n", "probe\n;id", "probe;", ";probe"):
            self.assertIsNone(ws.REMOTE_SESSION_RE.fullmatch(name), repr(name))
            self.assertIsNone(ws.REMOTE_SOCKET_RE.fullmatch(name), repr(name))

    def test_the_reason_never_repeats_the_refused_value(self):
        for name in HOSTILE:
            if len(name) > 2:
                self.assertNotIn(name, ws.remote_name_problem(name), repr(name))
                self.assertNotIn(name, ws.remote_name_problem("probe", name), repr(name))


class RemoteSessionSlotTest(unittest.TestCase):

    def test_the_exact_argv_for_plain_names(self):
        self.assertEqual(
            ws.slot_command(_session("cc-pilot", "fabric"), "laptop", host="alice@falcon"),
            ["ssh"] + ws.SSH_KEEPALIVE + ["-t", "--", "alice@falcon",
                                          ws.REMOTE_TMUX_PATH + " tmux -L fabric attach -t '=cc-pilot'"])
        self.assertEqual(
            ws.slot_command(_session("probe@host-b"), "laptop", host="falcon"),
            ["ssh"] + ws.SSH_KEEPALIVE + ["-t", "--", "falcon",
                                          ws.REMOTE_TMUX_PATH + " tmux attach -t '=probe@host-b'"])
        self.assertEqual(
            ws.slot_command(_session("w_1a+b-c", "s.1"), "laptop", host="falcon")[-1],
            ws.REMOTE_TMUX_PATH + " tmux -L s.1 attach -t '=w_1a+b-c'")

    def test_the_remote_string_parses_back_to_the_argv_tmux_should_get(self):
        argv = ws.slot_command(_session("cc-pilot", "fabric"), "laptop", host="falcon")
        far = shlex.split(argv[-1][len(ws.REMOTE_TMUX_PATH) + 1:])
        self.assertEqual(far, ["tmux", "-L", "fabric", "attach", "-t", "=cc-pilot"])

    def test_a_hostile_session_name_builds_nothing(self):
        for name in HOSTILE + DOTTED:
            if not name:
                continue
            for socket in ("", "fabric"):
                self.assertIsNone(
                    ws.slot_command(_session(name, socket), "laptop", host="alice@falcon"),
                    repr(name))

    def test_a_hostile_socket_builds_nothing(self):
        for label in HOSTILE:
            if not label:
                continue
            self.assertIsNone(
                ws.slot_command(_session("probe", label), "laptop", host="alice@falcon"),
                repr(label))

    def test_a_refused_slot_is_never_a_local_attach(self):
        """Refused means NOTHING: not a command, and not the local join/attach path either."""
        for name in ("x'; id; '", "a&calc", "-x", "a b"):
            slot = _session(name)
            self.assertFalse(ws.is_local_session_slot(slot, "laptop"))
            self.assertIsNone(ws.slot_command(slot, "laptop", host="falcon"))
            self.assertTrue(ws.slot_refusal(slot, "laptop"))
        self.assertEqual(ws.slot_refusal(_session("probe", "fabric"), "laptop"), "")
        self.assertEqual(ws.slot_refusal(dict(_session("a b"), node="laptop"), "laptop"), "",
                         "a LOCAL session is joined or attached by argv, and keeps any name")

    def test_no_argv_for_another_host_ever_carries_a_double_quote(self):
        for name in PLAIN:
            for socket in ("", "sk.1"):
                for argv in (ws.slot_command(_session(name, socket), "laptop", host="falcon"),
                             ws.relay_attach_argv("falcon", RELAY, name, socket)):
                    self.assertIsNotNone(argv, name)
                    for part in argv:
                        self.assertNotIn('"', part)


class RemoteCommandSlotTest(unittest.TestCase):
    """A command slot's argv is the operator's, from the layout: quoted, and no `"` is sent."""

    def _slot(self, *argv):
        return {"kind": ws.SLOT_COMMAND, "command": list(argv), "node": "falcon"}

    def test_the_exact_argv(self):
        self.assertEqual(
            ws.slot_command(self._slot("stem-board-tui", "--once"), "laptop", host="falcon"),
            ["ssh"] + ws.SSH_KEEPALIVE + ["-t", "--", "falcon", "stem-board-tui --once"])

    def test_words_are_single_quoted_without_a_double_quote(self):
        argv = ws.slot_command(self._slot("printf", "%s\n", "it's; $(id) `id` a&b"), "laptop",
                               host="falcon")
        self.assertEqual(argv[-1], "printf '%s\n' 'it'\\''s; $(id) `id` a&b'")
        self.assertNotIn('"', argv[-1])
        self.assertEqual(shlex.split(argv[-1]), ["printf", "%s\n", "it's; $(id) `id` a&b"])

    def test_a_double_quote_in_the_command_is_refused(self):
        slot = self._slot("sh", "-c", 'echo "hi"')
        self.assertIsNone(ws.slot_command(slot, "laptop", host="falcon"))
        self.assertIn("double quote", ws.slot_refusal(slot, "laptop"))
        self.assertEqual(ws.slot_command(dict(slot, node="laptop"), "laptop"),
                         ["sh", "-c", 'echo "hi"'], "a LOCAL command slot is its argv, verbatim")


class RelayTest(unittest.TestCase):

    def test_a_hostile_name_or_socket_builds_nothing(self):
        for name in HOSTILE + DOTTED:
            self.assertIsNone(ws.relay_attach_argv("falcon", RELAY, name), repr(name))
            self.assertIsNone(ws.relay_attach_argv("falcon", RELAY, name, typing=True), repr(name))
        for label in HOSTILE:
            if label:
                self.assertIsNone(ws.relay_attach_argv("falcon", RELAY, "probe", label),
                                  repr(label))

    def test_the_exact_argv_for_a_plain_name(self):
        argv = ws.relay_attach_argv("alice@falcon", RELAY, "w-1", "sk.1")
        self.assertEqual(argv[:-1], ["ssh"] + ws.SSH_KEEPALIVE + ["-t", "--", "alice@falcon"])
        on_via = shlex.split(argv[-1])
        self.assertEqual(on_via[:4], RELAY["command"])
        self.assertEqual(shlex.split(on_via[4]),
                         ["tmux", "-L", "sk.1", "attach", "-r", "-t", "=w-1"])


class RemotePrefixTest(unittest.TestCase):
    """`_remote_prefix` asks the far tmux for its prefix, with the slot's socket in the command."""

    def setUp(self):
        self.out, self.err = _quiet(self)
        self.ran = []
        saved = (cli._host_for, cli.subprocess.run, dict(cli._REMOTE_PREFIX))
        cli._REMOTE_PREFIX.clear()

        class _Done(object):
            returncode = 0
            stdout = b"prefix C-b\n"

        def run(argv, **kwargs):
            self.ran.append(argv)
            return _Done()
        cli._host_for = lambda node: "alice@falcon"
        cli.subprocess.run = run

        def restore():
            cli._host_for, cli.subprocess.run, cache = saved
            cli._REMOTE_PREFIX.clear()
            cli._REMOTE_PREFIX.update(cache)
        self.addCleanup(restore)

    def test_a_plain_socket_is_asked_with_the_exact_argv(self):
        self.assertEqual(cli._remote_prefix("falcon", "sk.1"), "C-b")
        self.assertEqual(self.ran, [["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "--",
                                     "alice@falcon", "tmux -L sk.1 show-options -g prefix"]])
        self.assertEqual(cli._remote_prefix("falcon"), "C-b")
        self.assertEqual(self.ran[-1][-1], "tmux show-options -g prefix")

    def test_a_hostile_socket_is_never_asked(self):
        for label in HOSTILE:
            if not label:
                continue
            self.assertEqual(cli._remote_prefix("falcon", label), "", repr(label))
        self.assertEqual(self.ran, [], "no ssh ran for any of them")


class JumpRefusalTest(unittest.TestCase):
    """`eye pick --switch` onto a remote row with a hostile name: said, and nothing is run."""

    def _jump(self, chosen, shell="posix"):
        from mindseye import pick as pick_mod
        out, err = _quiet(self)
        runs = []
        saved = (cli._pick_rows, cli._run, cli._session_exists, cli._host_for,
                 cli.observe_mod.local_node_name, pick_mod.choose, cli._shell_kind,
                 cli.pane_ids, cli._which)
        cli._pick_rows = lambda layout, switch=False, show_all=False: [chosen]
        cli._run = lambda argv: runs.append(argv) or 0
        cli._session_exists = lambda name: False
        cli._host_for = lambda node: "alice@falcon"
        cli.observe_mod.local_node_name = lambda: "laptop"
        pick_mod.choose = lambda rows, line, **kw: rows[0]
        cli._shell_kind = lambda: shell
        cli.pane_ids = lambda session: ["%9"]
        cli._which = lambda name: "C:\\OpenSSH\\%s.exe" % name

        def restore():
            (cli._pick_rows, cli._run, cli._session_exists, cli._host_for,
             cli.observe_mod.local_node_name, pick_mod.choose, cli._shell_kind,
             cli.pane_ids, cli._which) = saved
        self.addCleanup(restore)
        return cli._pick_switch({}, False), runs, err.getvalue()

    def test_a_hostile_name_is_refused_on_posix_and_on_powershell(self):
        for shell in ("posix", "powershell"):
            for name, socket in (("x'; id; '", ""), ("a&calc", ""), ("probe", "s; id"),
                                 ("$(touch /tmp/p)", ""), ("-x", "")):
                rc, runs, said = self._jump({"name": name, "node": "falcon", "remote": True,
                                             "socket": socket}, shell)
                self.assertEqual(rc, 1, (shell, name))
                self.assertEqual(runs, [], "nothing was run: no ssh, no tmux, no local session")
                self.assertIn("was not opened", said)
                self.assertIn("falcon", said)
                self.assertNotIn(name if socket == "" else socket, said,
                                 "the refusal does not repeat the hostile value")

    def test_a_plain_name_still_jumps(self):
        rc, runs, said = self._jump({"name": "operator-b", "node": "falcon", "remote": True,
                                     "socket": ""})
        self.assertEqual(rc, 0, said)
        self.assertTrue([c for c in runs if c[:2] == ["tmux", "new-session"]], runs)


# ---- a model of the Windows client chain: PowerShell 5.1, then ssh.exe's argument parser ----

def _ps51_native(args):
    """The command line PowerShell 5.1 builds for a native program: an argument holding a
    space is wrapped in `"…"`, and an embedded `"` is NOT escaped (the measured defect)."""
    return " ".join('"%s"' % a if (" " in a or "\t" in a or a == "") else a for a in args)


def _crt_split(line):
    """The Microsoft C runtime's argv rules: `"` toggles quoting, backslashes are literal unless
    they precede a `"` (2n -> n backslashes; 2n+1 -> n and a literal `"`)."""
    out, cur, quoted, started, i = [], "", False, False, 0
    while i < len(line):
        c = line[i]
        if c == "\\":
            n = 0
            while i < len(line) and line[i] == "\\":
                n += 1
                i += 1
            if i < len(line) and line[i] == '"':
                cur += "\\" * (n // 2)
                if n % 2:
                    cur += '"'
                    i += 1
            else:
                cur += "\\" * n
            started = True
            continue
        if c == '"':
            quoted = not quoted
            started = True
        elif c in " \t" and not quoted:
            if started:
                out.append(cur)
            cur, started = "", False
        else:
            cur += c
            started = True
        i += 1
    if started:
        out.append(cur)
    return out


def _far_string(argv):
    """What the far host's shell is handed when `argv` is run from a Windows eye."""
    return _crt_split(_ps51_native(argv))[-1]


class WindowsClientChainTest(unittest.TestCase):
    """What eye builds reaches the far shell UNCHANGED through the modelled PS 5.1 + CRT chain.
    A model, not a measurement: it agrees with the relay's measured B1 result."""

    def test_the_model_has_teeth_the_old_quoting_fell_open(self):
        old = ["ssh", "-t", "--", "falcon",
               "tmux attach -t " + shlex.quote("=x'; id; '")]
        far = _far_string(old)
        self.assertNotEqual(far, old[-1], "the chain strips the double quotes shlex wrote")
        self.assertEqual(far, "tmux attach -t '=x" + "'" * 3 + "; id; " + "'" * 4)
        self.assertEqual(shlex.split(far.replace(";", " ; "))[3:6], ["=x", ";", "id"],
                         "and `id` is a command of its own on the far host")

    def test_every_argv_eye_now_builds_survives_the_chain(self):
        built = []
        for name in PLAIN:
            for socket in ("", "sk.1"):
                built.append(ws.slot_command(_session(name, socket), "laptop", host="falcon"))
                built.append(ws.relay_attach_argv("falcon", RELAY, name, socket))
        built.append(ws.slot_command({"kind": ws.SLOT_COMMAND, "node": "falcon",
                                      "command": ["printf", "%s", "it's; $(id) a&b"]},
                                     "laptop", host="falcon"))
        for argv in built:
            self.assertIsNotNone(argv)
            self.assertEqual(_crt_split(_ps51_native(argv)), argv, argv)

    def test_the_far_shell_gets_exactly_tmuxs_argv(self):
        argv = ws.slot_command(_session("cc-pilot", "fabric"), "laptop", host="falcon")
        far = _far_string(argv)
        self.assertEqual(shlex.split(far[len(ws.REMOTE_TMUX_PATH) + 1:]),
                         ["tmux", "-L", "fabric", "attach", "-t", "=cc-pilot"])


if __name__ == "__main__":
    unittest.main()
