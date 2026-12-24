"""HOP-REMOTE: every live agent session the fleet runs is in the hop and pick lists, with its host.

The operator, 2026-11-30: "i don't seem to see them in the list of agents running in the terminal hop".
The fleet-worker VMs are no runners, so nothing in the runner inventory gives eye an address for
them, and `_pick_rows` dropped every remote row without one as history. brainstem's
`stem-sessions --json` now carries the sessions stem-sweep's adapters READ on those hosts
(`source: observed`, `harness`). These pin what eye does with them, from fake index records:
listed when live, with the host, marked read-only where eye has no address, and choosing one
says so instead of failing silently. No tmux, no ssh, no network.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_cli import CliTestCase, _quiet  # noqa: E402

from mindseye import cli  # noqa: E402
from mindseye import workspace as ws  # noqa: E402


def _entry(name, runner, live, source, pane="", harness="", project=""):
    return {"id": "%s/%s" % (runner, name), "name": name, "runner": runner, "state": pane or "started",
            "live": live, "ts": 1, "kind": "", "project": project, "source": source,
            "observed": pane if source == "observed" else "", "harness": harness, "pane": pane}


#: What `stem-sessions --json` says on the conductor (names as measured 2026-11-30, classes made
#: up): its own sessions, a laptop one, two VMs' agents and an ended one, a Windows psmux session,
#: and a non-observed row on a retired runner name.
DOC = json.dumps({"schema": "sessions-index/1", "self": "falcon", "snoozed": [], "sessions": [
    _entry("conductor", "falcon", "confirmed", "bus", pane="prompt-idle"),
    _entry("orchard", "laptop", "confirmed", "bus"),
    _entry("w-1", "farm-a", "confirmed", "observed", pane="idle", harness="claude"),
    _entry("job-w1", "farm-c", "confirmed", "observed", pane="working", harness="claude"),
    _entry("brainstem-ci", "farm-b", "confirmed", "observed", pane="unknown",
           harness="claude", project="galaxy-brain"),
    _entry("job-w2", "farm-c", "ended", "observed", pane="gone", harness="claude"),
    _entry("undesk-a", "host-b", "confirmed", "observed", pane="dialog", harness="claude"),
    _entry("old-name", "retired-runner", "confirmed", "bus"),
]})

#: The runner inventory: fabric, the laptop and host-b have addresses; the VMs do not.
HOSTS = {"falcon": "you@10.0.0.1", "laptop": "you@10.0.0.2", "host-b": "you@10.0.0.3"}


class _FleetCase(CliTestCase):
    """The fake fleet above, and an empty state home of its own."""

    def setUp(self):
        super().setUp()
        self._swap(cli, "_capture", lambda argv, timeout: DOC)
        self._swap(cli.shutil, "which",
                   lambda name: "/opt/bin/stem-sessions" if name == "stem-sessions" else None)
        self._swap(cli, "_local_pick_rows", lambda: [
            {"name": "conductor", "node": "falcon", "agent": "claude", "socket": ""}])
        self._swap(cli, "_borrowed_map", lambda layout, session: {})
        self._swap(cli.observe_mod, "local_node_name", lambda: "falcon")
        self._swap(cli, "_host_for", lambda node: HOSTS.get(node, ""))
        # HERMETIC: the relay file is read from the state home, so every test here gets an empty
        # one; a real `mindseye-relays.json` on the test machine must not change a verdict.
        self.home = tempfile.mkdtemp(prefix="eye-relay-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self._swap(cli.skein, "state_home", lambda: self.home)

    def _rows(self, **kw):
        return {(r["node"], r["name"]): r for r in cli._pick_rows(self.layout, **kw)}


class RemoteHostRowsTest(_FleetCase):

    def test_the_index_carries_the_adapters_harness_as_the_agent(self):
        rows = {r["name"]: r for r in cli._indexed_rows("")[0]}
        self.assertEqual(rows["w-1"]["agent"], "claude")
        self.assertEqual(rows["w-1"]["index_source"], "observed")
        self.assertEqual(rows["orchard"]["agent"], "", "no harness: still unknown")

    def test_every_live_vm_and_windows_agent_is_listed_with_its_host(self):
        rows = self._rows()
        self.assertEqual(sorted(rows), sorted([
            ("falcon", "conductor"), ("host-b", "undesk-a"),
            ("farm-a", "w-1"), ("farm-b", "brainstem-ci"),
            ("farm-c", "job-w1"), ("laptop", "orchard")]))
        # an ended VM session is not live; a non-observed row with no address is still history
        self.assertNotIn(("farm-c", "job-w2"), rows)
        self.assertNotIn(("retired-runner", "old-name"), rows)

    def test_a_host_with_no_address_is_read_only_and_one_with_an_address_opens(self):
        rows = self._rows()
        vm = rows[("farm-a", "w-1")]
        self.assertTrue(vm["read_only"])
        line = ws.pick_line(vm)
        self.assertIn("farm-a (read-only)", line)
        self.assertIn("idle", line)
        self.assertIn("claude", line)
        win = rows[("host-b", "undesk-a")]
        self.assertFalse(win.get("read_only"), "host-b has an address: the ssh -t path")
        self.assertIn("host-b (remote)", ws.pick_line(win))
        self.assertIn("dialog", ws.pick_line(win))

    def test_show_all_adds_the_ended_vm_session_but_never_the_addressless_history(self):
        rows = self._rows(show_all=True)
        self.assertIn(("farm-c", "job-w2"), rows)
        self.assertNotIn(("retired-runner", "old-name"), rows)

    def test_the_jump_list_lists_them_too(self):
        rows = self._rows(switch=True)
        self.assertIn(("farm-b", "brainstem-ci"), rows)
        self.assertTrue(rows[("farm-b", "brainstem-ci")]["read_only"])

    def test_list_only_prints_the_vm_rows(self):
        self.assertEqual(cli.cmd_pick(["hop", "--list-only"]), 0)
        out = self.out.getvalue()
        for name in ("w-1", "job-w1", "brainstem-ci", "undesk-a"):
            self.assertIn(name, out)
        self.assertIn("farm-c (read-only)", out)
        self.assertEqual(self.saved, [])

    def test_choosing_a_read_only_row_says_where_and_touches_nothing(self):
        from mindseye import pick as pick_mod
        ran = []
        self._swap(cli, "_run", lambda cmd: ran.append(cmd) or 0)
        self._swap(pick_mod, "choose", lambda rows, fmt, title="", footer="": [
            r for r in rows if r["name"] == "w-1"][0])
        self.assertEqual(cli.cmd_pick(["hop"]), 1)
        self.assertIn("w-1 runs on farm-a", self.err.getvalue())
        self.assertIn("read-only", self.err.getvalue())
        self.assertEqual((self.saved, ran), ([], []), "no layout write, no repoint, no ssh")

    def test_jumping_to_a_read_only_row_says_where_and_runs_nothing(self):
        from mindseye import pick as pick_mod
        ran = []
        self._swap(cli, "_run", lambda cmd: ran.append(cmd) or 0)
        self._swap(pick_mod, "choose", lambda rows, fmt, title="", footer="": [
            r for r in rows if r["name"] == "job-w1"][0])
        self.assertEqual(cli._pick_switch(self.layout, False), 1)
        self.assertIn("job-w1 runs on farm-c", self.err.getvalue())
        self.assertEqual(ran, [])


#: The relay route as the operator writes it: the fleet host's worker wrapper (path made up).
WRAPPER = "/home/you/bin/fleet-worker"


def _relay(node):
    return {"via": "falcon", "command": [WRAPPER, "ssh", node, "-tt"]}


class RelayJumpTest(_FleetCase):
    """FW-RELAY: a fleet-worker row has no address, but the operator can name a READ-ONLY route to
    it through the fleet host (`mindseye-relays.json`). `eye pick --switch` then opens
    `ssh -t <falcon> <wrapper> ssh <node> -tt 'tmux attach -r -t =<name>'` instead of refusing.
    The `-r` is eye's, never the file's: typing into a lane through the relay key is not granted."""

    def _write(self, data):
        with open(os.path.join(self.home, cli.RELAYS_FILENAME), "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def _jump(self, name, shell="posix"):
        from mindseye import pick as pick_mod
        ran = []
        self._swap(cli, "_run", lambda cmd: ran.append(cmd) or 0)
        self._swap(cli, "_session_exists", lambda s: False)
        self._swap(cli, "_shell_kind", lambda: shell)
        self._swap(pick_mod, "choose", lambda rows, fmt, title="", footer="": [
            r for r in rows if r["name"] == name][0])
        return cli._pick_switch(self.layout, False), ran

    def _ssh_of(self, ran):
        """The ssh argv inside the `new-session ... sh -c <script>` the jump ran."""
        new = [c for c in ran if c[:2] == ["tmux", "new-session"]]
        self.assertEqual(len(new), 1, ran)
        return shlex.split(new[0][-1].split(";", 1)[0])

    def test_a_relayed_row_jumps_read_only_through_the_via_host(self):
        self._write({"farm-b": _relay("farm-b")})
        rc, ran = self._jump("brainstem-ci")
        self.assertEqual(rc, 0, self.err.getvalue())
        ssh = self._ssh_of(ran)
        self.assertEqual(ssh[0], "ssh")
        self.assertEqual(ssh[-2], "you@10.0.0.1", "via fabric's own address, from the inventory")
        self.assertIn("-t", ssh)
        # what fabric's shell runs, then what farm-b's shell runs
        on_via = shlex.split(ssh[-1])
        self.assertEqual(on_via[:4], [WRAPPER, "ssh", "farm-b", "-tt"])
        self.assertEqual(len(on_via), 5, "the far command is ONE argument to the relay")
        self.assertEqual(shlex.split(on_via[4]), ["tmux", "attach", "-r", "-t", "=brainstem-ci"])
        self.assertIn(["tmux", "switch-client", "-t", "=brainstem-ci@farm-b"], ran)

    def test_a_name_outside_the_relay_charset_is_refused(self):
        # Bosun B1: on Windows PowerShell 5.1 and ssh.exe's CRT parse the argv before any POSIX
        # shell does, and a `"` in it collapses the quoting. So these never become an argv.
        for name in ["cc W1", 'q"; touch /tmp/p3; "', "x'y", "a;b", "$(id)", "`id`", "a\nb",
                     "a\tb", "", "caf\u00e9", "a&b", "a|b", "a\\b"]:
            self.assertIsNone(ws.relay_attach_argv("you@10.0.0.1", _relay("w"), name), repr(name))
            self.assertIsNone(ws.relay_attach_argv("you@10.0.0.1", _relay("w"), "ok", name or " "),
                              "socket %r" % name)

    def test_no_relay_argv_carries_a_double_quote_or_a_trailing_backslash(self):
        # The wider set the relay once took is refused now: one rule for every remote command.
        for name in ["a=b", "%1", "x.y,z+@-", "-r", "=x", "a/b", "a.b"]:
            self.assertIsNone(ws.relay_attach_argv("you@10.0.0.1", _relay("farm-a"), name), name)
        for name in ["brainstem-ci", "weather-channel", "A_9", "x@y+z-"]:
            for socket in ("", "sk.1"):
                argv = ws.relay_attach_argv("you@10.0.0.1", _relay("farm-a"), name, socket)
                self.assertIsNotNone(argv, name)
                for part in argv:
                    self.assertNotIn('"', part, (name, part))
                    self.assertFalse(part.endswith("\\"), (name, part))
        relay = _relay("w")
        relay["command"] = relay["command"] + ['say "hi"']
        self.assertIsNone(ws.relay_attach_argv("h", relay, "ok"), "an operator part with a quote")

    def test_an_unsafe_name_never_reaches_a_panel(self):
        self._write({"farm-a": _relay("farm-a")})
        ran = self._repoint({"kind": ws.SLOT_SESSION, "target": "cc W1", "node": "farm-a"})
        self.assertEqual(ran, [])
        self.assertIn("not a name eye passes through a relay", self.err.getvalue())

    def test_the_attach_is_always_read_only(self):
        relay = _relay("farm-a")
        relay["command"] = relay["command"] + ["tmux", "attach", "-t", "=other"]
        far = shlex.split(shlex.split(ws.relay_attach_argv("h", relay, "n")[-1])[-1])
        self.assertEqual(far, ["tmux", "attach", "-r", "-t", "=n"])
        sock = shlex.split(shlex.split(ws.relay_attach_argv("h", _relay("w"), "n", "sk")[-1])[-1])
        self.assertEqual(sock, ["tmux", "-L", "sk", "attach", "-r", "-t", "=n"])

    def test_the_powershell_jump_gets_the_same_relay_argv(self):
        self._write({"farm-a": _relay("farm-a")})
        got = []
        self._swap(cli, "_jump_remote_psmux",
                   lambda local, argv, origin, name, node: got.append((local, argv)) or 0)
        rc, ran = self._jump("w-1", shell="powershell")
        self.assertEqual(rc, 0)
        self.assertEqual(got[0][0], "w-1@farm-a")
        self.assertEqual(got[0][1], ws.relay_attach_argv("you@10.0.0.1", _relay("farm-a"),
                                                         "w-1"))

    def test_no_entry_for_the_node_is_the_old_refusal(self):
        self._write({"farm-b": _relay("farm-b")})
        rc, ran = self._jump("job-w1")
        self.assertEqual((rc, ran), (1, []))
        self.assertIn("job-w1 runs on farm-c", self.err.getvalue())

    def test_a_broken_file_or_entry_is_said_and_refused(self):
        cases = [("{not json", "unreadable"),
                 ({"farm-a": {"via": "falcon", "command": "fleet-worker ssh"}}, "command"),
                 ({"farm-a": {"via": "-oProxyCommand=x", "command": ["w"]}}, "via"),
                 ({"farm-a": {"via": "nowhere", "command": ["w"]}}, "no address"),
                 ({"farm-a": {"via": "falcon", "command": ["w", ""]}}, "command")]
        for data, word in cases:
            self.err.seek(0)
            self.err.truncate()
            self._write(data)
            rc, ran = self._jump("w-1")
            self.assertEqual((rc, ran), (1, []), data)
            self.assertIn(word, self.err.getvalue(), data)
            self.assertIn("w-1 runs on farm-a", self.err.getvalue())

    def _panel_pick(self, name):
        from mindseye import pick as pick_mod
        ran = []
        self._swap(cli, "_run", lambda cmd: ran.append(cmd) or 0)
        self._swap(pick_mod, "choose", lambda rows, fmt, title="", footer="": [
            r for r in rows if r["name"] == name][0])
        return cli.cmd_pick(["hop"]), ran

    def test_the_panel_picker_points_a_slot_at_a_relayed_row(self):
        self._write({"farm-a": _relay("farm-a")})
        rc, ran = self._panel_pick("w-1")
        self.assertEqual(rc, 0, self.err.getvalue())
        hop = ws.slot_by_id(self.saved[-1], "hop")
        self.assertEqual((hop["target"], hop["node"]), ("w-1", "farm-a"))
        self.assertEqual(len(ran), 1, "one run-shell -b repoint")
        self.assertIn("repoint", ran[0][-1])

    def test_the_panel_picker_without_a_relay_still_refuses(self):
        rc, ran = self._panel_pick("w-1")
        self.assertEqual((rc, self.saved, ran), (1, [], []))
        self.assertIn("mindseye-relays.json", self.err.getvalue())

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
        cli._repoint(self.layout, "hop")
        return ran

    def test_a_relayed_panel_runs_the_read_only_attach(self):
        self._write({"farm-a": _relay("farm-a")})
        ran = self._repoint({"kind": ws.SLOT_SESSION, "target": "w-1", "node": "farm-a"})
        flat = " ".join(" ".join(c) for c in ran)
        self.assertIn("respawn-pane", flat)
        self.assertIn(WRAPPER, flat)
        argv = ws.relay_attach_argv("you@10.0.0.1", _relay("farm-a"), "w-1")
        self.assertIn("%s %s" % (ws._q(argv[-2]), ws._q(argv[-1])), flat,
                      "the very relay argv, read-only attach and all")
        self.assertNotIn("no address", self.err.getvalue())

    def test_a_command_slot_on_a_relayed_node_is_never_relayed(self):
        self._write({"farm-a": _relay("farm-a")})
        ran = self._repoint({"kind": ws.SLOT_COMMAND, "command": ["sh"], "node": "farm-a"})
        self.assertEqual(ran, [])
        self.assertIn("no address for node 'farm-a'", self.err.getvalue())

    # ---- typing through the relay (the operator's card effcf5): opt-in per entry, jump only ----

    def _typing_relay(self, node):
        return dict(_relay(node), typing=True)

    def test_a_typing_entry_jumps_without_r_in_its_own_session(self):
        self._write({"farm-b": self._typing_relay("farm-b")})
        rc, ran = self._jump("brainstem-ci")
        self.assertEqual(rc, 0, self.err.getvalue())
        on_via = shlex.split(self._ssh_of(ran)[-1])
        self.assertEqual(on_via[:4], [WRAPPER, "ssh", "farm-b", "-tt"])
        self.assertEqual(shlex.split(on_via[4]), ["tmux", "attach", "-t", "=brainstem-ci"])
        self.assertIn(["tmux", "new-session", "-d", "-s", "brainstem-ci@farm-b-rw"],
                      [c[:5] for c in ran])
        self.assertIn(["tmux", "switch-client", "-t", "=brainstem-ci@farm-b-rw"], ran)

    def test_a_typing_jump_never_reuses_a_read_only_jump_session(self):
        self._write({"farm-b": self._typing_relay("farm-b")})
        from mindseye import pick as pick_mod
        ran = []
        self._swap(cli, "_run", lambda cmd: ran.append(cmd) or 0)
        # the read-only session from before is open; the typing one is not
        self._swap(cli, "_session_exists", lambda s: s == "brainstem-ci@farm-b")
        self._swap(cli, "_shell_kind", lambda: "posix")
        self._swap(pick_mod, "choose", lambda rows, fmt, title="", footer="": [
            r for r in rows if r["name"] == "brainstem-ci"][0])
        self.assertEqual(cli._pick_switch(self.layout, False), 0)
        self.assertEqual(len([c for c in ran if c[:2] == ["tmux", "new-session"]]), 1, ran)
        self.assertNotIn(["tmux", "switch-client", "-t", "=brainstem-ci@farm-b"], ran)

    def test_typing_drops_r_only_when_the_caller_and_the_entry_both_say_so(self):
        def far(relay, typing):
            return shlex.split(shlex.split(
                ws.relay_attach_argv("h", relay, "n", typing=typing)[-1])[-1])
        self.assertEqual(far(self._typing_relay("w"), True), ["tmux", "attach", "-t", "=n"])
        self.assertEqual(far(self._typing_relay("w"), False), ["tmux", "attach", "-r", "-t", "=n"])
        self.assertEqual(far(_relay("w"), True), ["tmux", "attach", "-r", "-t", "=n"])
        for truthy in ("true", 1, "yes", [True]):
            relay = dict(_relay("w"), typing=truthy)
            self.assertEqual(far(relay, True), ["tmux", "attach", "-r", "-t", "=n"], truthy)

    def test_typing_must_be_a_json_boolean_or_the_entry_is_refused(self):
        for bad in ("true", 1, None, {"x": 1}):
            self.err.seek(0)
            self.err.truncate()
            self._write({"farm-a": dict(_relay("farm-a"), typing=bad)})
            rc, ran = self._jump("w-1")
            self.assertEqual((rc, ran), (1, []), bad)
            self.assertIn("typing is not true or false", self.err.getvalue(), bad)
        self.assertEqual(ws.relay_problem(dict(_relay("w"), typing=False)), "")

    def test_a_typing_entry_still_gives_a_panel_the_read_only_attach(self):
        self._write({"farm-a": self._typing_relay("farm-a")})
        ran = self._repoint({"kind": ws.SLOT_SESSION, "target": "w-1", "node": "farm-a"})
        flat = " ".join(" ".join(c) for c in ran)
        argv = ws.relay_attach_argv("you@10.0.0.1", self._typing_relay("farm-a"), "w-1")
        self.assertIn("%s %s" % (ws._q(argv[-2]), ws._q(argv[-1])), flat)
        self.assertIn("'-r'", argv[-1], "a panel never types, whatever the entry says")

    def test_the_powershell_typing_jump_gets_the_rw_session_and_no_r(self):
        self._write({"farm-a": self._typing_relay("farm-a")})
        got = []
        self._swap(cli, "_jump_remote_psmux",
                   lambda local, argv, origin, name, node: got.append((local, argv)) or 0)
        rc, ran = self._jump("w-1", shell="powershell")
        self.assertEqual(rc, 0)
        self.assertEqual(got[0][0], "w-1@farm-a-rw")
        self.assertEqual(got[0][1], ws.relay_attach_argv(
            "you@10.0.0.1", self._typing_relay("farm-a"), "w-1", typing=True))
        self.assertNotIn("'-r'", got[0][1][-1])


@unittest.skipIf(os.name == "nt" or not shutil.which("sh"), "POSIX shells only")
class RelayThroughRealShellsTest(unittest.TestCase):
    """The relay argv run for real through TWO shells, with no network and no tmux server: a fake
    `ssh` hands its remote string to `sh -c` (as sshd hands it to the login shell), the fake
    wrapper does the same for its far hop, and a fake `tmux` records the argv it was given. So the
    quoting is proved by shells, not by shlex, and nothing can attach to a live pane."""

    def setUp(self):
        _quiet(self)
        self.dir = tempfile.mkdtemp(prefix="eye-relay-sh-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.log = os.path.join(self.dir, "tmux.argv")
        self.canary = os.path.join(self.dir, "pwned")
        bin_ = os.path.join(self.dir, "bin")
        os.mkdir(bin_)
        scripts = {
            # ssh [opts] host remote-command: run the last argument in a shell, like sshd does
            "ssh": '#!/bin/sh\nfor a; do last=$a; done\nexec sh -c "$last"\n',
            # fleet-worker ssh <node> -tt <far...>: ssh joins the rest, the far shell parses it
            "fleet-worker": '#!/bin/sh\nshift 3\nexec sh -c "$*"\n',
            "tmux": '#!/bin/sh\nfor a; do printf "%s\\n" "$a"; done > "$TMUX_LOG"\n',
        }
        for name, body in scripts.items():
            path = os.path.join(bin_, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
            os.chmod(path, 0o700)
        self.env = dict(os.environ, PATH=bin_ + os.pathsep + os.environ.get("PATH", ""),
                        TMUX_LOG=self.log)
        self.relay = {"via": "falcon",
                      "command": [os.path.join(bin_, "fleet-worker"), "ssh", "farm-a",
                                  "-tt"]}

    def _run(self, name, socket="", typing=False):
        import subprocess
        relay = dict(self.relay, typing=True) if typing else self.relay
        argv = ws.relay_attach_argv("you@10.0.0.1", relay, name, socket, typing=typing)
        subprocess.run(argv, env=self.env, check=True, timeout=20)
        with open(self.log, encoding="utf-8") as f:
            return f.read().split("\n")[:-1]

    def test_tmux_gets_a_read_only_attach_to_exactly_the_name(self):
        self.assertEqual(self._run("weather-channel"),
                         ["attach", "-r", "-t", "=weather-channel"])

    def test_every_allowed_character_reaches_tmux_whole(self):
        for name in ["weather-channel", "A_9", "x@y+z-", "w-1"]:
            self.assertEqual(self._run(name), ["attach", "-r", "-t", "=" + name], name)

    def test_a_socket_is_passed_whole(self):
        self.assertEqual(self._run("w", socket="sk.1"), ["-L", "sk.1", "attach", "-r", "-t", "=w"])

    def test_a_typing_jump_reaches_tmux_as_a_plain_attach_to_exactly_the_name(self):
        for name in ["weather-channel", "A_9", "x@y+z-"]:
            self.assertEqual(self._run(name, typing=True), ["attach", "-t", "=" + name], name)
        self.assertEqual(self._run("w", socket="sk.1", typing=True), ["-L", "sk.1", "attach", "-t", "=w"])


class MarkReadOnlyTest(unittest.TestCase):

    def setUp(self):
        _quiet(self)

    def test_only_remote_observed_rows_without_an_address(self):
        rows = [{"name": "a", "node": "vm", "remote": True, "index_source": "observed"},
                {"name": "b", "node": "laptop", "remote": True, "index_source": "observed"},
                {"name": "c", "node": "gone", "remote": True, "index_source": "bus"},
                {"name": "d", "node": "here", "remote": False, "index_source": "observed"}]
        got = ws.mark_read_only(rows, lambda node: "x@y" if node == "laptop" else "")
        self.assertEqual([r.get("read_only", False) for r in got], [True, False, False, False])
        self.assertNotIn("read_only", rows[0], "the input rows are not changed")

    def test_a_long_host_name_is_shown_whole_before_the_mark(self):
        line = ws.pick_line({"name": "x", "node": "farm-worker-12", "remote": True,
                             "read_only": True})
        self.assertTrue(line.endswith("farm-worker-12 (read-only)"), line)


if __name__ == "__main__":
    unittest.main()
