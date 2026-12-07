"""A read never creates state. CONTRACT §16.27, pinned so it cannot come back.

The defect this file exists to prevent was found in the operator's real home directory: `~/.fabric`
appeared on the conductor with two empty directories in it, no token, no keys, no bus, and no
credentials — the residue of *asking a question*. Every path helper under `state_home()` was
`ensure_dir()` wrapped around a `join`, so **computing** a path wrote to disk, and every
reader inherited that: `GET /api/health`, `/api/jobs`, `/api/jobs/<id>`, `/api/jobs/<id>/log`,
`/api/sessions` and the session stream route all provisioned the machine they were only being
asked to describe, as did `gb jobs`, `gb job`, `gb logs` and `gb sessions`.

Three reasons this is worth a whole test file rather than a one-line fix and a shrug, and the
first is the one that actually bites:

1. **A read that mutates cannot be trusted on a machine you are diagnosing.** The tool you
   reach for when something is wrong is the tool that must not change the evidence.
2. **The directory's existence stops being evidence.** "Is this host provisioned yet?" is
   answered by looking; a helper that creates on read makes the answer always yes, so the
   question can no longer be asked at all.
3. **`preflight.run()` promises in its own docstring that nothing there mutates state**, and
   the helpers quietly broke that promise underneath it. Measurement exonerated `preflight`
   itself (it creates nothing), which is precisely why the promise has to be kept by test:
   the module that made it is not the module that could break it.

The test shape is the whole point: `FABRIC_STATE` is pointed at a path inside `mkdtemp()`
that **does not exist**, a read is performed, and the assertion is that the path *still* does
not exist. Not "is empty" — absent. An empty directory is the defect, not the fix.

The write sites are asserted in the other direction in `WriteSitesCreateTestCase`, because
"nothing creates anything" would be trivially satisfiable and catastrophic: the first claim on
a fresh machine must still be able to open `jobs/<id>.claim` with `O_EXCL`.

Nothing here writes outside its own `mkdtemp()` (CONTRACT §0.2): `FABRIC_STATE`, `FABRIC_BUS`,
`FABRIC_AGENT_CREDENTIALS` and `FABRIC_CONDUCTOR` are all redirected into it, and the CLI
subprocesses inherit that environment rather than the developer's.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

import galaxybrain
from galaxybrain import api, bus, claim, federation, preflight, proc, sessions, transport

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FABRIC_CLI = os.path.join(REPO_ROOT, "bin", "gb")

#: Shaped like a real id (ids.py) so nothing refuses it for its shape; no such job exists.
MISSING_JOB = "20260817-000000-aaaaaa"

HAVE_TMUX = shutil.which("tmux") is not None


class _StateHomeCase(unittest.TestCase):
    """A `FABRIC_STATE` inside `mkdtemp()` that deliberately does not exist yet."""

    #: Set per subclass: True to create the state dir in setUp, False to leave it absent.
    CREATE_STATE = False

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-inert-")
        self.state = os.path.join(self.tmp, "state")
        self.keys = ("FABRIC_STATE", "FABRIC_BUS", "FABRIC_AGENT_CREDENTIALS",
                     "FABRIC_CONDUCTOR", "FABRIC_TMUX_SOCKET", "GB_TMUX_SOCKET", "CC_COCKPIT_STATE")
        self._saved = {k: os.environ.get(k) for k in self.keys}
        os.environ["GB_STATE"] = self.state
        os.environ["FABRIC_STATE"] = self.state
        # The bus resolves separately (§2) and `bus.append` makes its own parent, so it gets
        # its own directory: a test that let the bus land inside `state` could not tell an
        # append from the defect it is measuring.
        os.environ["GB_BUS"] = os.path.join(self.tmp, "bus", "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "bus", "events.jsonl")
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "credentials.json")
        os.environ.pop("FABRIC_CONDUCTOR", None)
        os.environ.pop("GB_TMUX_SOCKET", None)
        os.environ.pop("FABRIC_TMUX_SOCKET", None)
        os.environ.pop("CC_COCKPIT_STATE", None)
        if self.CREATE_STATE:
            os.makedirs(self.state, mode=0o700)

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def child_env(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = REPO_ROOT + os.pathsep + env.get("PYTHONPATH", "")
        return env

    def assert_state_absent(self, what):
        """The assertion the whole file is built around, with the residue named on failure."""
        if not os.path.exists(self.state):
            return
        residue = []
        for dirpath, dirnames, filenames in os.walk(self.state):
            for name in dirnames:
                residue.append(os.path.relpath(os.path.join(dirpath, name), self.state) + "/")
            for name in filenames:
                residue.append(os.path.relpath(os.path.join(dirpath, name), self.state))
        self.fail("%s created %s (CONTRACT §16.27: a read must leave a fresh FABRIC_STATE "
                  "still non-existent; found %s)"
                  % (what, self.state, sorted(residue) or ["the state root itself"]))


class PathHelpersComputeTestCase(_StateHomeCase):
    """The helpers themselves: a path is arithmetic on strings, not an act."""

    def test_no_path_helper_creates_anything(self):
        helpers = (
            ("galaxybrain.state_home", galaxybrain.state_home),
            ("galaxybrain.jobs_dir", galaxybrain.jobs_dir),
            ("galaxybrain.peer_dir", galaxybrain.peer_dir),
            ("galaxybrain.federation_dir", galaxybrain.federation_dir),
            ("galaxybrain.peers_dir", galaxybrain.peers_dir),
            ("sessions.sessions_dir", sessions.sessions_dir),
            ("transport.key_path", transport.key_path),
            ("transport.pub_path", transport.pub_path),
            ("transport.fingerprint_path", transport.fingerprint_path),
            ("transport.token_path", transport.token_path),
            ("transport.admitted_path", transport.admitted_path),
            ("transport.conductor_path", transport.conductor_path),
        )
        for name, fn in helpers:
            path = fn()
            self.assertTrue(path.startswith(self.state), "%s escaped FABRIC_STATE: %s"
                            % (name, path))
            self.assert_state_absent(name + "()")

    def test_per_job_and_per_session_paths_create_nothing(self):
        for name, fn in (("claim.claim_path", claim.claim_path),
                         ("claim.done_path", claim.done_path),
                         ("claim.child_path", claim.child_path),
                         ("claim.log_path", claim.log_path),
                         ("claim.worktree_path", claim.worktree_path),
                         ("api.spec_path", api.spec_path)):
            fn(MISSING_JOB)
            self.assert_state_absent(name + "()")
        for name, fn in (("sessions.record_path", sessions.record_path),
                         ("sessions.stream_path", sessions.stream_path),
                         ("sessions.lock_path", sessions.lock_path),
                         ("sessions.base_offset_path", sessions.base_offset_path)):
            fn("fabtest-inert")
            self.assert_state_absent(name + "()")
        federation.cursor_path("peerx")
        self.assert_state_absent("federation.cursor_path()")


class ReadHelpersAreInertTestCase(_StateHomeCase):
    """The module-level reads §16.27 measured, each one asserted absent afterwards."""

    def test_claim_reads_create_nothing(self):
        self.assertEqual(claim.read_claim(MISSING_JOB), {})
        self.assertEqual(claim.read_done(MISSING_JOB), {})
        self.assertEqual(claim.read_child(MISSING_JOB), {})
        self.assertFalse(claim.has_claim(MISSING_JOB))
        self.assertFalse(claim.has_done(MISSING_JOB))
        self.assertEqual(claim.claim_ids(), [])
        self.assertEqual(claim.reconcile(), [])
        self.assert_state_absent("the claim read helpers")

    def test_api_payload_builders_create_nothing(self):
        self.assertEqual(api.job_ids(), [])
        self.assertEqual(api.job_counts()["total"], 0)
        self.assertEqual(api.jobs_payload()["count"], 0)
        self.assertIsNone(api.job_payload(MISSING_JOB))
        self.assertEqual(api.read_spec(MISSING_JOB), {})
        self.assertEqual(api.sessions_payload()["count"], 0)
        api.health_payload(api.Context(name="inert", bind="127.0.0.1", token=""))
        self.assert_state_absent("the api payload builders")

    def test_session_reads_create_nothing(self):
        self.assertEqual(sessions.list_sessions(), [])
        self.assertIsNone(sessions.get_session("fabtest-inert"))
        # A stream read for a session with no record refuses, and refuses without writing:
        # the refusal is the honest answer on a machine that has never hosted a session.
        self.assertRaises(sessions.SessionError, sessions.read_stream, "fabtest-inert", 0)
        self.assert_state_absent("the sessions read helpers")

    def test_federation_reads_create_nothing(self):
        state = federation.read_state("peerx")
        self.assertEqual(state["offset"], 0)
        self.assertFalse(federation.is_stopped("peerx"))
        self.assert_state_absent("the federation read helpers")

    def test_transport_reads_create_nothing(self):
        self.assertEqual(transport.read_token(), "")
        self.assertFalse(transport.token_ok("anything"))
        self.assertEqual(transport.read_admitted(), {})
        self.assertFalse(transport.is_admitted("SHA256:nobody"))
        self.assertEqual(transport.read_conductor(), {})
        self.assert_state_absent("the transport read helpers")

    def test_preflight_run_creates_nothing(self):
        """§16.27 exonerated `preflight.run()` by measurement. This keeps it exonerated.

        `preflight`'s own docstring says nothing there mutates state — a promise it could
        keep perfectly while the path helpers broke it underneath, which is exactly what had
        happened. So the promise is measured here rather than trusted.
        """
        result = preflight.run()
        self.assertIn("state_home", result)
        self.assert_state_absent("preflight.run()")


INERT_TOKEN = "inert-test-token"


class ReadRoutesAreInertTestCase(_StateHomeCase):
    """Over a real socket, against the running server. The claim `API.md` is built on.

    In-process payload builders are checked above; this checks the thing a cockpit actually
    talks to, because the route handler does more than call one builder (it resolves offsets,
    opens logs, and reaches for the token file on every request).
    """

    def setUp(self):
        _StateHomeCase.setUp(self)
        # `ctx.token` is the in-memory override: a loopback caller confers no identity since
        # 2026-11-27, so the reads present a bearer, and the override is the one credential
        # path that cannot itself create state in the home this test proves stays absent.
        ctx = api.Context(name="inert", bind="127.0.0.1", token=INERT_TOKEN)
        self.httpd, _thread = api.serve(ctx, bind="127.0.0.1", port=0)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def get(self, path):
        """Status and body, with the response closed either way.

        An `HTTPError` is itself a response object holding a socket; letting it fall out of
        scope unread and unclosed leaks an fd and a `ResourceWarning`, and four of the seven
        paths below are expected 404s.
        """
        req = urllib.request.Request(self.base + path,
                                     headers={"Authorization": "Bearer " + INERT_TOKEN})
        try:
            resp = urllib.request.urlopen(req, timeout=10)
            try:
                return resp.status, resp.read()
            finally:
                resp.close()
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read()
            finally:
                exc.close()

    def test_every_get_route_leaves_a_fresh_state_home_absent(self):
        paths = ("/api/health", "/api/bus", "/api/jobs",
                 "/api/jobs/%s" % MISSING_JOB, "/api/jobs/%s/log" % MISSING_JOB,
                 "/api/sessions", "/api/sessions/fabtest-inert/stream",
                 "/api/sessions/fabtest-inert/screen")
        for path in paths:
            status, _body = self.get(path)
            self.assertIn(status, (200, 404), "%s answered %s" % (path, status))
            self.assert_state_absent("GET " + path)

    def test_a_bare_loopback_refusal_is_inert_too(self):
        """The 401 a bare loopback caller now gets (loopback confers no identity) must not
        create anything either: asking whether `loopback-trusted` exists is a stat, not a
        write."""
        for path in ("/api/bus", "/api/jobs", "/api/sessions"):
            try:
                urllib.request.urlopen(self.base + path, timeout=10).close()
                self.fail("%s answered a bare loopback caller" % path)
            except urllib.error.HTTPError as exc:
                self.assertEqual(401, exc.code, path)
                exc.close()
            self.assert_state_absent("bare GET " + path)

    def test_health_still_answers_with_no_state_directory_at_all(self):
        """Inertness must not be bought with a 500 — the route still has to work."""
        status, body = self.get("/api/health")
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["jobs"]["total"], 0)
        self.assert_state_absent("GET /api/health")


class ReadCommandsAreInertTestCase(_StateHomeCase):
    """The four CLI reads §16.27 named, plus the ones the audit did not name.

    Run as subprocesses on purpose: `bin/gb` is a script, not an importable module, and
    the defect was reproduced from a shell (`FABRIC_STATE=<fresh> gb jobs`). Reproducing
    it the same way is what makes the fix credible.
    """

    def run_cli(self, *argv):
        proc_result = subprocess.run(
            [sys.executable, FABRIC_CLI] + list(argv),
            env=self.child_env(), cwd=self.tmp, timeout=120,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return proc_result

    def test_read_only_commands_leave_the_state_home_absent(self):
        for argv in (("jobs",), ("jobs", "--json"),
                     ("job", MISSING_JOB), ("logs", MISSING_JOB),
                     ("sessions",), ("sessions", "--json"),
                     ("runners",), ("peers",), ("conductor",),
                     ("attach", "fabtest-inert"), ("preflight",)):
            self.run_cli(*argv)
            self.assert_state_absent("fabric " + " ".join(argv))


class WriteSitesCreateTestCase(_StateHomeCase):
    """The other half. Creation moved to the write sites; prove it arrived there.

    Without this, "no helper creates anything" is satisfiable by a package that cannot record
    a job at all — and the failure would appear on the first real claim on a fresh machine, as
    an ENOENT from `O_EXCL`, at the exact moment nothing is allowed to go wrong.
    """

    def test_claim_creates_the_jobs_directory(self):
        self.assertTrue(claim.claim(MISSING_JOB, {"job_id": MISSING_JOB, "pid_start": "1"}))
        self.assertTrue(os.path.isdir(galaxybrain.jobs_dir()))
        self.assertTrue(os.path.exists(claim.claim_path(MISSING_JOB)))

    def test_record_child_creates_the_jobs_directory_on_its_own(self):
        """No claim first, deliberately: a writer may not depend on another writer's mkdir."""
        self.assertTrue(claim.record_child(MISSING_JOB, 1234, "9999"))
        self.assertTrue(os.path.exists(claim.child_path(MISSING_JOB)))

    def test_write_done_creates_the_jobs_directory_on_its_own(self):
        """A refusal writes a done record with no claim before it (§16.23), so this is
        genuinely the first thing to touch `jobs/` when a fresh machine's first job is
        refused. `mkstemp` into a missing directory would turn that refusal into a crash."""
        claim.write_done(MISSING_JOB, {"outcome": "refused"})
        self.assertTrue(os.path.isdir(galaxybrain.jobs_dir()))
        self.assertEqual(claim.read_done(MISSING_JOB)["outcome"], "refused")

    def test_the_job_log_directory_is_created_by_the_spawn(self):
        log = claim.log_path(MISSING_JOB)
        pid, _pid_start = proc.spawn_to_file(
            [sys.executable, "-c", "pass"], self.tmp, {}, log)
        self.assertTrue(pid > 0)
        self.assertTrue(os.path.isdir(galaxybrain.jobs_dir()))
        self.assertTrue(os.path.exists(log))
        child = proc.spawned_popen(pid)       # waited here so no zombie outlives the test
        if child is not None:
            child.wait(timeout=30)

    def test_ensure_identity_creates_the_peer_directory(self):
        info = transport.ensure_identity()
        self.assertTrue(info["fingerprint"].startswith("SHA256:"))
        self.assertTrue(os.path.isdir(galaxybrain.peer_dir()))
        self.assertTrue(os.path.exists(transport.fingerprint_path()))

    def test_ensure_token_creates_the_token_file(self):
        token = transport.ensure_token()
        self.assertEqual(len(token), transport.TOKEN_BYTES * 2)
        self.assertTrue(os.path.exists(transport.token_path()))
        self.assertEqual(transport.read_token(), token)

    def test_cursor_writes_create_their_own_directories(self):
        """`bus.write_cursor` makes the parent, which is why `federation_dir()` and
        `peers_dir()` did not need `ensure_` calls threaded through their callers."""
        bus.write_cursor(federation.cursor_path("peerx"), 42)
        self.assertEqual(federation.read_state("peerx")["offset"], 42)
        bus.write_cursor(os.path.join(galaxybrain.peers_dir(), "conductor.cursor"), 7)
        self.assertTrue(os.path.isdir(galaxybrain.peers_dir()))

    def test_the_ensure_helpers_create_what_they_name(self):
        for fn, plain in ((galaxybrain.ensure_jobs_dir, galaxybrain.jobs_dir),
                          (galaxybrain.ensure_peer_dir, galaxybrain.peer_dir),
                          (galaxybrain.ensure_federation_dir, galaxybrain.federation_dir),
                          (galaxybrain.ensure_peers_dir, galaxybrain.peers_dir),
                          (sessions.ensure_sessions_dir, sessions.sessions_dir)):
            self.assertFalse(os.path.exists(plain()))
            self.assertEqual(fn(), plain())
            self.assertTrue(os.path.isdir(plain()))

    @unittest.skipUnless(HAVE_TMUX, "tmux is not installed")
    def test_sessions_create_creates_the_sessions_directory(self):
        """Against a **private** tmux server (`-L`), so no session of the operator's is visible to
        this test, let alone reachable by it (the same guard `test_sessions.py` uses)."""
        os.environ["GB_TMUX_SOCKET"] = "fabtest-inert-sock"
        os.environ["FABRIC_TMUX_SOCKET"] = "fabtest-inert-sock"
        name = "fabtest-inert-create"
        try:
            rec = sessions.create("fabtest-runner", name,
                                  {"kind": "pinned", "command": ["sleep", "60"]})
            self.assertEqual(rec["name"], name)
            self.assertTrue(os.path.isdir(sessions.sessions_dir()))
            self.assertTrue(os.path.exists(sessions.record_path(name)))
            self.assertTrue(os.path.exists(sessions.stream_path(name)))
        finally:
            try:
                sessions.end(name, "test cleanup")
            except sessions.SessionError:
                pass
            subprocess.run([shutil.which("tmux"), "-L", "fabtest-inert-sock", "kill-server"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
