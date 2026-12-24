"""LN-90, the lanes epic gate: register, `gb lane up`, `hold`, `down` refused, `unhold`, `down`.

Two real `runner.Runner` objects (n1, n2) tail one scratch bus from a pump thread while the real
CLI entry points (`projectcli.main`, `lanecli.main`) run in the test thread. Signing, placement,
runner-health, the project open and evict (real git against a local bare repo), `sessions.create` /
`sessions.end` (a real tmux server, private to this test) and the folds are the production code.

WHAT IS FAKED, and nothing else is:
* the harness: a `claude` script first on the private tmux server's PATH, which records its argv
  and sleeps;
* the remote: `https://example.invalid/demo.git`, rewritten to the bare repo by `url.*.insteadOf`;
* the runners' identities (fingerprints), and their bus fetch (the local file, no HTTP);
* `lanefacts.PASS_S` (no observation pass), see `lane_up`.

Both nodes share one GB_STATE, so they are two runners in name and fingerprint, not two disks.
Only n2 matches the worker class. Each pins the conductor under its own name, which keeps their
bus cursors apart.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from galaxybrain import (bus, lanecli, lanefacts, lanes, projectcli, projectops, runner as runner_mod,
                         sessions, transport)

try:
    from tests import _tmux_private
except ImportError:      # tests/ itself is the top level and the repo root is not on sys.path
    import _tmux_private

PREFIX = "fabtest-"
PROJECT = "fabtest-demo"          # the session is <project>--<lane>, so it carries the guard prefix
LANE = PROJECT + "/w1"
SESSION = PROJECT + "--w1"
REMOTE = "https://example.invalid/demo.git"
FINGERPRINTS = {"n1": "SHA256:fabtest-lanes-n1", "n2": "SHA256:fabtest-lanes-n2"}

PROJECT_FILE = """\
version: 1
project: %s
remote: %s
runbook: RUNBOOK.md
roles:
  builder:
    instructions: ROLE.md
    worker_class: big
sessions:
  - name: w1
    kind: lane
    role: builder
    lane:
      push: none
      isolation: none
""" % (PROJECT, REMOTE)

FAKE_CLAUDE = """\
#!/bin/sh
printf '%%s\\n' "$@" > '%s'
exec sleep 600
"""


@unittest.skipUnless(sys.platform.startswith("linux"),
                     "needs a POSIX harness stub and a measured mem_available (below-floor otherwise)")
@unittest.skipUnless(shutil.which("tmux") and shutil.which("git") and shutil.which("ssh-keygen"),
                     "needs tmux, git and ssh-keygen")
class LanesEndToEnd(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-lanes-e2e-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        self.bare = os.path.join(self.tmp, "bare.git")
        self.argv_file = os.path.join(self.tmp, "claude.argv")
        bin_dir = os.path.join(self.tmp, "bin")
        home = os.path.join(self.tmp, "home")
        for path in (self.state, bin_dir, home):
            os.mkdir(path, 0o700)
        self.write(os.path.join(bin_dir, "claude"), FAKE_CLAUDE % self.argv_file, 0o755)

        label = "fabtest-lanes-%d-%s" % (os.getpid(), self.id().rsplit("_", 1)[-1])
        bus_file = os.path.join(self.tmp, "events.jsonl")
        patcher = mock.patch.dict(os.environ, {
            "HOME": home, "SHELL": "/bin/sh",
            "PATH": bin_dir + os.pathsep + os.environ.get("PATH", ""),
            "GB_STATE": self.state, "FABRIC_STATE": self.state,
            "GB_BUS": bus_file, "FABRIC_BUS": bus_file,
            "CC_COCKPIT_STATE": os.path.join(self.tmp, "cockpit"),
            "FABRIC_AGENT_CREDENTIALS": os.path.join(self.tmp, "credentials.json"),
            "GB_CONDUCTOR": os.path.join(self.tmp, "no-conductor.json"),
            "FABRIC_CONDUCTOR": os.path.join(self.tmp, "no-conductor.json"),
            "GB_SESSION_BACKEND": "tmux",
            "GB_TMUX_SOCKET": label, "FABRIC_TMUX_SOCKET": label,
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "url.%s.insteadOf" % self.bare,
            "GIT_CONFIG_VALUE_0": REMOTE,
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("GB_TMUX", "FABRIC_TMUX", "TMUX", "CLAUDE_CONFIG_DIR", "GB_RUNNER_NAME",
                     "FABRIC_RUNNER_NAME"):
            os.environ.pop(name, None)                      # patch.dict restores these too
        self.assertTrue(bus.bus_path().startswith(self.tmp), bus.bus_path())

        # A private tmux server, started here so its panes inherit this PATH.
        self.server = _tmux_private.PrivateServer(label, PREFIX)
        os.environ["TMUX_TMPDIR"] = self.server.socket_home
        self.addCleanup(self.server.teardown)
        self.server.run(["-f", os.devnull, "new-session", "-d", "-s", PREFIX + "bootstrap",
                         "sleep 600"], check=True)

        self.project_dir = self.make_repo()
        self.write(os.path.join(self.state, "lane-policy.json"), json.dumps({
            "version": 1,
            "classes": {"big": {"select": {"tier": "big"}, "isolation": "none",
                                "permission_mode": "default", "may_run": [], "max_lanes": 2,
                                "floors": {"disk_free_bytes": 1, "mem_available_bytes": 1}}},
            "defaults": {"ttl": "1d", "idle_reap": "1h", "max_ttl": "7d"}}), 0o600)
        self.write(os.path.join(self.state, "runners"),
                   "%s n1 tier=small\n%s n2 tier=big\n" % (FINGERPRINTS["n1"], FINGERPRINTS["n2"]))

    # ----- fixtures ---------------------------------------------------------

    def write(self, path, text, mode=0o644):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(path, mode)

    def git(self, cwd, *args):
        subprocess.check_call(["git"] + list(args), cwd=cwd, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)

    def make_repo(self):
        seed = os.path.join(self.tmp, "seed")
        self.git(self.tmp, "init", "-q", "--bare", self.bare)
        self.git(self.bare, "symbolic-ref", "HEAD", "refs/heads/main")
        self.git(self.tmp, "init", "-q", seed)
        self.git(seed, "symbolic-ref", "HEAD", "refs/heads/main")
        for name, text in ((".fabric.yml", PROJECT_FILE), ("ROLE.md", "role\n"),
                           ("RUNBOOK.md", "runbook\n")):
            self.write(os.path.join(seed, name), text)
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-q", "-m", "seed")
        self.git(seed, "push", "-q", self.bare, "main")
        return seed

    def start_runners(self):
        conductor_fp = transport.ensure_identity()["fingerprint"]
        runners = [runner_mod.Runner(
            name=name, bind="127.0.0.1", identity={"fingerprint": fingerprint},
            conductor={"name": "conductor-" + name, "fingerprint": conductor_fp},
            fetch=bus.read_from) for name, fingerprint in sorted(FINGERPRINTS.items())]
        for daemon in runners:
            daemon.health_event()                           # placement needs a fresh health line
        stop = threading.Event()
        errors = []

        def pump():
            try:
                while not stop.is_set():
                    for daemon in runners:
                        daemon.tick()
                    stop.wait(0.1)
            except BaseException as exc:                    # noqa: BLE001 - reported below
                errors.append(exc)

        thread = threading.Thread(target=pump, name="lanes-e2e-pump")

        def finish():
            stop.set()
            thread.join(30)
            self.assertFalse(thread.is_alive(), "the runner pump did not stop")
            self.assertTrue(projectops.join_workers(30))
            self.assertEqual([], errors)

        thread.start()
        self.addCleanup(finish)

    # ----- helpers ----------------------------------------------------------

    def cli(self, main, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def lane_cli(self, expected, *argv):
        code, out, err = self.cli(lanecli.main, *argv)
        self.assertEqual(expected, code, "gb lane %s\n%s%s" % (" ".join(argv), out, err))
        return out, err

    def events(self, *states):
        text, _offset = bus.read_from(0)
        found = (bus.parse(line) for line in text.splitlines())
        return [ev for ev in found if ev is not None and ev.get("state") in states]

    def record(self):
        return lanes.read()[LANE]

    def session_live(self):
        return self.server.run(["has-session", "-t", "=" + SESSION])[0] == 0

    def wait_until(self, what, predicate, timeout=15.0):
        deadline = time.time() + timeout
        while not predicate():
            self.assertLess(time.time(), deadline, "timed out waiting for " + what)
            time.sleep(0.05)

    def lane_up(self):
        """Register and `gb lane up`, with no observation pass: when one lands between the copy's
        creation and the session's start, `down` fails (the second defect below), and left to
        timing that would make these tests flaky."""
        code, out, err = self.cli(projectcli.main, "register", "-f",
                                  os.path.join(self.project_dir, ".fabric.yml"), "--by", "t")
        self.assertEqual(0, code, out + err)
        patcher = mock.patch.object(lanefacts, "PASS_S", float("inf"))
        patcher.start()
        self.addCleanup(patcher.stop)                        # after the pump, added next, stops
        self.start_runners()
        self.lane_cli(0, "up", LANE, "--wait", "20")

    # ----- the flow ---------------------------------------------------------

    def test_up_hold_down_refused_unhold_down_reaped(self):
        self.lane_up()

        # up: placed on n2, running, with its copy and a live session
        record = self.record()
        self.assertEqual(("running", "n2", SESSION),
                         (record["state"], record["node"], record["session"]))
        copy = record["path"]
        self.assertEqual(os.path.join(self.state, "projects-work", PROJECT, "w1"), copy)
        self.assertTrue(os.path.isfile(os.path.join(copy, "ROLE.md")))
        self.assertTrue(self.session_live())
        self.assertEqual(["n2"], [ev["sess"]["runner"] for ev in self.events("session-started")])
        self.wait_until("the harness to start", lambda: os.path.exists(self.argv_file)
                        and os.path.getsize(self.argv_file) > 0)
        with open(self.argv_file, encoding="utf-8") as handle:
            argv = handle.read()
        self.assertIn("--permission-mode\ndefault\n", argv)
        self.assertIn("You are lane w1 of project " + PROJECT, argv)

        # hold, then down is refused and nothing is touched
        self.lane_cli(0, "hold", LANE, "--by", "conductor", "--reason", "review")
        holds = self.record()["holds"]
        self.assertEqual(["review"], [h["reason"] for h in holds])
        _out, err = self.lane_cli(1, "down", LANE, "--wait", "20")
        self.assertIn("held (hold:review)", err)
        record = self.record()
        self.assertEqual(("running", "hold:review"), (record["state"], record["rule"]))
        self.assertEqual(1, len(self.events("lane-held")))
        self.assertEqual([], self.events("session-end-requested", "lane-down-requested",
                                         "project-evict-requested"))
        self.assertTrue(self.session_live())
        self.assertTrue(os.path.isdir(copy))

        # unhold, then down reaps it
        self.lane_cli(0, "unhold", LANE, holds[0]["hold_id"], "--by", "conductor")
        self.assertEqual([], self.record()["holds"])
        self.lane_cli(0, "down", LANE, "--wait", "20")
        record = self.record()
        self.assertEqual(("reaped", "evicted"), (record["state"], record["last_step"]))
        reaped = self.events("lane-reaped")
        self.assertEqual(1, len(reaped))
        self.assertIs(True, reaped[0]["lane"]["evicted"])
        self.assertEqual(1, len(self.events("session-end-requested")))
        self.assertEqual(1, len(self.events("session-ended")))
        self.assertFalse(self.session_live())
        self.assertEqual([], [r["name"] for r in sessions.list_sessions() if not r.get("ended_at")])
        self.assertFalse(os.path.lexists(copy))

    # ----- regressions found at the gate ------------------------------------------

    # A lane's branch is made with `git checkout -B lane/<name>/work <sha>`, which sets no
    # upstream. Evict must still accept it when an origin ref contains its tip (PR-04b), or the
    # dry check of `gb lane down` holds every lane that owns its copy (`no-upstream`).
    def test_down_reaps_an_untouched_lane(self):
        self.lane_up()
        self.lane_cli(0, "down", LANE, "--wait", "20")

    # The runner can observe a node's first copy before it handles the session request. Such a
    # `lane-observed` (session_live false, older than `lane-up`) must not stand in for the
    # session end, or evict refuses `session-live`.
    def test_down_after_an_observation_taken_before_the_session_started(self):
        self.lane_up()
        # The line a pass between `project-opened` and `session-started` writes, put on the
        # bus by hand so the outcome does not depend on thread timing.
        early = lanes.observed_event(LANE, node="n2", rules=[], session_live=False,
                                     last_commit_ts=0, stream_mtime=0, bytes=0)
        early["ts"] = lanes.read()[LANE]["up_ts"] - 1
        self.assertTrue(bus.append(early))
        self.lane_cli(0, "down", LANE, "--wait", "20")

if __name__ == "__main__":
    unittest.main()
