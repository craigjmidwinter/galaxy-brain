"""runner.py — the daemon that actually runs jobs, tested against a real child and a real repo.

WHAT THESE TESTS ARE FOR. The runner is where four separate guarantees meet, and each one is
only worth as much as its negative case:

* **at-most-one attempt** (D-10) — a replayed cursor must start nothing, so
  `test_replaying_the_cursor_from_zero_starts_no_second_attempt` replays the whole bus from
  byte 0 and counts `job-claimed` events;
* **refuse before you spend anything** (CONTRACT §6, PROPOSALS §2.4) — a missing `needs:`
  name is refused **before a worktree exists** and a failing `requires:` probe **before a
  claim**, so both tests assert the absence of the artefact that must not have been created;
* **`Unreachable` is never a job failure** (CONTRACT §5.2) — the first proof requires the lid
  closed mid-run, so the test closes the lid mid-run and asserts that no `job-failed` appears
  and the child keeps running;
* **reconcile decides, the runner emits** (CONTRACT §16.2) — one result for an adopted child,
  one `job-failed` citing evidence for a dead one, and never two for either.

THE GIT REPO IS DISPOSABLE AND CREATED IN THE TMPDIR (PLAN T6.2). Every commit is made with
`-c commit.gpgsign=false` and explicit `GIT_AUTHOR_*`/`GIT_COMMITTER_*`, because alice commits
with a hardware key that is not present in a test process — an unguarded `git commit` does not
fail loudly, it fails at the signing step and takes the whole suite red for a reason that has
nothing to do with the fabric. `GIT_CONFIG_GLOBAL`/`GIT_CONFIG_NOSYSTEM` keep the real
`~/.gitconfig` (hooks, templates, signing) out of it entirely.

THE AGENT IS NEVER INVOKED. `argv_for` is injected with a `sys.executable -c` one-liner, so
the child is a real process with a real pid, a real start-time and a real exit code — which is
what the claim, the sidecar and adoption are about — without needing `claude`, a network, or an
OAuth token that expired on 2026-08-09.

Everything runs under `FABRIC_STATE`/`FABRIC_BUS` in a `tempfile.mkdtemp()` (CONTRACT §0.2).

CANCELLATION IS TESTED THREE TIMES, ON PURPOSE (CONTRACT §17.1). `WindowsKillStages` drives
`kill_windows` with fake syscalls and asserts the arguments and the ordering; `WindowsCancella-
tionThroughTheDaemon` runs a whole cancel through a Runner whose `platform_name` is win32,
with a real child and a real exit code and only the two syscalls faked; `TheTreeMustDie`
asserts by independent `ps -A` enumeration that no grandchild survives, and carries the
`skipUnless(win32)` twin that will assert the same thing by `Win32_Process` on the box. The
tree test is adversarial by construction — replacing the group signal with a bare
`os.kill(pid)` makes it fail with the surviving grandchild's pid in the message.
"""
from __future__ import annotations

import importlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import galaxybrain
from galaxybrain import api, bus, claim, creds, events, ids, proc, remotesig, runner as runner_mod, transport
from galaxybrain import jobbodies
from galaxybrain import spec as spec_mod
from galaxybrain import worktree as worktree_mod

FP = "SHA256:testrunnerfingerprintAAAABBBBCCCCDDDDEEEE"
OTHER_FP = "SHA256:someotherrunnerfingerprintZZZZYYYYXXXX"
RUNNER = "testrunner"

#: A git environment that cannot reach for a hardware key and cannot read alice's config.
GIT_ENV_EXTRA = {
    "GIT_AUTHOR_NAME": "fabric test",
    "GIT_AUTHOR_EMAIL": "fabric@example.invalid",
    "GIT_COMMITTER_NAME": "fabric test",
    "GIT_COMMITTER_EMAIL": "fabric@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
    "EMAIL": "fabric@example.invalid",
}


def dead_pid():
    """A pid that really is gone: spawn a trivial child and reap it.

    Better than a made-up number — a hardcoded pid can be live on the machine running the
    test, which turns "the process is gone" into "the pid was reused" at random.
    """
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def rmtree_writable(path):
    """rmtree that also removes READ-ONLY files: git writes its objects read-only, and on Windows
    rmtree cannot delete a read-only file, so `ignore_errors=True` left the repo behind and the next
    case's os.makedirs raised FileExistsError (the real Windows suite run at gb 0eb6893). The
    read-only bit is cleared and the removal retried; anything else still fails loudly."""
    def retry(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if not os.path.exists(path):
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:
        shutil.rmtree(path, onerror=retry)


class RunnerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-runner-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved = dict((k, os.environ.get(k))
                           for k in ("FABRIC_STATE", "FABRIC_BUS", "CC_COCKPIT_STATE",
                                     "FABRIC_AGENT_CREDENTIALS", "FABRIC_CONDUCTOR",
                                     "FABRIC_RUNNER_NAME"))
        self.addCleanup(self._restore)
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ.pop("CC_COCKPIT_STATE", None)
        os.environ.pop("FABRIC_RUNNER_NAME", None)
        os.environ["FABRIC_CONDUCTOR"] = os.path.join(self.tmp, "conductor.json")
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "credentials.json")
        self._children = []
        # Popen objects deliberately removed from `proc._SPAWNED` to simulate a restart. Held
        # so the interpreter does not warn about a garbage-collected running child, and reaped
        # in cleanup so nothing this suite spawned outlives it.
        self._orphaned = []
        self.addCleanup(self._reap_children)

    def _restore(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _reap_children(self):
        """Nothing this suite spawns may outlive it. A leaked `sleep 30` on alice's laptop is
        a test that littered."""
        for pid in self._children:
            if sys.platform.startswith("win"):
                try:
                    subprocess.run([proc.TASKKILL, "/T", "/F", "/PID", str(pid)],
                                   stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=10)
                except (OSError, subprocess.SubprocessError):
                    pass
                continue
            try:
                os.killpg(os.getpgid(pid), 9)
            except OSError:
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass
        for popen in self._orphaned:
            if popen is None:
                continue
            try:
                popen.kill()
            except OSError:
                pass
            try:
                popen.wait(timeout=5)
            except Exception:
                pass
        # And the ones still in the registry. `self._children` kills by PID, which ends the
        # process but leaves its `Popen` unreaped in `proc._SPAWNED` — a module-level dict, so
        # the object survives to interpreter shutdown with `returncode is None` and
        # `Popen.__del__` prints "subprocess N is still running" after the suite has already
        # said OK. Killing is not reaping.
        #
        # Found by a Codex session running the AGENTS.md commands on a clean checkout and
        # reporting the warning as something a first-time reader could not interpret. It is
        # test hygiene, not a product defect: nothing outlives the run either way, because the
        # kill above already happened.
        for popen in list(proc._SPAWNED.values()):
            try:
                popen.wait(timeout=5)
            except Exception:
                pass
        proc._SPAWNED.clear()

    # ----- fixtures -------------------------------------------------------

    def git(self, args, cwd, check=True):
        env = dict(os.environ)
        env.update(GIT_ENV_EXTRA)
        proc_ = subprocess.run(["git"] + args, cwd=cwd, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if check and proc_.returncode != 0:
            self.skipTest("git failed (%s): %s"
                          % (" ".join(args), proc_.stderr.decode("utf-8", "replace")))
        return proc_.stdout.decode("utf-8", "replace").strip()

    def make_repo(self):
        """A disposable repo with one commit. Returns `(path, 40-hex sha)`."""
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(repo)
        self.git(["init", "-q", "-b", "main"], repo)
        with open(os.path.join(repo, "README.md"), "w", encoding="utf-8") as f:
            f.write("disposable\n")
        self.git(["add", "README.md"], repo)
        self.git(["-c", "commit.gpgsign=false", "-c", "user.name=fabric test",
                  "-c", "user.email=fabric@example.invalid",
                  "commit", "-q", "-m", "initial"], repo)
        sha = self.git(["rev-parse", "HEAD"], repo)
        self.assertEqual(40, len(sha), "expected a full sha, got %r" % (sha,))
        return repo, sha

    def spec_dict(self, job_id=None, repo=None, ref=None, **overrides):
        spec = {
            "version": 1,
            "job_id": job_id or ids.new_job_id(),
            "requester": "conductor",
            "assignee": {"name": RUNNER, "fingerprint": FP},
            "repo": repo or "",
            "ref": ref or ("a" * 40),
            "prompt": "write the artifact",
            "prompt_file": "",
            "selectors": {},
            "requires": [],
            "needs": [],
            "artifact": "out.txt",
            "timeout_s": 600,
            "restart": "never",
        }
        spec.update(overrides)
        return spec

    def queue(self, spec):
        """Append `job-queued` to the (shared) conductor bus, exactly as dispatch would."""
        ev = events.job_event("job-queued", spec["job_id"], dict(spec),
                              "queued for %s" % RUNNER, "conductor")
        self.assertEqual([], events.validate(ev))
        self.assertEqual("", remotesig.sign_exec(ev))          # signed by this state's gb identity, as dispatch signs
        self.assertTrue(bus.append(ev))
        return ev

    def cancel(self, job_id):
        ev = events.job_event("job-cancel-requested", job_id, {"job_id": job_id},
                              "cancel requested", "conductor")
        self.assertEqual("", remotesig.sign_exec(ev))
        self.assertTrue(bus.append(ev))
        return ev

    def writer_argv(self, text="hello", delay=0.0):
        """A child that writes the artifact into its cwd (the worktree) and exits 0."""
        code = ("import time,sys\n"
                "time.sleep(%r)\n"
                "open('out.txt','w').write(%r)\n" % (delay, text))
        return [sys.executable, "-c", code]

    def sleeper_argv(self, seconds=30):
        return [sys.executable, "-c", "import time; time.sleep(%d)" % seconds]

    def make_runner(self, argv=None, fetch=None, **kwargs):
        """A Runner wired to the local bus, with a deterministic identity.

        `identity` is passed rather than discovered so no test shells out to `ssh-keygen`, and
        `fetch` reads this machine's own bus — which is not a shortcut but the real
        single-machine deployment: where a cockpit exists, the conductor's bus IS this file
        (CONTRACT §2), and `transport.fetch_since` is the same `(text, new_offset)` contract
        over a socket.
        """
        kwargs.setdefault("identity", {"fingerprint": FP})
        kwargs.setdefault("name", RUNNER)
        kwargs.setdefault("bind", "127.0.0.1")
        # the conductor this runner obeys is pinned by fingerprint: this test state's own gb identity, which signs queue()
        if "conductor" not in kwargs:                    # lazily: making the identity writes the state dir
            kwargs["conductor"] = {"name": "conductor", "fingerprint": transport.ensure_identity()["fingerprint"]}
        if fetch is None:
            fetch = lambda offset: bus.read_from(offset)                    # noqa: E731
        kwargs["fetch"] = fetch
        if argv is not None:
            kwargs["argv_for"] = lambda spec, worktree: list(argv)
        own_identity = "identity" in kwargs and kwargs["identity"].get("fingerprint") != FP
        daemon = runner_mod.Runner(**kwargs)
        if kwargs.get("conductor") == {} and not own_identity:
            # A conductor-less runner obeys its OWN fingerprint, but these tests give it the fake FP for the assignee
            # match. Their subject is not the pin (test_conductor_with_no_record_tails_its_own_local_bus covers the real
            # one), so the pin is this state's gb identity, which signs queue().
            daemon.exec_pin = lambda: transport.ensure_identity()["fingerprint"]
        self.addCleanup(daemon.stop.set)
        return daemon

    # ----- assertions -----------------------------------------------------

    def bus_events(self):
        text, _offset = bus.read_from(0)
        return [ev for _raw, ev in bus.iter_events(text) if ev]

    def states_for(self, job_id):
        return [ev.get("state") for ev in self.bus_events()
                if (ev.get("job") or {}).get("job_id") == job_id]

    def event_for(self, job_id, state):
        found = [ev for ev in self.bus_events()
                 if ev.get("state") == state
                 and (ev.get("job") or {}).get("job_id") == job_id]
        self.assertEqual(1, len(found),
                         "expected exactly one %s for %s, got %d"
                         % (state, job_id, len(found)))
        return found[0]

    def drain(self, daemon, job_id, timeout=20.0):
        """Poll until the job leaves the daemon's live set. Returns the finished job_ids."""
        deadline = time.time() + timeout
        finished = []
        while time.time() < deadline:
            self._reap_orphans()
            finished.extend(daemon.poll_children())
            if job_id not in daemon.running:
                return finished
            time.sleep(0.05)
        self.fail("job %s never finished" % job_id)

    def _reap_orphans(self):
        """Stand in for init, which is the adopted child's real parent after a restart.

        A test process cannot escape being its own children's parent, so a child that exits
        here becomes a **zombie** — and a zombie still answers `ps -o lstart=`, so
        `proc.alive()` would report an exited child as alive forever and adoption could never
        resolve. In production the child was reparented to init by the restart and init reaps
        it; polling the Popen we deliberately unregistered reproduces exactly that, and it is
        invisible to the runner, which was never given the Popen back.
        """
        for popen in self._orphaned:
            if popen is not None:
                try:
                    popen.poll()
                except OSError:
                    pass

    def track(self, daemon, job_id):
        entry = daemon.running.get(job_id)
        if entry and entry.get("pid"):
            self._children.append(entry["pid"])
        return entry


# ----- the full lifecycle ----------------------------------------------------


class JobLifecycle(RunnerTestCase):
    def test_a_job_runs_end_to_end_against_a_disposable_repo(self):
        """PLAN D-18's job template, as much of it as one process can observe.

        Bound under one `job_id`: the spec's repo and commit, the claim record, the child's
        `(pid, pid_start)`, the checked-out commit (== spec ref, which is why `ref` is a full
        sha), the worktree path (contains the `job_id`), and the artifact hash in `job-done`
        (== the on-disk sha, read off the filesystem and not reported by the child).
        """
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.writer_argv("hello"))

        report = daemon.run_once()
        self.assertEqual(1, report["handled"])
        self.track(daemon, job_id)

        # the claim: exclusion token, pre-spawn, immutable
        record = claim.read_claim(job_id)
        self.assertEqual(job_id, record["job_id"])
        self.assertEqual(spec_mod.parse(spec).sha256(), record["spec_sha256"],
                         "the claim must carry the hash of JobSpec.to_dict() (CONTRACT §16.5)")
        # the sidecar: identity record, post-spawn (CONTRACT §16.1)
        child = claim.read_child(job_id)
        self.assertTrue(child["pid"])
        self.assertTrue(child["pid_start"], "a claim with no pid_start can never be verified")

        # the worktree: created by the runner, named for the job, at the spec's commit
        worktree = claim.worktree_path(job_id)
        self.assertIn(job_id, worktree)
        self.assertTrue(worktree_mod.verify(worktree, sha))

        self.assertEqual(["job-queued", "job-claimed", "job-running"],
                         self.states_for(job_id))
        claimed = self.event_for(job_id, "job-claimed")
        self.assertEqual(child["pid"], claimed["job"]["pid"])
        self.assertEqual(worktree, claimed["cwd"])
        running = self.event_for(job_id, "job-running")
        self.assertEqual(sha, running["job"]["ref"])
        self.assertEqual(sha, running["job"]["checked_out"])

        self.drain(daemon, job_id)
        self.assertEqual(["job-queued", "job-claimed", "job-running", "job-done"],
                         self.states_for(job_id))
        done = self.event_for(job_id, "job-done")["job"]
        self.assertEqual(0, done["exit_code"])
        self.assertEqual("out.txt", done["artifact"])
        self.assertEqual(ids.sha256_text("hello"), done["artifact_sha256"])
        self.assertEqual(5, done["artifact_bytes"])
        self.assertEqual(ids.sha256_file(os.path.join(worktree, "out.txt")),
                         done["artifact_sha256"],
                         "the hash in the event must be the hash of the file on disk")
        self.assertEqual("done", claim.read_done(job_id)["outcome"])

    def test_the_done_record_is_written_before_the_result_event(self):
        """CONTRACT §4.3, checked at the moment of the append rather than afterwards.

        Ordering is the point: a crash between the two must lose an event, not the fact. The
        other order leaves a claim with no done record, which the next reconciliation would
        re-decide — inventing a second outcome for a finished job.
        """
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)

        seen = []

        class Ordered(runner_mod.Runner):
            def emit(self, ev):
                if ev.get("state") in events.TERMINAL_JOB_STATES:
                    seen.append((ev["state"], claim.has_done(ev["job"]["job_id"])))
                return runner_mod.Runner.emit(self, ev)

        daemon = self.make_runner(argv=self.writer_argv())
        daemon.__class__ = Ordered
        daemon.run_once()
        self.track(daemon, job_id)
        self.drain(daemon, job_id)
        self.assertEqual([("job-done", True)], seen)

    def test_the_spec_this_runner_acted_on_is_persisted_0600_and_served(self):
        """`/api/jobs/<job_id>` must return the spec (§10.1) and the runner has no other copy:
        `job-queued` lives on the conductor's bus, read by cursor and not kept."""
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.writer_argv())
        daemon.run_once()
        self.track(daemon, job_id)
        path = api.spec_path(job_id)
        self.assertTrue(os.path.exists(path))
        if os.name == "nt":
            self.assertTrue(creds._windows_acl_private(path))
        else:
            self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
        self.assertEqual(spec_mod.parse(spec).to_dict(), api.read_spec(job_id))
        served = api.job_payload(job_id)
        self.assertEqual(sha, served["spec"]["ref"])
        self.drain(daemon, job_id)

    def test_terminal_msgs_are_templates_over_ids_and_codes(self):
        """A job's msg crosses machines (federation.foreign_line keeps a fabric template), so it
        never carries an exception's text, git's stderr, a probe command or a malformed name:
        those stay in the payload, which the mirror does not carry."""
        daemon = self.make_runner()
        daemon.fail("job-tmpl-1", None, "worktree failed", "git: fatal: SECRET-STDERR at /srv/x")
        daemon.fail("job-tmpl-2", None, "nonzero exit", "exit 3", exit_code=3)
        daemon.refuse("job-tmpl-3", "probe failed", {"probe": "env | grep SECRET_TOKEN"})
        daemon.refuse("job-tmpl-4", "missing credential", {"credential": "GH_TOKEN"})
        daemon.refuse("job-tmpl-5", "missing credential", {"credential": "not a name\nSECRET"})
        daemon.refuse_session("tmpl-sess", "probe failed", {"probe": "cat ~/.ssh/id_SECRET"})
        msgs = dict(((ev.get("job") or {}).get("job_id") or ev["session"], ev["msg"])
                    for ev in self.bus_events())
        self.assertEqual("failed on %s: worktree failed" % RUNNER, msgs["job-tmpl-1"])
        self.assertEqual("failed on %s: nonzero exit (exit 3)" % RUNNER, msgs["job-tmpl-2"])
        self.assertEqual("refused by %s: probe failed" % RUNNER, msgs["job-tmpl-3"])
        self.assertEqual("refused by %s: missing credential: GH_TOKEN" % RUNNER, msgs["job-tmpl-4"])
        self.assertEqual("refused by %s: missing credential" % RUNNER, msgs["job-tmpl-5"])
        self.assertEqual("session tmpl-sess refused by %s: probe failed" % RUNNER,
                         msgs["fsession/%s/tmpl-sess" % RUNNER])
        self.assertNotIn("SECRET", "\n".join(msgs.values()))
        failed = self.event_for("job-tmpl-1", "job-failed")["job"]
        self.assertIn("SECRET-STDERR", failed["detail"], "the local payload keeps the detail")

    def test_a_nonzero_exit_is_job_failed_naming_the_code(self):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=[sys.executable, "-c", "raise SystemExit(3)"])
        daemon.run_once()
        self.track(daemon, job_id)
        self.drain(daemon, job_id)
        failed = self.event_for(job_id, "job-failed")["job"]
        self.assertEqual("nonzero exit", failed["reason"])
        self.assertEqual(3, failed["exit_code"])
        self.assertEqual("", failed["artifact_sha256"])

    def test_exit_zero_without_the_artifact_is_a_failure(self):
        """"It printed something plausible" is exactly the evidence D-18 exists to refuse."""
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=[sys.executable, "-c", "print('all good!')"])
        daemon.run_once()
        self.track(daemon, job_id)
        self.drain(daemon, job_id)
        self.assertEqual("artifact missing",
                         self.event_for(job_id, "job-failed")["job"]["reason"])

    def test_the_childs_output_goes_to_a_file_from_the_first_instant(self):
        """CONTRACT §4.3: never a pipe this daemon holds, or adoption is unimplementable."""
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(
            argv=[sys.executable, "-c",
                  "import sys; print('to stdout'); sys.stderr.write('to stderr\\n');"
                  " open('out.txt','w').write('x')"])
        daemon.run_once()
        self.track(daemon, job_id)
        self.drain(daemon, job_id)
        log = claim.log_path(job_id)
        if os.name == "nt":
            self.assertTrue(creds._windows_acl_private(log))
        else:
            self.assertEqual(0o600, stat.S_IMODE(os.stat(log).st_mode))
        with open(log, "r", encoding="utf-8") as f:
            body = f.read()
        self.assertIn("to stdout", body)
        self.assertIn("to stderr", body)

    def test_a_dispatch_for_another_machine_is_ignored(self):
        spec = self.spec_dict(assignee={"name": "host-a", "fingerprint": OTHER_FP})
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.writer_argv())
        report = daemon.run_once()
        self.assertEqual(0, report["handled"])
        self.assertFalse(claim.has_claim(job_id))
        self.assertEqual(["job-queued"], self.states_for(job_id))

    def test_a_checkout_that_does_not_match_the_spec_ref_fails_the_job(self):
        """D-18 binds "checked-out commit == spec ref" into the chain, so the runner measures
        the filesystem instead of trusting its own input."""
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.writer_argv())
        original = worktree_mod.create
        self.addCleanup(setattr, worktree_mod, "create", original)

        def _lying_create(repo_path, ref, path):
            original(repo_path, ref, path)
            return "b" * 40                 # a plausible-looking sha that is not the ref
        worktree_mod.create = _lying_create
        daemon.run_once()
        self.assertEqual("checkout mismatch",
                         self.event_for(job_id, "job-failed")["job"]["reason"])
        self.assertTrue(claim.has_done(job_id))


# ----- the argv cap: a COMMAND argv resolved from a job body --------------------


class CommandBodies(RunnerTestCase):
    """DESIGN-job-queued-argv-cap-2026-11-27 on the runner, with security review R2/R3/N1/N2/N5 and
    review C3/C4/C6. A job-queued line carrying `command_ref` is resolved — local store first,
    then the conductor's route — verified, rebuilt into the FULL spec, and only then run."""

    def big_command(self, text="from-a-body"):
        code = "open('out.txt','w').write(%r)\n#%s" % (text, "x" * 6000)
        return [sys.executable, "-c", code]

    def elided_spec(self, store=True, fingerprint=FP, **over):
        """`(bus payload, full spec dict, body bytes)`, stored as dispatch would store it."""
        repo, sha = self.make_repo()
        full = self.spec_dict(repo=repo, ref=sha, prompt="", command=self.big_command(),
                              **over)
        full = spec_mod.parse(full).to_dict()
        ref, raw = spec_mod.command_ref_for(full["command"])
        payload = dict(full)
        del payload["command"]
        payload["command_ref"] = ref
        if store:
            jobbodies.write_body(raw)
            jobbodies.write_ref(ref["sha256"], full["job_id"], fingerprint, bus.size())
        return payload, full, raw

    def refused_reason(self, job_id):
        return self.event_for(job_id, "job-refused")["job"]["reason"]

    def assertNothingSpent(self, job_id):
        self.assertFalse(os.path.exists(claim.worktree_path(job_id)), "no worktree")
        self.assertFalse(claim.has_claim(job_id), "no claim")

    def test_a_local_body_runs_the_exact_argv_and_hashes_equal_dispatchs(self):
        payload, full, _raw = self.elided_spec()
        job_id = full["job_id"]
        self.queue(payload)
        seen = []
        daemon = self.make_runner(conductor={})
        daemon._argv_for = lambda spec, wt: (seen.append(list(spec.command)) or
                                             runner_mod.default_argv(spec, wt))
        daemon.run_once()
        self.track(daemon, job_id)
        self.drain(daemon, job_id)
        self.assertEqual([full["command"]], seen, "the exact argv, not the head")
        self.assertEqual(["job-queued", "job-claimed", "job-running", "job-done"],
                         self.states_for(job_id))
        want = spec_mod.parse(full).sha256()
        # review C4: every consumer of the spec hash sees the FULL spec's hash.
        self.assertEqual(want, claim.read_claim(job_id)["spec_sha256"])
        self.assertEqual(want, self.event_for(job_id, "job-claimed")["job"]["spec_sha256"])
        self.assertEqual(full, api.read_spec(job_id))
        self.assertEqual(full["command"], api.job_payload(job_id)["spec"]["command"])
        self.assertEqual(want, api.job_summary(job_id)["spec_sha256"])
        self.assertNotEqual(ids.spec_sha256(payload), want, "nothing compares the bus form")
        if os.name != "nt":                                            # security review N2
            self.assertEqual(0o600, stat.S_IMODE(os.stat(api.spec_path(job_id)).st_mode))

    def test_a_tampered_local_body_is_refused(self):
        """security review R3: the local read is verified exactly like a remote fetch."""
        payload, full, raw = self.elided_spec()
        path = jobbodies.body_path(payload["command_ref"]["sha256"])
        os.chmod(path, 0o600)
        with open(path, "wb") as f:
            f.write(raw.replace(b"from-a-body", b"FROM-A-BODY"))
        self.queue(payload)
        daemon = self.make_runner(conductor={})
        daemon.run_once()
        self.assertEqual(spec_mod.BODY_SHA_MISMATCH, self.refused_reason(full["job_id"]))
        self.assertNothingSpent(full["job_id"])

    def test_a_missing_local_body_on_the_conductor_is_refused(self):
        payload, full, _raw = self.elided_spec(store=False)
        self.queue(payload)
        daemon = self.make_runner(conductor={})
        daemon.run_once()
        self.assertEqual("body-missing", self.refused_reason(full["job_id"]))
        self.assertNothingSpent(full["job_id"])

    def remote_runner(self, answer):
        calls = []

        def body_fetch(digest, max_bytes):
            calls.append((digest, max_bytes))
            if isinstance(answer, Exception):
                raise answer
            return answer
        daemon = self.make_runner(body_fetch=body_fetch)
        return daemon, calls

    def test_a_remote_body_is_fetched_verified_and_run(self):
        payload, full, raw = self.elided_spec(store=False)
        self.queue(payload)
        daemon, calls = self.remote_runner(raw)
        daemon.run_once()
        self.track(daemon, full["job_id"])
        self.drain(daemon, full["job_id"])
        self.assertEqual([(payload["command_ref"]["sha256"], spec_mod.JOB_BODY_MAX_BYTES)],
                         calls)
        self.assertEqual("done", claim.read_done(full["job_id"])["outcome"])
        self.assertEqual(spec_mod.parse(full).sha256(),
                         claim.read_claim(full["job_id"])["spec_sha256"])

    def test_every_remote_failure_is_job_refused_with_no_worktree(self):
        cases = [
            ("sha", spec_mod.BODY_SHA_MISMATCH),
            ("bytes", spec_mod.BODY_BYTES_MISMATCH),
            (transport.BodyMissing("404"), "body-missing"),
            (transport.BodyOverCap("too big"), spec_mod.BODY_OVER_CAP),
            (transport.Unreachable("lid closed"), "body-fetch-failed"),
            (transport.Unauthorized("401"), "body-fetch-failed"),
            (transport.TransportError("418"), "body-fetch-failed"),
        ]
        for answer, reason in cases:
            payload, full, raw = self.elided_spec(store=False)
            if answer == "sha":
                answer = raw.replace(b"from-a-body", b"FROM-A-BODY")
            elif answer == "bytes":
                answer = raw + b" "
            self.queue(payload)
            daemon, _calls = self.remote_runner(answer)
            daemon.run_once()
            self.assertEqual(reason, self.refused_reason(full["job_id"]), reason)
            self.assertNothingSpent(full["job_id"])
            rmtree_writable(os.path.join(self.tmp, "repo"))

    def test_a_refusal_carries_the_ref_but_no_body_bytes(self):
        """security review N1: the refusal and the daemon's log name a sha prefix and a length only."""
        payload, full, raw = self.elided_spec(store=False)
        self.queue(payload)
        daemon, _calls = self.remote_runner(raw + b" ")
        logged = []
        daemon.log = logged.append
        daemon.run_once()
        refused = self.event_for(full["job_id"], "job-refused")
        self.assertEqual(payload["command_ref"]["sha256"],
                         refused["job"]["command_ref"]["sha256"])
        self.assertNotIn("head", refused["job"]["command_ref"])
        text = json.dumps(refused) + "\n".join(logged)
        self.assertNotIn("x" * 600, text)

    def test_a_job_for_another_runner_makes_no_fetch(self):
        """review C3: resolve AFTER the assignee match — never fetch someone else's body."""
        payload, full, raw = self.elided_spec(store=False)
        payload["assignee"] = {"name": "other", "fingerprint": OTHER_FP}
        self.queue(payload)
        daemon, calls = self.remote_runner(raw)
        daemon.run_once()
        self.assertEqual([], calls)
        self.assertEqual(["job-queued"], self.states_for(full["job_id"]))

    def test_a_replayed_line_makes_no_second_fetch(self):
        payload, full, raw = self.elided_spec(store=False)
        self.queue(payload)
        daemon, calls = self.remote_runner(raw + b" ")
        daemon.run_once()
        bus.write_cursor(daemon.cursor_path(), 0)
        daemon.run_once()
        self.assertEqual(1, len(calls))
        self.assertEqual(["job-queued", "job-refused"], self.states_for(full["job_id"]))

    def test_a_local_store_is_tried_first_then_the_conductor(self):
        """review C6: a co-located runner reads the file; a runner without it fetches."""
        payload, full, raw = self.elided_spec(store=True)
        self.queue(payload)
        daemon, calls = self.remote_runner(AssertionError("fetched despite a local body"))
        daemon.run_once()
        self.track(daemon, full["job_id"])
        self.drain(daemon, full["job_id"])
        self.assertEqual([], calls)
        self.assertEqual("done", claim.read_done(full["job_id"])["outcome"])

    def test_an_old_full_line_still_parses_and_runs_unchanged(self):
        repo, sha = self.make_repo()
        full = self.spec_dict(repo=repo, ref=sha, prompt="", command=self.big_command())
        self.queue(full)
        daemon, calls = self.remote_runner(AssertionError("no ref, no fetch"))
        daemon.run_once()
        self.track(daemon, full["job_id"])
        self.drain(daemon, full["job_id"])
        self.assertEqual([], calls)
        self.assertEqual("done", claim.read_done(full["job_id"])["outcome"])

    def test_an_old_runner_refuses_a_command_ref_before_spending_anything(self):
        """security review N5: a runner built before this change parses the payload straight through
        `spec.parse`, which refuses `command_ref` as an unknown key — a refusal, never a run
        with a partial argv. Simulated by taking `split_queued` away."""
        payload, full, raw = self.elided_spec(store=True)
        self.queue(payload)
        daemon = self.make_runner(conductor={})
        real = spec_mod.split_queued
        spec_mod.split_queued = lambda _payload: None
        self.addCleanup(setattr, spec_mod, "split_queued", real)
        daemon.run_once()
        refused = self.event_for(full["job_id"], "job-refused")["job"]
        self.assertEqual("invalid spec", refused["reason"])
        self.assertTrue(any("command_ref" in p for p in refused["problems"]))
        self.assertNothingSpent(full["job_id"])

    def test_a_malformed_ref_is_an_invalid_spec_and_fetches_nothing(self):
        payload, full, raw = self.elided_spec(store=False)
        payload["command_ref"] = dict(payload["command_ref"], sha256="../../etc/passwd")
        self.queue(payload)
        daemon, calls = self.remote_runner(raw)
        daemon.run_once()
        self.assertEqual("invalid spec", self.refused_reason(full["job_id"]))
        self.assertEqual([], calls)

    def test_runner_health_advertises_job_bodies(self):
        daemon = self.make_runner()
        daemon.health_event()
        ev = [e for e in self.bus_events() if e["state"] == "runner-health"][0]
        self.assertEqual(1, ev["fab"]["job_bodies"])

    def test_the_conductor_daemon_prunes_on_its_tick_and_a_runner_does_not(self):
        calls = []
        real = jobbodies.prune
        jobbodies.prune = lambda *a, **k: calls.append(1) or []
        self.addCleanup(setattr, jobbodies, "prune", real)
        self.make_runner(conductor={"name": "conductor"}).run_once()
        self.assertEqual([], calls, "a runner pointed at a conductor holds no store")
        conductor = self.make_runner(conductor={})
        conductor.run_once()
        conductor.run_once()
        self.assertEqual([1], calls, "pruned once, then throttled")


# ----- the two refusals, each before the thing it must not create ------------


class RefusalsCostNothing(RunnerTestCase):
    def test_a_missing_needs_name_is_refused_before_a_worktree_exists(self):
        """CONTRACT §6: a missing credential costs nothing.

        The event names the credential NAME. There is no value anywhere to leak — `needs:`
        carries names by construction (spec.py refuses anything else and does not echo the
        offending text) — and the assertion below is that the refusal happens before a
        worktree, a claim, or a log exists.
        """
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha, needs=["ORCHARD_API_KEY"])
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.writer_argv())
        report = daemon.run_once()
        self.assertEqual(1, report["handled"])

        self.assertFalse(os.path.exists(claim.worktree_path(job_id)),
                         "a worktree must not exist for a job refused on credentials")
        self.assertFalse(claim.has_claim(job_id))
        self.assertFalse(os.path.exists(claim.log_path(job_id)))
        refused = self.event_for(job_id, "job-refused")
        self.assertEqual("missing credential", refused["job"]["reason"])
        self.assertEqual("ORCHARD_API_KEY", refused["job"]["credential"])
        self.assertEqual("", refused["cwd"], "no worktree, so cwd is empty")
        self.assertEqual("refused", claim.read_done(job_id)["outcome"])

    def test_a_needs_name_the_runner_holds_is_passed_to_the_child_and_nothing_else_is(self):
        """The whitelist door, from the child's side (PLAN §4 risk 4, T6.4's canary).

        `WANTED` is declared and must arrive; `CANARY` is in the same 0600 file, is not in
        `needs:`, and must be **absent** from the child's environment — not empty, absent.
        """
        repo, sha = self.make_repo()
        env_path = os.path.join(self.tmp, "runner.env")
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("WANTED=wanted-value\nCANARY=canary-value\n")
        if os.name == "nt":
            self.assertTrue(proc.restrict_windows_acl(env_path))
        else:
            os.chmod(env_path, 0o600)
        spec = self.spec_dict(repo=repo, ref=sha, needs=["WANTED"])
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=[
            sys.executable, "-c",
            "import os,json; open('out.txt','w').write(json.dumps("
            "{'wanted': os.environ.get('WANTED'), 'canary_present': 'CANARY' in os.environ,"
            " 'job': os.environ.get('FABRIC_JOB_ID')}))"])
        daemon.run_once()
        self.track(daemon, job_id)
        self.drain(daemon, job_id)
        with open(os.path.join(claim.worktree_path(job_id), "out.txt"),
                  encoding="utf-8") as f:
            observed = json.load(f)
        self.assertEqual("wanted-value", observed["wanted"])
        self.assertFalse(observed["canary_present"],
                         "a credential the spec did not name must be ABSENT from the child")
        self.assertEqual(job_id, observed["job"])
        # And the value is nowhere on the bus, which is replayed forever in front of anyone.
        text, _offset = bus.read_from(0)
        self.assertNotIn("canary-value", text)
        self.assertNotIn("wanted-value", text)

    def test_a_failing_requires_probe_is_refused_before_a_claim(self):
        """PROPOSALS §2.4, measured: host-a satisfies `os=linux` and has no `stockfish`.

        The probe runs on the machine, via `/bin/sh -c`, **before the claim** — so a machine
        that lacks a binary refuses instead of discovering it eight minutes in. The assertion
        is the absence of the claim file: this is the acceptance case as written.
        """
        repo, sha = self.make_repo()
        passing = "exit /b 0" if os.name == "nt" else "true"
        missing = ("where definitely-not-installed-xyz"
                   if os.name == "nt" else "command -v definitely-not-installed-xyz")
        spec = self.spec_dict(repo=repo, ref=sha, requires=[passing, missing])
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.writer_argv())
        daemon.run_once()
        self.assertFalse(claim.has_claim(job_id),
                         "no claim may exist for a job refused on a probe")
        self.assertFalse(os.path.exists(claim.worktree_path(job_id)))
        refused = self.event_for(job_id, "job-refused")
        self.assertEqual("probe failed", refused["job"]["reason"])
        self.assertEqual(missing, refused["job"]["probe"])
        # the probe is a shell command from the spec: payload only, never the msg template,
        # which crosses machines (federation.foreign_line)
        self.assertNotIn("definitely-not-installed-xyz", refused["msg"])
        self.assertEqual("refused by %s: probe failed" % RUNNER, refused["msg"])

    def test_probe_output_is_never_reported_only_which_probe_failed(self):
        """`env | grep TOKEN` is a legal probe. The only thing reportable is the command."""
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha, requires=["echo leaked-secret; exit 1"])
        self.queue(spec)
        self.make_runner(argv=self.writer_argv()).run_once()
        text, _offset = bus.read_from(0)
        self.assertIn("echo leaked-secret; exit 1", text, "the probe text is the spec's own")
        self.assertNotIn("leaked-secret\n", text, "probe OUTPUT must never be captured")

    def test_an_invalid_spec_is_refused_with_every_problem_listed(self):
        spec = self.spec_dict(ref="main", timeout_s=0)
        job_id = spec["job_id"]
        self.queue(spec)
        self.make_runner(argv=self.writer_argv()).run_once()
        refused = self.event_for(job_id, "job-refused")
        problems = " ".join(refused["job"]["problems"])
        self.assertIn("ref must be a full 40-hex commit sha", problems)
        self.assertIn("timeout_s", problems)
        self.assertFalse(claim.has_claim(job_id))

    def test_a_refusal_is_emitted_exactly_once_even_if_the_cursor_replays(self):
        """`docs/EVENTS.md` §4 promises exactly one terminal event per job_id, and a refusal
        is a terminal event — so the durable record has to be enough to suppress the second."""
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha, requires=["exit 1"])
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.writer_argv())
        daemon.run_once()
        bus.write_cursor(daemon.cursor_path(), 0)
        daemon.tick()
        self.assertEqual(1, len([s for s in self.states_for(job_id) if s == "job-refused"]))


# ----- the cursor: read first, act, ack last ---------------------------------


class CursorDiscipline(RunnerTestCase):
    def test_replaying_the_cursor_from_zero_starts_no_second_attempt(self):
        """D-10, and the acceptance case as PLAN T6.2 words it.

        `claim()` returning False is the mechanism, not an error: a replayed cursor, a
        duplicated dispatch and a second daemon each find the claim already there and start
        nothing.
        """
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.sleeper_argv(30))
        daemon.run_once()
        entry = self.track(daemon, job_id)
        first_pid = entry["pid"]
        with open(claim.claim_path(job_id), encoding="utf-8") as f:
            claim_body = f.read()

        # A SECOND DAEMON, replaying the whole bus from byte zero.
        bus.write_cursor(daemon.cursor_path(), 0)
        second = self.make_runner(argv=self.sleeper_argv(30))
        report = second.tick()
        self.assertEqual(1, report["handled"],
                         "the replayed dispatch must be DECIDED, not skipped")
        self.assertEqual(0, len(second.running), "no second attempt may be started")

        # And this daemon's own replay, from zero again (the cursor file is shared: one
        # machine, one position in the conductor's bus).
        bus.write_cursor(daemon.cursor_path(), 0)
        self.assertEqual(1, daemon.tick()["handled"])

        self.assertEqual(1, len([s for s in self.states_for(job_id) if s == "job-claimed"]))
        with open(claim.claim_path(job_id), encoding="utf-8") as f:
            self.assertEqual(claim_body, f.read(),
                             "the claim record is never rewritten")
        self.assertEqual(first_pid, daemon.running[job_id]["pid"])
        self.assertEqual(1, len([s for s in self.states_for(job_id) if s == "job-running"]))

        daemon.cancel_running(job_id)
        self.drain(daemon, job_id)

    def test_the_cursor_advances_only_past_decided_events(self):
        """An event that cannot be decided leaves the cursor behind it, so the next tick
        replays it. Skipping it instead would lose a dispatch in silence, which is the one
        outcome nobody can debug afterwards."""
        repo, sha = self.make_repo()
        good = self.spec_dict(repo=repo, ref=sha)
        poison = self.spec_dict(repo=repo, ref=sha)
        later = self.spec_dict(repo=repo, ref=sha)
        self.queue(good)
        self.queue(poison)
        self.queue(later)
        with open(bus.bus_path(), "rb") as f:
            lines = f.readlines()
        first_end = len(lines[0])

        daemon = self.make_runner(argv=self.writer_argv())
        real_handler = daemon.handle_queued

        def _handle(ev):
            if (ev.get("job") or {}).get("job_id") == poison["job_id"]:
                raise RuntimeError("undecidable")
            return real_handler(ev)
        daemon.handle_queued = _handle

        daemon.tick()
        offset, _extra = bus.read_cursor(daemon.cursor_path())
        self.assertEqual(first_end, offset,
                         "the cursor must sit immediately after the last decided event")
        self.assertTrue(claim.has_claim(good["job_id"]))
        self.assertFalse(claim.has_claim(later["job_id"]),
                         "an event after the undecided one must not have been consumed")
        self.track(daemon, good["job_id"])
        self.drain(daemon, good["job_id"])

    def test_an_empty_batch_does_not_rewrite_the_cursor(self):
        daemon = self.make_runner(argv=self.writer_argv())
        daemon.tick()
        self.assertFalse(os.path.exists(daemon.cursor_path()),
                         "a runner with nothing to read writes no cursor file at all")

    def test_the_cursor_file_is_the_runners_own_and_never_the_cockpits(self):
        """docs/EVENTS.md §3: the fabric never writes `~/.cockpit/events.cursor`."""
        daemon = self.make_runner(argv=self.writer_argv())
        self.assertEqual(os.path.join(self.tmp, "peers", "conductor.cursor"),
                         daemon.cursor_path())
        self.assertNotIn(".cockpit", daemon.cursor_path())


# ----- absence is not a verdict ----------------------------------------------


class UnreachableIsNotAFailure(RunnerTestCase):
    def start_a_long_job(self, daemon=None):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = daemon or self.make_runner(argv=self.sleeper_argv(30))
        daemon.run_once()
        self.track(daemon, job_id)
        return daemon, job_id

    def test_unreachable_mid_run_produces_no_job_failed_and_the_child_keeps_running(self):
        """CONTRACT §5.2 and the first proof's requirement: the lid closes mid-run.

        A runner that cannot reach the conductor has learned nothing about its job. No job is
        failed, no claim is released, and the cursor does not move — results queue on this
        machine's own bus until federation collects them.
        """
        daemon, job_id = self.start_a_long_job()
        before = list(self.states_for(job_id))
        cursor_before = bus.read_cursor(daemon.cursor_path())

        def _closed_lid(offset):
            raise transport.Unreachable("cannot reach the conductor (not a job failure)")
        daemon._fetch = _closed_lid

        for _ in range(3):
            report = daemon.tick()
            self.assertIn("unreachable", report["fetch_error"])
        self.assertEqual(before, self.states_for(job_id))
        self.assertNotIn("job-failed", self.states_for(job_id))
        self.assertIn(job_id, daemon.running)
        self.assertTrue(proc.alive(daemon.running[job_id]["pid"],
                                  daemon.running[job_id]["pid_start"]))
        self.assertEqual(cursor_before, bus.read_cursor(daemon.cursor_path()))

        daemon.cancel_running(job_id)
        self.drain(daemon, job_id)

    def test_a_result_is_still_recorded_locally_while_the_conductor_is_unreachable(self):
        """The lid stays closed and the job finishes anyway: the result lands on this
        machine's own bus, which is the whole of "publish is a local append" (D-19)."""
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.writer_argv())
        daemon.run_once()
        self.track(daemon, job_id)

        def _closed_lid(offset):
            raise transport.Unreachable("lid closed")
        daemon._fetch = _closed_lid
        daemon.tick()
        self.drain(daemon, job_id)
        self.assertEqual("job-done", self.states_for(job_id)[-1])

    def test_unauthorized_is_recorded_and_is_also_not_a_job_failure(self):
        daemon, job_id = self.start_a_long_job()

        def _refused(offset):
            raise transport.Unauthorized("the far end refused our credentials")
        daemon._fetch = _refused
        report = daemon.tick()
        self.assertIn("unauthorized", report["fetch_error"])
        self.assertNotIn("job-failed", self.states_for(job_id))
        self.assertIn(job_id, daemon.running)
        daemon.cancel_running(job_id)
        self.drain(daemon, job_id)

    def test_conductor_with_no_record_tails_its_own_local_bus(self):
        """A machine with no `conductor.json` IS the conductor, and it is ALSO a runner: its
        `fetch()` tails the LOCAL bus and claims jobs assigned to its own fingerprint, instead
        of refusing with "no conductor peer record". This is what lets the pilot run workloads
        on the laptop runner (PROPOSALS-PILOT-MIGRATION prereq 1.5); it is the exact event
        stream a remote runner tails over `/api/bus`, read locally rather than over a socket."""
        repo, sha = self.make_repo()
        me = transport.ensure_identity()["fingerprint"]       # the conductor runs its own jobs: it signed them itself
        spec = self.spec_dict(repo=repo, ref=sha, assignee={"name": RUNNER, "fingerprint": me})
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.writer_argv("laptop-ok"),
                                  fetch=False, conductor={}, identity={"fingerprint": me})
        daemon._fetch = None  # exercise the real fetch(): no conductor -> read the local bus

        report = daemon.run_once()
        self.assertEqual(1, report["handled"])
        self.assertEqual("", report["fetch_error"],
                         "a conductor tailing its own bus must not report itself unreachable")
        self.track(daemon, job_id)
        self.drain(daemon, job_id)
        self.assertEqual(["job-queued", "job-claimed", "job-running", "job-done"],
                         self.states_for(job_id))
        self.assertEqual(0, self.event_for(job_id, "job-done")["job"]["exit_code"])


# ----- reconciliation: claim.py decides, the runner emits --------------------


class Reconciliation(RunnerTestCase):
    def adoption_delay(self, seconds):
        # The Windows security boundary intentionally invokes native ACL tooling for the
        # claim and child sidecars after spawn.  Keep the simulated survivor alive through
        # that work; POSIX chmod is effectively immediate.
        return max(seconds, 5.0) if os.name == "nt" else seconds

    def fake_prior_daemon(self, argv, artifact=None, worktree=None):
        """Leave behind exactly what a daemon that died mid-run would leave.

        A claim with no pid (the exclusion token is written pre-spawn and never rewritten), a
        `.child` sidecar carrying the identity, a spec sidecar, and a real child running from
        a real worktree directory. `proc._SPAWNED` is then cleared for that pid, which is the
        one thing a test must fake: after a genuine restart the child belongs to init and this
        process has no `Popen` for it, so adoption is `alive(pid, pid_start)` plus the child's
        own log file and nothing else.
        """
        job_id = ids.new_job_id()
        worktree = worktree or claim.worktree_path(job_id)
        os.makedirs(worktree, exist_ok=True)
        spec = self.spec_dict(job_id=job_id, repo=os.path.join(self.tmp, "repo"),
                              ref="c" * 40, artifact=artifact or "out.txt")
        runner_mod.write_json_private(api.spec_path(job_id), spec)
        pid, pid_start = proc.spawn_to_file(argv, worktree, dict(os.environ),
                                           claim.log_path(job_id))
        self._children.append(pid)
        # A pre-spawn claim cannot carry a pid that does not exist yet (CONTRACT §16.1).
        self.assertTrue(claim.claim(job_id, {
            "job_id": job_id, "pid": None, "pid_start": "", "started_at": ids.now() - 5,
            "worktree": worktree, "assignee": {"name": RUNNER, "fingerprint": FP},
            "spec_sha256": spec_mod.parse(spec).sha256()}))
        self.assertTrue(claim.record_child(job_id, pid, pid_start))
        # This process did not spawn it: a restart did. Dropping the registry entry is the one
        # thing the test has to fake, and it is the exact difference a restart makes.
        self._orphaned.append(proc._SPAWNED.pop(pid, None))
        self.assertIsNone(proc.spawned_popen(pid))
        return job_id, pid, pid_start, worktree

    def test_a_still_running_child_is_adopted_and_yields_exactly_one_result(self):
        """CONTRACT §4.3 / §16.2. Adoption emits nothing at startup and exactly one result
        when the child ends — `job-claimed` may legitimately be the last event anyone saw."""
        job_id, pid, pid_start, worktree = self.fake_prior_daemon(
            self.writer_argv("adopted", delay=self.adoption_delay(0.6)))
        daemon = self.make_runner(argv=self.writer_argv())

        outcomes = daemon.reconcile()
        self.assertEqual(1, len(outcomes))
        self.assertEqual("adopted", outcomes[0]["outcome"])
        self.assertEqual("child", outcomes[0]["evidence"]["pid_source"],
                         "the pid came from the sidecar, and the report says so")
        self.assertEqual([], self.bus_events(), "adoption emits nothing by itself")
        self.assertIn(job_id, daemon.running)
        self.assertTrue(daemon.running[job_id]["adopted"])

        self.drain(daemon, job_id)
        self.assertEqual(["job-done"], self.states_for(job_id))
        done = self.event_for(job_id, "job-done")["job"]
        self.assertIsNone(done["exit_code"],
                          "nobody reaped the child, so the exit code is null, never 0")
        self.assertEqual(ids.sha256_text("adopted"), done["artifact_sha256"])
        self.assertEqual("done", claim.read_done(job_id)["outcome"])

    def test_reconciling_twice_does_not_produce_a_second_result(self):
        job_id, _pid, _start, _wt = self.fake_prior_daemon(
            self.writer_argv("adopted", delay=self.adoption_delay(0.4)))
        daemon = self.make_runner(argv=self.writer_argv())
        daemon.reconcile()
        self.drain(daemon, job_id)
        self.assertEqual(["job-done"], self.states_for(job_id))
        self.assertEqual([], daemon.reconcile(),
                         "a claim with a done record is skipped entirely")
        self.assertEqual(["job-done"], self.states_for(job_id))

    def test_an_adopted_child_that_died_without_the_artifact_is_one_job_failed(self):
        job_id, pid, _start, _wt = self.fake_prior_daemon(self.sleeper_argv(30))
        daemon = self.make_runner(argv=self.writer_argv())
        daemon.reconcile()
        self.assertIn(job_id, daemon.running)
        os.kill(pid, 9)
        self.drain(daemon, job_id)
        failed = self.event_for(job_id, "job-failed")["job"]
        self.assertEqual("process gone at reconciliation", failed["reason"])
        self.assertIsNone(failed["exit_code"])
        self.assertEqual(pid, failed["evidence"]["pid"])
        self.assertTrue(failed["evidence"]["adopted"])

    def test_a_dead_child_is_one_job_failed_citing_the_recorded_identity(self):
        """The failure branch names the recorded pid AND pid_start, plus what was observed
        now — which is what distinguishes "the process is gone" from "that pid belongs to
        something else now". A crash and a pid reuse want different human responses."""
        job_id = ids.new_job_id()
        gone = dead_pid()
        worktree = claim.worktree_path(job_id)
        os.makedirs(worktree, exist_ok=True)
        spec = self.spec_dict(job_id=job_id, ref="d" * 40)
        runner_mod.write_json_private(api.spec_path(job_id), spec)
        claim.claim(job_id, {"job_id": job_id, "pid": gone, "pid_start": "1234567",
                             "started_at": ids.now() - 60, "worktree": worktree,
                             "assignee": {"name": RUNNER, "fingerprint": FP},
                             "spec_sha256": "0" * 64})
        daemon = self.make_runner(argv=self.writer_argv())
        outcomes = daemon.reconcile()
        self.assertEqual("failed", outcomes[0]["outcome"])
        failed = self.event_for(job_id, "job-failed")["job"]
        self.assertEqual("process gone at reconciliation", failed["reason"])
        self.assertEqual(gone, failed["evidence"]["pid"])
        self.assertEqual("1234567", failed["evidence"]["pid_start"])
        self.assertEqual("claim", failed["evidence"]["pid_source"])
        self.assertIn("is gone", failed["detail"])
        self.assertEqual("failed", claim.read_done(job_id)["outcome"])
        self.assertEqual(1, len(self.bus_events()), "exactly one event for a dead claim")

    def test_a_claim_with_no_verifiable_identity_fails_and_says_why(self):
        """A crash in the window between the claim and the sidecar leaves a child nobody can
        identify. It must be neither adopted nor retried, and the reason must say so."""
        job_id = ids.new_job_id()
        claim.claim(job_id, {"job_id": job_id, "pid": None, "pid_start": "",
                             "started_at": ids.now(), "worktree": "",
                             "assignee": {"name": RUNNER}, "spec_sha256": "0" * 64})
        daemon = self.make_runner(argv=self.writer_argv())
        daemon.reconcile()
        failed = self.event_for(job_id, "job-failed")["job"]
        self.assertIn("can never be verified", failed["detail"])

    def test_reconciliation_runs_before_any_dispatch(self):
        """A daemon that dispatched before deciding the fate of its own leftover claims could
        spawn a second attempt for a job whose first attempt is still running."""
        job_id, _pid, _start, _wt = self.fake_prior_daemon(
            self.writer_argv("adopted", delay=self.adoption_delay(0.3)))
        repo, sha = self.make_repo()
        fresh = self.spec_dict(repo=repo, ref=sha)
        self.queue(fresh)
        daemon = self.make_runner(argv=self.writer_argv())
        report = daemon.run_once()
        self.assertEqual(1, len(report["reconciled"]))
        self.assertIn(job_id, daemon.running)
        self.assertIn(fresh["job_id"], daemon.running)
        self.drain(daemon, job_id)
        self.track(daemon, fresh["job_id"])
        self.drain(daemon, fresh["job_id"])


# ----- cancellation flows by pull, and only by pull -------------------------


class CancellationByPull(RunnerTestCase):
    def test_a_cancel_on_the_bus_kills_the_child_and_reports_job_cancelled(self):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.sleeper_argv(30))
        daemon.run_once()
        self.track(daemon, job_id)
        self.assertTrue(proc.alive(daemon.running[job_id]["pid"],
                                   daemon.running[job_id]["pid_start"]))

        self.cancel(job_id)
        daemon.tick()
        self.drain(daemon, job_id)
        self.assertEqual("job-cancelled", self.states_for(job_id)[-1])
        self.assertEqual("cancelled", claim.read_done(job_id)["outcome"])

    def test_a_cancel_that_arrives_with_the_dispatch_is_honoured_immediately(self):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        self.cancel(job_id)
        daemon = self.make_runner(argv=self.sleeper_argv(30))
        daemon.run_once()
        self.drain(daemon, job_id)
        self.assertEqual("job-cancelled", self.states_for(job_id)[-1])

    def test_a_cancel_before_the_probes_never_creates_a_worktree(self):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.cancel(job_id)
        daemon = self.make_runner(argv=self.sleeper_argv(30))
        daemon.tick()                      # sees the cancel first
        self.queue(spec)
        daemon.tick()                      # then the dispatch
        self.assertEqual("job-cancelled", self.states_for(job_id)[-1])
        self.assertFalse(claim.has_claim(job_id))
        self.assertFalse(os.path.exists(claim.worktree_path(job_id)))

    def test_a_cancel_for_a_job_this_machine_never_held_emits_nothing(self):
        daemon = self.make_runner(argv=self.writer_argv())
        self.cancel("20260817-090000-abcdef")
        daemon.tick()
        self.assertEqual(["job-cancel-requested"],
                         [ev["state"] for ev in self.bus_events()])

    def test_there_is_no_inbound_cancel_route(self):
        """CONTRACT §10.1: cancellation flows by pull precisely so that "no inbound route can
        cause execution or mutation" stays absolutely true."""
        for route in api.ROUTES:
            self.assertNotIn("cancel", route.path)
        self.assertEqual(set(("GET",)), api.method_set())


# ----- cancellation on native win32 (CONTRACT §17.1) ------------------------


def _ticker(step=1.0):
    """A monotonic clock that advances one step per reading.

    Used instead of `time.time` so a five-second grace period costs no wall-clock time and the
    test asserts the *control flow* rather than the sleep.
    """
    state = {"t": 0.0}

    def clock():
        state["t"] += step
        return state["t"]

    return clock


class FakeChild(object):
    """A child that is alive until `die()`, and that FAILS the test if terminated.

    `terminate()` and `kill()` both map to `TerminateProcess` on win32 — one process, no
    flush, and `claude` has children (§17.1). A win32 kill path that reaches either of them is
    the exact bug this class exists to catch.
    """

    def __init__(self, pid=4242, code=None):
        self.pid = pid
        self.returncode = None
        self._code = code

    def die(self, code=-1073741510):
        # 0xC000013A / STATUS_CONTROL_C_EXIT is the real exit code of a win32 process that
        # went down to a console CTRL event; it is here so the fixture is not a fiction.
        self.returncode = code

    def poll(self):
        return self.returncode

    def terminate(self):
        raise AssertionError("TerminateProcess kills one process out of a tree (§17.1)")

    kill = terminate


class WindowsKillStages(unittest.TestCase):
    """`runner.kill_windows`, driven on darwin.

    Nothing here can deliver a real CTRL_BREAK — that is `GenerateConsoleCtrlEvent` and there
    is no console and no win32 — so `signal_fn` and `tree_kill_fn` are injected and what is
    asserted is the argument, the ordering and the recorded fact. The W17 report names these
    lines as unexecuted on real win32; the `skipUnless` test at the bottom of
    `TheTreeMustDie` is what will execute them.
    """

    def setUp(self):
        self.signals = []
        self.trees = []

    def tree_kill(self, result=(0, [5150, 4242, 1000])):
        def kill(pid):
            self.trees.append(pid)
            return result

        return kill

    def signal_fn(self, then=None):
        def send(pid, sig):
            self.signals.append((pid, sig))
            if then is not None:
                then()

        return send

    def test_stage_one_is_ctrl_break_to_the_group_and_nothing_else(self):
        child = FakeChild()
        result = runner_mod.kill_windows(
            4242, popen=child, grace_s=5,
            signal_fn=self.signal_fn(then=child.die),
            tree_kill_fn=self.tree_kill(), sleep_fn=lambda s: None, clock_fn=_ticker())
        self.assertEqual([(4242, 1)], self.signals,
                         "CTRL_BREAK_EVENT is signal 1 and it goes to the pid, which is the "
                         "process-group id because the child was spawned with "
                         "CREATE_NEW_PROCESS_GROUP (§17.2)")
        self.assertEqual([], self.trees, "no taskkill when the child went down politely")
        self.assertEqual(runner_mod.KILL_STAGE_GRACEFUL, result["stage"])
        self.assertEqual("CTRL_BREAK_EVENT", result["signal"])

    def test_stage_two_kills_the_tree_when_the_grace_period_expires(self):
        child = FakeChild()                       # never dies
        result = runner_mod.kill_windows(
            1000, popen=child, grace_s=5, signal_fn=self.signal_fn(),
            tree_kill_fn=self.tree_kill(), sleep_fn=lambda s: None, clock_fn=_ticker())
        self.assertEqual([(1000, 1)], self.signals, "the graceful stage is still attempted")
        self.assertEqual([1000], self.trees)
        self.assertEqual(runner_mod.KILL_STAGE_FORCEFUL, result["stage"])
        self.assertEqual([5150, 4242, 1000], result["terminated_pids"],
                         "three processes died, and the event says three — a payload that "
                         "only said 'killed' could not tell a tree from a parent")
        self.assertEqual(0, result["tree_exit_code"])
        self.assertIn("taskkill /T /F", result["detail"])

    def test_a_daemon_with_no_console_cannot_deliver_stage_one_and_says_so(self):
        # The finding that decides how fabricd may be supervised: GenerateConsoleCtrlEvent
        # delivers within the CALLER'S console, and a Windows service has none. Stage 1 then
        # fails outright and every cancellation on that machine is forceful.
        def no_console(pid, sig):
            raise OSError(6, "The handle is invalid")

        child = FakeChild()
        result = runner_mod.kill_windows(
            1000, popen=child, grace_s=5, signal_fn=no_console,
            tree_kill_fn=self.tree_kill(), sleep_fn=lambda s: None, clock_fn=_ticker())
        self.assertEqual([1000], self.trees, "an undeliverable CTRL_BREAK must not abort the "
                                             "cancellation; stage 2 still runs")
        self.assertEqual(runner_mod.KILL_STAGE_FORCEFUL, result["stage"])
        self.assertIn("could not be delivered", result["detail"])

    def test_a_child_that_already_exited_is_not_reported_as_killed(self):
        child = FakeChild()
        child.die(0)
        result = runner_mod.kill_windows(4242, popen=child, signal_fn=self.signal_fn(),
                                         tree_kill_fn=self.tree_kill())
        self.assertEqual(runner_mod.KILL_STAGE_ALREADY_DEAD, result["stage"])
        self.assertEqual([], self.signals)
        self.assertEqual([], self.trees)

    def test_taskkill_that_fails_on_a_live_pid_is_unreachable_not_success(self):
        child = FakeChild()
        result = runner_mod.kill_windows(
            1000, popen=child, grace_s=5, signal_fn=self.signal_fn(),
            tree_kill_fn=lambda pid: (128, []), sleep_fn=lambda s: None, clock_fn=_ticker())
        self.assertEqual(runner_mod.KILL_STAGE_UNREACHABLE, result["stage"],
                         "claiming a kill we did not observe is the one thing the payload may "
                         "not do")
        self.assertIn("still alive", result["detail"])

    def test_taskkill_that_fails_because_the_tree_was_already_gone(self):
        # No console (so no graceful stage) and a tree that collapsed on its own: taskkill
        # exits 128 with `ERROR: The process "1000" not found.` and the honest verdict is
        # already-dead, not a kill this daemon can take credit for.
        def no_console(pid, sig):
            raise OSError(6, "The handle is invalid")

        result = runner_mod.kill_windows(
            1000, pid_start="20260817T165301.123456Z", popen=None, grace_s=5,
            signal_fn=no_console, tree_kill_fn=lambda pid: (128, []),
            alive_fn=lambda pid, want: False, sleep_fn=lambda s: None, clock_fn=_ticker())
        self.assertEqual(runner_mod.KILL_STAGE_ALREADY_DEAD, result["stage"])
        self.assertIn("the tree is gone", result["detail"])

    def test_an_adopted_child_is_judged_by_identity_not_by_a_popen(self):
        # After a daemon restart there is no Popen (§4.3), so liveness is pid+pid_start.
        asked = []

        def alive(pid, want):
            asked.append((pid, want))
            return False

        result = runner_mod.kill_windows(
            1000, pid_start="20260817T165301.123456Z", popen=None, grace_s=5,
            signal_fn=self.signal_fn(), tree_kill_fn=self.tree_kill(), alive_fn=alive,
            sleep_fn=lambda s: None, clock_fn=_ticker())
        self.assertEqual(runner_mod.KILL_STAGE_GRACEFUL, result["stage"])
        self.assertEqual([(1000, "20260817T165301.123456Z")], asked[:1])

    def real_child(self, code, capture=False):
        """A real process in its own session, reaped in cleanup whatever the test does."""
        child = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                                 stdout=subprocess.PIPE if capture else None)

        def finish():
            try:
                os.killpg(os.getpgid(child.pid), signal.SIGKILL)
            except OSError:
                pass
            if child.stdout is not None:
                child.stdout.close()
            child.wait()

        self.addCleanup(finish)
        return child

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_the_posix_stages_still_report_which_one_ended_it(self):
        # The same vocabulary on the platform that has SIGTERM, so the payload's meaning does
        # not change with the runner's OS.
        child = self.real_child("import time; time.sleep(30)")
        result = runner_mod.kill_posix(child.pid, popen=child, grace_s=5)
        self.assertEqual(runner_mod.KILL_STAGE_GRACEFUL, result["stage"])
        self.assertEqual("SIGTERM", result["signal"])
        self.assertEqual(-signal.SIGTERM, child.wait())

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_a_posix_child_that_ignores_sigterm_is_killed_forcefully(self):
        code = ("import signal, sys, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "sys.stdout.write('ready\\n'); sys.stdout.flush()\n"
                "time.sleep(30)\n")
        child = self.real_child(code, capture=True)
        child.stdout.readline()                   # not racing the handler's installation
        result = runner_mod.kill_posix(child.pid, popen=child, grace_s=1)
        self.assertEqual(runner_mod.KILL_STAGE_FORCEFUL, result["stage"])
        self.assertEqual("SIGKILL", result["signal"])
        self.assertEqual(-signal.SIGKILL, child.wait())

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_a_posix_kill_of_a_pid_that_is_gone_is_not_a_claimed_kill(self):
        result = runner_mod.kill_posix(dead_pid(), pid_start="", popen=None, grace_s=1,
                                       alive_fn=lambda pid, want: False)
        self.assertEqual(runner_mod.KILL_STAGE_ALREADY_DEAD, result["stage"])


@unittest.skipIf(os.name == "nt",
                 "POSIX syscall simulation; native Windows acceptance is TheTreeMustDie")
class WindowsCancellationThroughTheDaemon(RunnerTestCase):
    """A whole cancel, through a Runner whose `platform_name` is win32.

    Everything except the two syscalls darwin cannot make is real: a real bus, a real claim, a
    real git worktree, a real child with a real pid and a real exit code. `signal_fn` stands in
    for `GenerateConsoleCtrlEvent` by doing the POSIX thing that means the same to a process
    group, and `tree_kill_fn` stands in for `taskkill /T /F`. What is being tested is that the
    win32 path reaches the same end state and records the extra fact §17.1 demands.
    """

    def win_runner(self, argv, hooks):
        return self.make_runner(argv=argv, platform_name="win32", kill_hooks=hooks)

    def test_a_graceful_cancel_records_the_stage_and_the_child_s_real_exit_code(self):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)

        def as_if_ctrl_break(pid, sig):
            # On the box this is GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, pid). Here it is
            # the POSIX statement of the same intent: reach the whole group, politely.
            self.assertEqual(1, sig)
            os.killpg(os.getpgid(pid), signal.SIGTERM)

        daemon = self.win_runner(self.sleeper_argv(30),
                                 {"signal_fn": as_if_ctrl_break,
                                  "tree_kill_fn": lambda pid: self.fail(
                                      "stage 2 must not run when stage 1 worked")})
        daemon.run_once()
        entry = self.track(daemon, job_id)
        pid, pid_start = entry["pid"], entry["pid_start"]

        self.cancel(job_id)
        daemon.tick()
        self.drain(daemon, job_id)

        payload = self.event_for(job_id, "job-cancelled")["job"]
        self.assertEqual("graceful", payload["kill_stage"])
        self.assertEqual("CTRL_BREAK_EVENT", payload["kill_signal"])
        # The REAL code, not a fabricated one: §17.1 wants the exit code because a CTRL_BREAK
        # exit and a TerminateProcess exit are different facts. On win32 this is
        # 0xC000013A; here it is -SIGTERM. Either way it is the child's own.
        self.assertEqual(-signal.SIGTERM, payload["exit_code"])
        self.assertEqual("cancelled", claim.read_done(job_id)["outcome"])
        self.assertEqual("graceful", claim.read_done(job_id)["kill_stage"])
        self.assertFalse(proc.alive(pid, pid_start))

    def test_a_forceful_cancel_records_the_tree_it_had_to_kill(self):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        killed = []

        def as_if_taskkill(pid):
            killed.append(pid)
            os.killpg(os.getpgid(pid), signal.SIGKILL)
            return 0, [pid, pid + 1, pid + 2]

        daemon = self.win_runner(self.sleeper_argv(30),
                                 {"signal_fn": lambda pid, sig: None,   # a child that ignores
                                  "tree_kill_fn": as_if_taskkill,
                                  "sleep_fn": lambda s: None,
                                  "clock_fn": _ticker()})
        daemon.run_once()
        entry = self.track(daemon, job_id)
        pid, pid_start = entry["pid"], entry["pid_start"]

        self.cancel(job_id)
        daemon.tick()
        self.drain(daemon, job_id)

        payload = self.event_for(job_id, "job-cancelled")["job"]
        self.assertEqual("forceful", payload["kill_stage"])
        self.assertEqual([pid, pid + 1, pid + 2], payload["killed_pids"])
        self.assertEqual([pid], killed)
        self.assertEqual(-signal.SIGKILL, payload["exit_code"])
        self.assertFalse(proc.alive(pid, pid_start))

    def test_a_win32_timeout_is_killed_by_the_same_two_stages_and_says_which(self):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha, timeout_s=1)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.win_runner(
            self.sleeper_argv(30),
            {"signal_fn": lambda pid, sig: os.killpg(os.getpgid(pid), signal.SIGTERM),
             "tree_kill_fn": lambda pid: (0, [pid])})
        daemon.run_once()
        entry = self.track(daemon, job_id)
        entry["started_at"] = ids.now() - 30
        daemon.poll_children()
        failed = self.event_for(job_id, "job-failed")["job"]
        self.assertEqual("timeout", failed["reason"])
        self.assertEqual("graceful", failed["evidence"]["kill_stage"])


class TheTreeMustDie(RunnerTestCase):
    """§17.1's acceptance test: the TREE, asserted by independent enumeration.

    "Spawn a child that itself spawns a grandchild holding the worktree open, cancel, then
    assert *by independent observation* that no descendant survives — the same standard D-18
    sets for job execution (`ps`-equivalent, never the runner's own log)."

    Two tests, deliberately: the POSIX one runs here and proves the mechanism (group signal,
    grandchild included, verified with `ps -A`); the win32 one is `skipUnless` and is the thing
    to run on `A-WIN-HOST` the moment it is reachable. Neither reads the runner's log or
    the daemon's own `running` dict for its verdict.
    """

    def family_argv(self, marker):
        """A child that spawns a grandchild holding a file in the worktree open, then waits.

        The grandchild writes its pid where the test can read it — from the *worktree*, i.e.
        from the filesystem, not from anything the runner reports.
        """
        code = ("import os, subprocess, sys, time\n"
                "held = open(%r, 'w')\n"
                "grand = subprocess.Popen([sys.executable, '-c',\n"
                "    \"import time; time.sleep(300)\"])\n"
                "open('grandchild.pid', 'w').write(str(grand.pid))\n"
                "open('child.pid', 'w').write(str(os.getpid()))\n"
                "sys.stdout.write('family up\\n'); sys.stdout.flush()\n"
                "time.sleep(300)\n" % marker)
        return [sys.executable, "-c", code]

    def read_pid(self, worktree, name, timeout=20.0):
        path = os.path.join(worktree, name)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    text = f.read().strip()
                if text:
                    return int(text)
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        self.fail("%s never appeared in %s" % (name, worktree))

    def survivors_posix(self, pids):
        """Which of `pids` a fresh `ps -A` still shows as a living process.

        Independent observation, per D-18: this is the OS's own answer, and a zombie is
        excluded because a zombie is a dead process waiting to be reaped, not a survivor
        holding a worktree.
        """
        out = subprocess.run(["ps", "-A", "-o", "pid=,stat="], stdout=subprocess.PIPE)
        living = {}
        for line in out.stdout.decode("utf-8", "replace").splitlines():
            fields = line.split(None, 1)
            if len(fields) < 2:
                continue
            try:
                living[int(fields[0])] = fields[1].strip()
            except ValueError:
                continue
        return dict((pid, living[pid]) for pid in pids
                    if pid in living and not living[pid].startswith("Z"))

    @unittest.skipIf(os.name == "nt", "POSIX process enumeration")
    def test_no_descendant_survives_a_cancel(self):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        worktree = claim.worktree_path(job_id)
        daemon = self.make_runner(
            argv=self.family_argv(os.path.join(worktree, "held-open.txt")))
        daemon.run_once()
        entry = self.track(daemon, job_id)
        grandchild = self.read_pid(worktree, "grandchild.pid")
        child = self.read_pid(worktree, "child.pid")
        self.assertEqual(entry["pid"], child, "the runner's child is the family's head")
        self._children.append(grandchild)          # so a failure cannot litter the laptop
        self.assertEqual({}, self.survivors_posix([]))
        self.assertIn(grandchild, self.survivors_posix([grandchild]),
                      "the fixture is only meaningful if the grandchild is really running")

        self.cancel(job_id)
        daemon.tick()
        self.drain(daemon, job_id)

        deadline = time.time() + 10
        survivors = self.survivors_posix([child, grandchild])
        while survivors and time.time() < deadline:
            time.sleep(0.1)
            survivors = self.survivors_posix([child, grandchild])
        self.assertEqual({}, survivors,
                         "a descendant survived the cancel: it outlives the job, holds the "
                         "worktree, and appears in no event this daemon emits")
        self.assertEqual("job-cancelled", self.states_for(job_id)[-1])

    @unittest.skipUnless(sys.platform.startswith("win"),
                         "native win32 only: this is the test that has never run (§17)")
    def test_no_descendant_survives_a_cancel_on_win32(self):        # pragma: no cover
        """The same claim, enumerated by `Win32_Process` instead of `ps`.

        UNRUN as of 2026-08-17 — there is no route to `A-WIN-HOST` from the machine this
        was written on (22 closed, WinRM closed; §17). It is written out in full rather than
        described in a comment so that running it is a single command on the box rather than a
        writing session.
        """
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        worktree = claim.worktree_path(job_id)
        daemon = self.make_runner(
            argv=self.family_argv(os.path.join(worktree, "held-open.txt")))
        daemon.run_once()
        self.track(daemon, job_id)
        grandchild = self.read_pid(worktree, "grandchild.pid")
        child = self.read_pid(worktree, "child.pid")

        self.cancel(job_id)
        daemon.tick()
        self.drain(daemon, job_id)

        deadline = time.time() + 15
        survivors = self.survivors_win32([child, grandchild])
        while survivors and time.time() < deadline:
            time.sleep(0.2)
            survivors = self.survivors_win32([child, grandchild])
        self.assertEqual([], survivors,
                         "TerminateProcess kills one process; the grandchild holding the "
                         "worktree open is what /T or a Job Object is for (§17.1)")
        payload = self.event_for(job_id, "job-cancelled")["job"]
        self.assertIn(payload["kill_stage"], ("graceful", "forceful"))
        self.assertTrue(payload["kill_detail"])

    def survivors_win32(self, pids):               # pragma: no cover - win32 only
        """Which of `pids` `Win32_Process` still lists. The OS's own answer, not the runner's.

        A separate PowerShell process is used on purpose: asking the same daemon that did the
        killing would be asking the defendant.
        """
        script = ("(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -in @(%s) } "
                  "| ForEach-Object { $_.ProcessId }) -join ','"
                  % ",".join(str(int(p)) for p in pids))
        out = subprocess.run([proc.POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
                              script], stdout=subprocess.PIPE)
        text = out.stdout.decode("utf-8", "replace").strip()
        return [int(t) for t in text.split(",") if t.strip().isdigit()]


# ----- timeouts, health, and the daemon's own lifecycle ---------------------


class Timeouts(RunnerTestCase):
    def test_a_job_that_outlives_its_timeout_is_killed_and_failed(self):
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha, timeout_s=1)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.sleeper_argv(30))
        daemon.run_once()
        entry = self.track(daemon, job_id)
        pid, pid_start = entry["pid"], entry["pid_start"]
        entry["started_at"] = ids.now() - 30          # age it rather than sleep for it

        daemon.poll_children()
        failed = self.event_for(job_id, "job-failed")["job"]
        self.assertEqual("timeout", failed["reason"])
        self.assertIn("timeout_s=1", failed["detail"])
        deadline = time.time() + 5
        while time.time() < deadline and proc.alive(pid, pid_start):
            time.sleep(0.05)
        self.assertFalse(proc.alive(pid, pid_start), "the child must actually be dead")


class DaemonLifecycle(RunnerTestCase):
    def test_runner_online_carries_the_bind_labels_and_fingerprint(self):
        with open(os.path.join(self.tmp, "runners"), "w", encoding="utf-8") as f:
            f.write("%s %s os=linux,docker=true\n" % (FP, RUNNER))
        daemon = self.make_runner(argv=self.writer_argv(), name=None)
        self.assertEqual(RUNNER, daemon.name, "the inventory names the machine (D-20)")
        self.assertEqual({"os": "linux", "docker": "true"}, daemon.labels)
        daemon.announce()
        ev = self.bus_events()[0]
        self.assertEqual("runner-online", ev["state"])
        self.assertEqual("runner/%s" % RUNNER, ev["session"])
        self.assertEqual("127.0.0.1", ev["fab"]["bind"])
        self.assertEqual(FP, ev["fab"]["fingerprint"])
        self.assertEqual({"os": "linux", "docker": "true"}, ev["fab"]["labels"])

    def test_runner_health_reports_agent_auth_timestamps_and_no_token(self):
        secret = "sk-ant-oat01-NOT-A-REAL-TOKEN"
        with open(os.environ["FABRIC_AGENT_CREDENTIALS"], "w", encoding="utf-8") as f:
            json.dump({"claudeAiOauth": {"accessToken": secret, "refreshToken": secret,
                                         "expiresAt": 1786264770702,
                                         "refreshTokenExpiresAt": 1788264770702,
                                         "subscriptionType": "max"}}, f)
        daemon = self.make_runner(argv=self.writer_argv())
        daemon.health_event()
        ev = self.bus_events()[0]
        self.assertEqual("runner-health", ev["state"])
        self.assertEqual(1786264770, ev["fab"]["agent_auth"]["expires_at"])
        text, _offset = bus.read_from(0)
        self.assertNotIn(secret, text)

    def test_every_event_the_runner_emits_validates(self):
        """The bus is append-only and replayed forever: a malformed line cannot be withdrawn,
        so `emit` validates before it appends and refuses rather than writing."""
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.writer_argv())
        daemon.announce()
        daemon.health_event()
        daemon.run_once()
        self.track(daemon, job_id)
        self.drain(daemon, job_id)
        daemon.offline()
        for ev in self.bus_events():
            self.assertEqual([], events.validate(ev), ev)
        self.assertFalse(daemon.emit({"not": "an event"}))

    def test_the_daemon_serves_the_get_only_surface_and_reports_itself(self):
        """The two halves together: the daemon listens, and what it says about itself is what
        the api module measures."""
        daemon = self.make_runner(argv=self.writer_argv(), port=0)
        httpd = daemon.serve()
        self.addCleanup(daemon.shutdown)
        self.assertEqual("127.0.0.1", httpd.server_address[0])
        self.assertNotEqual(0, daemon.port)

        from tests.test_api import provision_local_credential, raw_request
        # A bare loopback caller gets only liveness and the route table (security review R1), so the
        # full self-report is read the way a co-located tool reads it: with a credential.
        secret = provision_local_credential()
        status, _headers, body = raw_request(daemon.bind, daemon.port, "GET", "/api/health",
                                             {"Authorization": "Bearer " + secret})
        self.assertEqual(200, status)
        payload = json.loads(body)
        self.assertEqual(RUNNER, payload["runner"])
        self.assertEqual(FP, payload["fingerprint"])
        self.assertEqual(["GET"], payload["methods"])
        status, headers, _body = raw_request(daemon.bind, daemon.port, "POST", "/api/health")
        self.assertEqual(405, status)
        self.assertIn("GET", headers.get("allow", ""))

    def test_shutdown_records_runner_offline_and_leaves_the_children_alone(self):
        """A restart adopts them (D-10); killing a job because its supervisor restarted would
        make every deploy a lost run."""
        repo, sha = self.make_repo()
        spec = self.spec_dict(repo=repo, ref=sha)
        job_id = spec["job_id"]
        self.queue(spec)
        daemon = self.make_runner(argv=self.sleeper_argv(30))
        daemon.run_once()
        entry = self.track(daemon, job_id)
        daemon.shutdown()
        self.assertEqual("runner-offline", self.bus_events()[-1]["state"])
        self.assertTrue(proc.alive(entry["pid"], entry["pid_start"]),
                        "the child must survive its daemon")
        os.kill(entry["pid"], 9)


class PromptFileCannotEscapeTheWorktreeTest(unittest.TestCase):
    """`prompt_file` is read from a spec that arrived OVER THE BUS. It must stay inside.

    `default_argv` resolves `prompt_file` against the job's worktree and refuses anything that
    resolves outside it. Without that check a posted spec could name
    `../../../../etc/passwd` — or any file the runner user can read — and have its contents
    handed to an agent as a prompt, which is an exfiltration primitive rather than a bug.

    The guard existed and NO TEST REACHED IT, found by `tests/unreached_raises.py`. Reachable,
    just unexercised — but "the security check is fine, nobody has ever run it" is exactly the
    sentence this session has been finding untrue elsewhere, so it is exercised now.

    Note the traversal cases use `realpath`, so a symlink pointing out of the tree is caught
    too: that is the reason the code compares resolved paths rather than doing string surgery
    on the relative one.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-prompt-escape-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.worktree = os.path.join(self.tmp, "worktree")
        os.makedirs(self.worktree)
        self.outside = os.path.join(self.tmp, "secret.txt")
        with open(self.outside, "w", encoding="utf-8") as handle:
            handle.write("a credential a spec must not be able to read\n")

    def _spec(self, prompt_file):
        return spec_mod.JobSpec(
            job_id="20260825-000000-aaaaaa", requester="conductor",
            assignee={"name": "r", "fingerprint": "SHA256:" + "a" * 43},
            repo="/tmp/r.git", ref="0" * 40, prompt="", prompt_file=prompt_file,
            artifact="out/x.txt", timeout_s=60)

    def test_a_relative_escape_is_refused(self):
        for escape in ("../secret.txt", "../../secret.txt", "a/../../secret.txt"):
            with self.assertRaises(ValueError) as caught:
                runner_mod.default_argv(self._spec(escape), self.worktree)
            self.assertIn("escapes the worktree", str(caught.exception),
                          "%r was not refused by the traversal guard" % escape)

    def test_an_absolute_path_outside_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            runner_mod.default_argv(self._spec(self.outside), self.worktree)
        self.assertIn("escapes the worktree", str(caught.exception))

    def test_a_symlink_pointing_outside_is_refused(self):
        """`realpath` is what makes this work; a string check on the relative path would not."""
        link = os.path.join(self.worktree, "innocent.txt")
        try:
            os.symlink(self.outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable on this platform")
        with self.assertRaises(ValueError) as caught:
            runner_mod.default_argv(self._spec("innocent.txt"), self.worktree)
        self.assertIn("escapes the worktree", str(caught.exception))

    def test_a_prompt_file_inside_the_worktree_is_read(self):
        """The other direction: the guard must not refuse the normal case."""
        inside = os.path.join(self.worktree, "prompts")
        os.makedirs(inside)
        with open(os.path.join(inside, "task.md"), "w", encoding="utf-8") as handle:
            handle.write("do the thing")
        argv = runner_mod.default_argv(self._spec("prompts/task.md"), self.worktree)
        self.assertTrue(argv, "a legitimate prompt_file produced no argv")
        self.assertIn("do the thing", " ".join(argv))


class ExtensionHooks(RunnerTestCase):
    """The hooks into modules that may or may not be installed. Stubs go in `sys.modules`; a `None` entry
    there is how a module is made missing, so these hold once the real modules exist."""

    NAMES = ("projectops", "sessionend", "lanefacts", "housekeeping")

    def setUp(self):
        super(ExtensionHooks, self).setUp()
        self.calls = []
        patcher = mock.patch.dict(sys.modules, dict(("galaxybrain." + n, None) for n in self.NAMES))
        patcher.start()
        self.addCleanup(patcher.stop)

    def stub(self, name, **functions):
        module = types.ModuleType("galaxybrain." + name)
        module.__dict__.update(functions)
        sys.modules["galaxybrain." + name] = module
        return module

    def recorder(self, name, result=None):
        def record(*args):
            self.calls.append((name,) + args)
            return result
        return record

    def test_a_missing_module_is_None(self):
        for name in self.NAMES:
            self.assertIsNone(runner_mod._ext_module(name))

    def test_an_import_error_inside_a_module_propagates(self):
        package = os.path.join(self.tmp, "ext")
        os.makedirs(package)
        with open(os.path.join(package, "extbroken.py"), "w", encoding="utf-8") as f:
            f.write("import no_such_dependency_c01b\n")
        with mock.patch.object(galaxybrain, "__path__", list(galaxybrain.__path__) + [package]):
            importlib.invalidate_caches()
            with self.assertRaises(ImportError) as caught:
                runner_mod._ext_module("extbroken")
        self.assertEqual("no_such_dependency_c01b", caught.exception.name)

    def test_requests_are_not_ours_without_the_module(self):
        daemon = self.make_runner()
        for state in ("project-open-requested", "project-evict-requested", "session-end-requested"):
            self.assertIs(False, daemon.handle_event({"state": state}))

    def test_requests_go_to_their_module(self):
        self.stub("projectops", handle=self.recorder("projectops", True))
        self.stub("sessionend", handle=self.recorder("sessionend", True))
        daemon = self.make_runner()
        expected = []
        for state, name in (("project-open-requested", "projectops"),
                            ("project-evict-requested", "projectops"),
                            ("session-end-requested", "sessionend")):
            # addressed to this runner and signed by its pinned conductor: only such a line reaches a module (C3)
            ev = events.base("x/%s" % state, state, msg="m", source="conductor")
            ev[remotesig.BODY_KEYS[state]] = {"name": "n1", "assignee": {"name": RUNNER, "fingerprint": FP}}
            self.assertEqual("", remotesig.sign_exec(ev))
            self.assertIs(True, daemon.handle_event(ev))
            expected.append((name, daemon, ev))
        self.assertEqual(expected, self.calls)

    def test_tick_calls_both_in_order(self):
        self.stub("lanefacts", tick=self.recorder("lanefacts"))
        self.stub("housekeeping", tick=self.recorder("housekeeping"))
        daemon = self.make_runner()
        daemon.tick()
        self.assertEqual([("lanefacts", daemon), ("housekeeping", daemon)], self.calls)

    def test_a_raising_tick_is_logged_and_does_not_stop_the_runner(self):
        def boom(_daemon):
            raise RuntimeError("free text that must not be logged")
        self.stub("lanefacts", tick=boom)
        self.stub("housekeeping", tick=self.recorder("housekeeping"))
        daemon = self.make_runner()
        lines = []
        daemon.log = lines.append
        report = daemon.tick()
        self.assertIn("handled", report)
        self.assertEqual([("housekeeping", daemon)], self.calls)
        self.assertEqual(["lanefacts tick failed: RuntimeError"],
                         [line for line in lines if "tick failed" in line])


if __name__ == "__main__":
    unittest.main()


class NameIsPinnedAndDeliberate(RunnerTestCase):
    """A host resolves ONE canonical runner name and pins it, so the macOS hostname flap
    (Mac -> My-MacBook -> laptop) can never silently rename a known machine. A rename is a
    deliberate operator act: edit the inventory, pass --name, or set the env."""

    def _write_inventory(self, name):
        with open(os.path.join(self.tmp, "runners"), "w", encoding="utf-8") as f:
            f.write("%s %s os=darwin,host=10.0.0.1\n" % (FP, name))

    def _pin(self):
        path = os.path.join(self.tmp, "runner-name")
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read().strip()

    def test_inventory_name_wins_and_is_pinned(self):
        self._write_inventory("canonical")
        daemon = self.make_runner(name=None)
        self.assertEqual("canonical", daemon.name)
        self.assertEqual("canonical", self._pin())

    def test_pinned_name_survives_inventory_loss_no_hostname_flap(self):
        self._write_inventory("canonical")
        self.make_runner(name=None)                          # resolves + pins "canonical"
        os.remove(os.path.join(self.tmp, "runners"))         # inventory briefly gone
        daemon = self.make_runner(name=None)                 # must NOT fall to the hostname
        self.assertEqual("canonical", daemon.name)

    def test_explicit_name_overrides_and_repins(self):
        self._write_inventory("canonical")
        daemon = self.make_runner(name="explicit")
        self.assertEqual("explicit", daemon.name)
        self.assertEqual("explicit", self._pin())

    def test_env_name_used_when_no_inventory(self):
        os.environ["FABRIC_RUNNER_NAME"] = "envname"
        try:
            daemon = self.make_runner(name=None)
            self.assertEqual("envname", daemon.name)
            self.assertEqual("envname", self._pin())
        finally:
            os.environ.pop("FABRIC_RUNNER_NAME", None)


class DiskFreeIsReportedOnEveryPlatform(unittest.TestCase):
    """host-b reported disk_free_bytes null (no os.statvfs on Windows) and then filled up."""

    def test_a_real_directory_reports_a_positive_integer(self):
        from galaxybrain import runner as runner_mod
        free = runner_mod._disk_free(os.path.dirname(os.path.abspath(__file__)))
        self.assertIsInstance(free, int)
        self.assertGreater(free, 0)

    def test_it_does_not_call_statvfs_itself(self):
        # Windows has no os.statvfs. shutil.disk_usage is the portable call (on POSIX it uses
        # statvfs internally, so it is stubbed here to keep the test about _disk_free).
        from galaxybrain import runner as runner_mod
        saved = getattr(os, "statvfs", None)
        if saved is not None:
            del os.statvfs
            self.addCleanup(setattr, os, "statvfs", saved)
        real = shutil.disk_usage
        shutil.disk_usage = lambda path: type("U", (), {"free": 4242})()
        self.addCleanup(setattr, shutil, "disk_usage", real)
        self.assertEqual(4242, runner_mod._disk_free("."))

    def test_a_missing_path_is_None_not_a_crash(self):
        from galaxybrain import runner as runner_mod
        self.assertIsNone(runner_mod._disk_free(os.path.join("no", "such", "dir", "x")))
