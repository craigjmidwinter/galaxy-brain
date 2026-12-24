"""fix/runner-orphan-after-spawn: no job is left "running" with nothing running it.

THE BUG (live on a Windows runner, two jobs): `claim.record_child` raised after the child was
spawned (its win32 ACL step failed), the exception escaped `Runner.start()` before the job was
put in `self.running`, the batch logged the line undecided, the replay found the claim already
held and skipped it, and a cancel for it was parked unverified. Only a daemon restart's
`reconcile()` could clear it. These tests pin each half of the fix:

* `AfterSpawn` — any failure after a successful spawn leaves the job either REGISTERED (poll and
  completion own it, the failure is a warning) or FAILED with its process tree killed;
* `ReplayReconciles` — a replayed `job-queued` that finds a held claim with nothing running
  decides it in place, as startup reconciliation would, and leaves a concurrent daemon's alone;
* `CancelFromTheClaim` — a cancel for a claimed job not in `self.running` fails it from its
  claim (killing a live recorded child's tree) instead of parking it;
* `JobObjectsAndTaskkill` — the win32 Job Object calls and the `taskkill` argv, driven with
  fakes, because a POSIX box cannot make them;
* `LingeringGrandchild` — a child the job's script leaves behind does not hold the job
  "running": completion keys on the script's own exit, and output goes to a file;
* `ListenerBeforeReconcile` — startup binds the port before reconcile runs any ACL helper;
* `DoneRecordCannotBeWritten` — a done record whose protected write fails is held in memory,
  named on the bus and retried with backoff, never written unprotected;
* `AclErrorTextIsDiagnosable` — the ACL error text carries the helper's rc and first stderr line;
* `TriStateLiveness`, `UnknownIsKeptNotFailed` — a timeout or error is UNKNOWN, and a job is kept
  on UNKNOWN, never failed; `AdoptedCancelVerifiesIdentity` — after a restart, cancel is
  `taskkill /T /F /PID`, only once the pid and start time match the claim.

Real POSIX processes in the test's scratch dir (`FABRIC_STATE` is a `mkdtemp`), never ~/.fabric.
"""
from __future__ import annotations

import errno
import os
import sys
import time
import unittest
from unittest import mock

from galaxybrain import claim, events, ids, proc, runner as runner_mod
from galaxybrain import spec as spec_mod

try:
    from . import test_runner as tr
except ImportError:                                     # run with `-s tests`
    import test_runner as tr


def _gone(pid):
    """True when `pid` no longer runs: absent, or a zombie (dead, only not yet reaped)."""
    try:
        with open("/proc/%d/stat" % pid, "r") as f:
            stat = f.read()
        return stat[stat.rindex(")") + 2] == "Z"
    except (OSError, ValueError, IndexError):
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _wait_gone(pid, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _gone(pid):
            return True
        time.sleep(0.05)
    return _gone(pid)


def _kill_quietly(pid):
    try:
        os.kill(pid, 9)
    except OSError:
        pass


@unittest.skipIf(os.name == "nt", "POSIX process groups and /proc; the win32 calls are faked below")
class OrphanTestCase(tr.RunnerTestCase):
    def family_argv(self, pidfile, then="sleep", seconds=30, artifact=False):
        """A child that starts a grandchild (writing its pid to `pidfile`), then sleeps or exits.

        The grandchild inherits the child's stdout, i.e. the job log, which is exactly what an
        agent's tool subprocess does.
        """
        code = ("import subprocess,sys,time\n"
                "g=subprocess.Popen([sys.executable,'-c','import time; time.sleep(%d)'])\n"
                "open(%r,'w').write(str(g.pid))\n" % (seconds * 2, pidfile))
        if artifact:
            code += "open('out.txt','w').write('done')\n"
        if then == "sleep":
            code += "time.sleep(%d)\n" % seconds
        return [sys.executable, "-c", code]

    def read_pid(self, pidfile, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with open(pidfile) as f:
                    text = f.read().strip()
                if text:
                    pid = int(text)
                    self.addCleanup(_kill_quietly, pid)
                    return pid
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        self.fail("the grandchild never wrote its pid to %s" % pidfile)

    def queued_job(self, **overrides):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha, **overrides)
        self.queue(spec)
        return spec

    def held_claim(self, spec, instance, with_child=None):
        """A claim exactly as `handle_queued` writes it, made by daemon `instance`.

        `with_child`, when given, is an argv spawned NOW (in this process, so its Popen is in
        `proc._SPAWNED`, as it is for the daemon's own orphan) and recorded in the sidecar.
        """
        job_id = spec["job_id"]
        worktree = claim.worktree_path(job_id)
        os.makedirs(worktree, exist_ok=True)
        runner_mod.write_json_private(runner_mod.api.spec_path(job_id), spec)
        self.assertTrue(claim.claim(job_id, {
            "job_id": job_id, "pid": None, "pid_start": "", "started_at": ids.now() - 5,
            "worktree": worktree, "assignee": {"name": tr.RUNNER, "fingerprint": tr.FP},
            "spec_sha256": spec_mod.parse(spec).sha256(), "runner_instance": instance}))
        if with_child is None:
            return None, None
        pid, pid_start = proc.spawn_to_file(with_child, worktree, dict(os.environ),
                                           claim.log_path(job_id))
        self._children.append(pid)
        self.assertTrue(claim.record_child(job_id, pid, pid_start))
        return pid, pid_start


class AfterSpawn(OrphanTestCase):
    def test_record_child_acl_failure_kills_the_whole_tree_and_fails_the_job(self):
        """The live bug's exact trigger. Fail closed: a job whose records cannot be made
        owner-only does not keep running, and its grandchildren die with it."""
        pidfile = os.path.join(self.tmp, "gc.pid")
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.family_argv(pidfile))
        spawned = []
        real_spawn = proc.spawn_to_file

        def spawn_and_note(*a, **k):
            pid, start = real_spawn(*a, **k)
            spawned.append(pid)
            self._children.append(pid)
            return pid, start

        def acl_fails(*_a, **_k):
            grandchild = self.read_pid(pidfile)   # the tree exists before the failure is raised
            spawned.append(grandchild)
            raise claim.ChildRecordUnprotected("could not protect Windows child-record ACL")

        with mock.patch.object(proc, "spawn_to_file", spawn_and_note), \
                mock.patch.object(claim, "record_child", acl_fails):
            report = daemon.run_once()

        self.assertEqual(1, report["handled"], "the line was decided, not left undecided")
        self.assertNotIn(job_id, daemon.running)
        self.assertEqual(["job-queued", "job-failed"], self.states_for(job_id),
                         "no job-claimed/job-running for a job that never got its record")
        failed = self.event_for(job_id, "job-failed")["job"]
        self.assertEqual("child record unprotected", failed["reason"])
        self.assertIn("ACL", failed["detail"])
        self.assertIn(failed["evidence"]["kill_stage"],
                      (runner_mod.KILL_STAGE_GRACEFUL, runner_mod.KILL_STAGE_FORCEFUL))
        self.assertEqual("failed", claim.read_done(job_id)["outcome"])
        child, grandchild = spawned
        self.assertTrue(_wait_gone(child), "the job's process survived the abort")
        self.assertTrue(_wait_gone(grandchild), "the grandchild survived: not a TREE kill")

        daemon.tick()                                       # a replay changes nothing
        self.assertEqual(["job-queued", "job-failed"], self.states_for(job_id))

    def test_any_other_record_child_error_also_fails_closed(self):
        """A sidecar that could not be written means the child is unidentifiable after any
        restart, so it is not left running either; the reason names the difference."""
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.sleeper_argv(30))
        full = OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(claim, "record_child", side_effect=full):
            daemon.run_once()
        self.assertNotIn(job_id, daemon.running)
        failed = self.event_for(job_id, "job-failed")["job"]
        self.assertEqual("child record failed", failed["reason"])
        self.assertIn("No space left", failed["detail"])
        pid = failed["evidence"]["pid"]
        self._children.append(pid)
        self.assertTrue(_wait_gone(pid))

    def test_a_bookkeeping_failure_after_registration_keeps_the_job_and_completes_it(self):
        """Outcome (a): the emit of job-claimed raises, the job is already registered, so poll
        still finishes it with exactly one result, and the failure is a warning."""
        spec = self.queued_job()
        job_id = spec["job_id"]

        class EmitFailsOnce(runner_mod.Runner):
            broke = []

            def emit(self, ev):
                if ev.get("state") == "job-claimed" and not self.broke:
                    self.broke.append(1)
                    raise OSError(errno.EIO, "bus append failed")
                return runner_mod.Runner.emit(self, ev)

        daemon = EmitFailsOnce(**self._runner_kwargs(self.writer_argv("kept", delay=0.3)))
        self.addCleanup(daemon.stop.set)
        report = daemon.run_once()
        self.assertEqual(1, report["handled"])
        self.assertIn(job_id, daemon.running, "registered before the bookkeeping ran")
        self.track(daemon, job_id)
        warnings = daemon.running[job_id]["warnings"]
        self.assertTrue(any("bookkeeping failed" in w for w in warnings), warnings)
        self.drain(daemon, job_id)
        self.assertEqual("job-done", self.states_for(job_id)[-1])
        self.assertEqual("done", claim.read_done(job_id)["outcome"])

    def test_no_job_object_is_a_warning_and_the_job_runs(self):
        """Outcome (a): only the Job Object is missing (the files are protected), and cancel
        has a fallback, so the job runs and says so."""
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.writer_argv("ran", delay=0.2))
        with mock.patch.object(proc, "job_object_problem",
                               lambda pid: "AssignProcessToJobObject failed (error 5)"):
            daemon.run_once()
        self.track(daemon, job_id)
        running = self.event_for(job_id, "job-running")["job"]
        self.assertTrue(any("taskkill /T /F /PID" in w for w in running["warnings"]))
        self.drain(daemon, job_id)
        self.assertEqual("job-done", self.states_for(job_id)[-1])

    def _runner_kwargs(self, argv):
        kwargs = {"identity": {"fingerprint": tr.FP}, "name": tr.RUNNER, "bind": "127.0.0.1",
                  "conductor": {"name": "conductor",
                                "fingerprint": tr.transport.ensure_identity()["fingerprint"]},
                  "fetch": lambda offset: tr.bus.read_from(offset),
                  "argv_for": lambda spec, worktree: list(argv)}
        return kwargs


class ReplayReconciles(OrphanTestCase):
    def test_a_replayed_line_fails_a_held_claim_with_no_child_record(self):
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.writer_argv())
        self.held_claim(spec, daemon.instance_id)            # this instance's own orphan
        daemon.tick()                                         # NOT run_once: no startup pass
        self.assertNotIn(job_id, daemon.running)
        failed = self.event_for(job_id, "job-failed")["job"]
        self.assertEqual("process gone at reconciliation", failed["reason"])
        self.assertIn("can never be verified", failed["detail"])
        self.assertEqual("failed", claim.read_done(job_id)["outcome"])
        self.assertEqual(["job-queued", "job-failed"], self.states_for(job_id),
                         "no second attempt: nothing was spawned for the replay")

    def test_a_replayed_line_adopts_a_held_claim_whose_child_is_alive(self):
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.sleeper_argv(30))
        pid, _start = self.held_claim(spec, daemon.instance_id,
                                      with_child=self.writer_argv("adopted", delay=0.5))
        daemon.tick()
        self.assertIn(job_id, daemon.running)
        self.assertTrue(daemon.running[job_id]["adopted"])
        self.assertEqual(pid, daemon.running[job_id]["pid"])
        self.drain(daemon, job_id)
        done = self.event_for(job_id, "job-done")["job"]
        self.assertEqual(0, done["exit_code"], "its own orphan still has a Popen: a real code")
        self.assertEqual(["job-queued", "job-done"], self.states_for(job_id))

    def test_a_claim_from_a_concurrent_daemon_instance_is_left_alone(self):
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.writer_argv())
        self.held_claim(spec, "99999-0123456789ab")
        daemon.tick()
        self.assertEqual(["job-queued"], self.states_for(job_id))
        self.assertFalse(claim.has_done(job_id))

    def test_a_pre_fix_claim_with_no_instance_is_reconciled(self):
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.writer_argv())
        self.held_claim(spec, None)
        daemon.tick()
        self.assertEqual("failed", claim.read_done(job_id)["outcome"])

    def test_a_replay_of_a_running_job_changes_nothing(self):
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.sleeper_argv(30))
        daemon.run_once()
        self.track(daemon, job_id)
        tr.bus.write_cursor(daemon.cursor_path(), 0)          # replay the bus from byte 0
        daemon.tick()
        self.assertIn(job_id, daemon.running)
        self.assertEqual(["job-queued", "job-claimed", "job-running"], self.states_for(job_id))


class CancelFromTheClaim(OrphanTestCase):
    def test_a_cancel_for_a_claimed_job_with_no_child_fails_it_and_is_not_parked(self):
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.writer_argv())
        self.held_claim(spec, daemon.instance_id)
        tr.bus.write_cursor(daemon.cursor_path(),
                            os.path.getsize(os.environ["FABRIC_BUS"]))   # past the queue line
        self.cancel(job_id)
        daemon.tick()
        self.assertNotIn(job_id, daemon._pending_cancels, "parked unverified")
        failed = self.event_for(job_id, "job-failed")["job"]
        self.assertEqual("cancelled", failed["reason"])
        self.assertEqual("failed", claim.read_done(job_id)["outcome"])

    def test_a_cancel_for_a_claimed_job_with_a_live_child_kills_its_tree(self):
        pidfile = os.path.join(self.tmp, "gc.pid")
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.writer_argv())
        pid, _start = self.held_claim(spec, daemon.instance_id,
                                      with_child=self.family_argv(pidfile))
        grandchild = self.read_pid(pidfile)
        tr.bus.write_cursor(daemon.cursor_path(), os.path.getsize(os.environ["FABRIC_BUS"]))
        self.cancel(job_id)
        daemon.tick()
        self.drain(daemon, job_id)
        self.assertEqual("job-cancelled", self.states_for(job_id)[-1])
        self.assertEqual("cancelled", claim.read_done(job_id)["outcome"])
        self.assertTrue(_wait_gone(pid))
        self.assertTrue(_wait_gone(grandchild), "the recorded child's TREE must die")

    def test_an_unsigned_cancel_for_a_claimed_job_stops_nothing(self):
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.writer_argv())
        self.held_claim(spec, daemon.instance_id)
        ev = events.job_event("job-cancel-requested", job_id, {"job_id": job_id},
                              "cancel requested", "conductor")        # never signed
        self.assertFalse(daemon.handle_cancel(ev))
        self.assertFalse(claim.has_done(job_id))


class _K32(object):
    """kernel32, faked: records every call and answers from a script."""

    def __init__(self, assign_ok=True, set_ok=True, create=0x1234):
        self.calls = []
        self.assign_ok, self.set_ok, self.create = assign_ok, set_ok, create

    def CreateJobObjectW(self, attrs, name):                  # noqa: N802 (the Win32 name)
        self.calls.append(("CreateJobObjectW", attrs, name))
        return self.create

    def SetInformationJobObject(self, job, klass, info, size):  # noqa: N802
        struct = getattr(info, "_obj", None)
        self.calls.append(("SetInformationJobObject", job, klass,
                           struct.BasicLimitInformation.LimitFlags if struct is not None else None,
                           size))
        return 1 if self.set_ok else 0

    def AssignProcessToJobObject(self, job, handle):           # noqa: N802
        self.calls.append(("AssignProcessToJobObject", job, handle))
        return 1 if self.assign_ok else 0

    def TerminateJobObject(self, job, code):                   # noqa: N802
        self.calls.append(("TerminateJobObject", job, code))
        return 1

    def CloseHandle(self, handle):                              # noqa: N802
        self.calls.append(("CloseHandle", handle))
        return 1


class _Child(object):
    def __init__(self, pid=4343, handle=0x99):
        self.pid, self._handle, self.returncode = pid, handle, None


class JobObjectsAndTaskkill(unittest.TestCase):
    def tearDown(self):
        for pid in (4343, 4344):
            proc._JOBS.pop(pid, None)
            proc._JOB_PROBLEMS.pop(pid, None)
            proc._SPAWNED.pop(pid, None)

    def test_the_child_goes_into_a_job_with_no_kill_on_close(self):
        """A gbd exit must NOT kill running jobs (adoption across a restart is relied on): the
        job is a grouping for cancel only, never KILL_ON_JOB_CLOSE, and has no limits at all."""
        k32 = _K32()
        job, problem = proc.assign_job_object(_Child(), kernel32=k32)
        self.assertEqual((0x1234, ""), (job, problem))
        self.assertEqual(0, proc.JOB_OBJECT_LIMIT_FLAGS & proc.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
        self.assertEqual(0x2000, proc.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
        set_calls = [c for c in k32.calls if c[0] == "SetInformationJobObject"]
        self.assertEqual([], [c for c in set_calls if c[3] and c[3] & 0x2000],
                         "KILL_ON_JOB_CLOSE was set on the job")
        self.assertEqual([
            ("CreateJobObjectW", None, None),
            ("AssignProcessToJobObject", 0x1234, 0x99),
        ], k32.calls)
        self.assertTrue(proc.release_job_object(4343) is False, "nothing registered for 4343 here")

    def test_a_failed_assignment_closes_the_job_and_reports_why(self):
        k32 = _K32(assign_ok=False)
        job, problem = proc.assign_job_object(_Child(), kernel32=k32)
        self.assertIsNone(job)
        self.assertIn("AssignProcessToJobObject failed", problem)
        self.assertEqual(("CloseHandle", 0x1234), k32.calls[-1])

    def test_without_kernel32_assignment_is_a_problem_not_an_exception(self):
        job, problem = proc.assign_job_object(_Child(), kernel32=None) if os.name != "nt" \
            else (None, "skipped on win32")
        self.assertIsNone(job)
        self.assertTrue(problem)

    def test_spawn_registers_the_job_and_cancel_and_release_use_it(self):
        log = os.path.join(self._tmp(), "job.log")
        k32 = _K32()

        def factory(argv, **kwargs):
            return _Child()

        pid, _start = proc.spawn_to_file(
            ["claude.exe", "-p", "hi"], os.path.dirname(log), {}, log, platform="win32",
            popen_factory=factory, win32_reader=lambda p: "2026-12-10T00:00:00.0000000Z",
            win32_acl=lambda path: True,
            job_object_fn=lambda child: proc.assign_job_object(child, kernel32=k32))
        self.assertTrue(proc.has_job_object(pid))
        self.assertEqual("", proc.job_object_problem(pid))
        self.assertTrue(proc.terminate_job_object(pid, kernel32=k32))
        self.assertEqual(("TerminateJobObject", 0x1234, proc.JOB_OBJECT_TERMINATE_EXIT_CODE),
                         k32.calls[-1])
        self.assertTrue(proc.release_job_object(pid, kernel32=k32))
        self.assertEqual(("CloseHandle", 0x1234), k32.calls[-1])
        self.assertFalse(proc.has_job_object(pid))
        self.assertFalse(proc.terminate_job_object(pid, kernel32=k32), "released: no job left")

    def test_a_failed_assignment_at_spawn_is_recorded_and_the_child_kept(self):
        log = os.path.join(self._tmp(), "job.log")
        pid, _start = proc.spawn_to_file(
            ["claude.exe"], os.path.dirname(log), {}, log, platform="win32",
            popen_factory=lambda argv, **kw: _Child(pid=4344),
            win32_reader=lambda p: "2026-12-10T00:00:00.0000000Z", win32_acl=lambda path: True,
            job_object_fn=lambda child: (None, "AssignProcessToJobObject failed (error 5)"))
        self.assertEqual(4344, pid)
        self.assertIn(4344, proc._SPAWNED)
        self.assertFalse(proc.has_job_object(pid))
        self.assertIn("error 5", proc.job_object_problem(pid))

    def test_cancel_prefers_the_job_object_over_taskkill(self):
        child = tr.FakeChild()
        killed = []

        def job_kill(pid):
            killed.append(pid)
            child.die(1)
            return True

        result = runner_mod.kill_windows(
            4242, popen=child, grace_s=0.0, signal_fn=lambda pid, sig: None,
            tree_kill_fn=lambda pid: self.fail("taskkill must not run when the job object worked"),
            job_kill_fn=job_kill, sleep_fn=lambda s: None, clock_fn=tr._ticker())
        self.assertEqual([4242], killed)
        self.assertEqual(runner_mod.KILL_STAGE_FORCEFUL, result["stage"])
        self.assertEqual("TerminateJobObject", result["signal"])

    def test_without_a_job_cancel_falls_back_to_taskkill_by_pid(self):
        child = tr.FakeChild()
        argvs = []

        def runner(argv, timeout_s):
            argvs.append((list(argv), timeout_s))
            child.die(1)
            return 0, "SUCCESS: The process with PID 4242 (child process of PID 1000) has been terminated.\r\n"

        result = runner_mod.kill_windows(
            4242, popen=child, grace_s=0.0, signal_fn=lambda pid, sig: None,
            tree_kill_fn=lambda pid: proc.taskkill_tree(pid, runner=runner),
            job_kill_fn=lambda pid: False, sleep_fn=lambda s: None, clock_fn=tr._ticker())
        self.assertEqual([(["taskkill.exe", "/T", "/F", "/PID", "4242"], proc.TASKKILL_TIMEOUT_S)],
                         argvs)
        self.assertNotIn("/IM", argvs[0][0], "never by image name")
        self.assertEqual([4242], result["terminated_pids"])

    def test_the_default_job_kill_finds_no_job_for_an_unknown_pid(self):
        self.assertFalse(proc.terminate_job_object(987654, kernel32=_K32()))

    def _tmp(self):
        import tempfile
        import shutil
        path = tempfile.mkdtemp(prefix="fabric-jobobj-")
        self.addCleanup(shutil.rmtree, path, True)
        return path


class LingeringGrandchild(OrphanTestCase):
    def test_a_grandchild_that_outlives_the_script_does_not_hold_the_job_running(self):
        """Completion keys on the script's own exit, and the log is a regular file, not a pipe,
        so a grandchild still holding the log open cannot keep the job "running"."""
        pidfile = os.path.join(self.tmp, "gc.pid")
        spec = self.queued_job()
        job_id = spec["job_id"]
        daemon = self.make_runner(argv=self.family_argv(pidfile, then="exit", seconds=30,
                                                        artifact=True))
        started = time.time()
        daemon.run_once()
        self.track(daemon, job_id)
        grandchild = self.read_pid(pidfile)
        self.drain(daemon, job_id, timeout=15.0)
        self.assertLess(time.time() - started, 15.0)
        self.assertEqual("job-done", self.states_for(job_id)[-1])
        self.assertFalse(_gone(grandchild),
                         "the grandchild must still be alive, or this test proves nothing")


class ListenerBeforeReconcile(OrphanTestCase):
    """Scope update after the 2026-12-10 Windows-runner restart: startup reconcile ran the failing
    win32 ACL helper (20 s timeout per path) BEFORE the bind, and 8787 stayed closed ~100 s."""

    def test_the_port_is_bound_before_any_acl_helper_call_at_startup(self):
        import socket
        import threading
        job_id = ids.new_job_id()
        self.assertTrue(claim.claim(job_id, {
            "job_id": job_id, "pid": tr.dead_pid(), "pid_start": "1234567",
            "started_at": ids.now() - 60, "worktree": "", "assignee": {"name": tr.RUNNER},
            "spec_sha256": "0" * 64}))                    # an undecided claim: reconcile must write
        daemon = self.make_runner(argv=self.writer_argv(), port=0)
        calls = []
        called = threading.Event()

        def slow_acl_helper(path, *a, **k):
            bound = daemon._httpd is not None
            listening = False
            if bound:
                try:
                    socket.create_connection(("127.0.0.1", daemon.port), timeout=2).close()
                    listening = True
                except OSError:
                    pass
            calls.append((os.path.basename(str(path)), bound, listening))
            called.set()
            time.sleep(0.3)                               # the helper is slow; the port must not wait
            return True

        with mock.patch.object(claim, "_acl_applies", lambda: True), \
                mock.patch.object(proc, "restrict_windows_acl", slow_acl_helper):
            thread = threading.Thread(target=daemon.run_forever, daemon=True)
            thread.start()
            self.assertTrue(called.wait(20), "reconcile never reached the ACL helper")
            deadline = time.time() + 20
            while not claim.has_done(job_id) and time.time() < deadline:
                time.sleep(0.05)
            daemon.stop.set()
            thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertTrue(calls)
        self.assertEqual([], [c for c in calls if not (c[1] and c[2])],
                         "an ACL helper call ran before the port was bound and listening: %r" % calls)
        self.assertEqual("failed", claim.read_done(job_id)["outcome"], "reconcile still ran")


class DoneRecordCannotBeWritten(OrphanTestCase):
    """Scope update: the live bef58a stayed "running" because its failure record hit the same
    ACL error. Fail closed: held in memory, named on the bus, retried with backoff, never
    written unprotected."""

    def test_a_failed_done_write_is_announced_held_and_retried_with_backoff(self):
        job_id = ids.new_job_id()
        self.assertTrue(claim.claim(job_id, {
            "job_id": job_id, "pid": tr.dead_pid(), "pid_start": "1234567",
            "started_at": ids.now() - 60, "worktree": "", "assignee": {"name": tr.RUNNER},
            "spec_sha256": "0" * 64, "runner_instance": None}))
        daemon = self.make_runner(argv=self.writer_argv())
        clock = {"t": 1000.0}
        daemon._clock = lambda: clock["t"]
        real_write = claim.write_done
        attempts = []
        acl_error = ("could not protect temporary Windows done-record ACL "
                     "(rc=5, stderr: icacls: Access is denied.)")

        def failing_twice(jid, record):
            attempts.append(dict(record))
            if len(attempts) <= 2:
                raise OSError(acl_error)
            return real_write(jid, record)

        with mock.patch.object(claim, "write_done", failing_twice):
            daemon.reconcile()
            failed = self.event_for(job_id, "job-failed")["job"]
            self.assertIn("rc=5", failed["done_record_error"], "the bus names the ACL error")
            self.assertFalse(claim.has_done(job_id), "nothing was written unprotected")
            self.assertIn(job_id, daemon._pending_done)
            self.assertIsNone(daemon.reconcile_held_claim(job_id, "replay"),
                              "a held outcome is not re-decided")

            self.assertEqual([], daemon.retry_pending_done(), "inside the backoff: no retry")
            self.assertEqual(1, len(attempts))
            clock["t"] += runner_mod.DONE_RETRY_BASE_S
            self.assertEqual([], daemon.retry_pending_done())         # second failure
            self.assertEqual(2, daemon._pending_done[job_id]["attempts"])
            clock["t"] += runner_mod.DONE_RETRY_BASE_S                 # backoff doubled: not yet
            self.assertEqual([], daemon.retry_pending_done())
            self.assertEqual(2, len(attempts))
            clock["t"] += runner_mod.DONE_RETRY_BASE_S
            self.assertEqual([job_id], daemon.retry_pending_done())    # the protected write lands
        self.assertEqual("failed", claim.read_done(job_id)["outcome"])
        self.assertNotIn(job_id, daemon._pending_done)
        self.assertEqual(attempts[0], attempts[-1], "the same record, retried as it was")
        self.assertEqual(["job-failed"], self.states_for(job_id), "exactly one outcome on the bus")

    def test_the_backoff_doubles_and_is_capped(self):
        self.assertEqual([5, 10, 20, 40, 80, 160, 300, 300],
                         [runner_mod._done_backoff(n) for n in range(1, 9)])


class AclErrorTextIsDiagnosable(unittest.TestCase):
    """The helper's verdict is still a boolean; its reason (timeout, rc and meaning, access
    denied, first stderr line) reaches the caller's error text and, capped, the daemon's stderr."""

    def setUp(self):
        proc.forget_verified_dirs()
        self.addCleanup(proc.forget_verified_dirs)

    def test_rc_meaning_access_denied_and_first_stderr_line(self):
        class Done(object):
            returncode = 5
            stdout = b""
            stderr = b"\r\nicacls: Access is denied.\r\nsecond line\r\n"
        with mock.patch.object(sys, "stderr") as err:
            self.assertFalse(proc.restrict_windows_acl("C:/x/y", runner=lambda argv, **kw: Done()))
        self.assertEqual(" (rc=5: an untrusted ACE remains; access denied; "
                         "stderr: icacls: Access is denied.)", proc.acl_error_detail())
        logged = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("gb acl: could not protect C:/x/y", logged)
        self.assertIn("second line", logged, "the capped stderr goes to the error log")

    def test_a_timeout_is_named(self):
        import subprocess

        def times_out(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        with mock.patch.object(sys, "stderr"):
            self.assertFalse(proc.restrict_windows_acl("C:/x/y", runner=times_out))
        self.assertIn("timeout after %ss" % proc.WIN32_ACL_TIMEOUT_S, proc.acl_error_detail())

    def test_success_clears_it_and_the_argv_is_unchanged(self):
        seen = {}

        class Ok(object):
            returncode = 0
            stdout = b""
            stderr = b""

        def ok(argv, **kw):
            seen["argv"], seen["kw"] = argv, kw
            return Ok()
        self.assertTrue(proc.restrict_windows_acl("C:/x/y", runner=ok))
        self.assertEqual("", proc.acl_error_detail())
        self.assertEqual([proc.POWERSHELL, "-NoProfile", "-NonInteractive", "-Command"],
                         seen["argv"][:4])
        self.assertEqual(proc.WIN32_ACL_TIMEOUT_S, seen["kw"]["timeout"])


class ParentProtectedOnce(unittest.TestCase):
    """The 2026-12-10 slowdown: every protected write re-applied `.fabric\\jobs`'s inheritable
    ACL, which Windows re-propagates through every job's worktree. N writes into one directory
    must protect it once and afterwards only READ it, and a wrong ACL must still fail closed."""

    ME = b"S-1-5-21-1111111111-2222222222-3333333333-1001"

    def setUp(self):
        proc.forget_verified_dirs()
        self.addCleanup(proc.forget_verified_dirs)
        self.scripts = []
        self.codes = []

    def helper(self, argv, **kw):
        script = argv[-1]
        self.scripts.append(script)
        code = self.codes.pop(0) if self.codes else 0
        return type("R", (), {"returncode": code, "stdout": self.ME if code == 0 else b"",
                              "stderr": b""})()

    @staticmethod
    def parent_part(script):
        return script[script.index("$parent=Split-Path"):script.index("if(Test-Path -LiteralPath $p")]

    def test_n_writes_into_one_directory_protect_the_parent_once(self):
        n = 25
        for i in range(n):
            self.assertTrue(proc.restrict_windows_acl(r"C:\fabric\jobs\job%d.done" % i,
                                                      runner=self.helper))
        applying = [s for s in self.scripts if "Protect-Path $parent" in self.parent_part(s)]
        checking = [s for s in self.scripts if "{exit 7}" in self.parent_part(s)]
        self.assertEqual(1, len(applying), "the parent may be (re)protected once, not %d times" % n)
        self.assertEqual(n - 1, len(checking), "afterwards it is only read and compared")
        for script in checking:
            self.assertNotIn("Grant-Trusted $parent", script)
            self.assertNotIn("Protect-Path $parent", script)
            self.assertIn("} else { Protect-Path $p }", script, "each FILE still gets its own ACL")

    def test_a_cached_parent_found_wrong_fails_closed_then_is_rechecked(self):
        self.assertTrue(proc.restrict_windows_acl(r"C:\fabric\jobs\a.done", runner=self.helper))
        self.codes = [7]
        with mock.patch.object(sys, "stderr"):
            self.assertFalse(proc.restrict_windows_acl(r"C:\fabric\jobs\b.done",
                                                       runner=self.helper))
        self.assertIn("rc=7", proc.acl_error_detail())
        self.assertTrue(proc.restrict_windows_acl(r"C:\fabric\jobs\c.done", runner=self.helper))
        self.assertIn("Protect-Path $parent", self.parent_part(self.scripts[-1]),
                      "after a failed check the next write re-checks and may repair once")

    def test_a_different_directory_is_protected_on_its_own_first_use(self):
        proc.restrict_windows_acl(r"C:\fabric\jobs\a.done", runner=self.helper)
        proc.restrict_windows_acl(r"C:\fabric\specs\a.json", runner=self.helper)
        self.assertIn("Protect-Path $parent", self.parent_part(self.scripts[-1]))

    def test_no_sid_reported_means_no_cache(self):
        def silent(argv, **kw):
            self.scripts.append(argv[-1])
            return type("R", (), {"returncode": 0, "stdout": b"", "stderr": b""})()
        for i in range(3):
            proc.restrict_windows_acl(r"C:\fabric\jobs\%d" % i, runner=silent)
        self.assertEqual(3, sum("Protect-Path $parent" in self.parent_part(s) for s in self.scripts))

    def test_the_read_only_check_is_protect_paths_postcondition(self):
        script = proc.windows_acl_script(r"C:\fabric\jobs\a.done")
        check = script[script.index("function Test-Protected"):script.index("$parent=Split-Path")]
        self.assertNotIn("icacls", check, "the check writes nothing")
        for needed in ("AreAccessRulesProtected", "$trusted -notcontains $o",
                       "(Get-Untrusted $t).Count -ne 0", "FullControl", "-band 3) -eq 3"):
            self.assertIn(needed, check)

    def test_the_claim_error_carries_the_detail(self):
        import tempfile
        import shutil
        tmp = tempfile.mkdtemp(prefix="fabric-aclmsg-")
        self.addCleanup(shutil.rmtree, tmp, True)
        saved = {k: os.environ.get(k) for k in ("GB_STATE", "FABRIC_STATE")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        os.environ["GB_STATE"] = os.environ["FABRIC_STATE"] = tmp

        class Denied(object):
            returncode = 5
            stderr = b"Access is denied."
        real = proc.restrict_windows_acl
        with mock.patch.object(claim, "_acl_applies", lambda: True), \
                mock.patch.object(proc, "restrict_windows_acl",
                                  lambda path, **k: real(path, runner=lambda argv, **kw: Denied())):
            with self.assertRaises(OSError) as ctx, mock.patch.object(sys, "stderr"):
                claim.write_done("20261210-000000-abcdef", {"outcome": "failed"})
        self.assertIn("done-record ACL (rc=5: an untrusted ACE remains; access denied; "
                      "stderr: Access is denied.)", str(ctx.exception))
        self.assertFalse(claim.has_done("20261210-000000-abcdef"), "never written unprotected")


class _K32Query(object):
    """kernel32's process-query calls, faked: `procs` {pid: (exit_code, (low, high))}; any other
    pid fails OpenProcess with `error` (87 = no such process, 5 = access denied)."""

    def __init__(self, procs, error=87):
        self.procs, self.error, self.closed = procs, error, []

    def OpenProcess(self, access, inherit, pid):              # noqa: N802
        self.last = 0 if pid in self.procs else self.error
        return (1000 + pid) if pid in self.procs else 0

    def get_last_error(self):
        return self.last

    def GetExitCodeProcess(self, handle, code):               # noqa: N802
        code._obj.value = self.procs[handle - 1000][0]
        return 1

    def GetProcessTimes(self, handle, created, exited, kernel, user):  # noqa: N802
        low, high = self.procs[handle - 1000][1]
        created._obj.dwLowDateTime, created._obj.dwHighDateTime = low, high
        return 1

    def CloseHandle(self, handle):                             # noqa: N802
        self.closed.append(handle)
        return 1


class TriStateLiveness(unittest.TestCase):
    """Only a DEFINITIVE "no such process" is gone; a timeout or an error is UNKNOWN."""

    FT = (0x5A6B7C80, 0x01DB4A3E)      # a 2024 FILETIME

    def test_kernel32_says_gone_alive_or_unknown(self):
        k32 = _K32Query({10: (proc.STILL_ACTIVE, self.FT), 11: (0, self.FT)})
        start = proc.starttime_from_filetime(*self.FT)
        self.assertTrue(start)
        self.assertEqual((proc.PID_ALIVE, start), proc.win32_native_pid_state(10, kernel32=k32))
        self.assertEqual((proc.PID_GONE, ""), proc.win32_native_pid_state(11, kernel32=k32),
                         "an exited process whose object is still referenced is gone")
        self.assertEqual((proc.PID_GONE, ""), proc.win32_native_pid_state(12, kernel32=k32),
                         "ERROR_INVALID_PARAMETER: no such process")
        self.assertEqual([1010, 1011], k32.closed, "every opened handle is closed")
        denied = _K32Query({}, error=5)
        self.assertEqual((proc.PID_UNKNOWN, ""), proc.win32_native_pid_state(12, kernel32=denied),
                         "access denied means it exists: unknown, never gone")

    def test_a_powershell_timeout_is_unknown_not_gone(self):
        for native in (lambda pid: None, lambda pid: (proc.PID_UNKNOWN, "")):
            state = proc.pid_state(4242, platform="win32", win32_native=native,
                                   win32_reader=lambda pid: "")       # what a timeout returns
            self.assertEqual((proc.PID_UNKNOWN, ""), state)
        self.assertEqual(proc.PID_UNKNOWN, proc.alive_state(
            4242, "20261210T000000.000000Z", state_reader=lambda pid: (proc.PID_UNKNOWN, "")))

    def test_alive_gone_and_reused(self):
        want = "20261210T000000.000000Z"
        self.assertEqual(proc.PID_ALIVE, proc.alive_state(1, want, lambda p: (proc.PID_ALIVE, want)))
        self.assertEqual(proc.PID_GONE, proc.alive_state(
            1, want, lambda p: (proc.PID_ALIVE, "20261210T000001.000000Z")), "a reused pid")
        self.assertEqual(proc.PID_GONE, proc.alive_state(1, want, lambda p: (proc.PID_GONE, "")))

    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc")
    def test_linux_a_really_exited_pid_is_gone_and_a_live_one_alive(self):
        self.assertEqual(proc.PID_GONE, proc.pid_state(tr.dead_pid())[0])
        state, start = proc.pid_state(os.getpid())
        self.assertEqual(proc.PID_ALIVE, state)
        self.assertEqual(start, proc.pid_start(os.getpid()))


class UnknownIsKeptNotFailed(OrphanTestCase):
    def claim_with_identity(self):
        job_id = ids.new_job_id()
        self.assertTrue(claim.claim(job_id, {
            "job_id": job_id, "pid": tr.dead_pid(), "pid_start": "1234567",
            "started_at": ids.now() - 60, "worktree": "", "assignee": {"name": tr.RUNNER},
            "spec_sha256": "0" * 64}))
        return job_id

    def test_reconcile_on_a_timeout_keeps_the_job_and_decides_it_later(self):
        job_id = self.claim_with_identity()
        daemon = self.make_runner(argv=self.writer_argv())
        answer = {"state": proc.PID_UNKNOWN}
        with mock.patch.object(proc, "alive_state", lambda pid, want, *a, **k: answer["state"]):
            outcomes = daemon.reconcile()
            self.assertEqual(["unknown"], [o["outcome"] for o in outcomes])
            self.assertEqual([], self.states_for(job_id), "a timeout must not fail the job")
            self.assertFalse(claim.has_done(job_id))
            self.assertTrue(daemon.running[job_id]["unverified"])
            daemon.poll_children()
            self.assertIn(job_id, daemon.running, "still unknown: still kept")
            answer["state"] = proc.PID_GONE                  # now definitive
            daemon.poll_children()
        self.assertNotIn(job_id, daemon.running)
        self.assertEqual("failed", claim.read_done(job_id)["outcome"])
        self.assertEqual(["job-failed"], self.states_for(job_id))


class AdoptedCancelVerifiesIdentity(unittest.TestCase):
    """After a gbd restart there is no Job Object handle: cancel of an adopted job is
    `taskkill /T /F /PID`, and only after the pid and start time match the claim."""

    def setUp(self):
        self.signals, self.taskkills = [], []

        def no_console(pid, sig):
            self.signals.append(pid)
            raise OSError("no console")

        def taskkill(pid):
            self.taskkills.append(pid)
            return 0, [pid]
        self.hooks = {"signal_fn": no_console, "tree_kill_fn": taskkill,
                      "sleep_fn": lambda s: None, "clock_fn": tr._ticker(),
                      "alive_fn": lambda pid, start: False}

    def kill(self, state):
        daemon = runner_mod.Runner.__new__(runner_mod.Runner)
        daemon.platform_name = "win32"
        daemon._kill_hooks = self.hooks
        entry = {"pid": 424242, "pid_start": "20261210T000000.000000Z"}
        with mock.patch.object(proc, "alive_state", lambda pid, want, *a, **k: state):
            result = daemon._kill(entry)
        return entry, result

    def test_a_verified_adopted_job_is_taskkilled_by_pid(self):
        entry, result = self.kill(proc.PID_ALIVE)
        self.assertEqual([424242], self.taskkills)
        self.assertEqual(runner_mod.KILL_STAGE_FORCEFUL, result["stage"])
        self.assertFalse(entry["kill_pending"])

    def test_a_reused_or_gone_pid_is_never_signalled(self):
        _entry, result = self.kill(proc.PID_GONE)
        self.assertEqual(([], []), (self.signals, self.taskkills))
        self.assertEqual(runner_mod.KILL_STAGE_ALREADY_DEAD, result["stage"])

    def test_an_unverifiable_pid_is_not_signalled_and_the_kill_stays_pending(self):
        entry, result = self.kill(proc.PID_UNKNOWN)
        self.assertEqual(([], []), (self.signals, self.taskkills))
        self.assertEqual(runner_mod.KILL_STAGE_UNREACHABLE, result["stage"])
        self.assertTrue(entry["kill_pending"])


if __name__ == "__main__":
    unittest.main()
