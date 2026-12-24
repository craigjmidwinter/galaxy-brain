"""Nothing off the bus is printed raw, and nothing off the bus ends a PowerShell quote.

A session name, node, label or project comes from whoever reported the session. Printed as it
is, one holding an escape sequence is obeyed by the operator's terminal; put inside PowerShell
single quotes, one holding a curly quote closes them. These pin the filter every printed name
goes through (`workspace.shown`), the refusal and error messages that used to print a name raw,
PowerShell quoting of all five single-quote characters, and the two cli refusals that had no
test of their own (the pick's, before the layout is saved, and the repoint's). No ssh, no tmux.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_cli import CliTestCase  # noqa: E402

from mindseye import cli  # noqa: E402
from mindseye import workspace as ws  # noqa: E402

ESC = "\x1b"
#: Text a terminal would ACT on: escape sequences, C0 and C1 controls, bidi overrides,
#: zero-width and separator characters.
UNPRINTABLE = (ESC + "[2J", ESC + "]0;owned\x07", ESC + "[31m", "\x9b31m", "\x00", "\x07", "\x08",
               "\t", "\n", "\r", "\x7f", "\x85", "\u202e", "\u200b", "\u2028", "\u2029", "\ufeff")
HOSTILE_NAMES = tuple("a%sb" % bad for bad in UNPRINTABLE) + (ESC + "[2Jprobe", "probe\n")


def _printable(text):
    return all(c.isprintable() for c in text)


class ShownTest(unittest.TestCase):

    def test_every_character_a_terminal_would_act_on_becomes_a_question_mark(self):
        for bad in UNPRINTABLE:
            out = ws.shown("a%sb" % bad)
            self.assertTrue(_printable(out), repr(bad))
            self.assertTrue(out.startswith("a") and out.endswith("b"), repr(out))
            self.assertIn("?", out)
            self.assertNotIn(ESC, out)

    def test_ordinary_text_is_unchanged(self):
        for text in ("probe", "cc-pilot", "a b", "caf\u00e9", "\u540d\u524d", "x@y+z-", "a'b\"c",
                     "50% · done", ""):
            self.assertEqual(ws.shown(text), text)
        self.assertEqual(ws.shown(None), "")
        self.assertEqual(ws.shown(7), "7")

    def test_a_limit_cuts_with_an_ellipsis(self):
        self.assertEqual(ws.shown("abcdef", 4), "abc\u2026")
        self.assertEqual(ws.shown("abcd", 4), "abcd")
        self.assertEqual(len(ws.shown(ESC * 100, 10)), 10)

    def test_the_picker_line_is_printable_whatever_the_row_holds(self):
        for bad in HOSTILE_NAMES:
            row = {"name": bad, "node": bad, "agent": bad, "state": bad, "project": bad,
                   "slot": bad, "remote": True}
            for variant in (row, dict(row, read_only=True), dict(row, remote=False)):
                line = ws.pick_line(variant)
                self.assertTrue(_printable(line), repr(line))
        self.assertEqual(ws.pick_line({"name": "orchard", "agent": "claude", "node": "laptop"}),
                         ws.pick_line({"name": "orchard", "agent": "claude", "node": "laptop"}))
        self.assertIn("orchard", ws.pick_line({"name": "orchard", "node": "laptop"}))

    def test_a_pane_command_prints_no_escape_from_a_label_or_a_placeholder(self):
        for bad in HOSTILE_NAMES:
            for shell in ("posix", "powershell"):
                for script in (ws.shell_for(["ssh", "falcon", "true"], label=bad, shell=shell),
                               ws.shell_for([], placeholder=bad, shell=shell)):
                    self.assertNotIn(bad, script, repr(bad))
        plain = ws.shell_for(["ssh", "falcon", "true"], label="cc-pilot", shell="posix")
        self.assertIn("cc-pilot", plain)


class RefusalMessageTest(CliTestCase):
    """The messages for a session eye did NOT open never carry a raw name or node."""

    def test_the_read_only_refusal_keeps_a_plain_name_and_drops_any_other(self):
        self.assertEqual(cli._refuse_read_only({"name": "w-1", "node": "farm-a"}), 1)
        self.assertIn("w-1 runs on farm-a", self.err.getvalue())
        for bad in HOSTILE_NAMES + ("x'; id; '", "a b"):
            before = len(self.err.getvalue())
            self.assertEqual(cli._refuse_read_only({"name": bad, "node": bad}), 1)
            said = self.err.getvalue()[before:]
            self.assertIn("that session runs on ?", said)
            self.assertNotIn(bad, said)
            self.assertTrue(_printable(said.replace("\n", "")), repr(said))

    def test_a_broken_relay_entry_is_said_without_the_raw_node(self):
        home = tempfile.mkdtemp(prefix="eye-shown-")
        self.addCleanup(shutil.rmtree, home, True)
        self._swap(cli.skein, "state_home", lambda: home)
        bad = "farm" + ESC + "[2J"
        with open(os.path.join(home, cli.RELAYS_FILENAME), "w", encoding="utf-8") as f:
            json.dump({bad: "not an object", "farm-a": "not an object"}, f)
        via, reason = cli._relay_for(bad)
        self.assertIsNone(via)
        self.assertIn("entry for ?", reason)
        self.assertTrue(_printable(reason), repr(reason))
        self.assertIn("entry for farm-a", cli._relay_for("farm-a")[1])

    def test_the_psmux_jump_script_never_carries_a_raw_node(self):
        ran = []
        self._swap(cli, "_session_exists", lambda name: False)
        self._swap(cli, "_run", lambda argv: ran.append(argv) or 0)
        self._swap(cli, "_which", lambda name: "C:\\OpenSSH\\%s.exe" % name)
        bad = "falcon" + ESC + "[2J\u2019; calc; \u2018"
        self.assertEqual(cli._jump_remote_psmux("probe@x", ["ssh", "--", "falcon", "true"],
                                                "eye", "probe", bad), 0)
        respawn = [argv for argv in ran if "respawn-pane" in argv]
        self.assertEqual(len(respawn), 1, ran)
        try:
            script = base64.b64decode(respawn[0][-1]).decode("utf-16le")
        except (ValueError, UnicodeDecodeError):
            script = " ".join(respawn[0])
        self.assertIn("-f '?', $rc", script)
        self.assertNotIn("calc", script)
        self.assertNotIn(ESC + "[2J", script)


class PickRefusalTest(CliTestCase):
    """`eye pick <slot>` onto a remote row whose name is not plain: refused BEFORE the layout
    is saved, nothing handed to the server, and the name is not repeated."""

    def _pick(self, row):
        from mindseye import pick as pick_mod
        self.ran = []
        self._swap(cli, "_pick_rows", lambda layout, show_all=False: [row])
        self._swap(pick_mod, "choose", lambda rows, fmt, title="", footer="": row)
        self._swap(cli, "_run", lambda argv: self.ran.append(argv) or 0)
        self._swap(cli, "_eye_bin", lambda: "/opt/eye")
        return cli.cmd_pick(["hop"])

    def test_a_hostile_remote_row_is_refused_before_anything_is_saved(self):
        for name, socket in (("x'; id; '", ""), ("a&calc", ""), ("probe", "s; id"), ("-x", ""),
                             ("a.b", ""), (ESC + "[2Jprobe", "")):
            before = len(self.err.getvalue())
            rc = self._pick({"name": name, "node": "falcon", "remote": True, "socket": socket})
            said = self.err.getvalue()[before:]
            self.assertEqual(rc, 1, repr(name))
            self.assertEqual(self.saved, [], "the layout was not written")
            self.assertEqual(self.ran, [], "nothing was handed to tmux: no repoint")
            self.assertIn("was not opened", said)
            self.assertIn("falcon", said)
            self.assertNotIn(socket or name, said)
            self.assertTrue(_printable(said.replace("\n", "")), repr(said))

    def test_a_plain_remote_row_is_saved_and_repointed(self):
        rc = self._pick({"name": "operator-b", "node": "falcon", "remote": True, "socket": ""})
        self.assertEqual(rc, 0, self.err.getvalue())
        self.assertEqual(len(self.saved), 1)
        slot = ws.slot_by_id(self.saved[0], "hop")
        self.assertEqual((slot["target"], slot["node"]), ("operator-b", "falcon"))
        self.assertTrue(self.ran, "the repoint was handed to the server")


class RepointRefusalTest(CliTestCase):
    """`eye repoint` of a slot on another node that `slot_command` refuses: the panel is left
    as it is, the reason is said, and neither the name nor the command is repeated."""

    def setUp(self):
        super().setUp()
        self.home = tempfile.mkdtemp(prefix="eye-repoint-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self._swap(cli.skein, "state_home", lambda: self.home)      # no relays file
        self._swap(cli.observe_mod, "local_node_name", lambda: "laptop")
        self._swap(cli, "_host_for", lambda node: "alice@falcon" if node == "falcon" else "")

    def _repoint(self, slot):
        ran = []
        self.layout["slots"] = [dict(slot, id="hop")]
        self._swap(cli, "_session_exists", lambda s: True)
        self._swap(cli, "_slot_pane", lambda layout, session, sid: "%9")
        self._swap(cli, "_pane_home", lambda pane: None)
        self._swap(cli, "_run", lambda cmd: ran.append(cmd) or 0)
        self._swap(cli, "_shell_kind", lambda: "posix")
        self._swap(cli, "_which", lambda name: "/usr/bin/" + name)
        self._swap(cli, "title_panes", lambda layout, session: None)
        before = len(self.err.getvalue())
        cli._repoint(self.layout, "hop")
        return ran, self.err.getvalue()[before:]

    def test_a_hostile_session_name_leaves_the_panel_unchanged_and_says_why(self):
        for name, socket in (("x'; id; '", ""), ("a&calc", ""), ("probe", "s; id"),
                             (ESC + "[2Jprobe", "")):
            ran, said = self._repoint({"kind": ws.SLOT_SESSION, "target": name, "node": "falcon",
                                       "socket": socket})
            self.assertEqual(ran, [], "nothing was run: no respawn, no join, no local attach")
            self.assertIn("the slot on falcon gets nothing", said)
            self.assertIn("not a plain name", said)
            self.assertIn("the hop panel is unchanged", said)
            self.assertNotIn("no address", said, "refused, which is not the same as unreachable")
            self.assertNotIn(socket or name, said)
            self.assertTrue(_printable(said.replace("\n", "")), repr(said))

    def test_a_command_with_a_double_quote_leaves_the_panel_unchanged_and_says_why(self):
        ran, said = self._repoint({"kind": ws.SLOT_COMMAND, "command": ["sh", "-c", 'echo "hi"'],
                                   "node": "falcon"})
        self.assertEqual(ran, [])
        self.assertIn("the slot on falcon gets nothing", said)
        self.assertIn("double quote", said)
        self.assertNotIn("echo", said)

    def test_a_plain_remote_session_is_still_respawned_over_ssh(self):
        ran, said = self._repoint({"kind": ws.SLOT_SESSION, "target": "operator-b",
                                   "node": "falcon", "socket": ""})
        flat = " ".join(" ".join(c) for c in ran)
        self.assertIn("respawn-pane", flat)
        self.assertIn("alice@falcon", flat)
        self.assertNotIn("gets nothing", said)

    def test_an_unknown_node_is_still_no_address(self):
        ran, said = self._repoint({"kind": ws.SLOT_SESSION, "target": "operator-b",
                                   "node": "nowhere", "socket": ""})
        self.assertEqual(ran, [])
        self.assertIn("no address for node 'nowhere'", said)


# ---- PowerShell single quotes: the ASCII one and the four curly ones ----

PS_QUOTES = ("'", "\u2018", "\u2019", "\u201a", "\u201b")


def _ps_single_quoted(text):
    """A model of how PowerShell reads a single-quoted string that starts at `text[0]`:
    `(value, rest)`. Any of the five quote characters opens and closes it, and two in a row
    inside it are one literal quote character (the first of the two)."""
    if not text or text[0] not in PS_QUOTES:
        raise ValueError("not a single-quoted string")
    value, i = "", 1
    while i < len(text):
        c = text[i]
        if c in PS_QUOTES:
            if i + 1 < len(text) and text[i + 1] in PS_QUOTES:
                value += c
                i += 2
                continue
            return value, text[i + 1:]
        value += c
        i += 1
    raise ValueError("unterminated")


class PowerShellQuoteTest(unittest.TestCase):

    VALUES = ("plain", "it's", "a\u2019b", "\u2018a\u2019", "a\u201ab\u201bc", "\u2019; calc; \u2018",
              "'\u2019'\u2018", "", "caf\u00e9 \u201cquoted\u201d", "$env:X `n \"q\"")

    def test_each_quote_character_is_doubled(self):
        self.assertEqual(ws._psq("plain"), "'plain'")
        self.assertEqual(ws._psq("it's"), "'it''s'")
        for quote in PS_QUOTES:
            self.assertEqual(ws._psq("a%sb" % quote), "'a%sb'" % (quote * 2), repr(quote))

    def test_the_whole_value_comes_back_and_nothing_is_left_over(self):
        for value in self.VALUES:
            got, rest = _ps_single_quoted(ws._psq(value))
            self.assertEqual(got, value, repr(value))
            self.assertEqual(rest, "", "nothing after the closing quote is read as code")

    def test_the_model_has_teeth_doubling_only_the_ascii_quote_fell_open(self):
        value = "a\u2019; calc; \u2018b"
        old = "'" + value.replace("'", "''") + "'"
        got, rest = _ps_single_quoted(old)
        self.assertEqual(got, "a")
        self.assertIn("calc", rest)

    def test_a_powershell_command_line_quotes_every_argument_that_way(self):
        argv = ["tmux", "attach", "-t", "=it\u2019s; calc"]
        line = ws.shell_command(argv, "powershell")
        self.assertTrue(line.startswith("& "))
        rest, got = line[2:], []
        while rest:
            value, rest = _ps_single_quoted(rest)
            got.append(value)
            self.assertIn(rest[:1], ("", " "))
            rest = rest[1:]
        self.assertEqual(got, argv)

    def test_a_slot_label_with_a_curly_quote_stays_inside_its_quotes(self):
        script = ws.shell_for(["ssh", "falcon", "true"], label="a\u2019; calc; \u2018b",
                              shell="powershell")
        self.assertIn("'a\u2019\u2019; calc; \u2018\u2018b'", script)


if __name__ == "__main__":
    unittest.main()
