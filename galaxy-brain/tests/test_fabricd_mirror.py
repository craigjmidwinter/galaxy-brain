"""`bin/gbd` really starts the mirror — CONTRACT §16.28's missing caller, as a process.

`tests/test_federation*.py` prove the mirror works and that `federation.mirror_plan` decides
correctly. Neither could catch the defect §16.28 records, because the defect was that **nothing
called any of it**: every module's tests passed while the fabric replicated nothing. Only a test
that runs the daemon the way launchd runs it can fail for that reason, so this file runs
`bin/gbd` as a subprocess and reads what it wrote.

`--once` is the mode used throughout: it reconciles, tails once, mirrors once and exits, which
makes every assertion here deterministic rather than timing-shaped. The long-running path shares
the same `mirror_plan` and the same peer list — what `--once` cannot cover is the thread, and
`tests/test_federation.py::TestTheMirrorThread` covers that directly.

The origin is a real `galaxybrain.api.serve` on `127.0.0.1:0` in its own process, reusing the
harness in `tests/test_federation_e2e.py` rather than growing a second one. Nothing here writes
outside `tempfile.mkdtemp()`, nothing binds anything but loopback, and no remote host is
contacted (CONTRACT §0.2/§0.4).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

from galaxybrain import labels, transport

from tests.test_federation_e2e import REPO_ROOT, _WiringCase, origin_line

FABRICD = os.path.join(REPO_ROOT, "bin", "gbd")

#: `--once` reconciles and tails as well as mirroring, and on a machine with no conductor
#: record the tail is a named refusal rather than a job failure. Generous because a cold
#: interpreter start on a loaded laptop is the slow part, not the work.
RUN_TIMEOUT_S = 60


class _FabricdCase(_WiringCase):
    """`_WiringCase` plus a way to run the daemon in the environment this test set up."""

    def run_fabricd(self, *args):
        """`(returncode, parsed_stdout_or_None, stderr)` from a real `bin/gbd` process."""
        proc = subprocess.run(
            [sys.executable, FABRICD] + list(args),
            cwd=REPO_ROOT, env=dict(os.environ), timeout=RUN_TIMEOUT_S,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace")
        try:
            payload = json.loads(out)
        except ValueError:
            payload = None
        return proc.returncode, payload, err


class TestFabricdMirrorsOnTheConductor(_FabricdCase):

    def test_one_run_mirrors_a_live_runner_and_a_second_run_mirrors_nothing(self):
        """The wiring, and the cursor discipline, both observed from a shell.

        If `fabricd` did not call the mirror at all — the state §16.28 found — `mirror` comes
        back with zero mirrored and the local bus stays empty, which is exactly what this
        asserts against.
        """
        offsets = self.seed_origin([origin_line("one"), origin_line("two")])
        port = self.start_origin_daemon()
        self.write_inventory(port)

        code, payload, err = self.run_fabricd("--once", "--no-http")

        self.assertEqual(0, code, err)
        self.assertTrue(payload["conductor"], "no conductor.json, so this machine mirrors")
        self.assertEqual(2, payload["mirror"]["mirrored"])
        self.assertEqual([], payload["mirror"]["errors"])
        self.assertEqual({(self.peer_name, o): 1 for o in offsets}, self.identity_counts())
        self.assertIn("mirroring %s" % self.peer_name, err)

        # Run it twice and the second run does nothing — the promise `--once` already makes
        # about reconciliation, now true of replication as well.
        _code, again, _err = self.run_fabricd("--once", "--no-http")

        self.assertEqual(0, again["mirror"]["mirrored"])
        self.assertEqual({(self.peer_name, o): 1 for o in offsets}, self.identity_counts())

    def test_a_machine_with_a_conductor_record_mirrors_nothing(self):
        """The gate's other side, through the daemon, against the same reachable origin."""
        self.seed_origin([origin_line("one")])
        port = self.start_origin_daemon()
        self.write_inventory(port)
        self.become_a_runner()

        code, payload, err = self.run_fabricd("--once", "--no-http")

        self.assertEqual(0, code, err)
        self.assertFalse(payload["conductor"])
        self.assertEqual(0, payload["mirror"]["mirrored"])
        self.assertEqual([], self.mirrored())
        self.assertIn("RUNNER", err, "and it says which machine it thinks it is")

    def test_no_inventory_at_all_is_a_quiet_no_op_rather_than_a_failure(self):
        """A conductor before the operator has admitted anybody. Correct, and it must still exit 0."""
        code, payload, err = self.run_fabricd("--once", "--no-http")

        self.assertEqual(0, code, err)
        self.assertTrue(payload["conductor"])
        self.assertEqual(0, payload["mirror"]["mirrored"])
        self.assertEqual([], payload["mirror"]["errors"])
        self.assertIn("nothing to mirror yet", err,
                      "and it reads differently from an inventory that names a machine with "
                      "no address, because the two need different actions")

    def test_an_inventory_entry_with_no_address_is_named_on_stderr(self):
        """Named, never guessed at — and named where a daemon's operator actually looks."""
        with open(labels.inventory_path(), "w", encoding="utf-8") as f:
            f.write("%s conductorbox host=127.0.0.1\n" % self.fingerprint)
            f.write("SHA256:%s %s os=linux\n" % ("y" * 43, self.peer_name))

        code, payload, err = self.run_fabricd("--once", "--no-http")

        self.assertEqual(0, code, err)
        self.assertEqual(0, payload["mirror"]["mirrored"])
        self.assertIn("has no address", err)
        self.assertIn(self.peer_name, err)

    def test_no_mirror_turns_it_off_on_a_machine_that_would_otherwise_mirror(self):
        self.seed_origin([origin_line("one")])
        port = self.start_origin_daemon()
        self.write_inventory(port)

        code, payload, err = self.run_fabricd("--once", "--no-http", "--no-mirror")

        self.assertEqual(0, code, err)
        self.assertEqual(0, payload["mirror"]["mirrored"])
        self.assertEqual([], self.mirrored())
        self.assertIn("--no-mirror", err)

    def test_the_daemon_creates_no_federation_directory_when_it_mirrors_nobody(self):
        """§16.27's property, held by the daemon: `federation/` is evidence, not a side effect."""
        self.become_a_runner()
        code, _payload, err = self.run_fabricd("--once", "--no-http")
        self.assertEqual(0, code, err)
        self.assertFalse(os.path.exists(os.path.join(self.local_dir, "federation")))


class TestFabricdSelfExclusion(_FabricdCase):

    def test_the_daemon_never_mirrors_its_own_bus(self):
        """The inventory names only THIS machine, at a live and reachable address.

        A conductor that matched itself by name — or not at all — would fetch its own
        `/api/bus` and stamp its own lines with `origin=<itself>`, doubling every local event
        under an identity the loop guard cannot refuse, because the first copy is not mirrored.
        """
        self.seed_origin([origin_line("mine")])
        port = self.start_origin_daemon()
        with open(labels.inventory_path(), "w", encoding="utf-8") as f:
            f.write("%s conductorbox host=127.0.0.1,port=%d\n"
                    % (transport.ensure_identity()["fingerprint"], port))

        code, payload, err = self.run_fabricd("--once", "--no-http")

        self.assertEqual(0, code, err)
        self.assertTrue(payload["conductor"])
        self.assertEqual(0, payload["mirror"]["mirrored"])
        self.assertEqual([], self.mirrored())


if __name__ == "__main__":
    unittest.main()
