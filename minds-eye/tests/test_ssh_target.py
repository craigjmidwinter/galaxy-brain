"""Where eye may ssh to reach a node: the runner line's `ssh=` label, else the node name.

After a tunnel cutover a runner's `host=` label is `127.0.0.1` (where its API answers through
the tunnel). eye used that label as the ssh target, so a remote panel ran
`ssh -t 127.0.0.1 tmux attach` and opened THIS machine's session under the remote one's name.
These pin the rule that replaced it: `host=` is never an ssh target, loopback is refused, a
target that could be read as an ssh option is refused, a node name is checked like a label,
and every ssh argv carries `--` before the target. No ssh, no tmux, no network; the inventory
is a file in a temp state home.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_cli import _quiet  # noqa: E402

from mindseye import cli  # noqa: E402
from mindseye import skein  # noqa: E402
from mindseye import workspace as ws  # noqa: E402



def _gb_labels():
    """`galaxybrain.labels`, or None. eye's suite runs without Galaxy Brain installed; in the
    monorepo the package sits beside `minds-eye/`, and it is imported from there for these
    tests only (the path entry is taken out again, and `skein`'s own import is not redone)."""
    try:
        from galaxybrain import labels
        return labels
    except ImportError:
        pass
    beside = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "galaxy-brain")
    if not os.path.isfile(os.path.join(beside, "galaxybrain", "labels.py")):
        return None
    sys.path.insert(0, beside)
    try:
        from galaxybrain import labels
        return labels
    except ImportError:
        return None
    finally:
        sys.path.remove(beside)


GOOD = ("falcon", "alice@falcon", "alice@192.0.2.13", "host-b.example", "10.0.0.9",
        "fleet_box", "a")

LOOPBACK = ("127.0.0.1", "alice@127.0.0.1", "LOCALHOST", "Alice@LocalHost", "localhost.",
            "127.1", "127.255.255.254", "0.0.0.0", "alice@0.0.0.0", "0", "::1", "[::1]",
            "alice@::1", "0x7f.0.0.1", "2130706433", "0177.0.0.1", "sub.localhost",
            "localhost.localdomain", "::ffff:127.0.0.1", "::")

#: All-numeric hosts that are no valid address: refused with the loopbacks, not guessed at.
NOT_AN_ADDRESS = ("0x", "0X", "0x.0.0.1", "127.0x", "0x7f.0x", "0x7f.0.0.0x", "09.0.0.1",
                  "127.08", "256.0.0.1", "127.0.0.256", "1.2.3.4.5", "127.0.0.0.1", "4294967296",
                  "0x100000000", "1.16777216")
#: Hex spellings of loopback and of 0/8 that do parse.
HEX_LOOPBACK = ("0x7f.0.0.1", "0X7F.0.0.1", "0x7f.1", "0x7f000001", "0X7F000001", "0x7f.0x0.0x0.0x1",
                "0x0", "0x00.0.0.1", "0x7f.0xffffff", "0177.1", "017700000001")

INVALID = ("", "-oProxyCommand=touch /tmp/x", "-oProxyCommand=x", "-l", "-", "a b", "a;b",
           "a$(id)", "a`id`", "a|b", "a&b", "a/b", "a:b", "a@b@c", "@falcon", "alice@",
           "alice@-falcon", "-alice@falcon", "a\nb", "falcon\n", "a\tb", "a'b", 'a"b', "a\\b",
           "a*", "x" * 300, "félix", None, 7)


class SshTargetProblemTest(unittest.TestCase):

    def test_plain_names_and_addresses_pass(self):
        for target in GOOD:
            self.assertEqual(ws.ssh_target_problem(target), "", repr(target))

    def test_loopback_is_refused_in_every_spelling(self):
        for target in LOOPBACK:
            self.assertIn("loopback", ws.ssh_target_problem(target), repr(target))

    def test_anything_ssh_or_a_shell_could_read_as_more_than_a_name_is_refused(self):
        for target in INVALID:
            self.assertTrue(ws.ssh_target_problem(target), repr(target))

    def test_hex_spellings_of_loopback_are_refused(self):
        for host in HEX_LOOPBACK:
            self.assertTrue(ws.is_loopback_host(host), host)
            self.assertIn("loopback", ws.ssh_target_problem(host), host)
            self.assertIn("loopback", ws.ssh_target_problem("alice@" + host), host)
            self.assertEqual(ws.ssh_target("falcon", {"ssh": host})[0], "", host)
            self.assertIsNone(ws.ssh_argv(host, "true"), host)

    def test_a_number_that_is_no_address_is_refused_not_guessed_at(self):
        for host in NOT_AN_ADDRESS:
            self.assertTrue(ws.is_loopback_host(host), host)
            self.assertTrue(ws.ssh_target_problem(host), host)
            self.assertEqual(ws.ssh_target("falcon", {"ssh": host})[0], "", host)
            self.assertEqual(ws.ssh_target(host, {})[0], "", host)
            self.assertIsNone(ws.ssh_argv(host, "true"), host)
            self.assertIsNone(cli._ssh_batch_argv(host, "true"), host)

    def test_names_that_only_look_a_little_numeric_are_names(self):
        for host in ("7f", "0xfab.example", "3com", "x0x", "0x80.0.0.1", "128.1", "0x7g", "a.0x",
                     "1e100.example"):
            self.assertFalse(ws.is_loopback_host(host), host)

    def test_an_address_that_is_not_loopback_is_not_called_loopback(self):
        for host in ("192.0.2.13", "10.0.0.9", "128.0.0.1", "1.127.0.0", "falcon", "face",
                     "0xfab.example", "2001:db8::1"):
            self.assertFalse(ws.is_loopback_host(host), host)


class SshTargetTest(unittest.TestCase):

    def test_the_ssh_label_wins(self):
        labels = {"ssh": "alice@falcon.example", "host": "127.0.0.1", "port": "18787"}
        self.assertEqual(ws.ssh_target("falcon", labels), ("alice@falcon.example", ""))

    def test_no_label_is_the_node_name_and_never_the_api_host(self):
        for host in ("127.0.0.1", "192.0.2.13", "falcon.example"):
            labels = {"host": host, "port": "18787", "addr": host, "url": "http://%s" % host}
            self.assertEqual(ws.ssh_target("falcon", labels), ("falcon", ""), host)

    def test_an_ssh_user_label_goes_in_front_unless_the_target_names_one(self):
        self.assertEqual(ws.ssh_target("falcon", {"ssh_user": "alice"}), ("alice@falcon", ""))
        self.assertEqual(ws.ssh_target("falcon", {"user": "alice", "ssh": "f.example"}),
                         ("alice@f.example", ""))
        self.assertEqual(ws.ssh_target("falcon", {"ssh_user": "alice", "ssh": "bob@f.example"}),
                         ("bob@f.example", ""))

    def test_a_loopback_ssh_label_is_refused_and_the_node_name_is_not_used_instead(self):
        for label in ("127.0.0.1", "alice@localhost", "LocalHost", "0.0.0.0", "127.1"):
            target, problem = ws.ssh_target("falcon", {"ssh": label})
            self.assertEqual(target, "", label)
            self.assertIn("node falcon", problem)
            self.assertIn("loopback", problem)
            self.assertIn("ssh=", problem)

    def test_an_option_shaped_ssh_label_is_refused(self):
        for label in ("-oProxyCommand=touch /tmp/x", "-oProxyCommand=x", "-l", "a b", "a;b"):
            target, problem = ws.ssh_target("falcon", {"ssh": label})
            self.assertEqual(target, "", label)
            self.assertIn("node falcon", problem)
            self.assertIn("ssh=", problem)
            self.assertNotIn("ProxyCommand", problem, "the refused value is not echoed")

    def test_the_node_name_is_checked_exactly_like_the_label(self):
        for name in ("-oProxyCommand=x", "-falcon", "a b", "a;b", "a$(id)", "a|b", "a`id`",
                     "falcon\n", "a/b"):
            target, problem = ws.ssh_target(name, {"host": "192.0.2.13"})
            self.assertEqual(target, "", repr(name))
            self.assertIn("add ssh=", problem)
            self.assertIn("node ?", problem, "a refused name is not echoed either")

    def test_a_node_named_for_loopback_is_refused(self):
        for name in ("localhost", "LOCALHOST", "127.0.0.1"):
            target, problem = ws.ssh_target(name, {})
            self.assertEqual(target, "", name)
            self.assertIn("loopback", problem)
            self.assertIn("add ssh=", problem)

    def test_a_bad_user_label_refuses_the_whole_target(self):
        self.assertEqual(ws.ssh_target("falcon", {"ssh_user": "-oX"})[0], "")
        self.assertEqual(ws.ssh_target("falcon", {"ssh_user": "a b"})[0], "")


class ArgvShapeTest(unittest.TestCase):
    """`--` sits immediately before the target in every ssh argv eye builds."""

    def _assert_guarded(self, argv, target):
        self.assertEqual(argv[0], "ssh")
        at = argv.index(target)
        self.assertEqual(argv[at - 1], "--", argv)
        self.assertEqual(argv.count("--"), 1, argv)
        self.assertEqual(len(argv), at + 2, "one remote command after the target, nothing else")
        for part in argv[1:at - 1]:
            self.assertNotEqual(part, target)

    def test_ssh_argv(self):
        argv = ws.ssh_argv("alice@falcon", "tmux attach")
        self.assertEqual(argv, ["ssh"] + ws.SSH_KEEPALIVE + ["-t", "--", "alice@falcon",
                                                             "tmux attach"])
        self._assert_guarded(argv, "alice@falcon")

    def test_a_remote_session_slot(self):
        slot = {"kind": ws.SLOT_SESSION, "target": "probe", "node": "falcon"}
        self._assert_guarded(ws.slot_command(slot, "laptop", host="alice@falcon"), "alice@falcon")

    def test_a_remote_command_slot(self):
        slot = {"kind": ws.SLOT_COMMAND, "command": ["stem-board-tui"], "node": "falcon"}
        self._assert_guarded(ws.slot_command(slot, "laptop", host="falcon"), "falcon")

    def test_a_relay(self):
        relay = {"via": "falcon", "command": ["/opt/bin/fleet-worker", "ssh", "farm-a", "-tt"]}
        self._assert_guarded(ws.relay_attach_argv("alice@falcon", relay, "w-1"), "alice@falcon")

    def test_the_batch_asks(self):
        self._assert_guarded(cli._ssh_batch_argv("alice@falcon", "true"), "alice@falcon")
        self._assert_guarded(cli._fleet_argv("alice@falcon"), "alice@falcon")

    def test_no_argv_is_built_for_a_refused_target(self):
        session = {"kind": ws.SLOT_SESSION, "target": "probe", "node": "falcon"}
        command = {"kind": ws.SLOT_COMMAND, "command": ["true"], "node": "falcon"}
        relay = {"via": "falcon", "command": ["/opt/bin/fleet-worker", "ssh", "farm-a", "-tt"]}
        for bad in ("127.0.0.1", "alice@localhost", "-oProxyCommand=x", "a b", "::1"):
            self.assertIsNone(ws.ssh_argv(bad, "true"), bad)
            self.assertIsNone(ws.slot_command(session, "laptop", host=bad), bad)
            self.assertIsNone(ws.slot_command(command, "laptop", host=bad), bad)
            self.assertIsNone(ws.relay_attach_argv(bad, relay, "w-1"), bad)
            self.assertIsNone(cli._ssh_batch_argv(bad, "true"), bad)
            self.assertIsNone(cli._fleet_argv(bad), bad)
        self.assertIsNone(cli._capture(None, timeout=1), "a refused command is not run")

    def test_the_local_node_never_goes_over_ssh(self):
        slot = {"kind": ws.SLOT_SESSION, "target": "probe", "node": "laptop"}
        self.assertTrue(ws.is_local_session_slot(slot, "laptop"))
        self.assertIsNone(ws.slot_command(slot, "laptop", host=""), "a local session is joined")
        self.assertEqual(ws.local_attach_argv(slot), ["tmux", "attach", "-t", "=probe"])
        command = {"kind": ws.SLOT_COMMAND, "command": ["true"], "node": "laptop"}
        self.assertEqual(ws.slot_command(command, "laptop", host=""), ["true"])


class InventoryTest(unittest.TestCase):
    """End to end from a `runners` file in a temp state home to the argv eye would run."""

    FP = "SHA256:%s" % ("A" * 43)

    def setUp(self):
        gb_labels = _gb_labels()
        if gb_labels is None or not hasattr(gb_labels, "read_inventory"):
            self.skipTest("needs galaxybrain for the runner inventory")
        saved_labels = skein._labels
        skein._labels = gb_labels
        self.addCleanup(setattr, skein, "_labels", saved_labels)
        self.out, self.err = _quiet(self)
        self.home = tempfile.mkdtemp(prefix="eye-ssh-")
        self.addCleanup(shutil.rmtree, self.home, True)
        saved = {k: os.environ.get(k) for k in ("GB_STATE", "FABRIC_STATE")}
        os.environ["GB_STATE"] = self.home
        os.environ["FABRIC_STATE"] = self.home

        def restore_env():
            for key, value in saved.items():
                os.environ.pop(key, None)
                if value is not None:
                    os.environ[key] = value
        self.addCleanup(restore_env)
        hosts, warned = dict(cli._FLEET_HOSTS), set(cli._SSH_WARNED)
        cli._FLEET_HOSTS.clear()
        cli._SSH_WARNED.clear()

        def restore_cli():
            cli._FLEET_HOSTS.clear()
            cli._FLEET_HOSTS.update(hosts)
            cli._SSH_WARNED.clear()
            cli._SSH_WARNED.update(warned)
        self.addCleanup(restore_cli)

    def _runners(self, *lines):
        with open(os.path.join(self.home, "runners"), "w", encoding="utf-8") as f:
            f.write("".join("%s%d %s\n" % (self.FP[:-1], i, line)
                            for i, line in enumerate(lines)))

    def _attach(self, node):
        slot = {"kind": ws.SLOT_SESSION, "target": "probe", "node": node}
        return ws.slot_command(slot, "laptop", host=cli._host_for(node))

    def test_a_tunnelled_runner_is_reached_by_name_and_loopback_never_reaches_the_argv(self):
        self._runners("falcon os=linux,host=127.0.0.1,port=18787")
        self.assertEqual(skein.host_for("falcon"), "falcon")
        argv = self._attach("falcon")
        self.assertEqual(argv[-3:-1], ["--", "falcon"])
        self.assertFalse([part for part in argv if "127.0.0.1" in part], argv)
        self.assertEqual(self.err.getvalue(), "")

    def test_the_ssh_label_is_the_target(self):
        self._runners("falcon os=linux,host=127.0.0.1,port=18787,ssh=alice@falcon.example",
                      "host-b os=windows,host=127.0.0.1,port=18788,ssh=host-b.example,ssh_user=bob")
        self.assertEqual(self._attach("falcon")[-3:-1], ["--", "alice@falcon.example"])
        self.assertEqual(self._attach("host-b")[-3:-1], ["--", "bob@host-b.example"])

    def test_a_loopback_ssh_label_is_refused_out_loud_and_nothing_stands_in(self):
        self._runners("falcon os=linux,host=192.0.2.13,ssh=127.0.0.1")
        cli._FLEET_HOSTS["falcon"] = "alice@falcon.example"      # the fleet's word is not used
        self.assertEqual(cli._host_for("falcon"), "")
        self.assertIsNone(self._attach("falcon"))
        said = self.err.getvalue()
        self.assertIn("node falcon", said)
        self.assertIn("loopback", said)
        self.assertIn("ssh=", said)
        self.assertEqual(said.count("\n"), 1, "said once, not once per ask")

    def test_an_option_shaped_ssh_label_is_refused(self):
        self._runners("falcon os=linux,ssh=-oProxyCommand=x")
        self.assertEqual(cli._host_for("falcon"), "")
        self.assertIsNone(self._attach("falcon"))
        self.assertIn("node falcon", self.err.getvalue())

    def test_an_option_shaped_node_name_is_refused(self):
        self._runners("-oProxyCommand=x os=linux,host=192.0.2.13")
        self.assertEqual(cli._host_for("-oProxyCommand=x"), "")
        self.assertIsNone(self._attach("-oProxyCommand=x"))
        self.assertIn("add ssh=", self.err.getvalue())
        self.assertNotIn("ProxyCommand", self.err.getvalue())

    def test_a_node_the_inventory_does_not_list_has_no_target_and_no_complaint(self):
        self._runners("falcon os=linux")
        self.assertEqual(cli._host_for("nowhere"), "")
        self.assertEqual(self.err.getvalue(), "")


class FleetHostsTest(unittest.TestCase):
    """The fleet host's inventory: its `ssh=` label or the node name, checked the same way."""

    def test_a_refused_line_is_left_out_and_said(self):
        problems = []
        hosts = cli._fleet_hosts("falcon\t127.0.0.1\t\nlaptop\t\talice\nmac\t-oX\t\n"
                                 "localhost\t\t\n", "bob@192.0.2.13", problems)
        self.assertEqual(hosts, {"laptop": "alice@laptop"})
        self.assertEqual(len(problems), 3)
        self.assertIn("node falcon", problems[0])

    def test_the_round_trip_asks_for_the_ssh_label_and_not_the_host_label(self):
        script = cli._fleet_argv("alice@falcon")[-1]
        self.assertIn('.get("ssh")', script)
        self.assertNotIn('"host"', script)

    def test_a_cache_on_disk_is_checked_again_and_an_old_cache_is_not_read(self):
        import json
        tmp = tempfile.mkdtemp(prefix="eye-ssh-cache-")
        self.addCleanup(shutil.rmtree, tmp, True)
        saved = cli._fleet_hosts_path
        cli._fleet_hosts_path = lambda: os.path.join(tmp, cli.FLEET_HOSTS_FILENAME)
        self.addCleanup(setattr, cli, "_fleet_hosts_path", saved)
        with open(cli._fleet_hosts_path(), "w", encoding="utf-8") as f:
            json.dump({"falcon": "alice@127.0.0.1", "laptop": "alice@laptop",
                       "mac": "-oProxyCommand=x", "odd": 7}, f)
        self.assertEqual(cli._load_fleet_hosts(), {"laptop": "alice@laptop"})
        self.assertNotEqual(cli.FLEET_HOSTS_FILENAME, "mindseye-fleet-hosts.json")


class OneRuleTest(unittest.TestCase):
    """`fab` (galaxybrain.labels) and eye (workspace) carry the same rule; held to one table."""

    def test_both_copies_agree(self):
        labels = _gb_labels()
        if labels is None or not hasattr(labels, "ssh_target"):
            self.skipTest("no galaxybrain with ssh_target to compare with")
        for target in GOOD + LOOPBACK + INVALID + NOT_AN_ADDRESS + HEX_LOOPBACK:
            self.assertEqual(labels.ssh_target_problem(target), ws.ssh_target_problem(target),
                             repr(target))
        cases = [("falcon", {}), ("falcon", {"ssh": "127.0.0.1"}), ("-x", {}),
                 ("falcon", {"ssh": "alice@f.example", "host": "127.0.0.1"}),
                 ("falcon", {"ssh_user": "alice"}), ("localhost", {"user": "alice"}),
                 ("falcon", {"ssh": "-oProxyCommand=x"}), ("a b", {"ssh": "ok"})]
        for node, lab in cases:
            self.assertEqual(labels.ssh_target(node, lab), ws.ssh_target(node, lab), (node, lab))
        self.assertEqual(labels.SSH_TARGET_RE.pattern, ws.SSH_TARGET_RE.pattern)
        for host in NOT_AN_ADDRESS + HEX_LOOPBACK + ("7f", "3com", "0x80.0.0.1", "falcon"):
            self.assertEqual(labels.is_loopback_host(host), ws.is_loopback_host(host), host)

    def test_the_remote_name_rule_is_the_same_in_both_packages(self):
        """fab's and eye's allowlists for names that go into a remote command cannot drift."""
        from test_remote_names import DOTTED, HOSTILE, PLAIN
        labels = _gb_labels()
        if labels is None or not hasattr(labels, "remote_name_problem"):
            self.skipTest("no galaxybrain with remote_name_problem to compare with")
        self.assertEqual(labels.REMOTE_SESSION_RE.pattern, ws.REMOTE_SESSION_RE.pattern)
        self.assertEqual(labels.REMOTE_SOCKET_RE.pattern, ws.REMOTE_SOCKET_RE.pattern)
        for name in HOSTILE + DOTTED + PLAIN + (None, 7):
            self.assertEqual(labels.remote_name_problem(name), ws.remote_name_problem(name),
                             repr(name))
            self.assertEqual(labels.remote_name_problem("probe", name),
                             ws.remote_name_problem("probe", name), repr(name))


if __name__ == "__main__":
    unittest.main()
