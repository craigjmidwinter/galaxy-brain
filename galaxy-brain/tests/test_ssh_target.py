"""The ssh target of a runner: the `ssh=` label on its `runners` line, else its name.

`fab` used the `host=` label (or the bind address, or an address the runner reported) as the
ssh target for Enter-to-attach. Behind a tunnel that label is `127.0.0.1`, and
`ssh -t 127.0.0.1 tmux attach` opens THIS machine's session. These pin the rule: `host=` is
never an ssh target, loopback and option-shaped values are refused, a node name is checked
like a label, only the operator's inventory is believed, and `--` precedes the target.
"""
from __future__ import annotations

import unittest

from galaxybrain import labels
from galaxybrain.tui import screen


class _Runner(object):
    def __init__(self, labels_, bind=""):
        self.labels = labels_
        self.bind = bind
        self.fingerprint = "SHA256:x"


class _State(object):
    def __init__(self, runners):
        self.runners = runners


def _inventory(**lines):
    return {"SHA256:%d" % i: {"name": name, "labels": labels.parse_labels(text)}
            for i, (name, text) in enumerate(sorted(lines.items()))}


class SshTargetTest(unittest.TestCase):

    def test_the_label_is_parsed_and_wins(self):
        parsed = labels.parse_labels("os=linux,host=127.0.0.1,port=18787,ssh=alice@falcon.example")
        self.assertEqual(parsed["ssh"], "alice@falcon.example")
        self.assertEqual(labels.ssh_target("falcon", parsed), ("alice@falcon.example", ""))

    def test_no_label_is_the_node_name_never_the_api_host(self):
        parsed = labels.parse_labels("os=linux,host=127.0.0.1,port=18787")
        self.assertEqual(labels.ssh_target("falcon", parsed), ("falcon", ""))
        self.assertEqual(labels.ssh_target("falcon", {"host": "192.0.2.13", "ssh_user": "alice"}),
                         ("alice@falcon", ""))

    def test_loopback_is_refused(self):
        for value in ("127.0.0.1", "alice@127.0.0.1", "LOCALHOST", "alice@LocalHost", "0.0.0.0",
                      "::1", "127.1", "0x7f.0.0.1", "2130706433", "localhost."):
            self.assertIn("loopback", labels.ssh_target_problem(value), value)
            target, problem = labels.ssh_target("falcon", {"ssh": value})
            self.assertEqual(target, "", value)
            self.assertIn("node falcon", problem)
            self.assertIn("ssh=", problem)

    def test_an_option_shaped_value_is_refused_as_label_and_as_node_name(self):
        for value in ("-oProxyCommand=touch /tmp/x", "-oProxyCommand=x", "-l", "a b", "a;b",
                      "a$(id)", "a|b", "falcon\n", "a/b", "a@b@c"):
            self.assertTrue(labels.ssh_target_problem(value), value)
            self.assertEqual(labels.ssh_target("falcon", {"ssh": value})[0], "", value)
            target, problem = labels.ssh_target(value, {"host": "192.0.2.13"})
            self.assertEqual(target, "", value)
            self.assertIn("add ssh=", problem)
            self.assertNotIn("ProxyCommand", problem)

    def test_ssh_is_a_connection_key_and_never_satisfies_a_selector(self):
        self.assertIn("ssh", labels.CONNECTION_KEYS)
        self.assertFalse(labels.matches({"ssh": "falcon"}, {"ssh": "falcon", "os": "linux"}))
        self.assertTrue(labels.matches({"os": "linux"}, {"ssh": "falcon", "os": "linux"}))
        self.assertEqual(screen.clean_label_cell("ssh=alice@falcon,os=linux"), "os=linux")


class NodeHostTest(unittest.TestCase):

    def test_the_inventory_label_then_the_name(self):
        inv = _inventory(falcon="os=linux,host=127.0.0.1,port=18787,ssh=alice@falcon.example",
                         laptop="os=darwin,host=127.0.0.1,port=18789")
        self.assertEqual(screen.node_host(None, "falcon", inv), "alice@falcon.example")
        self.assertEqual(screen.node_host(None, "laptop", inv), "laptop")

    def test_host_bind_and_self_reported_labels_are_never_the_target(self):
        state = _State({"ghost": _Runner({"ssh": "alice@elsewhere.example",
                                          "host": "192.0.2.50"}, bind="192.0.2.50"),
                        "falcon": _Runner({"ssh": "alice@elsewhere.example"},
                                          bind="192.0.2.51")})
        inv = _inventory(falcon="os=linux,host=192.0.2.13")
        self.assertEqual(screen.node_host(state, "ghost", inv), "",
                         "a runner the operator never admitted names no ssh target")
        self.assertEqual(screen.node_host(state, "falcon", inv), "falcon")

    def test_a_refused_target_is_no_target(self):
        inv = _inventory(falcon="ssh=127.0.0.1", laptop="ssh=-oProxyCommand=x",
                         localhost="os=linux")
        for node in ("falcon", "laptop", "localhost", "nowhere", ""):
            self.assertEqual(screen.node_host(None, node, inv), "", node)


class AttachArgvTest(unittest.TestCase):

    def test_the_target_follows_a_double_dash(self):
        argv = screen.attach_argv("falcon", "probe", "", "laptop", host="alice@falcon")
        self.assertEqual(argv, ["ssh", "-t", "--", "alice@falcon", "tmux attach -t '=probe'"])

    def test_a_refused_host_builds_nothing(self):
        for host in ("127.0.0.1", "alice@localhost", "-oProxyCommand=x", "a b", "::1", ""):
            self.assertIsNone(screen.attach_argv("falcon", "probe", "", "laptop", host=host),
                              host)

    def test_the_local_node_is_untouched(self):
        self.assertEqual(screen.attach_argv("laptop", "probe", "", "laptop", host="",
                                            tmux_env=None),
                         ["tmux", "attach", "-t", "=probe"])


#: Session names and socket labels a remote attach must refuse: each would be more than one
#: word, or an option, to some shell (POSIX, cmd.exe, PowerShell) or to tmux on the far host.
HOSTILE = ("a b", " a", "a ", "a;b", "a;touch /tmp/p", "a$(id)", "$(id)", "a`id`", "`id`",
           "a'b", "'", "x'; id; '", "x'$(id)'", "a&calc", "@a", "+a", 'a"b', '"', "a\nb", "a\n", "\n", "a\tb", "a\rb", "-x", "-", "--", "-t",
           "a|b", "a&b", "a&&b", "a>b", "a<b", "a*", "a?", "a\\b", "a%b", "%PATH%", "a,b",
           "a=b", "=a", "a:b", "a/b", "../a", ".a", "a(b", "a)b", "a{b", "a}b", "a[b", "a]b",
           "a!b", "a#b", "#a", "a~b", "~a", "a^b", "a\x00b", "a\x1bb", "f\u00e9lix",
           "x" * 129, "")


class RemoteNameTest(unittest.TestCase):
    """fab's remote `tmux attach` is one string a shell on the far host parses; the session
    name and the socket come off the bus. Hostile ones build nothing; plain ones are quoted."""

    def test_the_exact_argv_for_plain_names(self):
        self.assertEqual(
            screen.attach_argv("falcon", "cc-pilot", "fabric", "laptop", host="alice@falcon"),
            ["ssh", "-t", "--", "alice@falcon", "tmux -L fabric attach -t '=cc-pilot'"])
        self.assertEqual(
            screen.attach_argv("falcon", "probe@host-b", "", "laptop", host="falcon"),
            ["ssh", "-t", "--", "falcon", "tmux attach -t '=probe@host-b'"])
        self.assertEqual(
            screen.attach_argv("falcon", "w_1a+b-c", "s.1", "laptop", host="falcon"),
            ["ssh", "-t", "--", "falcon", "tmux -L s.1 attach -t '=w_1a+b-c'"])
        self.assertEqual(
            screen.attach_argv("falcon", "x" * 128, "", "laptop", host="falcon"),
            ["ssh", "-t", "--", "falcon", "tmux attach -t '=%s'" % ("x" * 128)])

    def test_the_remote_string_parses_back_to_the_argv_tmux_should_get(self):
        import shlex
        argv = screen.attach_argv("falcon", "cc-pilot", "fabric", "laptop", host="falcon")
        self.assertEqual(shlex.split(argv[-1]),
                         ["tmux", "-L", "fabric", "attach", "-t", "=cc-pilot"])
        self.assertEqual(len(argv), 5, "one remote command, after the target")

    def test_a_hostile_session_name_builds_nothing(self):
        for name in HOSTILE:
            if not name:
                continue                              # no name is refused for every node
            self.assertIsNone(
                screen.attach_argv("falcon", name, "", "laptop", host="alice@falcon"), repr(name))
            self.assertIsNone(
                screen.attach_argv("falcon", name, "fabric", "laptop", host="alice@falcon"),
                repr(name))

    def test_a_hostile_socket_label_builds_nothing(self):
        for label in HOSTILE:
            if not label:
                continue                              # no label is the default server
            self.assertIsNone(
                screen.attach_argv("falcon", "probe", label, "laptop", host="alice@falcon"),
                repr(label))

    def test_nothing_hostile_reaches_any_argv_element(self):
        for name in HOSTILE:
            for argv in (screen.attach_argv("falcon", name, "", "laptop", host="falcon"),
                         screen.attach_argv("falcon", "probe", name, "laptop", host="falcon")):
                if name and argv is not None:
                    self.fail("%r built %r" % (name, argv))

    def test_the_check_is_anchored(self):
        for name in ("probe\n", "probe\n;id", "probe;", ";probe"):
            self.assertIsNone(labels.REMOTE_SESSION_RE.fullmatch(name), repr(name))
            self.assertIsNone(labels.REMOTE_SOCKET_RE.fullmatch(name), repr(name))
            self.assertTrue(labels.remote_name_problem(name), repr(name))
            self.assertTrue(labels.remote_name_problem("probe", name), repr(name))
        self.assertEqual(labels.remote_name_problem("probe"), "")
        self.assertEqual(labels.remote_name_problem("probe", "fabric"), "")

    def test_a_dot_is_tmux_target_syntax_in_a_session_name_and_only_a_file_name_in_a_socket(self):
        for name in ("a.b", "w_1.a+b-c", "a.", "a.0", "probe.1"):
            self.assertIsNone(
                screen.attach_argv("falcon", name, "", "laptop", host="falcon"), name)
            self.assertEqual(
                screen.attach_argv("falcon", "probe", name, "laptop", host="falcon"),
                ["ssh", "-t", "--", "falcon", "tmux -L %s attach -t '=probe'" % name])
        self.assertIsNone(screen.attach_argv("falcon", "probe", ".a", "laptop", host="falcon"))

    def test_the_reason_never_repeats_the_refused_value(self):
        for name in HOSTILE:
            if len(name) > 2:
                self.assertNotIn(name, labels.remote_name_problem(name), repr(name))
                self.assertNotIn(name, labels.remote_name_problem("probe", name), repr(name))

    def test_a_local_attach_is_an_argv_and_keeps_any_name(self):
        self.assertEqual(
            screen.attach_argv("laptop", "my session; $(id)", "", "laptop", tmux_env=None),
            ["tmux", "attach", "-t", "=my session; $(id)"])
        self.assertEqual(
            screen.attach_argv("laptop", "-x", "fabric", "laptop", tmux_env=None),
            ["tmux", "-L", "fabric", "attach", "-t", "=-x"])

    def test_the_attach_target_is_refused_end_to_end_from_bus_state(self):
        class _Obs(object):
            def __init__(self, target, socket=""):
                self.fsession, self.id, self.socket = "", "falcon/x", socket
                self.target, self.name, self.node = target, target, "falcon"
        inv = _inventory(falcon="os=linux,ssh=alice@falcon.example")
        host = screen.node_host(None, "falcon", inv)
        for target, socket in (("a;touch /tmp/p", ""), ("probe", "s; id"), ("$(id)", "")):
            obs = _Obs(target, socket)
            self.assertIsNone(screen.attach_argv(obs.node, obs.target, obs.socket, "laptop",
                                                 host=host), (target, socket))
        obs = _Obs("probe", "fabric")
        self.assertEqual(screen.attach_argv(obs.node, obs.target, obs.socket, "laptop", host=host),
                         ["ssh", "-t", "--", "alice@falcon.example",
                          "tmux -L fabric attach -t '=probe'"])


class RemoteQuoteTest(unittest.TestCase):
    """fab's second and third layers behind the name rule: quoting that never writes a double
    quote, and a last check that no argv for another host holds one."""

    def test_a_word_is_quoted_without_a_double_quote(self):
        self.assertEqual(screen._remote_quote("attach"), "attach")
        self.assertEqual(screen._remote_quote("=probe"), "'=probe'")
        self.assertEqual(screen._remote_quote("it's"), "'it'\\''s'")
        self.assertEqual(screen._remote_quote("a b; $(id)"), "'a b; $(id)'")
        for word in ("it's", "x'; id; '", "a b", "=x", "a$b", "a`b`", "a&b", "", "'"):
            quoted = screen._remote_quote(word)
            self.assertNotIn('"', quoted, repr(word))
            import shlex
            self.assertEqual(shlex.split(quoted), [word], repr(word))

    def test_the_last_check_refuses_any_double_quote(self):
        self.assertIsNone(screen._no_double_quote(None))
        self.assertIsNone(screen._no_double_quote(["ssh", "-t", "--", "falcon", 'tmux "x"']))
        argv = ["ssh", "-t", "--", "falcon", "tmux attach -t '=probe'"]
        self.assertEqual(screen._no_double_quote(argv), argv)

    def test_a_double_quote_builds_nothing_even_if_the_name_rule_let_it_through(self):
        saved = labels.remote_name_problem
        labels.remote_name_problem = lambda session, socket="": ""
        self.addCleanup(setattr, labels, "remote_name_problem", saved)
        for name, socket in (('a"b', ""), ("probe", 's"k'), ('"', "")):
            self.assertIsNone(
                screen.attach_argv("falcon", name, socket, "laptop", host="alice@falcon"),
                (name, socket))
        argv = screen.attach_argv("falcon", "it's", "", "laptop", host="alice@falcon")
        self.assertEqual(argv, ["ssh", "-t", "--", "alice@falcon", "tmux attach -t '=it'\\''s'"])


#: All-numeric hosts that are no valid address. Refused with the loopbacks, not guessed at.
NOT_AN_ADDRESS = ("0x", "0X", "0x.0.0.1", "127.0x", "0x7f.0x", "0x7f.0.0.0x", "09.0.0.1",
                  "127.08", "256.0.0.1", "127.0.0.256", "1.2.3.4.5", "127.0.0.0.1", "4294967296",
                  "0x100000000", "1.16777216")
#: Hex spellings of loopback and of 0/8 that do parse.
HEX_LOOPBACK = ("0x7f.0.0.1", "0X7F.0.0.1", "0x7f.1", "0x7f000001", "0X7F000001", "0x7f.0x0.0x0.0x1",
                "0x0", "0x00.0.0.1", "0x7f.0xffffff", "0177.1", "017700000001")


class NumericHostTest(unittest.TestCase):

    def test_hex_spellings_of_loopback_are_refused(self):
        for host in HEX_LOOPBACK:
            self.assertTrue(labels.is_loopback_host(host), host)
            self.assertIn("loopback", labels.ssh_target_problem(host), host)
            self.assertIn("loopback", labels.ssh_target_problem("alice@" + host), host)
            self.assertEqual(labels.ssh_target("falcon", {"ssh": host})[0], "", host)

    def test_a_number_that_is_no_address_is_refused_not_guessed_at(self):
        for host in NOT_AN_ADDRESS:
            self.assertTrue(labels.is_loopback_host(host), host)
            self.assertTrue(labels.ssh_target_problem(host), host)
            self.assertEqual(labels.ssh_target("falcon", {"ssh": host})[0], "", host)
            self.assertEqual(labels.ssh_target(host, {})[0], "", host)
            self.assertIsNone(screen.attach_argv("falcon", "probe", "", "laptop", host=host), host)

    def test_names_and_other_addresses_are_not_caught(self):
        for host in ("7f", "0xfab.example", "3com", "x0x", "10.0.0.9", "0x80.0.0.1", "128.1",
                     "192.0.2.13", "0x7g", "a.0x", "1e100.example", "falcon"):
            self.assertFalse(labels.is_loopback_host(host), host)


if __name__ == "__main__":
    unittest.main()
