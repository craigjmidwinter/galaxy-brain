"""IN-07: pairing changes take effect without a restart.

Each test starts a runner or a mirror, changes a file after start-up, and asserts the new value is used on the next
pass. (a) a newly admitted peer with an accepted token authenticates; (b) a revoked peer is refused; (c) the mirror
dials a `runners` line's new `host=`; (d) a runner tails the conductor a rewritten `conductor.json` names.

Temp state homes only; sockets are loopback only.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib import error as urllib_error
from urllib import request as urllib_request

from galaxybrain import federation, labels, runner as runner_mod, transport

FP_A = "SHA256:" + "A" * 43
FP_RUNNER = "SHA256:" + "R" * 43
SECRET_A = "a1" * 32


def sha(secret):
    return "sha256:" + hashlib.sha256(secret.encode("utf-8")).hexdigest()


def wait_for(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def rewrite_in_place(path, old, new):
    """An equal-size edit with the old mtime put back: invisible to an `(mtime_ns, size)` check."""
    before = os.stat(path)
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    assert old in text and len(old) == len(new)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace(old, new))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


class _State(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-pairlive-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ["GB_STATE"] = os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "credentials.json")
        for key in ("CC_COCKPIT_STATE", "GB_CONDUCTOR", "FABRIC_CONDUCTOR"):
            os.environ.pop(key, None)

    def runner(self):
        r = runner_mod.Runner(identity={"fingerprint": FP_RUNNER}, name="live", bind="127.0.0.1", port=0)
        r.log = lambda message: None
        return r


class PeerAuthIsLive(_State):
    """(a) and (b), over the running runner's own HTTP surface."""

    def setUp(self):
        _State.setUp(self)
        self.r = self.runner()
        self.r.serve()
        self.addCleanup(self.r.shutdown)

    def status(self):
        req = urllib_request.Request("http://127.0.0.1:%d/api/bus?from=0" % self.r.port,
                                     headers={"Authorization": "Bearer " + SECRET_A})
        opener = urllib_request.build_opener(urllib_request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=10) as resp:
                return resp.status
        except urllib_error.HTTPError as exc:
            exc.close()
            return exc.code

    def pair(self):
        transport.admit(FP_A, "peer-a")
        transport.accept_peer_token("peer-a", sha(SECRET_A))

    def test_a_a_newly_paired_peer_authenticates_its_next_request(self):
        self.assertEqual(401, self.status())
        self.pair()
        self.assertEqual(200, self.status())

    def test_b_a_revoked_peers_next_request_is_refused(self):
        self.pair()
        self.assertEqual(200, self.status())
        transport.revoke_peer_tokens(FP_A)
        self.assertEqual(401, self.status())

    def test_b_a_removed_admission_is_refused(self):
        self.pair()
        self.assertEqual(200, self.status())
        transport.remove(FP_A)
        self.assertEqual(401, self.status())

    def test_b_an_edit_that_keeps_size_and_mtime_still_refuses(self):
        self.pair()
        self.assertEqual(200, self.status())
        rewrite_in_place(transport.admitted_path(), FP_A, "SHA256:" + "Z" * 43)
        self.assertEqual(401, self.status())


class MirrorPlanIsLive(_State):
    """(c), through the mirror thread `fabricd` starts."""

    def setUp(self):
        _State.setUp(self)
        self.dialled = []

        def fetch(peer, offset, timeout_s=30):
            self.dialled.append((peer["host"], peer.get("token")))
            raise transport.Unreachable("test: nobody there")

        patcher = mock.patch.object(transport, "fetch_bytes_since", fetch)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.write_runners("%s peer-a host=127.0.0.2\n" % FP_A)

    def write_runners(self, text):
        with open(labels.inventory_path(), "w", encoding="utf-8") as f:
            f.write(text)

    def start(self):
        mirror = federation.start_mirror(stop=threading.Event(), interval=0.01, plan=federation.mirror_plan())
        self.addCleanup(mirror.shutdown)
        self.assertTrue(wait_for(lambda: self.dialled))
        self.assertEqual("127.0.0.2", self.dialled[-1][0])
        return mirror

    def next_passes(self, mirror, n=3):
        seen = mirror.summary["passes"]
        self.assertTrue(wait_for(lambda: mirror.summary["passes"] >= seen + n))

    def test_c_a_changed_host_is_the_address_dialled_next(self):
        self.start()
        rewrite_in_place(labels.inventory_path(), "127.0.0.2", "127.0.0.3")
        self.assertTrue(wait_for(lambda: self.dialled[-1][0] == "127.0.0.3"),
                        "the running mirror still dials %s" % self.dialled[-1][0])

    def test_c_a_removed_line_is_no_longer_dialled(self):
        mirror = self.start()
        self.write_runners("")
        self.next_passes(mirror, 2)
        count = len(self.dialled)
        self.next_passes(mirror)
        self.assertEqual(count, len(self.dialled))

    def test_c_an_unreadable_inventory_dials_nobody_and_the_thread_survives(self):
        mirror = self.start()
        with open(labels.inventory_path(), "wb") as f:
            f.write(b"\xff\xfe\n")
        self.next_passes(mirror, 2)
        count = len(self.dialled)
        self.next_passes(mirror)
        self.assertEqual(count, len(self.dialled))
        self.write_runners("%s peer-a host=127.0.0.4\n" % FP_A)
        self.assertTrue(wait_for(lambda: self.dialled[-1][0] == "127.0.0.4"))


class ConductorRecordIsLive(_State):
    """(d), through `Runner.tick`."""

    def setUp(self):
        _State.setUp(self)
        self.tailed = []

        def fetch(peer, offset, timeout_s=30):
            self.tailed.append((peer["name"], peer["host"]))
            return "", offset

        patcher = mock.patch.object(transport, "fetch_since", fetch)
        patcher.start()
        self.addCleanup(patcher.stop)

    def point_at(self, name, host, fp):
        transport.write_conductor({"name": name, "host": host, "port": 8787,
                                   "token": "shared-secret", "fingerprint": fp})

    def test_d_a_rewritten_conductor_json_is_tailed_next(self):
        self.point_at("boxone", "127.0.0.2", FP_A)
        r = self.runner()
        r.tick()
        fp_two = "SHA256:" + "B" * 43
        self.point_at("boxtwo", "127.0.0.3", fp_two)
        r.tick()
        self.assertEqual([("boxone", "127.0.0.2"), ("boxtwo", "127.0.0.3")], self.tailed)
        self.assertEqual(fp_two, r.exec_pin())

    def test_d_a_half_written_record_does_not_make_a_runner_the_conductor(self):
        self.point_at("boxone", "127.0.0.2", FP_A)
        r = self.runner()
        with open(transport.conductor_path(), "w", encoding="utf-8") as f:
            f.write('{"name": "box')
        report = r.tick()
        self.assertIn("conductor", report["fetch_error"])
        self.assertEqual([], self.tailed)
        self.assertEqual(FP_A, r.exec_pin())
        self.point_at("boxtwo", "127.0.0.3", FP_A)
        r.tick()
        self.assertEqual([("boxtwo", "127.0.0.3")], self.tailed)

    def test_d_an_injected_record_is_not_replaced_by_the_file(self):
        r = runner_mod.Runner(identity={"fingerprint": FP_RUNNER}, name="live",
                              conductor={"name": "given", "host": "127.0.0.9"})
        self.point_at("boxtwo", "127.0.0.3", FP_A)
        r.tick()
        self.assertEqual([("given", "127.0.0.9")], self.tailed)


if __name__ == "__main__":
    unittest.main()
