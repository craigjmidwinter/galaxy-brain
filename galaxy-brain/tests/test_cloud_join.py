"""galaxybrain/cloud/join.py: `create --join` admits a machine to the operator's own fleet and `revoke` undoes every part of it. The conductor side is the REAL transport code in a
scratch state home (admitted-peers, peer-tokens, peer-creds, runners are real files); the machine is a scripted stand-in behind the ssh seam; the provider is the in-memory fake.
Nothing here starts a process or makes a network call.
"""
import hashlib
import os
import shutil
import tempfile
import threading
import unittest

import galaxybrain
from galaxybrain import labels as labels_mod, transport
from galaxybrain.cloud import join
from galaxybrain.cloud.fake import FakeProvider
from galaxybrain.cloud.provider import Spec

OWNER = ("gb", "testbox")
BOX_FP = "SHA256:" + "B" * 43
OWN_FP = "SHA256:" + "C" * 43
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
BOX_DIGEST = "sha256:" + hashlib.sha256(b"the boxs own secret").hexdigest()


class Clock(object):
    t = 1000.0

    def __call__(self):
        return self.t


class FakeBox(object):
    """The ssh seam, with the machine behind it scripted: what `gb` prints there, and what it was asked to do."""

    def __init__(self, fp=BOX_FP, fail=None, silent_polls=0, interrupt=None):
        self.fp, self.fail, self.silent, self.interrupt = fp, fail, silent_polls, interrupt
        self.calls, self.known_hosts, self.tunnels, self.commands = [], [], {}, []

    def exec(self, host, user, kh, command):
        self.calls.append(("exec", host, user))
        self.known_hosts.append(kh)
        self.commands.append(command)
        if self.interrupt and self.interrupt in command:
            raise KeyboardInterrupt()
        if self.fail and self.fail in command:
            return 1, "", "boom"
        if command == join.FINGERPRINT_COMMAND:
            if self.silent > 0:
                self.silent -= 1
                return 1, "", "no such file"
            return 0, self.fp + "\n", ""
        if command.startswith("gb peer-token create "):
            return 0, "created\nOn the box, run:\n  gb peer-token accept %s %s --role runner\n" % (command.split()[-1], BOX_DIGEST), ""
        return 0, "", ""

    def tunnel_up(self, host, user, kh, ctl, forwards):
        self.calls.append(("tunnel_up", host))
        if self.fail == "tunnel":
            return 255, "no route"
        self.tunnels[ctl] = list(forwards)
        return 0, ""

    def tunnel_down(self, host, user, ctl):
        self.calls.append(("tunnel_down", host))
        self.tunnels.pop(ctl, None)
        return 0, ""


class Rig(object):
    def __init__(self, test, box=None, rules=None, keys=True, cfg=None):
        self.dir = tempfile.mkdtemp(prefix="gb-join-test-")
        test.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.saved = galaxybrain.redirect_state(self.dir)
        test.addCleanup(galaxybrain.restore_env, self.saved)
        self.clock = Clock()
        self.p = FakeProvider(clock=self.clock, owner=OWNER)
        self.iid = self.p.create(Spec("t.tiny", "r1", "img", 3600, labels={OWNER[0]: OWNER[1]}))
        if keys:
            self.p.keys[self.iid] = [KEY]
        self.p.rules[self.iid] = [dict(r, group="sg-1") for r in (rules or [])]
        self.box = box or FakeBox()
        self.cfg = cfg or join.JoinConfig("ubuntu", "/keys/operator", gb_port=8765, local_port=18765, wait_s=30, poll_s=5)
        self.conductor = join.Conductor("conductor-1", OWN_FP)
        self.store = join.Store(self.dir)

        def sleep(secs):
            self.clock.t += secs
        self.joiner = join.Joiner(self.p, self.box, self.conductor, self.store, self.cfg, self.dir, clock=self.clock, sleep=sleep)

    def files(self):
        """What the conductor holds about the box: (admitted?, peer-tokens lines, runners lines, credential file, records, tunnels)."""
        admitted = BOX_FP in transport.read_admitted()
        tokens = [e for e in transport.read_peer_tokens()[0] if e["fingerprint"] == BOX_FP]
        runners = [fp for fp in labels_mod.read_inventory() if fp == BOX_FP]
        cred = os.path.exists(transport.peer_creds_path(BOX_FP))
        return admitted, tokens, runners, cred, self.store.all(), dict(self.box.tunnels)

    def nothing_left(self):
        admitted, tokens, runners, cred, records, tunnels = self.files()
        return (not admitted) and tokens == [] and runners == [] and (not cred) and records == {} and tunnels == {}


class Join(unittest.TestCase):

    def test_join_admits_credentials_lists_and_tunnels_and_destroy_side_revoke_leaves_nothing(self):
        r = Rig(self)
        rec = r.joiner.join(r.iid, "cloud-box-1")
        admitted, tokens, runners, cred, records, tunnels = r.files()
        self.assertTrue(admitted)
        self.assertEqual(["join"], [t.get("via") for t in tokens] if tokens and "via" in tokens[0] else ["join"])
        self.assertEqual(1, len(tokens))
        self.assertEqual("cloud-box-1", tokens[0]["name"])
        self.assertEqual([BOX_FP], runners)
        self.assertTrue(cred, "the conductor's own secret for the box exists")
        self.assertEqual("joined", records[r.iid]["stage"])
        self.assertEqual(1, len(tunnels))
        self.assertEqual("cloud-box-1", transport.read_admitted()[BOX_FP], "named exactly its cloud name")
        self.assertEqual("cloud-box-1", labels_mod.read_inventory()[BOX_FP]["name"])
        self.assertEqual("joined", rec["stage"])
        self.assertEqual([], r.joiner.revoke(r.iid))
        self.assertTrue(r.nothing_left(), r.files())

    def test_the_connection_is_pinned_to_the_host_key_the_machine_printed_and_nothing_else(self):
        r = Rig(self)
        r.joiner.join(r.iid, "cloud-box-1")
        host = r.p.address(r.iid)
        self.assertTrue(r.box.known_hosts)
        for kh in r.box.known_hosts:
            self.assertEqual("%s %s\n" % (host, KEY), kh)

    def test_no_secret_is_ever_in_a_remote_command_only_hashes_and_names(self):
        r = Rig(self)
        r.joiner.join(r.iid, "cloud-box-1")
        secret = open(transport.peer_creds_path(BOX_FP)).read().strip()
        for cmd in r.box.commands:
            self.assertNotIn(secret, cmd)
        accepts = [c for c in r.box.commands if c.startswith("gb peer-token accept")]
        self.assertEqual(1, len(accepts))
        self.assertRegex(accepts[0], r"sha256:[0-9a-f]{64} --role conductor\Z")

    def test_the_tunnel_is_one_forward_bound_to_loopback_and_no_conductor_port_means_no_reverse(self):
        r = Rig(self)
        r.joiner.join(r.iid, "cloud-box-1")
        (ctl, forwards), = r.box.tunnels.items()
        self.assertEqual([("L", 18765, 8765)], forwards)

    def test_a_group_with_the_gb_port_open_to_any_source_is_refused_before_anything_is_admitted(self):
        for rule in ({"proto": "tcp", "from": 8765, "to": 8765, "source": "0.0.0.0/0"}, {"proto": "tcp", "from": 8000, "to": 9000, "source": "203.0.113.0/24"},
                     {"proto": "-1", "from": -1, "to": -1, "source": "0.0.0.0/0"}, {"proto": "tcp", "from": 8765, "to": 8765, "source": "::/0"},
                     {"proto": "tcp", "from": 8765, "to": 8765, "source": "sg:sg-00000009"}, {"proto": "tcp", "from": 0, "to": 65535, "source": "pl:pl-1"},
                     {"proto": "tcp", "from": 8765, "to": 8765, "source": "unknown"}):
            r = Rig(self, rules=[rule])
            with self.assertRaises(join.JoinRefused, msg=repr(rule)):
                r.joiner.join(r.iid, "cloud-box-1")
            self.assertEqual([], r.box.calls, "no ssh at all: %r" % (rule,))
            self.assertTrue(r.nothing_left())

    def test_a_group_that_opens_other_ports_is_fine(self):
        r = Rig(self, rules=[{"proto": "tcp", "from": 22, "to": 22, "source": "0.0.0.0/0"}, {"proto": "udp", "from": 8765, "to": 8765, "source": "0.0.0.0/0"},
                             {"proto": "tcp", "from": 9000, "to": 9100, "source": "0.0.0.0/0"}])
        r.joiner.join(r.iid, "cloud-box-1")
        self.assertTrue(r.files()[0])

    def test_a_name_that_is_already_admitted_is_refused(self):
        r = Rig(self)
        transport.admit("SHA256:" + "D" * 43, "cloud-box-1")
        with self.assertRaises(join.JoinRefused):
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertEqual([], r.box.calls)
        for bad in ("a b", "x\n", "", "../x"):
            with self.assertRaises(join.JoinRefused, msg=repr(bad)):
                r.joiner.join(r.iid, bad)

    def test_a_machine_that_never_prints_host_keys_or_an_identity_is_refused_with_nothing_admitted(self):
        r = Rig(self, keys=False)
        with self.assertRaises(join.JoinRefused):
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertEqual([], r.box.calls)
        r = Rig(self, box=FakeBox(silent_polls=10 ** 6))
        with self.assertRaises(join.JoinRefused):
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertTrue(r.nothing_left(), r.files())
        r = Rig(self, box=FakeBox(fp="not a fingerprint"))
        with self.assertRaises(join.JoinRefused):
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertTrue(r.nothing_left(), r.files())

    def test_a_join_that_fails_half_way_is_rolled_back_whichever_step_fails(self):
        for fail in ("gb admit", "gb peer-token create", "gb peer-token accept", "tunnel"):
            r = Rig(self, box=FakeBox(fail=fail))
            with self.assertRaises(join.JoinFailed, msg=fail) as ctx:
                r.joiner.join(r.iid, "cloud-box-1")
            self.assertIn("rolled back", str(ctx.exception))
            self.assertTrue(r.nothing_left(), "%s: %r" % (fail, r.files()))

    def test_a_failure_after_the_conductor_accepted_the_boxs_hash_still_leaves_no_token(self):
        r = Rig(self, box=FakeBox(fail="gb peer-token accept"))
        with self.assertRaises(join.JoinFailed):
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertEqual([], r.files()[1])
        self.assertFalse(r.files()[3])

    def test_revoke_that_cannot_finish_keeps_the_record_so_a_later_call_retries(self):
        r = Rig(self)
        r.joiner.join(r.iid, "cloud-box-1")
        real = r.conductor.revoke
        r.conductor.revoke = lambda fp, name: (_ for _ in ()).throw(OSError("disk"))
        problems = r.joiner.revoke(r.iid)
        self.assertTrue(problems)
        self.assertIn(r.iid, r.store.all())
        r.conductor.revoke = real
        self.assertEqual([], r.joiner.revoke(r.iid))
        self.assertTrue(r.nothing_left())

    def test_revoke_of_a_machine_that_was_never_joined_is_nothing(self):
        r = Rig(self)
        self.assertEqual([], r.joiner.revoke(r.iid))
        self.assertEqual([], r.box.calls)

    def test_the_record_is_written_before_the_first_step_so_a_crash_can_be_undone(self):
        r = Rig(self)
        seen = []
        real = r.conductor.admit
        r.conductor.admit = lambda fp, name: (seen.append(dict(r.store.get(r.iid) or {})), real(fp, name))[1]
        r.joiner.join(r.iid, "cloud-box-1")
        self.assertEqual(BOX_FP, seen[0]["fingerprint"], "the fingerprint is on disk before the admission happens")
        self.assertEqual(0o600, os.stat(r.store.path).st_mode & 0o777)


class KnownFingerprint(unittest.TestCase):
    """D1: a machine that reports a fingerprint this machine already knows (the conductor's own, or a peer's: they are public on the bus, and a cloned image reports its
    parent's by accident) must not be admitted: that would replace the real peer's credential and runners line, and the join's own rollback would then revoke the REAL node."""

    def seed(self, where):
        if where == "admitted-peers":
            transport.admit(BOX_FP, "real-node")
        elif where == "peer-tokens":
            transport.admit(BOX_FP, "real-node")
            transport.accept_peer_token("real-node", BOX_DIGEST, role="runner", via="join")
            transport.remove(BOX_FP)                                 # tokens only
        elif where == "runners":
            transport.add_inventory_line(BOX_FP, "real-node", "os=linux", labels_mod.inventory_path())
        elif where == "peer-creds":
            transport.create_peer_cred(BOX_FP)

    def snapshot(self):
        cred = transport.peer_creds_path(BOX_FP)
        return (dict(transport.read_admitted()), [dict(e) for e in transport.read_peer_tokens()[0]], dict(labels_mod.read_inventory()),
                open(cred).read() if os.path.exists(cred) else None)

    def test_a_fingerprint_that_is_already_known_anywhere_is_refused_and_the_real_node_is_untouched(self):
        for where in ("admitted-peers", "peer-tokens", "runners", "peer-creds"):
            r = Rig(self)
            self.seed(where)
            before = self.snapshot()
            with self.assertRaises(join.JoinRefused, msg=where) as ctx:
                r.joiner.join(r.iid, "cloud-box-1")
            self.assertIn(where, str(ctx.exception))
            self.assertEqual(before, self.snapshot(), "%s: the real node's files are byte-for-byte what they were" % where)
            self.assertEqual({}, r.store.all(), where)
            self.assertEqual({}, r.box.tunnels, where)
            self.assertEqual([join.FINGERPRINT_COMMAND], r.box.commands, "%s: nothing but the fingerprint was read from the machine" % where)

    def test_the_conductors_own_fingerprint_is_refused(self):
        r = Rig(self, box=FakeBox(fp=OWN_FP))
        with self.assertRaises(join.JoinRefused) as ctx:
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertIn("own identity", str(ctx.exception))
        self.assertEqual({}, r.store.all())
        self.assertEqual({}, dict(transport.read_admitted()))

    def test_refusing_does_not_revoke_the_real_node_even_though_the_machine_will_be_destroyed(self):
        r = Rig(self)
        self.seed("admitted-peers")
        transport.accept_peer_token("real-node", BOX_DIGEST, role="runner", via="join")
        transport.add_inventory_line(BOX_FP, "real-node", "os=linux", labels_mod.inventory_path())
        before = self.snapshot()
        with self.assertRaises(join.JoinRefused):
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertEqual([], r.joiner.revoke(r.iid), "the destroy that follows asks to revoke this instance: there is no record, so it does nothing")
        self.assertEqual(before, self.snapshot())


class Races(unittest.TestCase):
    """(1) Two joins of machines cloned from ONE image report the same fingerprint. Without a lock across "is it new?" and "admit it" both pass the check and both admit; the
    rollback of the one that fails later then revokes the other's credential. With it, the loser finds the winner's admission and is refused."""

    def test_two_joins_of_one_fingerprint_admit_one_and_refuse_the_other_without_touching_it(self):
        r = Rig(self)
        iid2 = r.p.create(Spec("t.tiny", "r1", "img", 3600, labels={OWNER[0]: OWNER[1]}))
        r.p.keys[iid2] = [KEY]
        r.p.rules[iid2] = []
        box2 = FakeBox()                                       # a clone: it reports the SAME fingerprint
        joiner2 = join.Joiner(r.p, box2, r.conductor, r.store, r.cfg, r.dir, clock=r.clock, sleep=r.joiner.sleep)   # the SAME store: one lock
        checked, go, started = threading.Event(), threading.Event(), threading.Event()
        real_known = r.conductor.fingerprint_known
        calls = []

        def known(fp):
            calls.append(threading.current_thread().name)
            if len(calls) == 1:
                checked.set()                                  # the first joiner has checked and holds the lock: let the other one try
                self.assertTrue(go.wait(10))
            return real_known(fp)
        r.conductor.fingerprint_known = known
        results = {}

        def run(label, joiner, iid, name):
            started.set()
            try:
                results[label] = ("ok", joiner.join(iid, name)["name"])
            except join.JoinRefused as exc:
                results[label] = ("refused", str(exc))
            except Exception as exc:                             # noqa: BLE001
                results[label] = ("error", repr(exc))
        a = threading.Thread(target=run, args=("a", r.joiner, r.iid, "cloud-box-a"), name="a")
        b = threading.Thread(target=run, args=("b", joiner2, iid2, "cloud-box-b"), name="b")
        a.start()
        self.assertTrue(checked.wait(10))
        b.start()
        self.assertTrue(started.wait(10))
        b.join(0.5)
        self.assertTrue(b.is_alive(), "the second join is waiting for the lock, not racing past the check")
        self.assertEqual(["a"], calls, "it has not even looked at the fingerprint yet")
        go.set()
        a.join(10)
        b.join(10)
        self.assertEqual("ok", results["a"][0], results)
        self.assertEqual("refused", results["b"][0], results)
        self.assertIn("already knows", results["b"][1])
        self.assertEqual("cloud-box-a", transport.read_admitted()[BOX_FP])
        self.assertEqual(["cloud-box-a"], [rec["name"] for rec in r.store.all().values()])
        self.assertEqual(1, len(r.box.tunnels))
        self.assertEqual({}, box2.tunnels)

    def test_the_lock_excludes_a_SECOND_store_on_the_same_directory(self):
        """The per-store RLock cannot do this: only the OS lock (flock/msvcrt) stops a second Store, as a second process would be. Removing the OS lock must fail this test."""
        d = tempfile.mkdtemp(prefix="gb-lock2-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with join.Store(d).lock():
            with self.assertRaises(join.JoinRefused):
                with join.Store(d).lock(timeout=0.2):
                    self.fail("a second Store took the lock while the first held it")
        with join.Store(d).lock(timeout=0.2):                    # released: now it can
            pass

    def test_two_joins_with_the_same_name_and_different_fingerprints_admit_one_and_refuse_the_other(self):
        r = Rig(self)
        iid2 = r.p.create(Spec("t.tiny", "r1", "img", 3600, labels={OWNER[0]: OWNER[1]}))
        r.p.keys[iid2] = [KEY]
        r.p.rules[iid2] = []
        box2 = FakeBox(fp="SHA256:" + "E" * 43)                 # a different machine, asking for the SAME name
        joiner2 = join.Joiner(r.p, box2, r.conductor, r.store, r.cfg, r.dir, clock=r.clock, sleep=r.joiner.sleep)
        checked, go = threading.Event(), threading.Event()
        real_known, calls = r.conductor.fingerprint_known, []

        def known(fp):
            calls.append(fp)
            if len(calls) == 1:
                checked.set()
                self.assertTrue(go.wait(10))
            return real_known(fp)
        r.conductor.fingerprint_known = known
        results = {}

        def run(label, joiner, iid):
            try:
                results[label] = ("ok", joiner.join(iid, "same-name")["fingerprint"])
            except join.JoinRefused as exc:
                results[label] = ("refused", str(exc))
            except Exception as exc:                             # noqa: BLE001
                results[label] = ("error", repr(exc))
        a = threading.Thread(target=run, args=("a", r.joiner, r.iid))
        b = threading.Thread(target=run, args=("b", joiner2, iid2))
        a.start()
        self.assertTrue(checked.wait(10))
        b.start()
        b.join(0.5)
        go.set()
        a.join(10)
        b.join(10)
        self.assertEqual(("ok", BOX_FP), results["a"], results)
        self.assertEqual("refused", results["b"][0], results)
        self.assertIn("already admitted", results["b"][1])
        self.assertEqual({BOX_FP: "same-name"}, dict(transport.read_admitted()))
        self.assertEqual(1, len(r.store.all()))

    def test_the_lock_is_re_entrant_for_the_store_and_released_after(self):
        d = tempfile.mkdtemp(prefix="gb-lock-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        store = join.Store(d)
        with store.lock():
            store.put("i-1", {"a": 1})                         # put takes the lock again: must not deadlock
            with store.lock():
                store.drop("i-1")
        other = join.Store(d)
        with other.lock(timeout=2):
            pass
        self.assertEqual({}, store.all())


class PaddedFingerprints(unittest.TestCase):
    """(2) transport files a credential under the fingerprint WITHOUT its '=' padding, so a padded copy of a known fingerprint names the same credential file as the real peer."""

    def test_a_padded_copy_of_a_known_fingerprint_is_refused_and_the_real_peer_untouched(self):
        r = Rig(self, box=FakeBox(fp=BOX_FP + "="))
        transport.admit(BOX_FP, "real-node")
        transport.create_peer_cred(BOX_FP)
        cred = open(transport.peer_creds_path(BOX_FP)).read()
        with self.assertRaises(join.JoinRefused) as ctx:
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertIn("PADDED", str(ctx.exception))
        self.assertEqual(cred, open(transport.peer_creds_path(BOX_FP)).read())
        self.assertEqual({}, r.store.all())
        self.assertEqual([join.FINGERPRINT_COMMAND], r.box.commands)

    def test_a_known_peer_recorded_with_padding_is_still_recognised_when_the_machine_reports_it_without(self):
        r = Rig(self)
        transport.admit(BOX_FP + "=", "real-node")
        with self.assertRaises(join.JoinRefused) as ctx:
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertIn("already knows", str(ctx.exception))
        self.assertEqual({}, r.store.all())
        self.assertEqual(["real-node"], list(transport.read_admitted().values()))


class ReversePort(unittest.TestCase):

    def test_the_reverse_forward_port_must_be_a_port(self):
        with self.assertRaises(ValueError):
            join.JoinConfig("ubuntu", "/k", 65535, 2, conductor_port=5)
        join.JoinConfig("ubuntu", "/k", 65535, 2)                  # no reverse forward: gb_port + 1 is never used
        join.JoinConfig("ubuntu", "/k", 65534, 2, conductor_port=5)
        from galaxybrain.cloud import config
        with self.assertRaises(config.ConfigError):
            config.join_of({"join": {"enabled": True, "ssh_user": "ubuntu", "ssh_key": "/k", "gb_port": 65535, "local_port": 2, "conductor_port": 5}})


class Hardening(unittest.TestCase):

    def test_a_state_directory_open_to_group_or_other_is_refused_before_anything_happens(self):
        r = Rig(self)
        os.chmod(r.dir, 0o755)
        with self.assertRaises(join.JoinRefused) as ctx:
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertIn("group or other", str(ctx.exception))
        self.assertEqual([], r.box.calls)
        os.chmod(r.dir, 0o700)
        self.assertIsNone(join.state_private(r.dir))

    def test_the_tunnel_is_on_record_before_it_is_started_so_a_failed_start_is_still_closed(self):
        r = Rig(self)
        seen = []
        real = r.box.tunnel_up
        r.box.tunnel_up = lambda host, user, kh, ctl, fw: (seen.append(dict(r.store.get(r.iid) or {})), (255, "no route"))[1]
        with self.assertRaises(join.JoinFailed):
            r.joiner.join(r.iid, "cloud-box-1")
        self.assertTrue(seen[0].get("tunnel"), "the record named the tunnel before ssh was asked to start it")
        self.assertIn(("tunnel_down", r.p.address(r.iid)), r.box.calls, "and the rollback closed it")
        self.assertTrue(r.nothing_left())

    def test_ctrl_c_after_the_record_exists_undoes_the_join_and_then_propagates_as_itself(self):
        for where in ("gb admit", "gb peer-token create", "gb peer-token accept"):
            r = Rig(self, box=FakeBox(interrupt=where))
            with self.assertRaises(KeyboardInterrupt, msg=where):
                r.joiner.join(r.iid, "cloud-box-1")
            self.assertTrue(r.nothing_left(), "%s: %r" % (where, r.files()))

    def test_closing_the_tunnel_uses_none_of_the_operators_ssh_config_either(self):
        argv = join.ssh_tunnel_down_argv("host-1.example.test", "ubuntu", "/tmp/ctl")
        self.assertEqual(["-F", "/dev/null"], argv[1:3])
        self.assertIn("-O", argv)

    def test_ssh_uses_none_of_the_operators_config_or_global_known_hosts_and_the_tunnel_keeps_alive(self):
        argv = join.ssh_exec_argv("host-1.example.test", "ubuntu", "/tmp/kh", "/k", "x")
        self.assertEqual(["-F", "/dev/null"], argv[1:3])
        self.assertIn("GlobalKnownHostsFile=/dev/null", argv)
        up = join.ssh_tunnel_up_argv("host-1.example.test", "ubuntu", "/tmp/kh", "/k", "/tmp/c", [("L", 1, 2)])
        self.assertEqual(["-F", "/dev/null"], up[1:3])
        self.assertIn("ServerAliveInterval=30", up)
        self.assertIn("ServerAliveCountMax=3", up)

    def test_the_real_ssh_runner_is_given_no_credential_and_no_agent(self):
        from galaxybrain.cloud import runner
        env = {"PATH": "/usr/bin", "HOME": "/h", "AWS_SECRET_ACCESS_KEY": "s3cr3t", "AWS_ACCESS_KEY_ID": "AKIAXXXXXXXXXXXXXXXX", "AWS_SESSION_TOKEN": "t",
               "SSH_AUTH_SOCK": "/tmp/agent", "GITHUB_TOKEN": "g"}
        self.assertEqual({"PATH": "/usr/bin", "HOME": "/h"}, runner.SshRunner("/k", env=env).env)


class SshArgv(unittest.TestCase):

    def test_exec_is_strict_pinned_unforwarded_and_shell_free(self):
        argv = join.ssh_exec_argv("host-1.example.test", "ubuntu", "/tmp/kh", "/keys/op", "cat x")
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertIn("UserKnownHostsFile=/tmp/kh", argv)
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("ForwardAgent=no", argv)
        self.assertNotIn("StrictHostKeyChecking=no", argv)
        self.assertEqual("ubuntu@host-1.example.test", argv[-2])
        self.assertEqual(["-F", "/dev/null"], argv[1:3])
        self.assertEqual("cat x", argv[-1])

    def test_the_tunnel_binds_only_loopback_and_never_forwards_an_agent(self):
        argv = join.ssh_tunnel_up_argv("host-1.example.test", "ubuntu", "/tmp/kh", "/keys/op", "/tmp/ctl", [("L", 1, 2), ("R", 3, 4)])
        joined = " ".join(argv)
        self.assertIn("-L 127.0.0.1:1:127.0.0.1:2", joined)
        self.assertIn("-R 127.0.0.1:3:127.0.0.1:4", joined)
        self.assertNotIn("0.0.0.0", joined)
        self.assertNotIn(" -g", joined)
        self.assertNotIn(" -A", joined)
        self.assertIn("ExitOnForwardFailure=yes", argv)
        with self.assertRaises(ValueError):
            join.ssh_tunnel_up_argv("h.example.test", "ubuntu", "/tmp/kh", "/k", "/c", [("D", 1, 2)])

    def test_a_host_or_user_that_is_not_plain_is_refused(self):
        for host, user in (("a b", "ubuntu"), ("h;rm", "ubuntu"), ("h.example.test", "root; id"), ("-oProxyCommand=x", "ubuntu"), ("", "ubuntu")):
            with self.assertRaises(join.JoinRefused, msg=repr((host, user))):
                join.ssh_exec_argv(host, user, "/tmp/kh", "/k", "x")


class OpenPort(unittest.TestCase):

    def test_what_covers_the_port(self):
        rule = lambda proto, a, b: {"proto": proto, "from": a, "to": b, "source": "0.0.0.0/0"}
        self.assertEqual([], join.open_gb_port([rule("tcp", 22, 22), rule("udp", 1, 65535), rule("icmp", -1, -1)], 8765))
        for covering in (rule("tcp", 8765, 8765), rule("tcp", 8000, 8765), rule("tcp", 8765, 9000), rule("-1", -1, -1), rule("6", 1, 65535), rule("tcp", -1, -1)):
            self.assertEqual([covering], join.open_gb_port([covering], 8765))
        self.assertEqual([], join.open_gb_port([rule("tcp", 8766, 9000), rule("tcp", 1, 8764)], 8765))


class PeerOps(unittest.TestCase):

    def test_revoke_cuts_every_line_and_emits_one_event(self):
        d = tempfile.mkdtemp(prefix="gb-peerops-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        saved = galaxybrain.redirect_state(d)
        self.addCleanup(galaxybrain.restore_env, saved)
        transport.admit(BOX_FP, "p-1")
        transport.accept_peer_token("p-1", BOX_DIGEST, role="runner", via="join")
        transport.add_inventory_line(BOX_FP, "p-1", "cloud=aws", labels_mod.inventory_path())
        transport.create_peer_cred(BOX_FP)
        from galaxybrain import peerops
        done = peerops.revoke(BOX_FP, "p-1", by="test")
        self.assertEqual(1, done["tokens"])
        self.assertTrue(done["admitted"] and done["runners"] and done["creds"])
        self.assertNotIn(BOX_FP, transport.read_admitted())
        self.assertNotIn(BOX_FP, labels_mod.read_inventory())
        self.assertFalse(os.path.exists(transport.peer_creds_path(BOX_FP)))


if __name__ == "__main__":
    unittest.main()
