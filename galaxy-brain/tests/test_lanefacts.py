"""galaxybrain/lanefacts.py: what a runner reports about its working copies."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from galaxybrain import events, lanefacts, lanes, rehydrate, sessions  # noqa: E402

NOW = 1_000_000


def git(path, *args, **env):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "commit.gpgsign=false"] + list(args), cwd=path, check=True,
                   env=dict(os.environ, **env), stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


class Runner(object):
    name = "n1"

    def __init__(self):
        self.events, self.logs = [], []

    def emit(self, ev):
        assert not events.validate(ev), events.validate(ev)
        self.events.append(ev)
        return True

    def log(self, message):
        self.logs.append(message)


class Clock(object):
    t = 0.0

    def __call__(self):
        return self.t


class LaneFactsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = tmp.name
        patch = mock.patch.dict(os.environ, {"GB_STATE": self.state,
                                             "GB_BUS": os.path.join(self.state, "bus.jsonl"),
                                             "FABRIC_STATE": self.state})
        patch.start()
        self.addCleanup(patch.stop)
        self.runner = Runner()

    def repo(self, name="alpha", project="proj"):
        path = rehydrate.work_path(project, name, self.state)
        os.makedirs(path)
        git(path, "init", "-q")
        # evict.check trusts exactly one origin (PR-91a); lanefacts runs with fetch=False, so no network
        git(path, "remote", "add", "origin", "https://example.invalid/r.git")
        self.commit(path, 1000)
        return path

    def commit(self, path, when):
        git(path, "commit", "-q", "--allow-empty", "-m", "c",
            GIT_COMMITTER_DATE="@%d +0000" % when)

    def tick(self, now, **kw):
        before = len(self.runner.events)
        lanefacts.tick(self.runner, now=now, **kw)
        return [e["lane"] for e in self.runner.events[before:]]

    def test_first_tick_emits_unchanged_does_not_new_commit_does(self):
        path = self.repo()
        self.repo("_main")
        first = self.tick(NOW)
        self.assertEqual(["proj/alpha"], [p["lane"] for p in first])
        self.assertEqual(1000, first[0]["last_commit_ts"])
        self.assertEqual("n1", first[0]["node"])
        self.assertIn("no-upstream", first[0]["rules"])
        self.assertFalse(first[0]["session_live"])
        self.assertGreater(first[0]["bytes"], 0)
        self.assertEqual("runner/n1", self.runner.events[0]["source"])
        self.assertEqual([], self.tick(NOW + 300))
        self.commit(path, 2000)
        self.assertEqual([], self.tick(NOW + 301), "a pass starts at most once per 300 s")
        self.assertEqual(2000, self.tick(NOW + 600)[0]["last_commit_ts"])
        self.assertEqual([], self.tick(NOW + 900))
        self.assertEqual(1, len(self.tick(NOW + 600 + lanes.HEARTBEAT_S)), "heartbeat")

    def test_state_survives_a_restart(self):
        self.repo()
        self.tick(NOW)
        lanefacts._docs.clear()
        self.assertEqual([], self.tick(NOW + 300))
        with open(lanefacts.facts_path()) as handle:
            self.assertIn("proj/alpha", json.load(handle)["lanes"])

    def test_a_raising_check_is_swallowed_and_the_pass_goes_on(self):
        self.repo("alpha")
        self.repo("beta")

        def check(path, session_live=None, fetch=True):
            self.assertFalse(fetch)
            if path.endswith("alpha"):
                raise RuntimeError("boom")
            return []
        self.assertEqual(["proj/beta"], [p["lane"] for p in self.tick(NOW, check=check)])
        self.assertIn("proj/alpha", self.runner.logs[0])

    def test_tick_never_raises(self):
        self.repo()
        with mock.patch.object(lanefacts, "_copies", side_effect=OSError("no")):
            self.assertEqual([], self.tick(NOW))
        self.assertIn("OSError", self.runner.logs[0])

    def test_a_failed_append_is_tried_again(self):
        self.repo()
        self.tick(NOW, append=lambda ev: False)
        self.assertEqual(1, len(self.tick(NOW + 300)))

    def test_budget_cursor_resumes_at_the_next_lane(self):
        for name in ("alpha", "beta", "gamma"):
            self.repo(name)
        clock, seen = Clock(), []

        def check(path, session_live=None, fetch=True):
            seen.append(os.path.basename(path))
            clock.t += 6
            return []
        for i in range(3):
            self.tick(NOW + i, check=check, clock=clock)
            self.assertEqual(i + 1, len(seen))
        self.assertEqual(["alpha", "beta", "gamma"], seen)
        self.assertEqual(3, len(self.runner.events))
        self.tick(NOW + 3, check=check, clock=clock)
        self.assertEqual(3, len(seen), "the pass is over until PASS_S has gone by")

    def test_a_slow_look_does_not_hold_the_tick(self):
        self.repo()
        release, calls = threading.Event(), []

        def check(path, session_live=None, fetch=True):
            calls.append(path)
            release.wait(10)
            return []
        self.assertEqual([], self.tick(NOW, check=check, budget_s=0.05))
        self.assertEqual([], self.tick(NOW + 5, check=check, budget_s=0.05))
        release.set()
        self.assertEqual(1, len(self.tick(NOW + 10, check=check, budget_s=5)))
        self.assertEqual(1, len(calls))

    def test_session_live_and_stream_mtime_come_from_the_session_records(self):
        path = self.repo()
        os.makedirs(sessions.sessions_dir())
        record = {"name": "proj--alpha", "runner": "n1", "cwd": path, "ended_at": 0}
        with open(sessions.record_path("proj--alpha"), "w") as handle:
            json.dump(record, handle)
        with open(sessions.stream_path("proj--alpha"), "w") as handle:
            handle.write("x")
        os.utime(sessions.stream_path("proj--alpha"), (555, 555))
        with mock.patch.object(sessions, "get_session", return_value={"live": None}):
            first = self.tick(NOW)[0]
        self.assertTrue(first["session_live"])
        self.assertEqual(555, first["stream_mtime"])
        with mock.patch.object(sessions, "get_session", return_value={"live": False}):
            self.assertFalse(self.tick(NOW + 300)[0]["session_live"])


if __name__ == "__main__":
    unittest.main()
