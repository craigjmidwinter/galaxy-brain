"""`galaxybrain.projectops`: signed open/evict requests and the runner's handlers.

The runner is a fake exposing the methods `handle` uses. Git runs for real against a local bare
repo reached through an https URL that `url.<bare>.insteadOf` rewrites (as in test_rehydrate);
the rewrite rides `GIT_CONFIG_*` in os.environ, which both rehydrate and evict inherit.
Workers are waited for with `projectops.join_workers` or explicit events, never with sleeps.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import events, projectops, rehydrate, remotesig, winacl  # noqa: E402

REMOTE = "https://example.invalid/demo.git"
FP = "SHA256:runnerfingerprint"


class FakeSeen(object):
    def __init__(self, keys, room=True):
        self.keys, self.room = keys, room

    def __contains__(self, key):
        return key in self.keys

    def has_room(self):
        return self.room


class FakeRunner(object):
    def __init__(self, name="node-a", signature_problem=""):
        self.name = name
        self.fingerprint = FP
        self.signature_problem = signature_problem
        self.replays_dropped = 0
        self.seen_keys = set()
        self.room = True
        self.emitted = []
        self.unverified = []
        self.logs = []
        self.problems = []
        self._emit_lock = threading.Lock()

    def for_me(self, assignee):
        return isinstance(assignee, dict) and assignee.get("fingerprint") == self.fingerprint

    def exec_seen(self):
        return FakeSeen(self.seen_keys, self.room)

    def exec_signature_problem(self, ev):
        return self.signature_problem

    def mark_seen(self, ev):
        self.seen_keys.add(remotesig.exec_seen_key(ev))

    def emit(self, ev):
        problems = events.validate(ev)
        if "proj" not in ev:
            problems.append("no proj payload")
        with self._emit_lock:
            self.problems.extend(problems)
            self.emitted.append(ev)
        return not problems

    def refuse_unverified(self, kind, reason, job_id=None, assignee=None, name=None):
        self.unverified.append((kind, reason, name))
        return True

    def log(self, message):
        self.logs.append(message)


def request(kind, project="demo", name="_main", fingerprint=FP, **extra):
    payload = {"id": project, "name": name, "req_id": "r-0123456789ab",
               "assignee": {"name": "node-a", "fingerprint": fingerprint}, "requested_by": "dispatch"}
    if kind == projectops.OPEN:
        payload.update({"remote": REMOTE, "ref": "HEAD", "branch": ""})
    payload.update(extra)
    ev = events.project_event(kind, project if isinstance(project, str) else "x", payload, "m", "conductor")
    ev["sig"], ev["sig_pub"], ev["signer"] = "-----BEGIN SSH SIGNATURE-----fake", "ssh-ed25519 AAAA", "SHA256:c"
    return ev


class Base(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state = os.path.join(self.tmp, "state")
        os.mkdir(self.state)
        self.bare = os.path.join(self.tmp, "bare.git")
        env = {"GB_STATE": self.state, "FABRIC_STATE": self.state,
               "GB_BUS": os.path.join(self.tmp, "bus.jsonl"), "FABRIC_BUS": os.path.join(self.tmp, "bus.jsonl"),
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "url.%s.insteadOf" % self.bare,
               "GIT_CONFIG_VALUE_0": REMOTE,
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(projectops.join_workers)
        self.runner = FakeRunner()

    def handle(self, ev, wait=True):
        got = projectops.handle(self.runner, ev)
        if wait:
            self.assertTrue(projectops.join_workers(60))
        return got

    def tearDown(self):
        self.assertEqual([], self.runner.problems)
        for ev in self.runner.emitted:
            text = repr(ev)
            self.assertNotIn("example.invalid", text)        # never the remote URL in a runner's answer

    def make_bare(self, files=None):
        seed = os.path.join(self.tmp, "seed")
        self.git(self.tmp, "init", "-q", "--bare", self.bare)
        self.git(self.bare, "symbolic-ref", "HEAD", "refs/heads/main")
        self.git(self.tmp, "init", "-q", seed)
        self.git(seed, "symbolic-ref", "HEAD", "refs/heads/main")
        for name, text in sorted((files or {"a.txt": "one\n"}).items()):
            if os.path.dirname(name):
                os.makedirs(os.path.join(seed, os.path.dirname(name)), exist_ok=True)
            with open(os.path.join(seed, name), "w") as fh:
                fh.write(text)
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-q", "-m", "seed")
        self.git(seed, "push", "-q", self.bare, "main")
        return self.git(seed, "rev-parse", "HEAD")

    def git(self, cwd, *args):
        return subprocess.check_output(["git"] + list(args), cwd=cwd,
                                       stderr=subprocess.PIPE).decode("utf-8").strip()

    def states(self):
        return [ev["state"] for ev in self.runner.emitted]

    def only(self, state):
        self.assertEqual([state], self.states())
        return self.runner.emitted[0]["proj"]


class GateTest(Base):

    def test_not_for_me_returns_false_and_emits_nothing(self):
        with mock.patch.object(rehydrate, "open_copy", side_effect=AssertionError("tripwire")):
            self.assertFalse(self.handle(request(projectops.OPEN, fingerprint="SHA256:other")))
        self.assertEqual([], self.runner.emitted)
        self.assertEqual(set(), self.runner.seen_keys)

    def test_unsigned_refused_before_any_git(self):
        self.runner.signature_problem = "unsigned"
        with mock.patch.object(rehydrate, "open_copy", side_effect=AssertionError("tripwire")) as trip:
            self.assertTrue(self.handle(request(projectops.OPEN)))
        trip.assert_not_called()
        self.assertEqual([(projectops.OPEN, "unsigned", "_main")], self.runner.unverified)
        self.assertEqual([], self.runner.emitted)          # no bus line beyond refuse_unverified's
        self.assertEqual(set(), self.runner.seen_keys)

    def test_bad_signature_on_evict_writes_nothing_itself(self):
        self.runner.signature_problem = "bad-signature"
        with mock.patch.object(projectops.evict, "evict", side_effect=AssertionError("tripwire")):
            self.assertTrue(self.handle(request(projectops.EVICT)))
        self.assertEqual([(projectops.EVICT, "bad-signature", "_main")], self.runner.unverified)
        self.assertEqual([], self.runner.emitted)

    def test_replay_is_a_noop(self):
        ev = request(projectops.OPEN)
        self.runner.seen_keys.add(remotesig.exec_seen_key(ev))
        with mock.patch.object(rehydrate, "open_copy", side_effect=AssertionError("tripwire")):
            self.assertTrue(self.handle(ev))
        self.assertEqual(1, self.runner.replays_dropped)
        self.assertEqual([], self.runner.emitted)

    def test_dotdot_name_dropped_silently(self):
        for name in ("..", "../x", "a/b", ""):
            with mock.patch.object(rehydrate, "open_copy", side_effect=AssertionError("tripwire")):
                self.assertFalse(self.handle(request(projectops.OPEN, name=name)))
        self.assertFalse(self.handle(request(projectops.EVICT, project="..")))
        self.assertEqual([], self.runner.emitted)
        self.assertEqual([], self.runner.unverified)

    def test_stale_request_refused(self):
        ev = request(projectops.OPEN)
        ev["ts"] -= remotesig.EXEC_MAX_AGE_S + 60
        with mock.patch.object(rehydrate, "open_copy", side_effect=AssertionError("tripwire")):
            self.assertTrue(self.handle(ev))
        proj = self.only("project-open-refused")
        self.assertEqual(remotesig.STALE_SIGNATURE, proj["rule"])
        self.assertEqual("r-0123456789ab", proj["req_id"])

    def test_seen_set_full_refused(self):
        self.runner.room = False
        with mock.patch.object(rehydrate, "open_copy", side_effect=AssertionError("tripwire")):
            self.assertTrue(self.handle(request(projectops.EVICT)))
        self.assertEqual(remotesig.SEEN_SET_FULL, self.only("project-evict-refused")["rule"])
        self.assertEqual(set(), self.runner.seen_keys)


class ValidationTest(Base):

    def refused(self, **extra):
        with mock.patch.object(rehydrate, "open_copy", side_effect=AssertionError("tripwire")):
            self.assertTrue(self.handle(request(projectops.OPEN, **extra)))
        proj = self.only("project-open-refused")
        self.assertEqual("r-0123456789ab", proj["req_id"])
        self.assertEqual(1, len(self.runner.seen_keys))      # decided
        return proj["rule"]

    def test_dash_leading_ref_is_bad_request(self):
        self.assertEqual("bad-request", self.refused(ref="--upload-pack=x"))

    def test_bad_remote_is_bad_request(self):
        self.assertEqual("bad-request", self.refused(remote="/tmp/plain/path"))

    def test_remote_with_credentials_is_bad_request(self):
        self.assertEqual("bad-request", self.refused(remote="https://s3cret@example.invalid/x.git"))
        self.assertNotIn("s3cret", repr(self.runner.emitted) + repr(self.runner.logs))

    def test_remote_with_query_fragment_or_control_is_bad_request(self):
        for i, remote in enumerate(("https://h/x.git?access_token=SECRET", "https://h/x.git#frag",
                    "ssh://h/x.git?t=SECRET", "https://h/x\x1b]0;pwn\x07.git", "https://h\u00e9.example/x.git")):
            self.runner = FakeRunner()
            ev = request(projectops.OPEN, remote=remote, req_id="r-%012x" % i)
            with mock.patch.object(rehydrate, "open_copy", side_effect=AssertionError("tripwire")):
                self.assertTrue(self.handle(ev))
            self.assertEqual("bad-request", self.only("project-open-refused")["rule"], repr(remote))
            self.assertNotIn("SECRET", repr(self.runner.emitted) + repr(self.runner.logs))

    def test_bad_branch_is_bad_request(self):
        self.assertEqual("bad-request", self.refused(branch="-b"))

    def test_run_as_is_no_isolation_principal(self):
        self.assertEqual("no-isolation-principal", self.refused(run_as="lane-user"))

    def test_keygen_is_no_isolation_principal(self):
        self.assertEqual("no-isolation-principal", self.refused(keygen=True))

    def test_missing_req_id_is_bad_request_and_echoes_nothing(self):
        ev = request(projectops.OPEN)
        del ev["proj"]["req_id"]
        self.assertTrue(self.handle(ev))
        proj = self.only("project-open-refused")
        self.assertEqual("bad-request", proj["rule"])
        self.assertNotIn("req_id", proj)


class WorkerTest(Base):

    def test_handle_returns_before_a_slow_open_finishes_and_same_pair_is_busy(self):
        release, entered = threading.Event(), threading.Event()

        def slow(remote, ref, path, branch=""):
            entered.set()
            self.assertTrue(release.wait(30))
            return {"sha": "a" * 40, "created": True, "branch": ""}

        with mock.patch.object(rehydrate, "open_copy", side_effect=slow):
            self.assertTrue(projectops.handle(self.runner, request(projectops.OPEN)))
            self.assertTrue(entered.wait(30))
            self.assertEqual([], self.runner.emitted)          # returned while the clone still runs
            second = request(projectops.OPEN, req_id="r-bbbbbbbbbbbb")
            second["ts"] += 1                                   # a different signed line
            self.assertTrue(projectops.handle(self.runner, second))
            busy = self.only("project-open-refused")
            self.assertEqual(("busy", "r-bbbbbbbbbbbb"), (busy["rule"], busy["req_id"]))
            release.set()
            self.assertTrue(projectops.join_workers(30))
        self.assertEqual(["project-open-refused", "project-opened"], self.states())
        self.assertEqual("r-0123456789ab", self.runner.emitted[1]["proj"]["req_id"])

    def test_third_worker_is_busy(self):
        release = threading.Event()
        started = []

        def slow(remote, ref, path, branch=""):
            started.append(path)
            release.wait(30)
            return {"sha": "a" * 40, "created": True, "branch": ""}

        with mock.patch.object(rehydrate, "open_copy", side_effect=slow):
            for name in ("one", "two", "three"):
                self.assertTrue(projectops.handle(self.runner, request(projectops.OPEN, name=name)))
            self.assertEqual("busy", self.only("project-open-refused")["rule"])
            self.assertEqual("three", self.runner.emitted[0]["proj"]["name"])
            release.set()
            self.assertTrue(projectops.join_workers(30))

    def test_rehydrate_error_reaches_bus_as_code_only(self):
        err = rehydrate.RehydrateError("clone-failed", "fatal: secret stderr https://user:pw@host/x")
        with mock.patch.object(rehydrate, "open_copy", side_effect=err):
            self.assertTrue(self.handle(request(projectops.OPEN)))
        proj = self.only("project-open-refused")
        self.assertEqual(("clone-failed", ["clone-failed"]), (proj["rule"], proj["rules"]))
        self.assertNotIn("secret", repr(self.runner.emitted))


class WorkRootAclTest(Base):
    """WN-14: with `os.name` forced to "nt" the work root gets an ACL before anything is cloned."""

    def open_as_windows(self, protected):
        path = rehydrate.work_path("demo", "_main", self.state)
        got = {"sha": "a" * 40, "created": True, "branch": ""}
        with mock.patch.object(rehydrate, "open_copy", return_value=got) as opened, \
                mock.patch.object(projectops.proc, "restrict_windows_acl", return_value=protected) as acl, \
                mock.patch.object(os, "name", "nt"):
            projectops._open_worker(self.runner, "demo", "_main", path,
                                    {"remote": REMOTE, "ref": "HEAD"}, "r-0123456789ab")
        # the work root first, before anything is cloned (later calls are the remote record's own files)
        self.assertEqual(acl.call_args_list[0], mock.call(rehydrate.work_root(self.state)))
        return opened

    def test_the_work_root_is_restricted(self):
        self.open_as_windows(True).assert_called_once()
        self.only("project-opened")
        self.assertTrue(os.path.isdir(rehydrate.work_root(self.state)))

    def test_a_failed_acl_clones_nothing(self):
        self.open_as_windows(False).assert_not_called()
        self.assertEqual("clone-failed", self.only("project-open-refused")["rule"])

    def test_no_acl_call_off_windows(self):
        path = rehydrate.work_path("demo", "_main", self.state)
        with mock.patch.object(projectops.proc, "restrict_windows_acl", side_effect=AssertionError("tripwire")), \
                mock.patch.object(os, "name", "posix"):
            self.assertTrue(projectops._protect_work_root(path))


class CrashReplayTest(Base):
    """C3: the line is marked seen before the handler's first side effect, so a crash mid-handler
    does not let the same signed line act a second time."""

    def crash_then_replay(self, ev, module, act_name, refused_state):
        key = remotesig.exec_seen_key(ev)
        marked_at_call = []          # recorded, not asserted: the worker catches what the act raises

        def crash(*args, **kwargs):
            marked_at_call.append(key in self.runner.exec_seen())
            if len(marked_at_call) == 1:
                raise RuntimeError("crash right after mark_seen")
            raise AssertionError("the same signed line acted twice")

        with mock.patch.object(module, act_name, side_effect=crash) as act:
            self.assertTrue(self.handle(ev))
            self.assertEqual([True], marked_at_call)
            self.only(refused_state)
            first_run = list(self.runner.emitted)
            self.assertEqual(0, self.runner.replays_dropped)

            self.assertTrue(self.handle(ev))
        self.assertEqual(1, act.call_count)
        self.assertEqual(1, self.runner.replays_dropped)
        self.assertEqual(first_run, self.runner.emitted)     # no second worker answered

    def test_open_that_crashed_is_not_run_again_by_the_same_line(self):
        self.crash_then_replay(request(projectops.OPEN), rehydrate, "open_copy", "project-open-refused")

    def test_evict_that_crashed_is_not_run_again_by_the_same_line(self):
        os.makedirs(rehydrate.work_path("demo", "_main", self.state))   # an absent copy skips evict.evict
        self.crash_then_replay(request(projectops.EVICT), projectops.evict, "evict", "project-evict-refused")


class RoundTripTest(Base):

    def test_open_then_evict(self):
        sha = self.make_bare({"a.txt": "one\n", "AGENTS.md": "x\n", ".claude/settings.json": "{}\n"})
        self.assertTrue(self.handle(request(projectops.OPEN)))
        opened = self.only("project-opened")
        path = rehydrate.work_path("demo", "_main", self.state)
        self.assertEqual({"id": "demo", "name": "_main", "req_id": "r-0123456789ab", "sha": sha, "created": True,
                          "branch": "", "path": path, "repo_config": [".claude", "AGENTS.md"]}, opened)
        self.assertTrue(os.path.isfile(os.path.join(path, "a.txt")))
        self.assertEqual("project/demo", self.runner.emitted[0]["session"])
        self.assertEqual("runner/node-a", self.runner.emitted[0]["source"])

        self.runner.emitted = []
        self.assertTrue(self.handle(request(projectops.EVICT, req_id="r-eeeeeeeeeeee")))
        evicted = self.only("project-evicted")
        self.assertEqual("r-eeeeeeeeeeee", evicted["req_id"])
        self.assertEqual(sha, evicted["sha"])
        self.assertGreater(evicted["freed_bytes"], 0)
        self.assertNotIn("remote", evicted)
        self.assertFalse(os.path.exists(path))

        # idempotent: a missing copy is evicted with nothing freed
        self.runner.emitted = []
        again = request(projectops.EVICT, req_id="r-ffffffffffff")
        self.assertTrue(self.handle(again))
        self.assertEqual(0, self.only("project-evicted")["freed_bytes"])

    def test_the_work_root_of_an_opened_copy_is_private(self):
        self.make_bare()
        self.assertTrue(self.handle(request(projectops.OPEN)))
        self.only("project-opened")
        root = rehydrate.work_root(self.state)
        if os.name != "nt":
            self.assertEqual(0o700, stat.S_IMODE(os.stat(root).st_mode))
        else:
            self.assertIsNone(winacl.owner_only_problem(root), winacl.describe(root))

    def opened_copy(self):
        self.make_bare()
        self.assertTrue(self.handle(request(projectops.OPEN)))
        self.only("project-opened")
        self.runner.emitted = []
        return rehydrate.work_path("demo", "_main", self.state)

    def evicted_branch(self, branch):
        path = self.opened_copy()
        self.git(path, "checkout", "-q", "-b", branch)
        self.git(path, "push", "-q", "-u", "origin", branch)
        self.assertTrue(self.handle(request(projectops.EVICT, req_id="r-444444444444")))
        return self.only("project-evicted")["branch"]

    def test_evicted_reports_a_plain_branch_name(self):
        self.assertEqual("feature/ok", self.evicted_branch("feature/ok"))

    def test_evicted_blanks_a_branch_name_outside_the_pattern(self):
        self.assertEqual("", self.evicted_branch("x+y-\u00e9"))

    def test_opened_blanks_values_outside_the_pattern(self):
        got = {"sha": "not a sha", "created": True, "branch": "x+y"}
        with mock.patch.object(rehydrate, "open_copy", return_value=got):
            self.assertTrue(self.handle(request(projectops.OPEN)))
        opened = self.only("project-opened")
        self.assertEqual(("", ""), (opened["sha"], opened["branch"]))

    def evict_refused(self, path, req_id="r-555555555555", **extra):
        self.runner.emitted = []
        self.assertTrue(self.handle(request(projectops.EVICT, req_id=req_id, **extra)))
        proj = self.only("project-evict-refused")
        self.assertTrue(os.path.isfile(os.path.join(path, "a.txt")))
        return proj

    def record(self):
        return projectops.remote_record_path("demo", "_main", self.state)

    def test_record_is_private_outside_the_copy_and_removed_by_evict(self):
        path = self.opened_copy()
        self.assertEqual(os.path.join(os.path.dirname(path), "._main.remote"), self.record())
        with open(self.record()) as fh:
            self.assertEqual(REMOTE + "\n", fh.read())
        if os.name != "nt":
            self.assertEqual(0o600, stat.S_IMODE(os.stat(self.record()).st_mode))
        self.assertTrue(self.handle(request(projectops.EVICT, req_id="r-666666666666", dry=True)))
        self.assertTrue(os.path.isfile(self.record()))               # a dry run keeps it
        self.runner.emitted = []
        self.assertTrue(self.handle(request(projectops.EVICT, req_id="r-777777777777")))
        self.only("project-evicted")
        self.assertFalse(os.path.exists(self.record()))

    def test_origin_changed_after_open_is_refused(self):
        path = self.opened_copy()
        self.git(path, "remote", "set-url", "origin", "ssh://localhost" + path)
        proj = self.evict_refused(path)
        self.assertEqual(("origin-untrusted", ["origin-untrusted"]), (proj["rule"], proj["rules"]))
        proj = self.evict_refused(path, "r-888888888888", dry=True)
        self.assertEqual(("dry-run", ["origin-untrusted"]), (proj["rule"], proj["rules"]))

    def test_missing_or_bad_record_is_refused(self):
        path = self.opened_copy()
        for i, text in enumerate((None, "", REMOTE, "/tmp/x\n", REMOTE + "\n\n")):
            os.remove(self.record())
            if text is not None:
                with open(self.record(), "w") as fh:
                    fh.write(text)
            self.assertEqual("origin-untrusted", self.evict_refused(path, "r-%012x" % i)["rule"], repr(text))
            self.assertEqual(["origin-untrusted"],
                             self.evict_refused(path, "r-d%011x" % i, dry=True)["rules"], repr(text))
            if text is None:
                open(self.record(), "w").close()

    def write_record_bytes(self, data):
        with open(self.record(), "wb") as fh:
            fh.write(data)

    def test_record_with_a_crlf_ending_is_read_and_allows_evict(self):
        path = self.opened_copy()
        self.write_record_bytes(REMOTE.encode("ascii") + b"\r\n")
        self.assertEqual(REMOTE, projectops._recorded_remote("demo", "_main", self.state))
        self.assertTrue(self.handle(request(projectops.EVICT, req_id="r-999999999999")))
        self.only("project-evicted")
        self.assertFalse(os.path.exists(path))

    def test_record_with_any_other_carriage_return_is_refused(self):
        path = self.opened_copy()
        good = REMOTE.encode("ascii")
        bad = (good + b"\r\n\r\n", good[:5] + b"\r" + good[5:] + b"\n", good + b"\r\r\n", good + b"\r")
        for i, data in enumerate(bad):
            self.write_record_bytes(data)
            self.assertEqual("origin-untrusted", self.evict_refused(path, "r-c%011x" % i)["rule"], repr(data))

    def test_record_that_cannot_be_written_refuses_the_open(self):
        self.make_bare()
        with mock.patch.object(projectops, "write_remote_record", side_effect=OSError("disk full")):
            self.assertTrue(self.handle(request(projectops.OPEN)))
        self.assertEqual("clone-failed", self.only("project-open-refused")["rule"])
        self.assertFalse(os.path.exists(self.record()))

    def test_dirty_copy_is_refused_and_kept(self):
        path = self.opened_copy()
        with open(os.path.join(path, "a.txt"), "w") as fh:
            fh.write("changed\n")
        self.assertTrue(self.handle(request(projectops.EVICT, req_id="r-111111111111")))
        proj = self.only("project-evict-refused")
        self.assertEqual("dirty", proj["rule"])
        self.assertIn("dirty", proj["rules"])
        self.assertEqual("r-111111111111", proj["req_id"])
        with open(os.path.join(path, "a.txt")) as fh:
            self.assertEqual("changed\n", fh.read())

    def test_dry_run_on_clean_copy_removes_nothing(self):
        path = self.opened_copy()
        self.assertTrue(self.handle(request(projectops.EVICT, req_id="r-222222222222", dry=True)))
        proj = self.only("project-evict-refused")
        self.assertEqual({"id": "demo", "name": "_main", "req_id": "r-222222222222", "rule": "dry-run",
                          "rules": [], "dry": True}, proj)
        self.assertTrue(os.path.isfile(os.path.join(path, "a.txt")))

    def test_live_session_inside_blocks_evict(self):
        path = self.opened_copy()
        recs = [{"name": "s", "cwd": os.path.join(path, "sub"), "live": True, "ended_at": 0}]
        with mock.patch.object(projectops.sessions_mod, "list_sessions", return_value=recs):
            self.assertTrue(self.handle(request(projectops.EVICT, req_id="r-333333333333")))
        self.assertEqual("session-live", self.only("project-evict-refused")["rule"])
        self.assertTrue(os.path.isdir(path))


class ConductorSideTest(Base):

    INV = {FP: {"name": "node-a", "labels": {}}}

    def fake_sign(self, ev, keygen=None):
        ev["sig"], ev["sig_pub"], ev["signer"] = "-----BEGIN SSH SIGNATURE-----x", "ssh-ed25519 AAAA", "SHA256:c"
        return ""

    def bus_lines(self):
        try:
            with open(os.environ["GB_BUS"]) as fh:
                return fh.read().splitlines()
        except OSError:
            return []

    def test_request_open_signed_and_appended(self):
        with mock.patch.object(remotesig, "sign_exec", side_effect=self.fake_sign):
            ev = projectops.request_open("demo", "_main", REMOTE, "HEAD", "", "node-a", inventory=self.INV)
        self.assertEqual([], events.validate(ev))
        proj = ev["proj"]
        self.assertRegex(proj["req_id"], r"^r-[0-9a-f]{12}$")
        self.assertEqual({"name": "node-a", "fingerprint": FP}, proj["assignee"])
        self.assertEqual((REMOTE, "HEAD", "", "dispatch"),
                         (proj["remote"], proj["ref"], proj["branch"], proj["requested_by"]))
        self.assertEqual(1, len(self.bus_lines()))
        # the runner accepts what the conductor wrote
        with mock.patch.object(rehydrate, "open_copy",
                               return_value={"sha": "b" * 40, "created": True, "branch": ""}):
            self.assertTrue(self.handle(ev))
        self.assertEqual(proj["req_id"], self.only("project-opened")["req_id"])

    def test_request_evict_dry(self):
        with mock.patch.object(remotesig, "sign_exec", side_effect=self.fake_sign):
            ev = projectops.request_evict("demo", "lane1", "node-a", inventory=self.INV, dry=True)
            plain = projectops.request_evict("demo", "lane1", "node-a", inventory=self.INV)
        self.assertTrue(ev["proj"]["dry"])
        self.assertNotIn("dry", plain["proj"])
        for key in ("remote", "ref", "branch"):
            self.assertNotIn(key, ev["proj"])
        self.assertNotEqual(ev["proj"]["req_id"], plain["proj"]["req_id"])

    def test_unknown_node(self):
        with mock.patch.object(remotesig, "sign_exec", side_effect=self.fake_sign):
            with self.assertRaises(projectops.ProjectOpsError) as caught:
                projectops.request_open("demo", "_main", REMOTE, "HEAD", "", "nobody", inventory=self.INV)
        self.assertEqual("unknown-node", caught.exception.code)
        self.assertEqual([], self.bus_lines())

    def test_unsigned_appends_nothing(self):
        with mock.patch.object(remotesig, "sign_exec", return_value="no ssh-keygen to sign with"), \
                mock.patch.object(projectops, "_log") as logged:
            with self.assertRaises(projectops.ProjectOpsError) as caught:
                projectops.request_evict("demo", "_main", "node-a", inventory=self.INV)
        self.assertEqual("unsigned", caught.exception.code)
        self.assertIn("no ssh-keygen", logged.call_args[0][0])      # the prose stays local
        self.assertEqual([], self.bus_lines())

    def test_bad_request_refused_before_signing(self):
        with mock.patch.object(remotesig, "sign_exec", side_effect=AssertionError("tripwire")):
            for args in (("demo", "..", REMOTE, "HEAD", ""), ("demo", "_main", REMOTE, "-x", ""),
                         ("demo", "_main", "file:///x", "HEAD", ""),
                         ("demo", "_main", "https://s3cret@h/x.git", "HEAD", ""),
                         ("demo", "_main", "ssh://u:s3cret@h/x.git", "HEAD", ""),
                         ("demo", "_main", "https://h/x.git?access_token=SECRET", "HEAD", ""),
                         ("demo", "_main", "https://h/x.git#frag", "HEAD", ""),
                         ("demo", "_main", "https://h/x\x1b.git", "HEAD", ""),
                         ("demo", "_main", "https://h\u00e9.example/x.git", "HEAD", ""),
                         ("demo", "_main", REMOTE + "\n", "HEAD", ""),
                         ("demo", "_main", REMOTE, "HEAD", "main\n")):
                with self.assertRaises(projectops.ProjectOpsError) as caught:
                    projectops.request_open(*args, assignee="node-a", inventory=self.INV)
                self.assertEqual("bad-request", caught.exception.code)


if __name__ == "__main__":
    unittest.main()
