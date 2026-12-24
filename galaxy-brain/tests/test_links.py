"""`gb link` declarations, keys and the tunnel process. No ssh, ssh-keygen or socket is used."""
from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import galaxybrain  # noqa: E402
from galaxybrain import linkcli, links, proc, transport  # noqa: E402


def _blob(kind):
    name = kind.encode("ascii")
    return base64.b64encode(len(name).to_bytes(4, "big") + name + b"\0\0\0\x20" + b"k" * 32).decode()


PUB = "ssh-ed25519 %s gb-link-p" % _blob("ssh-ed25519")
HOST_LINE = "far.example ssh-ed25519 %s" % _blob("ssh-ed25519")


def tunnel(**over):
    decl = {"peer": "p", "mode": "ssh-tunnel",
            "ssh": {"host": "far.example", "user": "gb", "port": 2222},
            "forwards": [
                {"dir": "L", "listen_port": 18787, "target_host": "127.0.0.1", "target_port": 8787},
                {"dir": "R", "listen_port": 28787, "target_host": "localhost", "target_port": 8788}]}
    decl.update(over)
    return decl


def fake_keygen(calls):
    def run(argv):
        calls.append(argv)
        key = argv[argv.index("-f") + 1]
        for path, text in ((key, "private\n"), (key + ".pub", PUB + "\n")):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        saved = galaxybrain.redirect_state(self.tmp, os.path.join(self.tmp, "bus.jsonl"))
        self.addCleanup(galaxybrain.restore_env, saved)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = linkcli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def files(self):
        return sorted(os.path.relpath(os.path.join(root, name), self.tmp)
                      for root, _, names in os.walk(self.tmp) for name in names)

    def declare(self, key=True):
        links.save(tunnel())
        if key:
            links.keygen("p", run=fake_keygen([]))


class Declarations(Base):
    def test_valid_shapes(self):
        for decl in (tunnel(), {"peer": "p", "mode": "direct"}, {"peer": "p", "mode": "tls"},
                     {"peer": "p", "mode": "remote-tunnel", "probe_port": 28787}):
            self.assertEqual(links.problems(decl), [], decl)

    def test_refused_shapes(self):
        fwd = tunnel()["forwards"][0]
        ssh = tunnel()["ssh"]
        bad = [
            tunnel(mode="vpn"), tunnel(peer="../x"), tunnel(peer="watch"), tunnel(peer="-x"),
            tunnel(forwards=[]), tunnel(forwards=[fwd, fwd]), tunnel(probe_port=2000),
            {"peer": "p", "mode": "ssh-tunnel"},
            {"peer": "p", "mode": "direct", "ssh": ssh},
            {"peer": "p", "mode": "tls", "forwards": [fwd]},
            {"peer": "p", "mode": "remote-tunnel"},
            {"peer": "p", "mode": "remote-tunnel", "probe_port": 80},
            {"peer": "p", "mode": "remote-tunnel", "probe_port": 2000, "ssh": ssh},
            {"peer": "p", "mode": "remote-tunnel", "probe_port": 2000, "forwards": [fwd]},
        ]
        for key, value in (("listen_port", 1023), ("listen_port", 65536), ("target_port", 80),
                           ("listen_port", True), ("listen_port", "2000"), ("dir", "D"),
                           ("target_host", 'h",command="sh'), ("target_host", "a:b"),
                           ("listen_host", "0.0.0.0")):
            bad.append(tunnel(forwards=[dict(fwd, **{key: value})]))
        for key, value in (("host", "-oProxyCommand=x"), ("user", "a b"), ("port", 0),
                           ("host", "h\n")):
            bad.append(tunnel(ssh=dict(ssh, **{key: value})))
        for decl in bad:
            self.assertTrue(links.problems(decl), decl)
            with self.assertRaises(links.LinkError):
                links.save(decl)
        self.assertEqual(self.files(), [])

    def test_port_bounds_are_inclusive(self):
        fwd = dict(tunnel()["forwards"][0], listen_port=1024, target_port=65535)
        self.assertEqual(links.problems(tunnel(forwards=[fwd])), [])

    def test_save_load_list(self):
        links.save(tunnel())
        self.assertEqual(links.load("p"), tunnel())
        self.assertEqual(links.list_all(), [tunnel()])
        self.assertIsNone(links.load("other"))
        if os.name != "nt":
            self.assertEqual(os.stat(links.decl_path("p")).st_mode & 0o777, 0o600)

    def test_a_hand_edited_file_is_not_trusted(self):
        links.save(tunnel())
        with open(links.decl_path("p"), "w", encoding="utf-8") as f:
            json.dump(tunnel(peer="q"), f)
        with self.assertRaises(links.LinkError):
            links.load("p")
        self.assertEqual(links.list_all(), [])

    def test_cli_add(self):
        code, _, err = self.cli("add", "p", "--mode", "ssh-tunnel", "--ssh", "gb@far.example:2222",
                                "--forward", "L:18787:127.0.0.1:8787",
                                "--forward", "R:28787:localhost:8788")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(links.load("p"), tunnel())
        self.assertEqual(self.cli("add", "p", "--mode", "direct")[0], 2)
        self.assertEqual(self.cli("add", "c", "--mode", "remote-tunnel", "--probe-port", "2000")[0], 0)
        self.assertEqual(self.cli("add", "d", "--mode", "direct", "--ssh", "a@b")[0], 2)
        self.assertEqual(self.cli("add", "e", "--mode", "ssh-tunnel")[0], 2)
        self.assertEqual(links.names(), ["c", "p"])
        self.assertEqual(json.loads(self.cli("list", "--json")[1])[1], tunnel())


class Lines(Base):
    def test_authorized_keys_line(self):
        self.assertEqual(
            links.authorized_keys_line(tunnel(), PUB),
            'restrict,port-forwarding,permitopen="127.0.0.1:8787",permitlisten="127.0.0.1:28787",'
            'command="/bin/false" ' + PUB)

    def test_authorized_keys_line_l_only_denies_listeners(self):
        decl = tunnel(forwards=[tunnel()["forwards"][0]])
        self.assertEqual(
            links.authorized_keys_line(decl, PUB),
            'restrict,port-forwarding,permitopen="127.0.0.1:8787",permitlisten="127.0.0.1:1",'
            'command="/bin/false" ' + PUB)

    def test_authorized_keys_line_r_only_denies_local_forwards(self):
        decl = tunnel(forwards=[tunnel()["forwards"][1]])
        self.assertEqual(
            links.authorized_keys_line(decl, PUB),
            'restrict,port-forwarding,permitopen="127.0.0.1:1",permitlisten="127.0.0.1:28787",'
            'command="/bin/false" ' + PUB)

    def test_every_line_restricts_both_directions(self):
        l_fwd, r_fwd = tunnel()["forwards"]
        for forwards in ([l_fwd], [r_fwd], [l_fwd, r_fwd], [l_fwd, l_fwd], [r_fwd, r_fwd]):
            line = links.authorized_keys_line(tunnel(forwards=forwards), PUB)
            self.assertIn('permitopen="', line, forwards)
            self.assertIn('permitlisten="', line, forwards)

    def expected(self, key, known):
        return ["ssh", "-F", "/dev/null", "-N", "-T", "-i", key,
                "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + known,
                "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15",
                "-o", "ServerAliveCountMax=3", "-o", "ConnectTimeout=10", "-p", "2222",
                "-L", "127.0.0.1:18787:127.0.0.1:8787", "-R", "127.0.0.1:28787:localhost:8788",
                "gb@far.example"]

    def test_tunnel_argv(self):
        d = os.path.join(self.tmp, "links")
        self.assertEqual(links.tunnel_argv(tunnel()),
                         self.expected(os.path.join(d, "p.key"), os.path.join(d, "known_hosts")))

    def test_tunnel_argv_windows_key_path(self):
        key = "D:\\gb\\links\\p.key"
        known = "D:\\gb\\links\\known_hosts"
        with mock.patch.object(links, "key_path", lambda peer: key), \
                mock.patch.object(links, "known_hosts_path", lambda: known):
            argv = links.tunnel_argv(tunnel())
        self.assertEqual(argv, self.expected(key, known))
        self.assertIn(" -i %s -o " % key, subprocess.list2cmdline(argv))

    def test_known_hosts_with_a_space_is_quoted(self):
        with mock.patch.object(links, "known_hosts_path", lambda: "/a b/known_hosts"):
            self.assertIn('UserKnownHostsFile="/a b/known_hosts"', links.tunnel_argv(tunnel()))


class Keys(Base):
    def test_keygen_is_idempotent(self):
        links.save(tunnel())
        calls = []
        first = links.keygen("p", run=fake_keygen(calls))
        self.assertEqual(links.keygen("p", run=fake_keygen(calls)), first)
        self.assertEqual(calls, [["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "gb-link-p",
                                  "-f", links.key_path("p")]])
        self.assertEqual(first["pub"], PUB)
        self.assertTrue(first["fingerprint"].startswith("SHA256:"))
        code, out, _ = self.cli("keygen", "p")
        self.assertEqual(code, 0)
        self.assertIn(links.authorized_keys_line(tunnel(), PUB) + "\n", out)
        self.assertTrue(out.endswith(links.FAR_SIDE_WARNING + "\n"))
        self.assertIn("AllowStreamLocalForwarding no", out)

    def test_trust_host(self):
        self.declare(key=False)
        self.assertEqual(self.cli("trust-host", "p", "--line", HOST_LINE + "\n")[0], 0)
        self.assertEqual(self.cli("trust-host", "p", "--line", HOST_LINE)[0], 0)
        with open(links.known_hosts_path(), encoding="utf-8") as f:
            self.assertEqual(f.read(), HOST_LINE + "\n")

    def test_trust_host_refuses(self):
        self.declare(key=False)
        key = _blob("ssh-ed25519")
        for line in (HOST_LINE + "\n" + HOST_LINE, HOST_LINE + " " + HOST_LINE,
                     HOST_LINE + "\r" + HOST_LINE, "@cert-authority " + HOST_LINE,
                     "* ssh-ed25519 " + key, "h ssh-rsa " + key, "h ssh-ed25519 !!!!", ""):
            self.assertEqual(self.cli("trust-host", "p", "--line", line)[0], 2, repr(line))
        self.assertFalse(os.path.exists(links.known_hosts_path()))


class Process(Base):
    def setUp(self):
        super().setUp()
        self.spawned = []

    def spawn(self, argv, log):
        self.spawned.append((argv, log))
        return 4242, "100"

    @staticmethod
    def alive(pid):
        return proc.PID_ALIVE, "100"

    @staticmethod
    def gone(pid):
        return proc.PID_GONE, ""

    def test_up_writes_the_pidfile_and_refuses_a_second_start(self):
        self.declare()
        self.assertEqual(links.up("p", spawn=self.spawn, state_reader=self.alive), 4242)
        self.assertEqual(self.spawned, [(links.tunnel_argv(tunnel()), links.log_path("p"))])
        self.assertEqual(links.read_pid("p"), (4242, "100"))
        with self.assertRaisesRegex(links.LinkError, "already up"):
            links.up("p", spawn=self.spawn, state_reader=self.alive)
        self.assertEqual(len(self.spawned), 1)
        links.up("p", spawn=self.spawn, state_reader=self.gone)      # a dead pid is no obstacle
        self.assertEqual(len(self.spawned), 2)

    def test_up_needs_a_key(self):
        self.declare(key=False)
        with self.assertRaisesRegex(links.LinkError, "no key"):
            links.up("p", spawn=self.spawn)
        self.assertEqual(self.spawned, [])

    def test_backoff_refuses_up(self):
        self.declare()
        links.write_backoff("p")
        since = os.path.getmtime(links.backoff_path("p"))
        with self.assertRaisesRegex(links.LinkError, "backoff"):
            links.up("p", spawn=self.spawn, now=since + 899)
        self.assertEqual(self.spawned, [])
        links.up("p", spawn=self.spawn, now=since + 901)
        self.assertEqual(len(self.spawned), 1)

    def test_down_signals_only_the_recorded_process(self):
        self.declare()
        killed = []
        kill = lambda pid, sig: killed.append((pid, sig))  # noqa: E731
        links.up("p", spawn=self.spawn)
        with self.assertRaisesRegex(links.LinkError, "cannot tell"):
            links.down("p", state_reader=lambda pid: (proc.PID_UNKNOWN, ""), kill=kill)
        self.assertFalse(links.down("p", state_reader=lambda pid: (proc.PID_ALIVE, "999"), kill=kill))
        self.assertEqual(killed, [])
        links.up("p", spawn=self.spawn, state_reader=self.gone)
        self.assertTrue(links.down("p", state_reader=self.alive, kill=kill))
        self.assertEqual(killed, [(4242, signal.SIGTERM)])
        self.assertIsNone(links.read_pid("p"))

    def test_rm_refuses_while_up(self):
        self.declare()
        links.up("p", spawn=self.spawn)
        with self.assertRaisesRegex(links.LinkError, "is up"):
            links.remove("p", state_reader=self.alive)
        self.assertEqual(links.load("p"), tunnel())
        links.remove("p", state_reader=self.gone)
        self.assertEqual([f for f in self.files() if f.startswith("links")], [])


class LoopbackTrust(Base):
    def opt_in(self, mode=0o600):
        path = transport.loopback_trust_path()
        with open(path, "w", encoding="utf-8") as f:
            f.write("")
        os.chmod(path, mode)
        return path

    def test_link_refused_when_loopback_trusted_is_present(self):
        links.save(tunnel())
        spawned, generated = [], []
        self.opt_in()
        self.assertTrue(transport.loopback_trusted())
        before = self.files()
        with mock.patch.object(links, "_spawn", lambda *a: spawned.append(a) or (1, "1")), \
                mock.patch.object(links, "_run_keygen", fake_keygen(generated)):
            for verb in ("keygen", "up"):
                code, out, err = self.cli(verb, "p")
                self.assertEqual((code, out), (2, ""), verb)
                self.assertIn("loopback-trusted", err)
                self.assertIn("far end", err)
        with self.assertRaisesRegex(links.LinkError, "loopback-trusted"):
            links.keygen("p", run=fake_keygen(generated))
        with self.assertRaisesRegex(links.LinkError, "loopback-trusted"):
            links.up("p", spawn=lambda *a: spawned.append(a) or (1, "1"))
        self.assertEqual((spawned, generated, self.files()), ([], [], before))

    @unittest.skipIf(os.name == "nt", "POSIX modes and symlinks")
    def test_a_refused_loopback_trusted_file_does_not_block(self):
        # Not honoured means loopback confers nothing, so there is no trust for a tunnel to pass on.
        self.declare()
        for make in (lambda: self.opt_in(0o620),
                     lambda: os.symlink(os.path.join(self.tmp, "bus.jsonl"),
                                        transport.loopback_trust_path())):
            make()
            self.assertFalse(transport.loopback_trusted())
            self.assertNotEqual(transport.loopback_trust_status()[1], "absent")
            links.keygen("p", run=fake_keygen([]))
            links.up("p", spawn=lambda *a: (4242, "100"),
                     state_reader=lambda pid: (proc.PID_GONE, ""))
            os.unlink(transport.loopback_trust_path())


class Refusals(Base):
    def test_nothing_to_start_on_this_side(self):
        links.save({"peer": "r", "mode": "remote-tunnel", "probe_port": 28787})
        links.save({"peer": "d", "mode": "direct"})
        links.save({"peer": "t", "mode": "tls"})
        before = self.files()
        for peer in ("r", "d", "t"):
            for verb in ("up", "down", "keygen"):
                code, _, err = self.cli(verb, peer)
                self.assertEqual(code, 2, (verb, peer))
                self.assertIn("nothing to start on this side", err)
        self.assertEqual(self.files(), before)

    def test_tls_verbs_exit_2_and_write_nothing(self):
        for argv in (["tls-init"], ["pin", "p", "h", "8789", "0" * 64], ["unpin", "p"]):
            code, out, err = self.cli(*argv)
            self.assertEqual((code, out), (2, ""), argv)
            self.assertEqual(err, "gb link %s: pinned TLS is designed and not built in this version\n"
                             % argv[0])
        self.assertEqual(self.files(), [])

    def test_bad_usage_returns_2(self):
        for argv in ([], ["nope"], ["up"], ["show", "../x"], ["rm", "absent"]):
            self.assertEqual(self.cli(*argv)[0], 2, argv)
        self.assertEqual(self.files(), [])


if __name__ == "__main__":
    unittest.main()
