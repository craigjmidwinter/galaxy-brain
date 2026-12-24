"""gb-actions (galaxybrain/actions_runners.py, bin/gb-actions): runners for PRIVATE repos on our own machines.

NO TEST HERE MAKES A REAL CALL. GitHub is `FakeGitHub`, an injected transport (and once, the same fake behind an
http.server on 127.0.0.1, to exercise the urllib transport); ssh, `gh`, systemctl and every other child process
are injected recorders. The properties under test: the repo gate refuses before anything is minted; the code never
appears in any argv, output or log; the runner host's files say what the docs say; default OFF.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import shlex
import shutil
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer

from galaxybrain import actions_runners as ar

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(HERE), "bin", "gb-actions")

REG_TOKEN = "AREGTOKENSENTINEL0123456789ABCDEFG"
REMOVE_TOKEN = "AREMOVETOKENSENTINEL0123456789ABCD"
JIT_CODE = "eyJKSVRTRU5USU5FTCI6InZhbHVlIn0" + "A" * 40
PAT = "github_pat_PATSENTINEL_0123456789abcdef"
LOGIN = "gho_LOGINSENTINEL0123456789"
SENTINELS = (REG_TOKEN, REMOVE_TOKEN, JIT_CODE, PAT, LOGIN)
SHA256 = "ab" * 32
NO_SCAN = lambda s: {"count": 0, "more": False, "first": []}       # noqa: E731 - never scan this machine in tests
ORG = {"login": "acme", "type": "Organization"}
ME_LOGIN = "operator-login"
USER = {"login": ME_LOGIN, "type": "User"}
MEMINFO = "MemTotal:        8000000 kB\nMemAvailable:    3500000 kB\n"


def _load_bin():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("gb_actions_bin", BIN)
    spec = importlib.util.spec_from_loader("gb_actions_bin", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class FakeGitHub(object):
    """GitHub's REST API, in memory. Records every call; `fail` maps a path fragment to a status to return."""

    def __init__(self, repos=None, jobs=None):
        self.repos = repos if repos is not None else {
            "acme/private-app": {"private": True, "visibility": "private", "fork": False, "allow_forking": False, "owner": ORG,
                                 "full_name": "acme/private-app"},
        }
        self.jobs = jobs or {}            # repo -> [job dicts]
        self.fork_pr = {}                 # repo -> the fork-PR settings object; absent: run_workflows False
        self.fork_pr_missing = set()      # repos whose fork-PR endpoint answers 404
        self.collab = {}                  # repo -> [logins]; absent: the owner alone
        self.workflows = {}               # repo -> {path: text}; absent: no .github/workflows
        self.runners = {}                 # repo -> [{"id", "name"}]: self-hosted runners registered to it
        self.deleted = []                 # (repo, runner id) the API was asked to delete
        self.calls = []
        self.fail = {}
        self.minted = []

    def __call__(self, method, url, headers, body):
        path = url.split("://", 1)[1].split("/", 1)[1]
        path = "/" + path
        self.calls.append((method, path, dict(headers)))
        if getattr(self, "redirect", False) and not path.startswith("/elsewhere"):
            return 302, {"Location": "/elsewhere" + path}, b""
        for frag, status in self.fail.items():
            if frag in path:
                hdr = {"Retry-After": "7"} if status == 429 else {}
                return status, hdr, b""
        parts = path.split("?")[0].strip("/").split("/")
        if parts == ["user"]:
            return 200, {}, json.dumps({"login": ME_LOGIN}).encode()
        if parts[0] != "repos" or len(parts) < 3:
            return 404, {}, b""
        repo = parts[1] + "/" + parts[2]
        rest = parts[3:]
        if method == "GET" and not rest:
            if repo not in self.repos:
                return 404, {}, b""
            return 200, {}, json.dumps(self.repos[repo]).encode()
        if method == "GET" and rest == ["actions", "permissions", "fork-pr-workflows-private-repos"]:
            if repo in self.fork_pr_missing:
                return 404, {}, b""
            return 200, {}, json.dumps(self.fork_pr.get(repo, {
                "run_workflows_from_fork_pull_requests": False, "send_write_tokens_to_workflows": False,
                "send_secrets_and_variables": False, "require_approval_for_fork_pr_workflows": True})).encode()
        if method == "GET" and rest == ["actions", "runners"]:
            rows = self.runners.get(repo, [])
            return 200, {}, json.dumps({"total_count": len(rows), "runners": rows}).encode()
        if method == "DELETE" and len(rest) == 3 and rest[:2] == ["actions", "runners"]:
            rid = int(rest[2])
            self.deleted.append((repo, rid))
            self.runners[repo] = [r for r in self.runners.get(repo, []) if r["id"] != rid]
            return 204, {}, b""
        if method == "GET" and rest == ["collaborators"]:
            owner = (self.repos.get(repo, {}).get("owner") or {}).get("login", "acme")
            return 200, {}, json.dumps([{"login": l} for l in self.collab.get(repo, [owner])]).encode()
        if method == "GET" and rest[:2] == ["contents", ".github"]:
            files = self.workflows.get(repo)
            if files is None:
                return 404, {}, b""
            if rest == ["contents", ".github", "workflows"]:
                return 200, {}, json.dumps([{"type": "file", "path": p, "name": p.rsplit("/", 1)[1]}
                                            for p in sorted(files)]).encode()
            p = "/".join(rest[1:])
            return 200, {}, json.dumps({"encoding": "base64", "content": base64.b64encode(
                files[p].encode()).decode()}).encode()
        if method == "POST" and rest == ["actions", "runners", "registration-token"]:
            self.minted.append(("registration", repo))
            return 201, {}, json.dumps({"token": REG_TOKEN, "expires_at": "2026-12-01T15:00:00Z"}).encode()
        if method == "POST" and rest == ["actions", "runners", "remove-token"]:
            return 201, {}, json.dumps({"token": REMOVE_TOKEN, "expires_at": "2026-12-01T15:00:00Z"}).encode()
        if method == "POST" and rest == ["actions", "runners", "generate-jitconfig"]:
            req = json.loads(body.decode())
            self.minted.append(("jit", repo, req["name"], tuple(req["labels"])))
            return 201, {}, json.dumps({"runner": {"id": 1}, "encoded_jit_config": JIT_CODE}).encode()
        if method == "GET" and rest == ["actions", "runs"]:
            runs = sorted(set(j["run_id"] for j in self.jobs.get(repo, [])))
            return 200, {}, json.dumps({"workflow_runs": [{"id": r} for r in runs]}).encode()
        if method == "GET" and len(rest) == 4 and rest[:2] == ["actions", "runs"] and rest[3] == "jobs":
            rid = int(rest[2])
            return 200, {}, json.dumps({"jobs": [j for j in self.jobs.get(repo, []) if j["run_id"] == rid]}).encode()
        return 404, {}, b""

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]


class Recorder(object):
    """A stand-in for every child process: records (argv, stdin bytes, env) and answers with `rc`."""

    def __init__(self, rc=0, rcs=None):
        self.calls = []
        self.rc = rc
        self.rcs = rcs or {}

    def ssh(self, argv, data):
        self.calls.append({"argv": list(argv), "stdin": data, "env": {}})
        for word, rc in self.rcs.items():
            if word in argv:
                return rc
        return self.rc

    def run(self, argv, env=None, cwd=None, as_user=None):
        self.calls.append({"argv": list(argv), "stdin": b"", "env": dict(env or {}), "as_user": as_user,
                           "cwd": cwd})
        for word, rc in self.rcs.items():
            if word in argv:
                return rc
        return self.rc

    def argv_text(self):
        return "\n".join(" ".join(c["argv"]) for c in self.calls)


def helper_cfg(tmp, os_name="linux", allow=("acme/private-app",)):
    # what install makes, with its modes whatever the test's umask: the root, its bin and the helper lock's home
    for d, mode in (("opt", 0o755), (os.path.join("opt", "bin"), 0o755), (os.path.join("opt", "state"), 0o700)):
        os.makedirs(os.path.join(tmp, d), exist_ok=True)
        os.chmod(os.path.join(tmp, d), mode)
    return {"enabled": True, "allow_repos": list(allow),
            "helper": {"host": "host-a", "os": os_name, "root": os.path.join(tmp, "opt"),
                       "home": os.path.join(tmp, "home"), "envdir": os.path.join(tmp, "run"),
                       "slot_homes": os.path.join(tmp, "homes"),
                       "runner_version": "2.321.0", "runner_sha256": SHA256,
                       "forbidden_paths": ["/root"]}}


class FakeAccounts(object):
    """The host's accounts for `claim_slot`: users by name, uids already taken (by a user, a group or a file)."""

    def __init__(self, users=None, taken=()):
        self.users = dict(users or {})
        self.taken = set(taken)
        self.asked = []

    def user_uid(self, name):
        return self.users.get(name)

    def uid_taken(self, uid):
        self.asked.append(uid)
        return uid in self.taken or uid in self.users.values()


class SlotRecorder(Recorder):
    """A Recorder whose useradd/userdel change `accounts`, so a second register sees the first one's account."""

    def __init__(self, accounts, **kw):
        Recorder.__init__(self, **kw)
        self.accounts = accounts

    def run(self, argv, env=None, cwd=None, as_user=None):
        rc = Recorder.run(self, argv, env, cwd, as_user)
        if argv[0] == "useradd" and rc == 0:
            self.accounts.users[argv[-1]] = int(argv[argv.index("--uid") + 1])
        elif argv[0] == "userdel":
            self.accounts.users.pop(argv[-1], None)
        return rc


class SandboxExecutor(ar.Executor):
    """The real executor, with every /etc path moved under the test's temp dir, and any other path outside it a
    failure: a test can never write the real systemd tree or any other system path."""

    def __init__(self, tmp, secret=None, run=None, accounts=None):
        ar.Executor.__init__(self, secret=secret, run=run,
                             user_exists=(lambda u: u in accounts.users) if accounts else (lambda u: False))
        self.tmp = os.path.realpath(tmp)

    def _map(self, path):
        if path.startswith("/etc/"):
            path = os.path.join(self.tmp, "etc", path[len("/etc/"):])
        if not os.path.realpath(path).startswith(self.tmp + os.sep):
            raise AssertionError("a test executor was asked to touch %s" % path)
        return path

    def _step_mkdir(self, path, opts, cleanup):
        ar.Executor._step_mkdir(self, self._map(path), opts, cleanup)

    def _step_write(self, path, opts, cleanup):
        ar.Executor._step_write(self, self._map(path), opts, cleanup)

    def _step_rmtree(self, path, opts, cleanup):
        ar.Executor._step_rmtree(self, self._map(path), opts, cleanup)

    def _step_copytree(self, src, opts, cleanup):
        ar.Executor._step_copytree(self, self._map(src), dict(opts, dest=self._map(opts["dest"])), cleanup)

    def _step_slot_home(self, path, opts, cleanup):
        ar.Executor._step_slot_home(self, self._map(path), opts, cleanup)

    def _chown_fd(self, fd, uid, gid, path):
        # recorded, never done: a test cannot (and must not) give a directory to another uid
        self._run(["fchown", "%d:%d" % (uid, gid), path], env={}, cwd=None, as_user=None)


def _write(path, text):
    with open(path, "w") as h:
        h.write(text)


def assert_no_sentinel(test, *texts):
    for t in texts:
        for s in SENTINELS:
            test.assertNotIn(s, t if isinstance(t, str) else repr(t))


# ------------------------------------------------------------------------------------------------------ the gate

class RepoGateTest(unittest.TestCase):

    def test_excluded_names_refuse_whatever_the_allowlist_says(self):
        for repo in ("acme/galaxy-brain", "acme/katra", "Other/Galaxy-Brain", "x/KATRA", "x/katra.git"):
            with self.assertRaises(ar.Refused) as cm:
                ar.gate_repo(repo, [repo])
            self.assertEqual("excluded", cm.exception.word, repo)

    def test_not_on_the_allowlist_refuses_without_asking_the_api(self):
        gh = FakeGitHub()
        with self.assertRaises(ar.Refused) as cm:
            ar.gate_repo("acme/private-app", [], ar.GitHub(ar.Secret(PAT), transport=gh))
        self.assertEqual("not-allowlisted", cm.exception.word)
        self.assertEqual([], gh.calls)

    def test_the_default_allowlist_is_empty(self):
        with self.assertRaises(ar.Refused):
            ar.gate_repo("acme/private-app", None)

    def test_public_internal_and_fork_refuse_and_private_passes(self):
        gh = FakeGitHub({
            "acme/pub": {"private": False, "visibility": "public", "fork": False, "allow_forking": False, "owner": ORG},
            "acme/novis": {"private": False, "fork": False, "allow_forking": False, "owner": ORG},
            "acme/forkable": {"private": True, "visibility": "private", "fork": False, "allow_forking": True, "owner": ORG},
            "acme/forkunknown": {"private": True, "visibility": "private", "fork": False, "owner": ORG},
            "acme/int": {"private": True, "visibility": "internal", "fork": False, "allow_forking": False, "owner": ORG},
            "acme/fork": {"private": True, "visibility": "private", "fork": True, "allow_forking": False, "owner": ORG},
            "acme/nofork": {"private": True, "visibility": "private", "allow_forking": False, "owner": ORG},
            "acme/ok": {"private": True, "visibility": "private", "fork": False, "allow_forking": False, "owner": ORG},
            "acme/renamed": {"private": True, "visibility": "private", "fork": False, "allow_forking": False, "owner": ORG,
                             "full_name": "acme/katra"},
        })
        client = ar.GitHub(ar.Secret(PAT), transport=gh)
        allow = ["acme/pub", "acme/novis", "acme/forkable", "acme/forkunknown", "acme/int", "acme/fork", "acme/nofork", "acme/ok", "acme/renamed"]
        want = {"acme/pub": "public", "acme/novis": "public", "acme/forkable": "forking-allowed",
                "acme/forkunknown": "forking-allowed", "acme/int": "internal", "acme/fork": "fork", "acme/nofork": "fork",
                "acme/renamed": "excluded"}
        for repo, word in want.items():
            with self.assertRaises(ar.Refused) as cm:
                ar.gate_repo(repo, allow, client)
            self.assertEqual(word, cm.exception.word, repo)
        self.assertEqual("acme/ok", ar.gate_repo("acme/ok", allow, client))
        self.assertEqual([], gh.posts())

    def test_malformed_repo_names_refuse(self):
        for repo in ("acme", "acme/../x", "-x/y", "a/b/c", "", "acme/ok;rm"):
            with self.assertRaises(ar.Refused):
                ar.check_name(repo)


# -------------------------------------------------------------------------------------------------- config, OFF

class DefaultOffTest(unittest.TestCase):

    def test_no_file_and_enabled_not_true_are_both_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ar.Refused) as cm:
                ar.load_config(os.path.join(tmp, "nope.json"))
            self.assertEqual("disabled", cm.exception.word)
            for val in (False, "true", 1, None):
                p = os.path.join(tmp, "c.json")
                with open(p, "w") as h:
                    json.dump({"enabled": val}, h)
                with self.assertRaises(ar.Refused) as cm:
                    ar.load_config(p)
                self.assertEqual("disabled", cm.exception.word)

    def test_the_cli_does_nothing_without_a_config(self):
        mod = _load_bin()
        with tempfile.TemporaryDirectory() as tmp:
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = mod.main(["--config", os.path.join(tmp, "none.json"), "helper", "check"])
            self.assertEqual(ar.REFUSED, rc)
            self.assertIn("refused-disabled", out.getvalue())


# ------------------------------------------------------------------------------------------------- the secret

class SecretTest(unittest.TestCase):

    def test_repr_and_str_never_show_the_value(self):
        s = ar.Secret(REG_TOKEN)
        assert_no_sentinel(self, repr(s), str(s), "%s" % s, "%r" % [s], repr({"k": s}))
        self.assertEqual(REG_TOKEN, s.reveal())

    def test_read_code_shapes(self):
        self.assertEqual(REG_TOKEN, ar.read_code(io.BytesIO(REG_TOKEN.encode() + b"\n"), "registration").reveal())
        self.assertEqual(JIT_CODE, ar.read_code(io.StringIO(JIT_CODE), "jit").reveal())
        for bad in (b"", b"   \n", b"two words here!!!!!!", b"\xff" * 20, b"A" * (ar.MAX_CODE + 2), b"short"):
            with self.assertRaises(ar.Refused):
                ar.read_code(io.BytesIO(bad), "registration")
        with self.assertRaises(ar.Refused):
            ar.read_code(io.BytesIO(REG_TOKEN.encode()), "other")


# ------------------------------------------------------------------------------------------------ GitHub client

class GitHubClientTest(unittest.TestCase):

    def test_the_token_goes_only_in_the_authorization_header(self):
        gh = FakeGitHub()
        c = ar.GitHub(ar.Secret(PAT), transport=gh)
        c.repo("acme/private-app")
        method, path, headers = gh.calls[0]
        self.assertEqual("Bearer " + PAT, headers["Authorization"])
        self.assertNotIn(PAT, path)
        assert_no_sentinel(self, repr(c), str(c))

    def test_the_api_base_is_pinned(self):
        """C3: without the test seam (an explicit transport) the token goes to https://api.github.com only."""
        for api in ("https://api.example.test", "http://127.0.0.1:9", "http://localhost", "https://api.github.com.evil"):
            with self.assertRaises(ar.Refused, msg=api):
                ar.GitHub(ar.Secret(PAT), api=api)
        self.assertEqual(ar.DEFAULT_API, ar.GitHub(ar.Secret(PAT)).api)
        with self.assertRaises(ar.Refused):
            ar.GitHub(ar.Secret(PAT), api="http://api.example.test", transport=FakeGitHub())
        ar.GitHub(ar.Secret(PAT), api="http://127.0.0.1:9", transport=FakeGitHub())
        self.assertEqual(ar.DEFAULT_API, ar._github_for({"api": "https://elsewhere.test"}, None, ar.Secret(PAT)).api)

    def test_errors_carry_status_and_retry_after(self):
        gh = FakeGitHub()
        gh.fail["/repos/"] = 429
        with self.assertRaises(ar.ApiError) as cm:
            ar.GitHub(ar.Secret(PAT), transport=gh).repo("acme/private-app")
        self.assertEqual((429, 7, True), (cm.exception.status, cm.exception.retry_after, cm.exception.transient))
        c = ar.GitHub(ar.Secret(PAT), transport=lambda *a: (403, {"X-RateLimit-Remaining": "0",
                                                                    "X-RateLimit-Reset": "1100"}, b""),
                      clock=lambda: 1000)
        with self.assertRaises(ar.ApiError) as cm:
            c.repo("acme/x")
        self.assertEqual(100, cm.exception.retry_after)

    def test_the_urllib_transport_against_a_loopback_fake(self):
        fake = FakeGitHub()

        class H(BaseHTTPRequestHandler):
            def _do(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else None
                status, hdrs, raw = fake(self.command, "http://x" + self.path, dict(self.headers), body)
                self.send_response(status)
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            do_GET = do_POST = _do

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            c = ar.GitHub(ar.Secret(PAT), api="http://127.0.0.1:%d" % srv.server_address[1],
                          transport=ar.urllib_transport)
            self.assertTrue(c.repo("acme/private-app")["private"])
            self.assertEqual(REG_TOKEN, c.registration_token("acme/private-app").reveal())
            with self.assertRaises(ar.ApiError) as cm:
                c.repo("acme/missing")
            self.assertEqual(404, cm.exception.status)
            # a redirect is never followed: urllib would replay the Authorization header to its target
            fake.redirect = True
            with self.assertRaises(ar.ApiError) as cm:
                c.repo("acme/private-app")
            self.assertEqual(302, cm.exception.status)
            self.assertFalse([x for x in fake.calls if "/elsewhere" in x[1]])
        finally:
            srv.shutdown()
            srv.server_close()


# ------------------------------------------------------------------------------------------- the Linux helper

class LinuxHelperTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.cfg = helper_cfg(self.tmp)
        self.s = ar.helper_settings(self.cfg)

    def tearDown(self):
        self._tmp.cleanup()

    def test_labels_are_self_hosted_os_and_host(self):
        self.assertEqual(["self-hosted", "linux", "host-a"], self.s["labels"])
        self.assertEqual(["self-hosted", "macOS", "m"], ar.labels_for("m", "macos"))
        self.assertEqual(["self-hosted", "windows", "w", "big"], ar.labels_for("w", "windows", ["big"]))

    def _register(self, kind, code, rec, root=True):
        made = {}

        accounts = FakeAccounts()

        def factory(secret):
            e = SandboxExecutor(self.tmp, secret=secret, run=rec.run, accounts=accounts)
            made["e"] = e
            return e
        os.makedirs(os.path.join(self.s["root"], "dist", "2.321.0"))
        os.makedirs(os.path.join(self.s["root"], "state"), exist_ok=True)
        with open(os.path.join(self.s["root"], "dist", "2.321.0", "run.sh"), "w") as h:
            h.write("#!/bin/sh\n")
        os.makedirs(self.s["envdir"], exist_ok=True)
        return ar.helper_register(self.cfg, "acme/private-app", kind, io.BytesIO(code.encode()),
                                  executor_factory=factory, is_root=lambda: root, accounts=accounts,
                                  jit_units=lambda: [])

    def test_registration_runs_config_as_the_runner_user_with_the_token_in_env_only(self):
        rec = Recorder()
        self.assertEqual("registered", self._register("registration", REG_TOKEN, rec))
        cfg_call = [c for c in rec.calls if c["argv"][0].endswith("config.sh")][0]
        self.assertEqual(ar.slot_user("acme/private-app"), cfg_call["as_user"])
        self.assertEqual(REG_TOKEN, cfg_call["env"]["ACTIONS_RUNNER_INPUT_TOKEN"])
        argv = cfg_call["argv"]
        self.assertIn("--replace", argv)
        self.assertIn("--unattended", argv)
        self.assertNotIn("--ephemeral", argv)
        self.assertEqual("self-hosted,linux,host-a", argv[argv.index("--labels") + 1])
        self.assertEqual("https://github.com/acme/private-app", argv[argv.index("--url") + 1])
        self.assertIn(["systemctl", "enable", "--now", "gb-actions-runner@repo-acme--private-app.service"],
                      [c["argv"] for c in rec.calls])
        assert_no_sentinel(self, rec.argv_text())
        for c in rec.calls:
            if c is not cfg_call:
                assert_no_sentinel(self, json.dumps(c["env"]))

    def test_jit_goes_through_a_root_only_env_file_that_is_gone_afterwards(self):
        seen = {}

        class R(Recorder):
            def run(inner, argv, env=None, cwd=None, as_user=None):
                if argv[:2] == ["systemctl", "start"]:
                    p = os.path.join(self.s["envdir"], "jit.env")
                    with open(p) as h:
                        seen["text"] = h.read()
                    seen["mode"] = stat.S_IMODE(os.stat(p).st_mode)
                return Recorder.run(inner, argv, env, cwd, as_user)
        rec = R(rcs={"is-active": 3})
        self.assertEqual("started", self._register("jit", JIT_CODE, rec))
        self.assertEqual("ACTIONS_RUNNER_INPUT_JITCONFIG=%s\n" % JIT_CODE, seen["text"])
        if os.name != "nt":
            self.assertEqual(0o600, seen["mode"])
        self.assertFalse(os.path.exists(os.path.join(self.s["envdir"], "jit.env")))
        self.assertIn(["systemctl", "start", "gb-actions-jit@jit.service"], [c["argv"] for c in rec.calls])
        assert_no_sentinel(self, rec.argv_text(), json.dumps([c["env"] for c in rec.calls]))

    def test_jit_refuses_while_the_one_job_runner_is_busy(self):
        rec = Recorder(rc=0)        # is-active answers 0: busy
        with self.assertRaises(ar.Refused) as cm:
            self._register("jit", JIT_CODE, rec)
        self.assertEqual(("busy", ar.TEMPFAIL), (cm.exception.word, cm.exception.code))

    def test_the_helper_refuses_excluded_unlisted_and_non_root(self):
        rec = Recorder()
        with self.assertRaises(ar.Refused) as cm:
            self._register("registration", REG_TOKEN, rec, root=False)
        self.assertEqual("not-root", cm.exception.word)
        for repo, word in (("acme/katra", "excluded"), ("acme/galaxy-brain", "excluded"),
                           ("acme/other", "not-allowlisted")):
            cfg = helper_cfg(self.tmp, allow=(repo,) if word == "excluded" else ("acme/private-app",))
            with self.assertRaises(ar.Refused) as cm:
                ar.helper_register(cfg, repo, "registration", io.BytesIO(REG_TOKEN.encode()),
                                   executor_factory=lambda secret: self.fail("no plan may run"),
                                   is_root=lambda: True)
            self.assertEqual(word, cm.exception.word)

    def test_the_units_say_what_the_docs_say(self):
        files = ar.linux_files(self.s)
        jit = files["/etc/systemd/system/gb-actions-jit@.service"][0]
        reg = files["/etc/systemd/system/gb-actions-runner@.service"][0]
        for unit in (jit, reg):
            for line in ("User=gh-runner", "NoNewPrivileges=yes", "ProtectHome=yes", "PrivateTmp=yes",
                         "KillMode=control-group"):
                self.assertIn(line, unit)
        self.assertIn("EnvironmentFile=%s/%%i.env" % self.s["envdir"], jit)
        self.assertIn("ExecStopPost=+%s/bin/wipe-slot.sh %%i" % self.s["root"], jit)
        self.assertIn("Restart=no", jit)
        self.assertIn("ACTIONS_RUNNER_HOOK_JOB_COMPLETED=%s/bin/job-completed.sh" % self.s["root"], reg)
        self.assertIn("Restart=always", reg)
        for text, _mode in files.values():
            self.assertNotRegex(text, r"@[A-Z]+@")

    @unittest.skipIf(os.name == "nt", "the hook is a POSIX sh script")
    def test_the_job_completed_hook_wipes_the_work_dir_and_home_and_nothing_outside_the_root(self):
        root, home = self.s["root"], self.s["home"]
        files = ar.linux_files(self.s)
        hook = os.path.join(self.tmp, "hook.sh")
        with open(hook, "w") as h:
            h.write(files[os.path.join(root, "bin", "job-completed.sh")][0])
        work = os.path.join(root, "repo-acme--x", "_work")
        for d in (os.path.join(work, "x", "src"), os.path.join(work, "_temp"), os.path.join(home, ".cache")):
            os.makedirs(d)
        for f in (os.path.join(work, "x", "src", "a"), os.path.join(home, ".bash_history"),
                  os.path.join(root, "repo-acme--x", ".runner")):
            open(f, "w").close()
        env = dict(os.environ, RUNNER_WORKSPACE=os.path.join(work, "x"))
        self.assertEqual(0, subprocess.call(["sh", hook], env=env))
        self.assertEqual([], os.listdir(work))
        self.assertEqual([], os.listdir(home))
        self.assertTrue(os.path.exists(os.path.join(root, "repo-acme--x", ".runner")))
        outside = os.path.join(self.tmp, "elsewhere", "_work")
        os.makedirs(os.path.join(outside, "keep"))
        env = dict(os.environ, RUNNER_WORKSPACE=os.path.join(outside, "keep"))
        self.assertEqual(0, subprocess.call(["sh", hook], env=env, stderr=subprocess.DEVNULL))
        self.assertEqual(["keep"], os.listdir(outside))

    @unittest.skipIf(os.name == "nt", "the wipe is a POSIX sh script")
    def test_the_one_job_wipe_removes_the_slot_and_empties_home(self):
        root, home = self.s["root"], self.s["home"]
        script = os.path.join(self.tmp, "wipe.sh")
        with open(script, "w") as h:
            h.write(ar.linux_files(self.s)[os.path.join(root, "bin", "wipe-slot.sh")][0])
        os.makedirs(os.path.join(root, "jit", "_work", "r"))
        os.makedirs(os.path.join(home, ".config"))
        self.assertEqual(0, subprocess.call(["sh", script, "jit"]))
        self.assertFalse(os.path.exists(os.path.join(root, "jit")))
        self.assertEqual([], os.listdir(home))
        for bad in ("", "../x", ".", "a/b"):
            self.assertEqual(2, subprocess.call(["sh", script, bad], stderr=subprocess.DEVNULL))

    def test_install_is_a_plan_needing_a_pinned_version_and_sha256(self):
        steps = ar.install_plan(self.s)
        text = ar.render_plan(steps)
        self.assertIn("useradd --system", text)
        self.assertIn("--shell /usr/sbin/nologin", text)
        self.assertIn("sha256 " + SHA256, text)
        self.assertIn("actions-runner-linux-x64-2.321.0.tar.gz", text)
        for key, val in (("runner_sha256", ""), ("runner_sha256", "abc"), ("runner_version", "latest")):
            cfg = helper_cfg(self.tmp)
            cfg["helper"][key] = val
            with self.assertRaises(ar.Refused):
                ar.install_plan(ar.helper_settings(cfg))

    def test_fetch_verifies_the_sha256_and_leaves_nothing_on_a_mismatch(self):
        import hashlib
        body = b"runner-archive-bytes"
        dest = os.path.join(self.tmp, "a.tar.gz")
        ok = ("fetch", "https://example.test/a", {"dest": dest, "sha256": hashlib.sha256(body).hexdigest()})
        ar.Executor(fetch=lambda url: iter([body])).execute([ok])
        with open(dest, "rb") as h:
            self.assertEqual(body, h.read())
        os.unlink(dest)
        bad = ("fetch", "https://example.test/a", {"dest": dest, "sha256": SHA256})
        with self.assertRaises(ar.Refused) as cm:
            ar.Executor(fetch=lambda url: iter([body])).execute([bad])
        self.assertEqual("sha256-mismatch", cm.exception.word)
        self.assertEqual([], [f for f in os.listdir(self.tmp) if f.startswith("a.tar.gz")])

    def test_a_printed_plan_holds_no_secret(self):
        for kind in ar.KINDS:
            text = ar.render_plan(ar.register_plan(self.s, "acme/private-app", kind))
            self.assertIn("<the code from stdin>", text)
            assert_no_sentinel(self, text)

    def test_check_reports_state_without_opening_secrets(self):
        opened = []
        real_open = open

        def spy_open(path, *a, **k):
            opened.append(path)
            return real_open(path, *a, **k)
        present = {os.path.join(self.s["root"], "repo-acme--private-app", ".runner")}
        rec = Recorder(rcs={"is-active": 0, "runuser": 1})
        import builtins
        builtins.open, saved = spy_open, builtins.open
        try:
            state = ar.helper_check(self.cfg, foreign=NO_SCAN, run=lambda argv: rec.run(argv), exists=lambda p: p in present,
                                    listdir=lambda d: ["repo-acme--private-app", "jit"],
                                    capture=lambda argv: (0, "v22.11.0\n"), meminfo=lambda: MEMINFO)
        finally:
            builtins.open = saved
        self.assertEqual([], [o for o in opened if not str(o).endswith("foreign-scan.json")])
        self.assertEqual("active", state["registered"]["acme/private-app"])
        self.assertEqual([], state["forbidden_readable"])
        self.assertEqual(["repo-acme--private-app"], state["registered_slots"])
        self.assertEqual(("ok", True, []), (state["slot_cap"], state["legacy_shared_user"],
                                            state["cross_slot_readable"]))
        state = ar.helper_check(self.cfg, foreign=NO_SCAN, run=lambda argv: 0, exists=lambda p: False, listdir=lambda d: [],
                                capture=lambda argv: (1, ""), meminfo=lambda: "")
        self.assertEqual(["/root"], state["forbidden_readable"])
        self.assertEqual("absent", state["registered"]["acme/private-app"])


# -------------------------------------------------------------------------------------------- the laptop (B)

class LaptopTest(unittest.TestCase):

    def run_laptop(self, repos, rec, gh=None, **kw):
        gh = gh or FakeGitHub()
        out = io.StringIO()
        logins = []

        def token_source():
            logins.append(1)
            return ar.Secret(LOGIN)
        rc = ar.laptop_register(repos, ar.ssh_prefix_for("admin@host-a"),
                                ["sudo", "-n", "/usr/local/bin/gb-actions", "helper"], token_source=token_source,
                                github_factory=lambda tok: ar.GitHub(tok, transport=gh), run=rec.ssh, out=out, **kw)
        return rc, out.getvalue(), gh

    def test_registers_with_the_token_on_ssh_stdin_only(self):
        rec = Recorder(rcs={"check": 3})
        rc, out, gh = self.run_laptop(["acme/private-app"], rec)
        self.assertEqual(ar.OK, rc)
        self.assertEqual("acme/private-app registered\n", out)
        reg = [c for c in rec.calls if "register" in c["argv"]][0]
        self.assertEqual(REG_TOKEN.encode(), reg["stdin"])
        self.assertEqual(["ssh", "-T", "-o", "BatchMode=yes", "--", "admin@host-a", "sudo", "-n",
                          "/usr/local/bin/gb-actions", "helper", "register", "--repo", "acme/private-app",
                          "--kind", "registration"], reg["argv"])
        assert_no_sentinel(self, rec.argv_text(), out)
        self.assertEqual("Bearer " + LOGIN, gh.calls[0][2]["Authorization"])

    def test_dry_run_mints_nothing_and_sends_nothing(self):
        rec = Recorder(rcs={"check": 3})
        rc, out, gh = self.run_laptop(["acme/private-app"], rec, dry_run=True)
        self.assertEqual("acme/private-app would-register\n", out)
        self.assertEqual([], gh.posts())
        self.assertEqual([], [c for c in rec.calls if "register" in c["argv"]])
        assert_no_sentinel(self, rec.argv_text(), out, [c["stdin"] for c in rec.calls])

    def test_idempotent_a_registered_repo_is_skipped_unless_forced(self):
        rec = Recorder(rc=0)
        rc, out, gh = self.run_laptop(["acme/private-app"], rec)
        self.assertEqual("acme/private-app already-registered\n", out)
        self.assertEqual([], gh.posts())
        rc, out, gh = self.run_laptop(["acme/private-app"], Recorder(rc=0), force=True)
        self.assertEqual("acme/private-app registered\n", out)

    def test_public_fork_and_excluded_refuse_before_any_mint(self):
        gh = FakeGitHub({"acme/pub": {"private": False, "visibility": "public", "fork": False, "allow_forking": False, "owner": ORG},
                         "acme/fork": {"private": True, "visibility": "private", "fork": True, "allow_forking": False, "owner": ORG},
                         "acme/katra": {"private": True, "visibility": "private", "fork": False, "allow_forking": False, "owner": ORG},
                         "acme/galaxy-brain": {"private": True, "visibility": "private", "fork": False, "allow_forking": False, "owner": ORG}})
        rec = Recorder(rcs={"check": 3})
        rc, out, gh = self.run_laptop(["acme/pub", "acme/fork", "acme/katra", "acme/galaxy-brain"], rec, gh=gh)
        self.assertEqual(ar.REFUSED, rc)
        self.assertEqual(["ALERT acme/pub public: the repo is public", "acme/pub refused-public",
                          "ALERT acme/fork fork: the repo is a fork", "acme/fork refused-fork",
                          "acme/katra refused-excluded", "acme/galaxy-brain refused-excluded"], out.splitlines())
        self.assertEqual([], gh.posts())
        self.assertEqual([], rec.calls)

    def test_a_given_allowlist_is_applied(self):
        rec = Recorder(rcs={"check": 3})
        rc, out, gh = self.run_laptop(["acme/private-app"], rec, allow=[])
        self.assertEqual("acme/private-app refused-not-allowlisted\n", out)
        self.assertEqual([], gh.calls)

    def test_a_failed_register_is_reported(self):
        rec = Recorder(rcs={"check": 3, "register": 4})
        rc, out, _gh = self.run_laptop(["acme/private-app"], rec)
        self.assertEqual((ar.FAILED, "acme/private-app failed\n"), (rc, out))

    def test_the_ssh_target_and_helper_words_must_be_plain(self):
        for bad in ("-oProxyCommand=x", "a b@c", "", "x;y"):
            with self.assertRaises(ar.Refused):
                ar.ssh_prefix_for(bad)
        with self.assertRaises(ar.Refused):
            ar.remote_argv(["ssh", "h"], ["sudo", "$(id)"], "check")

    def test_gh_auth_token_is_read_from_stdout_and_never_in_argv(self):
        calls = []

        class R(object):
            returncode = 0
            stdout = (LOGIN + "\n").encode()

        def run(argv, **kw):
            calls.append(argv)
            return R()
        self.assertEqual(LOGIN, ar.gh_cli_token(run=run).reveal())
        self.assertEqual([["gh", "auth", "token"]], calls)
        R.returncode = 1
        with self.assertRaises(ar.Refused):
            ar.gh_cli_token(run=run)

    def test_help_says_once_per_repo_and_the_hook_keeps_jobs_clean(self):
        mod = _load_bin()
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit):
                mod.main(["laptop", "--help"])
        text = " ".join(out.getvalue().split())
        self.assertIn("registers ONCE per repo", text)
        self.assertIn("ACTIONS_RUNNER_HOOK_JOB_COMPLETED", text)
        self.assertIn("--dry-run", text)


# ------------------------------------------------------------------------- the review's install conditions

class FakeStat(object):
    def __init__(self, uid=0, mode=0o100600):
        self.st_uid = uid
        self.st_mode = mode


class UnitHardeningTest(unittest.TestCase):
    """Condition 1: ProtectSystem=strict, no LAN, resource caps, the heavy-job lock, in BOTH units."""

    def files(self, **extra):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            cfg["helper"].update(extra)
            s = ar.helper_settings(cfg)
            return s, ar.linux_files(s)

    def units(self, files):
        return [files["/etc/systemd/system/gb-actions-jit@.service"][0],
                files["/etc/systemd/system/gb-actions-runner@.service"][0]]

    def test_both_units_are_strict_off_the_lan_and_capped(self):
        s, files = self.files()
        for unit in self.units(files):
            lines = unit.splitlines()
            self.assertIn("ProtectSystem=strict", lines)
            self.assertNotIn("ProtectSystem=full", lines)
            self.assertIn("TemporaryFileSystem=/dev/shm:mode=1777", lines)     # no shared /dev/shm across slots
            self.assertIn("ProtectProc=invisible", lines)                     # no sight of other slots' processes
            self.assertIn("ReadWritePaths=%s/%%i %s" % (s["root"], s["home"]), lines)
            deny = [l for l in lines if l.startswith("IPAddressDeny=")][0].split("=", 1)[1].split()
            for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10"):
                self.assertIn(net, deny)
            self.assertFalse([l for l in lines if l.startswith("IPAddressAllow=")])
            for line in ("MemoryMax=2G", "CPUQuota=200%", "TasksMax=512",
                         "Environment=ACTIONS_RUNNER_HOOK_JOB_STARTED=%s/bin/job-started.sh" % s["root"],
                         "Environment=ACTIONS_RUNNER_HOOK_JOB_COMPLETED=%s/bin/job-completed.sh" % s["root"]):
                self.assertIn(line, lines)
            self.assertFalse([l for l in lines if l.startswith("BindReadOnlyPaths")])

    def test_config_sets_the_limits_the_dns_allowance_the_lock_and_ffmpeg(self):
        s, files = self.files(memory_max="3G", cpu_quota="150%", tasks_max="256", dns_allow=["192.0.2.1"],
                              heavy_lock="/tmp/heavy-test.lock", ffmpeg_path="/opt/ffmpeg-lgpl/bin/ffmpeg")
        for unit in self.units(files):
            lines = unit.splitlines()
            for line in ("MemoryMax=3G", "CPUQuota=150%", "TasksMax=256", "IPAddressAllow=192.0.2.1",
                         "BindReadOnlyPaths=/tmp/heavy-test.lock",
                         "ExecStartPre=+%s/bin/ensure-heavy-lock.sh" % s["root"],
                         "Environment=GB_ACTIONS_FFMPEG=/opt/ffmpeg-lgpl/bin/ffmpeg"):
                self.assertIn(line, lines)
        started = files[os.path.join(s["root"], "bin", "job-started.sh")][0]
        self.assertIn("lock='/tmp/heavy-test.lock'", started)
        self.assertIn("wait='5400'", started)

    def test_bad_limits_and_addresses_refuse(self):
        for key, val in (("memory_max", "lots"), ("cpu_quota", "2"), ("tasks_max", "-1"), ("dns_allow", ["dns"]),
                         ("heavy_lock", "relative.lock"), ("heavy_lock_wait", -5), ("ffmpeg_path", "ffmpeg")):
            with tempfile.TemporaryDirectory() as tmp:
                cfg = helper_cfg(tmp)
                cfg["helper"][key] = val
                with self.assertRaises(ar.Refused, msg=key):
                    ar.helper_settings(cfg)


@unittest.skipIf(os.name == "nt" or not shutil.which("flock"), "the hooks are POSIX sh and need flock")
class HeavyLockHookTest(unittest.TestCase):
    """The started hook takes the host's heavy-job lock and keeps it until the completed hook; run for real."""

    def test_the_lock_is_held_for_the_job_and_released_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            lock = os.path.join(tmp, "heavy.lock")
            open(lock, "w").close()
            cfg["helper"].update(heavy_lock=lock, heavy_lock_wait=30)
            s = ar.helper_settings(cfg)
            os.makedirs(s["home"])
            files = ar.linux_files(s)
            started, done = os.path.join(tmp, "started.sh"), os.path.join(tmp, "done.sh")
            with open(started, "w") as h:
                h.write(files[os.path.join(s["root"], "bin", "job-started.sh")][0])
            with open(done, "w") as h:
                h.write(files[os.path.join(s["root"], "bin", "job-completed.sh")][0])

            def free():
                return subprocess.call(["flock", "-n", lock, "true"]) == 0
            self.assertTrue(free())
            # the hook must return with its output closed, or the runner would wait for the job's end to start it
            r = subprocess.run(["sh", started], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
            self.assertEqual(0, r.returncode)
            self.assertFalse(free(), "the heavy-job lock is not held during the job")
            subprocess.run(["sh", done], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                           env=dict(os.environ, RUNNER_WORKSPACE=""))
            for _ in range(50):
                if free():
                    break
                time.sleep(0.1)
            self.assertTrue(free(), "the completed hook did not release the lock")

    def hook(self, tmp, lock, wait=30):
        cfg = helper_cfg(tmp)
        cfg["helper"].update(heavy_lock=lock, heavy_lock_wait=wait)
        s = ar.helper_settings(cfg)
        os.makedirs(s["home"], exist_ok=True)
        files = ar.linux_files(s)
        paths = {}
        for name in ("job-started.sh", "job-completed.sh"):
            paths[name] = os.path.join(tmp, name)
            with open(paths[name], "w") as h:
                h.write(files[os.path.join(s["root"], "bin", name)][0])
        return s, paths

    @staticmethod
    def free(lock):
        return subprocess.call(["flock", "-n", lock, "true"]) == 0

    def test_a_held_lock_makes_the_job_wait_and_a_timeout_fails_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "heavy.lock")
            open(lock, "w").close()
            s, paths = self.hook(tmp, lock, wait=2)
            other = subprocess.Popen(["flock", lock, "sleep", "30"])
            try:
                time.sleep(0.3)
                t0 = time.time()
                r = subprocess.run(["sh", paths["job-started.sh"]], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=20)
                self.assertGreaterEqual(time.time() - t0, 1.5)
                self.assertEqual(1, r.returncode, "a lock not taken in time must fail the job, never run it")
                self.assertIn(b"does not run", r.stderr)
            finally:
                other.kill()
                other.wait()

    def test_a_missing_lock_is_created_0600_and_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "heavy.lock")
            s, paths = self.hook(tmp, lock)
            r = subprocess.run(["sh", paths["job-started.sh"]], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=20)
            self.assertEqual(0, r.returncode, r.stderr)
            self.assertTrue(os.path.isfile(lock))
            self.assertEqual(0o600, stat.S_IMODE(os.stat(lock).st_mode))
            self.assertFalse(self.free(lock), "created but not held")
            subprocess.run(["sh", paths["job-completed.sh"]], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=20, env=dict(os.environ, RUNNER_WORKSPACE=""))
            for _ in range(50):
                if self.free(lock):
                    break
                time.sleep(0.1)
            self.assertTrue(self.free(lock))

    def test_a_lock_that_cannot_be_made_or_is_a_link_fails_the_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            for lock in (os.path.join(tmp, "no-such-dir", "heavy.lock"), os.path.join(tmp, "link.lock")):
                if lock.endswith("link.lock"):
                    os.symlink(os.path.join(tmp, "elsewhere"), lock)
                s, paths = self.hook(tmp, lock)
                r = subprocess.run(["sh", paths["job-started.sh"]], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=10)
                self.assertEqual(1, r.returncode, lock)
                self.assertIn(b"does not run", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(tmp, "elsewhere")))

    def test_a_cancelled_job_releases_the_lock(self):
        """No completed hook: the process that ran the started hook (the job's worker) just ends."""
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "heavy.lock")
            s, paths = self.hook(tmp, lock)
            worker = subprocess.Popen(["sh", "-c", "sh '%s'; sleep 2" % paths["job-started.sh"]],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(50):
                if os.path.exists(os.path.join(s["home"], ".gb-actions-heavy-held")):
                    break
                time.sleep(0.1)
            self.assertFalse(self.free(lock), "not held while the job runs")
            worker.wait(timeout=10)
            for _ in range(50):
                if self.free(lock):
                    break
                time.sleep(0.1)
            self.assertTrue(self.free(lock), "a cancelled job kept the heavy-job lock")

    def test_the_root_ensure_script_creates_the_shared_lock_and_refuses_a_link(self):
        import getpass
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "heavy.lock")
            cfg = helper_cfg(tmp)
            cfg["helper"].update(heavy_lock=lock, heavy_lock_owner=getpass.getuser())
            s = ar.helper_settings(cfg)
            script = os.path.join(tmp, "ensure.sh")
            with open(script, "w") as h:
                h.write(ar.linux_files(s)[os.path.join(s["root"], "bin", "ensure-heavy-lock.sh")][0])
            self.assertEqual(0, subprocess.call(["sh", script]))
            self.assertEqual(0o644, stat.S_IMODE(os.stat(lock).st_mode))
            self.assertEqual(0, subprocess.call(["sh", script]))       # present: left alone
            os.unlink(lock)
            os.symlink(os.path.join(tmp, "target"), lock)
            self.assertEqual(1, subprocess.call(["sh", script], stderr=subprocess.DEVNULL))
            self.assertFalse(os.path.exists(os.path.join(tmp, "target")))


def slot_entry(cfg, repo, uid, docker=False):
    s = ar.helper_settings(cfg)
    return {"repo": repo, "user": ar.slot_user(repo), "uid": uid, "home": ar.slot_home(s, repo), "docker": docker}


class SlotCapTest(unittest.TestCase):
    """A slot per repo: up to helper.max_slots per host (legacy slots counted), a docker slot alone on its host, and
    a one-job runner never beside a registered one."""

    def register(self, cfg, repo, kind, dirs, slots=None, code=REG_TOKEN, accounts=None, docker=(), jits=()):
        ran = []
        root = cfg["helper"]["root"]
        word = ar.helper_register(cfg, repo, kind, io.BytesIO(code.encode()),
                                  executor_factory=lambda secret: type("E", (), {"execute": lambda self, st:
                                                                                 ran.append(st)})(),
                                  is_root=lambda: True, listdir=lambda d: list(dirs),
                                  exists=lambda p: p.startswith(root) and p.endswith(".runner"),
                                  accounts=accounts or FakeAccounts(), slots_reader=lambda s: dict(slots or {}),
                                  docker_members=lambda: list(docker), jit_units=lambda: list(jits))
        return word, ran

    def refused(self, *a, **k):
        with self.assertRaises(ar.Refused) as cm:
            self.register(*a, **k)
        return cm.exception

    def test_the_cap_counts_every_slot_legacy_included_and_the_same_repo_re_registers(self):
        with tempfile.TemporaryDirectory() as tmp:
            repos = ["acme/r%d" % i for i in range(7)]
            cfg = helper_cfg(tmp, allow=repos)
            self.assertEqual(6, ar.helper_settings(cfg)["max_slots"])
            slots = dict((ar.slot_for(r, "registration"), slot_entry(cfg, r, 1201 + i)) for i, r in enumerate(repos[:5]))
            legacy = ["repo-acme--old"]
            exc = self.refused(cfg, repos[6], "registration", legacy + sorted(slots), slots=slots)
            self.assertEqual(("host-full", ar.REFUSED), (exc.word, exc.code))
            word, ran = self.register(cfg, repos[0], "registration", legacy + sorted(slots), slots=slots,
                                      accounts=FakeAccounts(users={ar.slot_user(repos[0]): 1201}))
            self.assertEqual(("registered", 1), (word, len(ran)))
            word, _ = self.register(cfg, repos[6], "registration", sorted(slots), slots=slots)
            self.assertEqual("registered", word)
            cfg["helper"]["max_slots"] = 2
            exc = self.refused(cfg, repos[6], "registration", [], slots=dict(list(slots.items())[:2]))
            self.assertEqual("host-full", exc.word)
            for bad in (0, -1, "6", True):
                cfg["helper"]["max_slots"] = bad
                with self.assertRaises(ar.Refused):
                    ar.helper_settings(cfg)

    def test_a_docker_repo_is_alone_on_its_host_both_ways(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp, allow=("acme/castapp", "acme/pages"))
            cfg["helper"]["repos"] = {"ACME/CastApp": {"docker": True}}
            pages = {ar.slot_for("acme/pages", "registration"): slot_entry(cfg, "acme/pages", 1201)}
            exc = self.refused(cfg, "acme/castapp", "registration", sorted(pages), slots=pages)
            self.assertEqual(("docker-exclusive", ar.REFUSED), (exc.word, exc.code))
            exc = self.refused(cfg, "acme/castapp", "registration", ["repo-acme--legacy"])
            self.assertEqual("docker-exclusive", exc.word)
            cast = {ar.slot_for("acme/castapp", "registration"): slot_entry(cfg, "acme/castapp", 1202, docker=True)}
            exc = self.refused(cfg, "acme/pages", "registration", sorted(cast), slots=cast)
            self.assertEqual("docker-exclusive", exc.word)
            # alone, it registers, and only its own account joins docker
            word, ran = self.register(cfg, "acme/castapp", "registration", [])
            self.assertEqual("registered", word)
            argvs = [st[1] for st in ran[0] if st[0] == "run"]
            self.assertIn(["usermod", "--append", "--groups", "docker", ar.slot_user("acme/castapp")], argvs)
            word, ran = self.register(cfg, "acme/pages", "registration", [])
            self.assertFalse([a for a in [st[1] for st in ran[0] if st[0] == "run"] if "docker" in a])
            cfg["helper"]["repos"] = {"acme/castapp": {"docker": "yes"}}
            with self.assertRaises(ar.Refused):
                ar.helper_settings(cfg)
            # "heavy_lock": a bool only; false drops the lock from that repo's slot hook alone
            cfg["helper"]["repos"] = {"acme/board": {"heavy_lock": "no"}}
            with self.assertRaises(ar.Refused):
                ar.helper_settings(cfg)
            cfg["helper"]["repos"] = {"Acme/Board": {"heavy_lock": False}, "acme/castapp": {"docker": True}}
            cfg["helper"]["heavy_lock"] = os.path.join(tmp, "heavy.lock")
            s = ar.helper_settings(cfg)
            self.assertEqual((False, True, True), (ar.repo_heavy_lock(s, "acme/board"),
                                                   ar.repo_heavy_lock(s, "acme/castapp"),
                                                   ar.repo_heavy_lock(s, "acme/pages")))
            for repo, want in (("acme/board", "lock=''"), ("acme/pages", "lock='%s'" % s["heavy_lock"])):
                e = {"repo": repo, "user": ar.slot_user(repo), "home": ar.slot_home(s, repo)}
                files = ar.slot_files(s, ar.slot_for(repo, "registration"), e)
                started = [t for p, (t, m) in files.items() if p.endswith("/job-started.sh")][0]
                self.assertIn(want, started)
            self.assertTrue(s["heavy_lock"])

    def test_a_one_job_runner_refuses_beside_a_registered_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            exc = self.refused(cfg, "acme/private-app", "jit", ["repo-acme--private-app"], code=JIT_CODE)
            self.assertEqual("host-has-repo", exc.word)
            slots = {"repo-acme--private-app": slot_entry(cfg, "acme/private-app", 1201)}
            exc = self.refused(cfg, "acme/private-app", "jit", [], slots=slots, code=JIT_CODE)
            self.assertEqual("host-has-repo", exc.word)

    def test_uids_are_explicit_in_range_and_checked_unused(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp, allow=("acme/a", "acme/b"))
            s = ar.helper_settings(cfg)
            acc = FakeAccounts(taken={1201, 1202})
            entry, new = ar.claim_slot(s, "acme/a", {}, acc)
            self.assertEqual((1203, True, [1201, 1202, 1203]), (entry["uid"], new, acc.asked))
            slots = {"repo-acme--a": entry}
            entry_b, _ = ar.claim_slot(s, "acme/b", slots, FakeAccounts(taken={1201, 1202}))
            self.assertEqual(1204, entry_b["uid"])
            cfg["helper"].update(slot_uid_min=1201, slot_uid_max=1202)
            with self.assertRaises(ar.Refused) as cm:
                ar.claim_slot(ar.helper_settings(cfg), "acme/a", {}, FakeAccounts(taken={1201, 1202}))
            self.assertEqual("step-failed", cm.exception.word)
            # an account of that name the slot map does not give to this slot is never adopted
            with self.assertRaises(ar.Refused):
                ar.claim_slot(s, "acme/a", {}, FakeAccounts(users={ar.slot_user("acme/a"): 1500}))
            again, new = ar.claim_slot(s, "acme/a", slots, FakeAccounts(users={ar.slot_user("acme/a"): 1203}))
            self.assertEqual((1203, False), (again["uid"], new))
            for lo, hi in ((5, 10), (1300, 1201), ("1201", 1299)):
                cfg["helper"].update(slot_uid_min=lo, slot_uid_max=hi)
                with self.assertRaises(ar.Refused):
                    ar.helper_settings(cfg)
            cfg["helper"].update(slot_uid_min=1201, slot_uid_max=1299)
            s = ar.helper_settings(cfg)
            self.assertEqual((600, 24, 3600, 60), (s["uid_scan_timeout"], s["uid_scan_max_age_hours"],
                                                   s["uid_census_timeout"], s["foreign_scan_timeout"]))
            cfg["helper"].update(uid_scan_timeout=2400, uid_census_timeout=7200, foreign_scan_timeout=900)
            s = ar.helper_settings(cfg)
            self.assertEqual((2400, 7200, 900), (s["uid_scan_timeout"], s["uid_census_timeout"],
                                                 s["foreign_scan_timeout"]))
            # the stdin code-read bound: default 30, settable 5..300 for a worker whose mint is slow
            self.assertIsNone(s["code_read_timeout"])                       # unset: CODE_READ_TIMEOUT (30)
            for good in (5, 90, 300):
                c = json.loads(json.dumps(cfg))
                c["helper"]["code_read_timeout"] = good
                self.assertEqual(good, ar.helper_settings(c)["code_read_timeout"])
            for bad in (4, 301, 0, "90", True, 1.5):
                c = json.loads(json.dumps(cfg))
                c["helper"]["code_read_timeout"] = bad
                with self.assertRaises(ar.Refused, msg=("code_read_timeout", bad)):
                    ar.helper_settings(c)
            for key in ("uid_scan_timeout", "uid_census_timeout", "foreign_scan_timeout", "uid_scan_max_age_hours"):
                for bad in (0, -5, "600", True, 10 ** 6, 1.5):
                    c = json.loads(json.dumps(cfg))
                    c["helper"][key] = bad
                    with self.assertRaises(ar.Refused, msg=(key, bad)):
                        ar.helper_settings(c)

    def test_the_uid_check_reads_passwd_group_and_the_filesystem_and_fails_closed(self):
        argvs = []

        def find(answer):
            def f(argv, limit, timeout, **kw):
                argvs.append((argv, limit))
                return answer
            return f
        free = 59999 - 7     # not a real account on a test machine, one hopes; checked below
        try:
            import grp
            import pwd
        except ImportError:
            self.skipTest("no passwd database")
        while True:
            try:
                pwd.getpwuid(free)
            except KeyError:
                try:
                    grp.getgrgid(free)
                except KeyError:
                    break
            free -= 1
        self.assertFalse(ar.SystemAccounts(find=find(([], "complete"))).uid_taken(free))
        self.assertEqual((["find", "/", "-xdev", "(", "-uid", str(free), "-o", "-gid", str(free), ")", "-print",
                           "-quit"], 0), argvs[-1])
        self.assertTrue(ar.SystemAccounts(find=find((["/usr/local/x"], "limit"))).uid_taken(free))
        for status in ("timeout", "failed"):
            with self.assertRaises(ar.Refused):
                ar.SystemAccounts(find=find(([], status))).uid_taken(free)
        self.assertTrue(ar.SystemAccounts(find=lambda *a, **k: self.fail("no scan for a known uid")).uid_taken(0))
        # the walk runs at the lowest priority (Bosun N1 on 31499415): the prefix goes first, find unchanged
        ar.SystemAccounts(find=find(([], "complete")), prefix=["nice", "-n19"]).uid_taken(free)
        self.assertEqual(["nice", "-n19", "find", "/", "-xdev"], argvs[-1][0][:5])
        s = ar.helper_settings({"helper": {"host": "h", "os": "linux"}})
        self.assertEqual(["ionice", "-c3", "nice", "-n19"], ar.walk_prefix(s, which=lambda n: "/usr/bin/" + n))
        self.assertEqual(["nice", "-n19"], ar.walk_prefix(s, which=lambda n: None))
        s = ar.helper_settings({"helper": {"host": "h", "os": "linux", "uid_walk_read_max": "20M"}})
        self.assertEqual(["systemd-run", "--scope", "--quiet", "--collect", "-p", "RuntimeMaxSec=630",
                          "-p", "IOReadBandwidthMax=/ 20M", "ionice", "-c3", "nice", "-n19"],
                         ar.walk_prefix(s, which=lambda n: "/x/" + n))
        s = ar.helper_settings({"helper": {"host": "h", "os": "linux", "uid_walk_read_iops": 200,
                                           "uid_scan_timeout": 1800}})
        self.assertEqual(["systemd-run", "--scope", "--quiet", "--collect", "-p", "RuntimeMaxSec=1830",
                          "-p", "IOReadIOPSMax=/ 200", "nice", "-n19"], ar.walk_prefix(s, which=lambda n: None))
        for good in ("1M", "1024K", "20M", "1G"):
            ar.helper_settings({"helper": {"host": "h", "os": "linux", "uid_walk_read_max": good}})
        for bad in ("20 M", "0M", "20T", 20, "20M; x", True, "512K", "100000"):
            with self.assertRaises(ar.Refused, msg=bad):
                ar.helper_settings({"helper": {"host": "h", "os": "linux", "uid_walk_read_max": bad}})
        for bad in (9, 100001, "200", True, 1.5, -5):
            with self.assertRaises(ar.Refused, msg=bad):
                ar.helper_settings({"helper": {"host": "h", "os": "linux", "uid_walk_read_iops": bad}})
        # the register path hands the walk its prefix (_register_locked builds SystemAccounts)
        seen = []
        saved = ar.claim_slot

        def claim(s, repo, slots, accounts):
            seen.append(accounts._prefix)
            raise ar.Refused("step-failed", "stop here")
        ar.claim_slot = claim
        try:
            s = ar.helper_settings({"helper": {"host": "h", "os": "linux", "uid_walk_read_iops": 200}})
            with self.assertRaises(ar.Refused):
                ar._register_locked(s, "acme/app", "registration", "code", None, lambda p: [], lambda p: False,
                                    None, lambda s: {}, lambda: [], lambda: [], lambda p: None)
        finally:
            ar.claim_slot = saved
        self.assertEqual([ar.walk_prefix(s)], seen)
        # the live walk's cap is the setting's
        timeouts = []
        ar.SystemAccounts(find=lambda argv, limit, timeout, **k: timeouts.append(timeout) or ([], "complete"),
                          timeout=1234).uid_taken(free)
        self.assertEqual([1234], timeouts)
        # the helper's own fresh, complete census answers without a walk: listed refuses, unlisted is clear
        nowalk = lambda *a, **k: self.fail("a usable census means no find")            # noqa: E731
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            s = ar.helper_settings(cfg)
            now = 1_000_000_000
            me = os.geteuid()
            good = {"version": 1, "complete": True, "finished_at": now - 3600, "roots": ["/"], "xdev": True,
                    "uids": [0, 1000, free], "gids": [0, 1000, free + 1]}
            path = ar.uid_census_path(s)

            def put(data, mode=0o600, raw=None):
                if os.path.lexists(path):
                    os.unlink(path)
                with open(path, "w") as h:
                    h.write(raw if raw is not None else json.dumps(data))
                os.chmod(path, mode)

            def census(**kw):
                return ar.read_uid_census(s, clock=lambda: now, euid=kw.get("euid", me))
            put(good)
            acc = ar.SystemAccounts(find=nowalk, census=census)
            self.assertTrue(acc.uid_taken(free))                  # owns a file
            self.assertTrue(acc.uid_taken(free + 1))              # a group owns a file
            self.assertFalse(acc.uid_taken(free - 1))             # owns nothing: clear
            self.assertEqual("census", acc.cleared_by)
            # every unusable census falls back to the live walk
            bad = [("stale", dict(good, finished_at=now - 25 * 3600), 0o600, None),
                   ("future", dict(good, finished_at=now + 3600), 0o600, None),
                   ("partial", dict(good, complete=False), 0o600, None),
                   ("not /", dict(good, roots=["/usr"]), 0o600, None),
                   ("0644", good, 0o644, None),
                   ("garbage", None, 0o600, "{"),
                   ("bad uids", dict(good, uids=["x"]), 0o600, None)]
            for name, data, mode, raw in bad:
                put(data, mode, raw)
                self.assertIsNone(census(), name)
                walked = []
                ar.SystemAccounts(find=lambda *a, **k: walked.append(1) or ([], "complete"),
                                  census=census).uid_taken(free - 1)
                self.assertEqual([1], walked, name)
            put(good)
            self.assertIsNone(census(euid=me + 1), "not the helper's own")    # under root: not root-owned
            os.rename(path, path + ".real")
            os.symlink(path + ".real", path)
            self.assertIsNone(census(), "symlink")
            os.unlink(path)
            self.assertIsNone(census(), "missing")
            cfg["helper"]["uid_scan_max_age_hours"] = 48
            os.rename(path + ".real", path)
            put(dict(good, finished_at=now - 25 * 3600))
            self.assertIsNotNone(ar.read_uid_census(ar.helper_settings(cfg), clock=lambda: now, euid=me))

    def test_check_reports_the_cap_legacy_and_docker(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            state = ar.helper_check(cfg, foreign=NO_SCAN, run=lambda argv: 1, exists=lambda p: p.endswith(".runner"),
                                    listdir=lambda d: ["repo-a--x", "repo-b--y", "jit"],
                                    capture=lambda argv: (1, ""), meminfo=lambda: "", slots_reader=lambda s: {})
            self.assertEqual((["repo-a--x", "repo-b--y"], True, "ok", 6),
                             (state["registered_slots"], state["legacy_shared_user"], state["slot_cap"],
                              state["max_slots"]))
            cfg["helper"]["max_slots"] = 1
            dock = {"repo-acme--d": slot_entry(cfg, "acme/d", 1201, docker=True)}
            state = ar.helper_check(cfg, foreign=NO_SCAN, run=lambda argv: 1, exists=lambda p: p.endswith(".runner"),
                                    listdir=lambda d: ["repo-acme--d", "repo-b--y"], capture=lambda argv: (1, ""),
                                    meminfo=lambda: "", slots_reader=lambda s: dict(dock),
                                    docker_members=lambda: ["gh-runner", "operator", ar.slot_user("acme/d")])
            self.assertEqual(("over", "violated", True), (state["slot_cap"], state["docker_exclusive"],
                                                          state["legacy_shared_user"]))
            self.assertEqual((["gh-runner", "operator", ar.slot_user("acme/d")], ["gh-runner", ar.slot_user("acme/d")],
                              False), (state["docker_group"], state["docker_members"], state["docker_members_ok"]))
            self.assertFalse(state["slots"]["repo-acme--d"]["legacy"])
            self.assertTrue(state["slots"]["repo-b--y"]["legacy"])


@unittest.skipIf(os.name == "nt", "slots are a Linux host's")
class SlotPerRepoTest(unittest.TestCase):
    """Two slots on one host, end to end through the real executor (systemd paths moved into the temp dir, every
    child process recorded): distinct accounts, uids, dirs, homes, drop-ins and hooks; the cross-slot read check;
    the legacy slot moved; one slot removed and the other left running."""

    A, B = "acme/alpha", "acme/bravo-example.com"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.cfg = helper_cfg(self.tmp, allow=(self.A, self.B))
        self.cfg["helper"]["heavy_lock"] = os.path.join(self.tmp, "heavy.lock")
        self.s = ar.helper_settings(self.cfg)
        self.accounts = FakeAccounts()
        self.rec = SlotRecorder(self.accounts)
        dist = os.path.join(self.s["root"], "dist", "2.321.0")
        os.makedirs(dist)
        os.makedirs(os.path.join(self.s["root"], "state"), mode=0o700, exist_ok=True)
        with open(os.path.join(dist, "run.sh"), "w") as h:
            h.write("#!/bin/sh\n")

    def tearDown(self):
        self._tmp.cleanup()

    def factory(self, secret):
        return SandboxExecutor(self.tmp, secret=secret, run=self.rec.run, accounts=self.accounts)

    def register(self, repo, docker=(), factory=None, lock=None, jits=()):
        return ar.helper_register(self.cfg, repo, "registration", io.BytesIO(REG_TOKEN.encode()),
                                  executor_factory=factory or self.factory, is_root=lambda: True,
                                  accounts=self.accounts, docker_members=lambda: list(docker), lock=lock,
                                  jit_units=lambda: list(jits))

    def remove(self, repo):
        return ar.helper_remove(self.cfg, repo, io.BytesIO(REMOVE_TOKEN.encode()), executor_factory=self.factory,
                                is_root=lambda: True)

    def etc(self, path):
        return os.path.join(self.tmp, "etc", path[len("/etc/"):])

    def mark_registered(self, repo):
        open(os.path.join(self.s["root"], ar.slot_for(repo, "registration"), ".runner"), "w").close()

    def test_two_slots_have_distinct_accounts_uids_dirs_units_and_hooks(self):
        self.assertEqual("registered", self.register(self.A))
        self.mark_registered(self.A)
        self.assertEqual("registered", self.register(self.B))
        self.mark_registered(self.B)
        slots = ar.read_slots(self.s)
        a, b = slots[ar.slot_for(self.A, "registration")], slots[ar.slot_for(self.B, "registration")]
        self.assertEqual((1201, 1202), (a["uid"], b["uid"]))
        self.assertNotEqual(a["user"], b["user"])
        for e in (a, b):
            self.assertRegex(e["user"], r"^ghr-[0-9a-f]{10}$")
            self.assertLessEqual(len(e["user"]), 32)
        import hashlib
        self.assertEqual("ghr-" + hashlib.sha256(self.B.lower().encode()).hexdigest()[:10], ar.slot_user("ACME/Bravo-Example.com"))
        argvs = [c["argv"] for c in self.rec.calls]
        for e in (a, b):
            self.assertIn(["groupadd", "--system", "--gid", str(e["uid"]), e["user"]], argvs)
            self.assertIn(["useradd", "--system", "--uid", str(e["uid"]), "--gid", str(e["uid"]), "--home-dir",
                           e["home"], "--no-create-home", "--shell", "/usr/sbin/nologin", e["user"]], argvs)
        self.assertFalse([x for x in argvs if x[0] in ("usermod", "gpasswd") or "sudo" in x or "--groups" in x])
        units, homes, dirs = set(), set(), set()
        for repo, e in ((self.A, a), (self.B, b)):
            slot = ar.slot_for(repo, "registration")
            sdir = os.path.join(self.s["root"], slot)
            dirs.add(sdir)
            homes.add(e["home"])
            self.assertEqual(0o700, stat.S_IMODE(os.stat(e["home"]).st_mode))
            self.assertIn(["chmod", "0700", sdir], argvs)
            self.assertIn(["chown", "-R", "%s:%s" % (e["user"], e["user"]), sdir], argvs)
            self.assertIn(["fchown", "%d:%d" % (e["uid"], e["uid"]), e["home"]], argvs)
            unit = "gb-actions-runner@%s.service" % slot
            units.add(unit)
            self.assertIn(["systemctl", "enable", "--now", unit], argvs)
            with open(self.etc(ar.slot_dropin_dir(slot) + "/gb-actions-slot.conf")) as h:
                lines = h.read().splitlines()
            hooks = os.path.join(self.s["root"], "bin", "slots", slot)
            for line in ("User=" + e["user"], "Group=" + e["user"], "Environment=HOME=" + e["home"],
                         "ReadWritePaths=", "ReadWritePaths=%s %s" % (sdir, e["home"]),
                         "Environment=ACTIONS_RUNNER_HOOK_JOB_STARTED=%s/job-started.sh" % hooks,
                         "Environment=ACTIONS_RUNNER_HOOK_JOB_COMPLETED=%s/job-completed.sh" % hooks):
                self.assertIn(line, lines)
            with open(os.path.join(hooks, "job-completed.sh")) as h:
                done = h.read()
            self.assertIn("work='%s/_work'" % sdir, done)
            self.assertIn("home='%s'" % e["home"], done)
            with open(os.path.join(hooks, "job-started.sh")) as h:
                started = h.read()
            self.assertIn("lock='%s'" % self.s["heavy_lock"], started)       # the heavy lock stays shared
            self.assertIn("marker='%s/.gb-actions-heavy-held'" % e["home"], started)
            cfg_call = [c for c in self.rec.calls if c["argv"][0] == sdir + "/config.sh"][0]
            self.assertEqual((e["user"], {"HOME": e["home"], "ACTIONS_RUNNER_INPUT_TOKEN": REG_TOKEN}),
                             (cfg_call["as_user"], cfg_call["env"]))
            argv = cfg_call["argv"]
            self.assertEqual("self-hosted,linux,host-a", argv[argv.index("--labels") + 1])   # labels unchanged
        self.assertEqual((2, 2, 2), (len(units), len(homes), len(dirs)))
        if hasattr(os, "geteuid"):
            st = os.stat(ar.slots_path(self.s))
            self.assertEqual(0o600, stat.S_IMODE(st.st_mode))
        assert_no_sentinel(self, self.rec.argv_text())

    def test_each_slot_hook_wipes_its_own_slot_and_nothing_of_the_other(self):
        self.register(self.A)
        self.register(self.B)
        slots = ar.read_slots(self.s)
        trees = {}
        for repo in (self.A, self.B):
            slot = ar.slot_for(repo, "registration")
            work = os.path.join(self.s["root"], slot, "_work")
            home = slots[slot]["home"]
            os.makedirs(os.path.join(work, "x", "src"))
            os.makedirs(os.path.join(home, ".cache"))
            open(os.path.join(self.s["root"], slot, ".runner"), "w").close()
            trees[repo] = (slot, work, home)
        slot, work, home = trees[self.A]
        hook = os.path.join(self.s["root"], "bin", "slots", slot, "job-completed.sh")
        env = dict(os.environ, RUNNER_WORKSPACE=os.path.join(trees[self.B][1], "x"))   # a lying job cannot redirect it
        self.assertEqual(0, subprocess.call(["sh", hook], env=env))
        self.assertEqual(([], []), (os.listdir(work), os.listdir(home)))
        self.assertTrue(os.path.exists(os.path.join(self.s["root"], slot, ".runner")))
        _, bwork, bhome = trees[self.B]
        self.assertEqual((["x"], [".cache"]), (os.listdir(bwork), os.listdir(bhome)))

    def test_the_cross_slot_read_check_runs_as_each_slot_user_and_fails_when_it_should(self):
        self.register(self.A)
        self.register(self.B)
        slots = ar.read_slots(self.s)
        a, b = sorted(slots.values(), key=lambda e: e["uid"])
        adir = os.path.join(self.s["root"], ar.slot_for(self.A, "registration"))
        bdir = os.path.join(self.s["root"], ar.slot_for(self.B, "registration"))
        asked = []

        def run(answer):
            def r(argv):
                asked.append(argv)
                return answer(argv)
            return r
        kw = dict(foreign=NO_SCAN, exists=lambda p: p.endswith(".runner"),
                  listdir=lambda d: sorted(slots), capture=lambda argv: (1, ""), meminfo=lambda: "")
        ok = ar.helper_check(self.cfg, run=run(lambda argv: 1), **kw)
        self.assertEqual(([], False), (ok["cross_slot_readable"], ok["legacy_shared_user"]))
        for user, paths in ((a["user"], (bdir, b["home"])), (b["user"], (adir, a["home"]))):
            for p in paths:
                self.assertIn(["runuser", "-u", user, "--", "test", "-r", p, "-o", "-x", p], asked)
            self.assertIn(["runuser", "-u", user, "--", "test", "-r", "/root"], asked)
        leaky = ar.helper_check(self.cfg, run=run(lambda argv: 0 if argv[:3] == ["runuser", "-u", a["user"]]
                                                  and argv[-1] == b["home"] else 1), **kw)
        self.assertEqual(["%s: %s" % (a["user"], b["home"])], leaky["cross_slot_readable"])
        broken = ar.helper_check(self.cfg, run=run(lambda argv: 1), slots_reader=lambda s: (_ for _ in ()).throw(
            ar.Refused("step-failed", "bad map")), **kw)
        for key in ("cross_slot_readable", "legacy_shared_user", "slot_cap", "docker_exclusive", "slots",
                    "jit_beside_slots"):
            self.assertEqual("unknown", broken[key], key)          # N6: no clean-looking answer without the map
        self.assertEqual("active", ar.helper_check(self.cfg, repo=self.A, run=lambda argv: 0 if "is-active" in argv
                                                   else 1, **kw)["registered"][self.A])

    def test_a_legacy_slot_counts_is_removable_and_a_new_registration_moves_it(self):
        legacy = os.path.join(self.s["root"], ar.slot_for(self.A, "registration"))
        os.makedirs(legacy)
        with open(os.path.join(legacy, ".runner"), "w", encoding="utf-8-sig") as h:   # the runner writes a BOM
            json.dump({"agentName": "x", "gitHubUrl": "https://github.com/" + self.A}, h)
        kw = dict(foreign=NO_SCAN, run=lambda argv: 1, capture=lambda argv: (1, ""), meminfo=lambda: "")
        state = ar.helper_check(self.cfg, **kw)
        self.assertTrue(state["legacy_shared_user"])
        self.assertEqual({"user": "gh-runner", "legacy": True}, state["slots"][ar.slot_for(self.A, "registration")])
        self.cfg["helper"]["max_slots"] = 1
        with self.assertRaises(ar.Refused) as cm:
            self.register(self.B)
        self.assertEqual("host-full", cm.exception.word)
        self.assertEqual("registered", self.register(self.A))           # the same repo: moved to its own account
        self.mark_registered(self.A)
        argvs = [c["argv"] for c in self.rec.calls]
        unit = "gb-actions-runner@%s.service" % ar.slot_for(self.A, "registration")
        self.assertLess(argvs.index(["systemctl", "stop", unit]), [a[0] for a in argvs].index("useradd"))
        cfg_call = [c for c in self.rec.calls if c["argv"][0].endswith("config.sh")][0]
        self.assertEqual(ar.slot_user(self.A), cfg_call["as_user"])
        self.assertIn("--replace", cfg_call["argv"])
        self.assertFalse(ar.helper_check(self.cfg, **kw)["legacy_shared_user"])
        # a legacy slot is removable, as the shared account
        legacy_b = os.path.join(self.s["root"], ar.slot_for(self.B, "registration"))
        os.makedirs(legacy_b)
        open(os.path.join(legacy_b, ".runner"), "w").close()
        self.rec.calls = []
        self.assertEqual("removed", self.remove(self.B))
        remove_call = [c for c in self.rec.calls if c["argv"][0].endswith("config.sh")][0]
        self.assertEqual(("gh-runner", ["remove"]), (remove_call["as_user"], remove_call["argv"][1:]))
        self.assertFalse(os.path.exists(legacy_b))
        self.assertFalse([c for c in self.rec.calls if c["argv"][0] == "userdel"])

    def test_removing_one_slot_leaves_the_other_running(self):
        self.register(self.A)
        self.mark_registered(self.A)
        self.register(self.B)
        self.mark_registered(self.B)
        slots = ar.read_slots(self.s)
        a = slots[ar.slot_for(self.A, "registration")]
        b_slot = ar.slot_for(self.B, "registration")
        b = slots[b_slot]
        bdir = os.path.join(self.s["root"], b_slot)
        self.rec.calls = []
        self.assertEqual("removed", self.remove(self.A))
        argvs = [c["argv"] for c in self.rec.calls]
        a_slot = ar.slot_for(self.A, "registration")
        self.assertEqual(["systemctl", "disable", "--now", "gb-actions-runner@%s.service" % a_slot], argvs[0])
        rm = [c for c in self.rec.calls if c["argv"][0].endswith("config.sh")][0]
        self.assertEqual((a["user"], REMOVE_TOKEN), (rm["as_user"], rm["env"]["ACTIONS_RUNNER_INPUT_TOKEN"]))
        self.assertIn(["userdel", a["user"]], argvs)
        for x in argvs:
            self.assertFalse(b_slot in " ".join(x) or b["user"] in x, x)
        self.assertFalse(os.path.exists(os.path.join(self.s["root"], a_slot)))
        self.assertFalse(os.path.exists(a["home"]))
        self.assertFalse(os.path.exists(self.etc(ar.slot_dropin_dir(a_slot))))
        self.assertTrue(os.path.exists(os.path.join(bdir, ".runner")))
        self.assertTrue(os.path.isdir(b["home"]))
        self.assertTrue(os.path.exists(self.etc(ar.slot_dropin_dir(b_slot)) + "/gb-actions-slot.conf"))
        self.assertTrue(os.path.exists(os.path.join(self.s["root"], "bin", "slots", b_slot, "job-completed.sh")))
        self.assertEqual({b_slot: b}, ar.read_slots(self.s))
        self.assertEqual("not-registered", self.remove(self.A))
        assert_no_sentinel(self, self.rec.argv_text())

    def test_the_slot_map_fails_closed(self):
        path = ar.slots_path(self.s)
        for text in ("{", "[]", json.dumps({"slots": {"repo-acme--alpha": {"repo": self.A}}}),
                     json.dumps({"slots": {"repo-x": slot_entry(self.cfg, self.A, 1201)}}),
                     json.dumps({"slots": {"repo-acme--alpha": dict(slot_entry(self.cfg, self.A, 1201),
                                                                    user="gh-runner")}})):
            with open(path, "w") as h:
                h.write(text)
            with self.assertRaises(ar.Refused, msg=text) as cm:
                ar.read_slots(self.s)
            self.assertEqual("step-failed", cm.exception.word)
            with self.assertRaises(ar.Refused):
                self.register(self.A)
            state = ar.helper_check(self.cfg, foreign=NO_SCAN, run=lambda argv: 1, capture=lambda argv: (1, ""),
                                    meminfo=lambda: "")
            self.assertTrue(state["slots_state"].startswith("invalid"))
        with open(path, "w") as h:
            h.write(ar.slots_text({"repo-acme--alpha": slot_entry(self.cfg, self.A, 1201)}))
        self.assertEqual(["repo-acme--alpha"], list(ar.read_slots(self.s)))
        with self.assertRaises(ar.Refused):          # under root, a file root does not own alone refuses
            ar.read_slots(self.s, euid=0, lstat=lambda p: FakeStat(uid=1000, mode=0o100600))
        with self.assertRaises(ar.Refused):
            ar.read_slots(self.s, euid=0, lstat=lambda p: FakeStat(uid=0, mode=0o100644))
        self.assertEqual(1, len(ar.read_slots(self.s, euid=0, lstat=lambda p: FakeStat(uid=0, mode=0o100600))))

    def race(self, lock):
        """A registers and is held INSIDE the window (its checks passed, its plan not yet run); B registers
        meanwhile. Only one slot fits (max_slots 1). Returns (A's outcome, B's outcome, whether B ran while A was
        held)."""
        self.cfg["helper"]["max_slots"] = 1
        inside, release = threading.Event(), threading.Event()
        b_ran_early = []
        test = self

        class Held(SandboxExecutor):
            def execute(inner, steps):
                inside.set()
                release.wait(60)
                return SandboxExecutor.execute(inner, steps)

        def held_factory(secret):
            return Held(test.tmp, secret=secret, run=test.rec.run, accounts=test.accounts)

        def b_factory(secret):
            if not release.is_set():
                b_ran_early.append(True)
            return test.factory(secret)
        out = {}

        def go(name, repo, factory):
            try:
                out[name] = self.register(repo, factory=factory, lock=lock)
            except ar.Refused as exc:
                out[name] = "refused-" + exc.word
        a = threading.Thread(target=go, args=("a", self.A, held_factory))
        a.start()
        self.assertTrue(inside.wait(10))
        b = threading.Thread(target=go, args=("b", self.B, b_factory))
        b.start()
        b.join(30 if lock else 0.5)       # with no real lock B is let finish, so the two never write the map at once
        b_waited = b.is_alive()
        release.set()
        a.join(30)
        b.join(30)
        return out.get("a"), out.get("b"), b_waited and not b_ran_early

    def test_two_racing_registers_cannot_both_pass_the_cap(self):
        a, b, b_waited = self.race(lock=None)                       # the real helper lock
        self.assertEqual(("registered", "refused-host-full", True), (a, b, b_waited))
        self.assertEqual([ar.slot_for(self.A, "registration")], list(ar.read_slots(self.s)))

    def test_without_the_lock_the_race_would_let_both_through(self):
        import contextlib
        a, b, _ = self.race(lock=lambda s: contextlib.nullcontext())
        self.assertEqual(("registered", "registered"), (a, b))      # what R1 exists to stop

    def test_the_lock_file_is_root_owned_and_never_followed(self):
        lock = ar.helper_lock_path(self.s)
        with ar.helper_lock(self.s):
            pass
        self.assertTrue(stat.S_ISREG(os.lstat(lock).st_mode))
        self.assertEqual(0o600, stat.S_IMODE(os.lstat(lock).st_mode))
        os.unlink(lock)
        target = os.path.join(self.tmp, "elsewhere")
        open(target, "w").close()
        os.symlink(target, lock)
        with self.assertRaises(ar.Refused) as cm:
            with ar.helper_lock(self.s):
                pass
        self.assertEqual("step-failed", cm.exception.word)
        with self.assertRaises(ar.Refused):
            self.register(self.A)
        os.unlink(lock)
        if os.geteuid() != 0:
            with self.assertRaises(ar.Refused):                     # under root, a lock root does not own refuses
                with ar.helper_lock(self.s, euid=0):
                    pass
        # the state directory's parent (the runner root) and the state directory itself are checked first
        for d, mode in ((self.s["root"], 0o775), (os.path.join(self.s["root"], "state"), 0o720)):
            os.chmod(d, mode)
            with self.assertRaises(ar.Refused, msg=d) as cm:
                with ar.helper_lock(self.s):
                    self.fail("a group-writable %s must refuse before the lock is opened" % d)
            self.assertEqual("step-failed", cm.exception.word)
            os.chmod(d, 0o755 if d == self.s["root"] else 0o700)
        with ar.helper_lock(self.s):
            pass
        shutil.rmtree(os.path.join(self.s["root"], "state"))
        with self.assertRaises(ar.Refused):
            with ar.helper_lock(self.s):
                pass

    def test_remove_takes_the_lock_too(self):
        self.register(self.A)
        self.mark_registered(self.A)
        taken = []

        class Spy(object):
            def __init__(self, s):
                taken.append(ar.helper_lock_path(s))

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        self.assertEqual("removed", ar.helper_remove(self.cfg, self.A, io.BytesIO(REMOVE_TOKEN.encode()),
                                                     executor_factory=self.factory, is_root=lambda: True, lock=Spy))
        self.assertEqual([ar.helper_lock_path(self.s)], taken)
        # the code is read (and checked) BEFORE the lock, for remove and for register
        order = []

        class Stdin(object):
            def __init__(self, token):
                self.token = token

            def read(self, n):
                order.append("read")
                return self.token

        class Lock(object):
            def __init__(self, s):
                pass

            def __enter__(self):
                order.append("lock")
                return self

            def __exit__(self, *a):
                return False
        ar.helper_remove(self.cfg, self.A, Stdin(REMOVE_TOKEN.encode()), executor_factory=self.factory,
                         is_root=lambda: True, lock=Lock)
        ar.helper_register(self.cfg, self.A, "registration", Stdin(REG_TOKEN.encode()),
                           executor_factory=self.factory, is_root=lambda: True, accounts=self.accounts,
                           docker_members=lambda: [], jit_units=lambda: [], lock=Lock)
        self.assertEqual(["read", "lock", "read", "lock"], order)
        for bad in (b"", b"not a token"):
            with self.assertRaises(ar.Refused) as cm:
                ar.helper_remove(self.cfg, self.A, io.BytesIO(bad), is_root=lambda: True,
                                 lock=lambda s: self.fail("a bad token never reaches the lock"))
            self.assertEqual("bad-code", cm.exception.word)
        # a stdin that never sends: refused as bad-code within the bound, before the lock, for both commands
        self.assertEqual(30, ar.CODE_READ_TIMEOUT)
        never = threading.Event()

        class Silent(object):
            def read(self, n):
                never.wait(30)
                return b""
        saved_bound = ar.CODE_READ_TIMEOUT
        ar.CODE_READ_TIMEOUT = 0.3
        try:
            for call in (lambda: ar.helper_remove(self.cfg, self.A, Silent(), is_root=lambda: True,
                                                  lock=lambda s: self.fail("never reaches the lock")),
                         lambda: ar.helper_register(self.cfg, self.A, "registration", Silent(), is_root=lambda: True,
                                                    lock=lambda s: self.fail("never reaches the lock"))):
                started = time.time()
                with self.assertRaises(ar.Refused) as cm:
                    call()
                self.assertEqual("bad-code", cm.exception.word)
                self.assertLess(time.time() - started, 10)
        finally:
            ar.CODE_READ_TIMEOUT = saved_bound
            never.set()
        # a configured helper.code_read_timeout is the bound both commands pass to the reader
        seen, saved_reader = [], ar.read_code_bounded
        ar.read_code_bounded = lambda stream, kind, timeout=None: seen.append(timeout) or saved_reader(stream, kind,
                                                                                                   timeout)
        try:
            cfg90 = json.loads(json.dumps(self.cfg))
            cfg90["helper"]["code_read_timeout"] = 90
            for call in (lambda: ar.helper_remove(cfg90, self.A, io.BytesIO(b""), is_root=lambda: True,
                                                  lock=lambda s: self.fail("never reaches the lock")),
                         lambda: ar.helper_register(cfg90, self.A, "registration", io.BytesIO(b""),
                                                    is_root=lambda: True,
                                                    lock=lambda s: self.fail("never reaches the lock"))):
                with self.assertRaises(ar.Refused):
                    call()
            self.assertEqual([90, 90], seen)
        finally:
            ar.read_code_bounded = saved_reader
        # a caller that holds stdin open blocks only itself: another register runs to the end meanwhile
        release = threading.Event()

        class Held(object):
            def read(self, n):
                release.wait(300)
                return REG_TOKEN.encode()
        out = {}

        def go():
            try:
                out["held"] = ar.helper_register(self.cfg, self.A, "registration", Held(),
                                                 executor_factory=self.factory, is_root=lambda: True,
                                                 accounts=self.accounts, docker_members=lambda: [],
                                                 jit_units=lambda: [])
            except ar.Refused as exc:
                out["held"] = "refused-" + exc.word
        th = threading.Thread(target=go)
        th.start()
        try:
            self.assertEqual("registered", self.register(self.B))     # the real host lock, not held by the reader
            self.assertTrue(th.is_alive())
        finally:
            release.set()
            th.join(300)
        self.assertEqual("registered", out["held"])

    def test_the_real_docker_group_is_judged_on_register(self):
        self.register(self.A)
        self.mark_registered(self.A)
        for members in (["gh-runner"], [ar.slot_user(self.A)], ["operator"]):
            with self.assertRaises(ar.Refused, msg=members) as cm:
                self.register(self.B, docker=members)
            self.assertEqual("docker-exclusive", cm.exception.word)
        self.assertEqual("registered", self.register(self.B, docker=[]))
        # alone on the host, a marked docker slot may be in the group (its own account): re-register passes
        self.cfg["helper"]["repos"] = {self.A: {"docker": True}}
        self.remove(self.B)
        self.assertEqual("registered", self.register(self.A, docker=[ar.slot_user(self.A)]))

    def test_check_lists_every_docker_member_and_flags_a_stray_one(self):
        self.register(self.A)
        self.mark_registered(self.A)
        self.register(self.B)
        self.mark_registered(self.B)
        kw = dict(foreign=NO_SCAN, run=lambda argv: 1, capture=lambda argv: (1, ""), meminfo=lambda: "")
        ok = ar.helper_check(self.cfg, docker_members=lambda: [], **kw)
        self.assertEqual(([], "ok"), (ok["docker_group"], ok["docker_exclusive"]))
        bad = ar.helper_check(self.cfg, docker_members=lambda: ["gh-runner", "operator"], **kw)
        self.assertEqual((["gh-runner", "operator"], ["gh-runner"], False, "violated"),
                         (bad["docker_group"], bad["docker_members"], bad["docker_members_ok"],
                          bad["docker_exclusive"]))

    def test_the_docker_group_reader_takes_listed_and_primary_members(self):
        import types
        fake_grp = types.SimpleNamespace(getgrnam=lambda n: types.SimpleNamespace(gr_mem=["gh-runner"], gr_gid=999))
        fake_pwd = types.SimpleNamespace(getpwall=lambda: [types.SimpleNamespace(pw_name="ghr-0123456789", pw_gid=999),
                                                            types.SimpleNamespace(pw_name="op", pw_gid=1000)])
        saved = {k: sys.modules.get(k) for k in ("grp", "pwd")}
        sys.modules["grp"], sys.modules["pwd"] = fake_grp, fake_pwd
        try:
            self.assertEqual(["gh-runner", "ghr-0123456789"], ar.docker_group_members())

            def missing(n):
                raise KeyError(n)
            fake_grp.getgrnam = missing
            self.assertEqual([], ar.docker_group_members())
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_the_hooks_ancestors_must_be_root_alone_before_a_hook_is_written(self):
        steps = ar.register_plan(self.s, self.A, "registration")
        kinds = [(k, tgt) for k, tgt, _ in steps]
        root, binp, slotsbin = self.s["root"], os.path.join(self.s["root"], "bin"), os.path.join(self.s["root"], "bin",
                                                                                                    "slots")
        check = kinds.index(("require-root-owned", [root, binp, slotsbin, self.s["homes"]]))
        self.assertLess(check, kinds.index(("slot-home", ar.slot_home(self.s, self.A))))
        first_hook = min(i for i, (k, tgt) in enumerate(kinds) if k == "write" and "/bin/slots/" in tgt)
        self.assertLess(check, first_hook)
        hooks = ar.slot_hooks_dir(self.s, ar.slot_for(self.A, "registration"))
        last = [i for i, (k, tgt) in enumerate(kinds) if k == "require-root-owned" and tgt[0] == hooks]
        self.assertEqual(1, len(last))
        self.assertLess(last[0], kinds.index(("run", ["systemctl", "enable", "--now",
                                                     "gb-actions-runner@%s.service" % ar.slot_for(self.A,
                                                                                                  "registration")])))
        os.makedirs(binp, exist_ok=True)
        os.chmod(binp, 0o775)                                       # group-writable: a slot could swap a hook
        with self.assertRaises(ar.Refused) as cm:
            self.register(self.A)
        self.assertEqual("step-failed", cm.exception.word)
        self.assertFalse(os.path.exists(os.path.join(hooks, "job-completed.sh")))
        os.chmod(binp, 0o755)
        e = ar.Executor()
        for bad in ("link", "writable"):
            p = os.path.join(self.tmp, bad)
            if bad == "link":
                os.symlink(binp, p)
            else:
                open(p, "w").close()
                os.chmod(p, 0o646)
            with self.assertRaises(ar.Refused, msg=bad):
                e.execute([("require-root-owned", [p], {})])
        if os.geteuid() != 0:
            with self.assertRaises(ar.Refused):                      # under root, a path root does not own refuses
                ar.Executor(euid=0).execute([("require-root-owned", [binp], {})])
        ar.Executor().execute([("require-root-owned", [binp], {})])
        # the homes' parent too: group-writable refuses before anything is made or chowned
        homes, home = self.s["homes"], ar.slot_home(self.s, self.A)
        os.makedirs(homes, exist_ok=True)
        os.chmod(homes, 0o775)
        self.rec.calls = []
        with self.assertRaises(ar.Refused) as cm:
            self.register(self.A)
        self.assertEqual("step-failed", cm.exception.word)
        self.assertFalse([c for c in self.rec.calls if c["argv"][0] in ("fchown", "chown", "useradd")])
        os.chmod(homes, 0o755)
        # a link at the home's path refuses, and its target is neither removed nor chowned
        target = os.path.join(self.tmp, "victim")
        os.makedirs(os.path.join(target, "keep"))
        os.symlink(target, home)
        self.rec.calls = []
        with self.assertRaises(ar.Refused) as cm:
            self.register(self.A)
        self.assertEqual("step-failed", cm.exception.word)
        self.assertFalse([c for c in self.rec.calls if c["argv"][0] in ("fchown", "chown")])
        self.assertEqual(["keep"], os.listdir(target))
        self.assertTrue(os.path.islink(home))
        os.unlink(home)
        open(home, "w").close()                                     # a plain file there refuses as well
        with self.assertRaises(ar.Refused):
            ar.Executor().execute([("slot-home", home, {"uid": 1, "gid": 1})])
        os.unlink(home)

    def test_writes_are_fsynced_file_then_directory_and_never_follow_a_stale_tmp(self):
        synced = []
        real_fsync = os.fsync

        def fsync(fd):
            synced.append(stat.S_ISDIR(os.fstat(fd).st_mode))
            real_fsync(fd)
        path = os.path.join(self.tmp, "opt", "state", "slots.json")
        outside = os.path.join(self.tmp, "outside")
        with open(outside, "w") as h:
            h.write("keep")
        os.symlink(outside, path + ".gb-actions-tmp")             # a planted tmp link is removed, not followed
        ar.Executor(fsync=fsync).execute([("write", path, {"text": "{}\n", "mode": 0o600})])
        self.assertEqual([False, True], synced)
        with open(outside) as h:
            self.assertEqual("keep", h.read())
        with open(path) as h:
            self.assertEqual("{}\n", h.read())
        self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
        self.assertFalse(os.path.lexists(path + ".gb-actions-tmp"))
        # the scan cache and the poller's state go through the same writer
        synced[:] = []
        cache = ar.scan_cache_path(self.s)
        os.symlink(outside, "%s.%d.tmp" % (cache, os.getpid()))
        ar.write_scan_cache(self.s, {"status": "complete", "count": 0}, fsync=fsync)
        self.assertEqual([False, True], synced)
        with open(outside) as h:
            self.assertEqual("keep", h.read())
        self.assertEqual(0o600, stat.S_IMODE(os.stat(cache).st_mode))
        self.assertFalse(os.path.lexists("%s.%d.tmp" % (cache, os.getpid())))
        synced[:] = []
        saved = os.fsync
        os.fsync = fsync
        try:
            ar.save_state(os.path.join(self.tmp, "poll-state.json"), ar.PollState())
        finally:
            os.fsync = saved
        self.assertEqual([False, True, False, True], synced)        # the state, then its good copy

    def test_the_helper_runs_under_umask_022(self):
        mod = _load_bin()
        seen = []

        def spy(*a, **k):
            cur = os.umask(0)
            os.umask(cur)
            seen.append(cur)
            return {"registered": {}, "os": "linux"}
        saved_umask = os.umask(0o077)
        saved_check, saved_cfg = mod.ar.helper_check, mod._cfg
        mod.ar.helper_check, mod._cfg = spy, lambda args: {}
        try:
            with redirect_stdout(io.StringIO()):
                mod.main(["helper", "check", "--repo", self.A, "--quiet"])
        finally:
            mod.ar.helper_check, mod._cfg = saved_check, saved_cfg
            os.umask(saved_umask)
        self.assertEqual([0o022], seen)

    def test_a_slot_refuses_while_a_one_job_runner_is_active_and_check_says_so(self):
        with self.assertRaises(ar.Refused) as cm:
            self.register(self.A, jits=["gb-actions-jit@jit.service"])
        self.assertEqual(("host-has-repo", ar.REFUSED), (cm.exception.word, cm.exception.code))
        self.assertFalse(os.path.exists(ar.slots_path(self.s)))
        with self.assertRaises(ar.Refused) as cm:                   # systemd cannot be asked: fail closed
            ar.helper_register(self.cfg, self.A, "registration", io.BytesIO(REG_TOKEN.encode()),
                               executor_factory=self.factory, is_root=lambda: True, accounts=self.accounts,
                               docker_members=lambda: [], jit_units=lambda: None)
        self.assertEqual("step-failed", cm.exception.word)
        self.assertEqual("registered", self.register(self.A))
        self.mark_registered(self.A)
        listing = "gb-actions-jit@jit.service loaded active running GitHub Actions one-job runner jit\n"
        seen = []

        def capture(argv):
            if argv[:2] == ["systemctl", "list-units"]:
                seen.append(argv)
                return 0, listing
            return 1, ""
        kw = dict(foreign=NO_SCAN, run=lambda argv: 1, meminfo=lambda: "", docker_members=lambda: [])
        state = ar.helper_check(self.cfg, capture=capture, **kw)
        self.assertEqual((["gb-actions-jit@jit.service"], True), (state["jit_active_units"],
                                                                   state["jit_beside_slots"]))
        self.assertEqual(["systemctl", "list-units", "--state=active", "--plain", "--no-legend", "--no-pager",
                          "gb-actions-jit@*"], seen[0])
        listing = ""
        state = ar.helper_check(self.cfg, capture=capture, **kw)
        self.assertEqual(([], False), (state["jit_active_units"], state["jit_beside_slots"]))
        state = ar.helper_check(self.cfg, capture=lambda argv: (1, ""), **kw)
        self.assertEqual(("unknown", "unknown"), (state["jit_active_units"], state["jit_beside_slots"]))

    def test_a_legacy_slot_is_moved_only_by_its_own_repo(self):
        # two names, one slot directory: a/b.c and a/b-c both make repo-acme--b-c
        one, two = "acme/b.c", "acme/b-c"
        self.cfg["helper"]["repos"] = {}
        self.cfg["allow_repos"] = [one, two]
        self.assertEqual(ar.slot_for(one, "registration"), ar.slot_for(two, "registration"))
        legacy = os.path.join(self.s["root"], ar.slot_for(one, "registration"))
        os.makedirs(legacy)
        runner = os.path.join(legacy, ".runner")
        with open(runner, "w", encoding="utf-8-sig") as h:
            json.dump({"gitHubUrl": "https://github.com/" + two}, h)
        with self.assertRaises(ar.Refused) as cm:
            self.register(one)
        self.assertEqual("step-failed", cm.exception.word)
        self.assertTrue(os.path.exists(runner))                     # the other repo's runner is untouched
        self.assertFalse([c for c in self.rec.calls if c["argv"][0] in ("systemctl", "useradd")])
        self.assertEqual("https://github.com/" + two, ar.legacy_runner_url(runner))
        self.assertEqual("registered", self.register(two))
        # unreadable, a link, or not JSON: None, which refuses
        os.makedirs(os.path.join(self.tmp, "x"))
        for name, make in (("missing", lambda p: None), ("garbage", lambda p: _write(p, "{")),
                           ("link", lambda p: os.symlink(runner, p))):
            p = os.path.join(self.tmp, "x", name)
            make(p)
            self.assertIsNone(ar.legacy_runner_url(p), name)
        # a FIFO (the legacy account's own job can plant one): refused, and the open does not block root
        if hasattr(os, "mkfifo"):
            fifo = os.path.join(self.tmp, "x", "fifo")
            os.mkfifo(fifo)
            got = []
            th = threading.Thread(target=lambda: got.append(ar.legacy_runner_url(fifo)), daemon=True)
            th.start()
            th.join(5)
            self.assertFalse(th.is_alive(), "legacy_runner_url blocked on a FIFO")
            self.assertEqual([None], got)

    def test_a_failed_useradd_takes_away_the_group_it_just_made_and_still_refuses(self):
        self.rec.rcs = {"useradd": 1}
        with self.assertRaises(ar.Refused) as cm:
            self.register(self.A)
        self.assertEqual("step-failed", cm.exception.word)
        argvs = [c["argv"] for c in self.rec.calls]
        user = ar.slot_user(self.A)
        i = [a[0] for a in argvs].index("useradd")
        self.assertEqual(["groupadd", "--system", "--gid", "1201", user], argvs[i - 1])
        self.assertEqual(["groupdel", user], argvs[i + 1])
        self.assertFalse([a for a in argvs if a[0].endswith("config.sh")])
        self.assertNotIn(user, self.accounts.users)
        self.assertIn("on failure: groupdel " + user, ar.render_plan(ar.register_plan(self.s, self.A,
                                                                                       "registration")))
        # a useradd that works deletes no group
        self.rec.rcs, self.rec.calls = {}, []
        self.assertEqual("registered", self.register(self.A))
        self.assertFalse([c for c in self.rec.calls if c["argv"][0] == "groupdel"])

    def test_names_with_a_trailing_newline_refuse(self):
        for repo in ("acme/alpha\n", "acme\n/alpha"):
            with self.assertRaises(ar.Refused, msg=repr(repo)):
                ar.check_format(repo)
        self.assertIsNone(ar.SAFE_WORD.match("gb-actions\n"))
        self.assertIsNone(ar.HOST_RE.match("host-a\n"))
        self.assertIsNone(ar.SLOT_USER_RE.match(ar.slot_user(self.A) + "\n"))
        cfg = helper_cfg(self.tmp)
        cfg["helper"]["host"] = "host-a\n"
        with self.assertRaises(ar.Refused):
            ar.helper_settings(cfg)
        cfg = helper_cfg(self.tmp)
        cfg["helper"]["repos"] = {"acme/alpha\n": {"docker": True}}
        with self.assertRaises(ar.Refused):
            ar.helper_settings(cfg)
        with self.assertRaises(ar.Refused):
            ar.read_code(io.BytesIO(b"AREGTOKENSENTINEL0123456789ABCDEFG\nextra"), "registration")

    def test_the_ownership_scan_is_incomplete_without_a_readable_map(self):
        with open(ar.slots_path(self.s), "w") as h:
            h.write("{")
        out = ar.foreign_owned_system_files(self.s, uid_of=lambda u: None, find=lambda a: self.fail("no scan"),
                                            exists=lambda p: True)
        self.assertEqual(("incomplete", "slot-map-invalid"), (out["status"], out["reason"]))

    def test_the_cli_prints_the_two_new_refusal_words_on_one_line_with_exit_2(self):
        mod = _load_bin()
        for word in ("host-full", "docker-exclusive"):
            def boom(*a, **k):
                raise ar.Refused(word, "detail for stderr")
            saved_reg, saved_cfg = mod.ar.helper_register, mod._cfg
            mod.ar.helper_register, mod._cfg = boom, lambda args: {}
            out, err = io.StringIO(), io.StringIO()
            try:
                with redirect_stdout(out), redirect_stderr(err):
                    rc = mod.main(["helper", "register", "--repo", self.A, "--kind", "registration"])
            finally:
                mod.ar.helper_register, mod._cfg = saved_reg, saved_cfg
            self.assertEqual((2, "refused-%s\n" % word), (rc, out.getvalue()))
            self.assertIn("detail for stderr", err.getvalue())


class ConfigFileUnderRootTest(unittest.TestCase):
    """Condition 4: as root, the config and every directory above it are root-owned and not group/other-writable;
    root and home are absolute and outside the system's trees."""

    def stat_for(self, bad=None, uid=None, mode=None):
        def stat(p):
            if p == bad:
                return FakeStat(uid=0 if uid is None else uid, mode=mode if mode is not None else 0o40755)
            return FakeStat(uid=0, mode=0o40755 if p != os.path.realpath(self.path) else 0o100644)
        return stat

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "c.json")
        with open(self.path, "w") as h:
            json.dump({"enabled": True}, h)

    def tearDown(self):
        self._tmp.cleanup()

    def test_root_owned_and_not_writable_passes_and_non_root_is_not_checked(self):
        self.assertTrue(ar.load_config(self.path, euid=0, stat=self.stat_for())["enabled"])
        self.assertTrue(ar.load_config(self.path, euid=1000, stat=lambda p: FakeStat(uid=1000, mode=0o100666)))

    def test_a_wrong_owner_or_a_writable_file_or_parent_refuses(self):
        real = os.path.realpath(self.path)
        parent = os.path.dirname(real)
        for bad, uid, mode in ((real, 1000, 0o100644), (real, 0, 0o100664), (real, 0, 0o100646),
                               (parent, 1000, 0o40755), (parent, 0, 0o41777), ("/", 0, 0o40775)):
            with self.assertRaises(ar.Refused, msg=(bad, uid, oct(mode))) as cm:
                ar.load_config(self.path, euid=0, stat=self.stat_for(bad, uid, mode))
            self.assertEqual("config-insecure", cm.exception.word)

    def test_root_and_home_must_be_outside_system_trees(self):
        ok = (("root", "/opt/gh-actions"), ("home", "/var/lib/gb-actions/home"), ("root", "/srv/runners"))
        bad = (("root", "/etc/gh"), ("root", "/"), ("home", "/var/lib/gh-runner"), ("home", "/var/lib/gb-actions"),
               ("root", "/opt"), ("home", "relative/home"), ("home", "/root/x"), ("root", "/usr/local/x"),
               ("root", "/opt/x/../etc"), ("home", "/run/x"), ("root", "/boot/x"), ("root", "/lib64/x"))
        for key, val in ok + bad:
            cfg = {"enabled": True, "helper": {"host": "h", "os": "linux", "root": "/opt/gh-actions",
                                               "home": "/var/lib/gb-actions/home", key: val}}
            if (key, val) in ok:
                ar.helper_settings(cfg)
            else:
                with self.assertRaises(ar.Refused, msg=val):
                    ar.helper_settings(cfg)
        cfg = {"enabled": True, "helper": {"host": "h", "os": "linux", "root": "/opt/gh", "home": "/opt/gh/home"}}
        with self.assertRaises(ar.Refused):
            ar.helper_settings(cfg)
        self.assertEqual("/var/lib/gb-actions/home",
                         ar.helper_settings({"helper": {"host": "h", "os": "linux"}})["home"])


class RemoveTest(unittest.TestCase):
    """Condition 5: deregistration, with a removal token on stdin, never gated."""

    def test_the_helper_stops_removes_with_the_token_in_env_and_wipes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            s = ar.helper_settings(cfg)
            sdir = os.path.join(s["root"], "repo-acme--galaxy-brain")
            os.makedirs(sdir)
            open(os.path.join(sdir, ".runner"), "w").close()
            rec = Recorder()
            word = ar.helper_remove(cfg, "acme/galaxy-brain", io.BytesIO(REG_TOKEN.encode()),
                                    executor_factory=lambda secret: ar.Executor(secret=secret, run=rec.run),
                                    is_root=lambda: True)
            self.assertEqual("removed", word)
            argvs = [c["argv"] for c in rec.calls]
            self.assertEqual(["systemctl", "disable", "--now", "gb-actions-runner@repo-acme--galaxy-brain.service"],
                             argvs[0])
            self.assertEqual([sdir + "/config.sh", "remove"], argvs[1])
            self.assertEqual(("gh-runner", REG_TOKEN), (rec.calls[1]["as_user"],
                                                        rec.calls[1]["env"]["ACTIONS_RUNNER_INPUT_TOKEN"]))
            self.assertFalse(os.path.exists(sdir))
            assert_no_sentinel(self, rec.argv_text())

    def test_not_registered_non_root_and_a_bad_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            self.assertEqual("not-registered", ar.helper_remove(cfg, "acme/private-app",
                                                                io.BytesIO(REG_TOKEN.encode()),
                                                                executor_factory=lambda secret: self.fail("ran"),
                                                                is_root=lambda: True))
            with self.assertRaises(ar.Refused):
                ar.helper_remove(cfg, "acme/private-app", io.BytesIO(REG_TOKEN.encode()), is_root=lambda: False)
            with self.assertRaises(ar.Refused):
                ar.helper_remove(cfg, "acme/private-app", io.BytesIO(b""), is_root=lambda: True)

    def test_the_laptop_mints_a_removal_token_and_pipes_it(self):
        gh = FakeGitHub()
        rec = Recorder(rcs={"acme/gone": 3})
        out = io.StringIO()
        rc = ar.laptop_remove(["acme/private-app", "acme/gone", "acme/galaxy-brain"], ar.ssh_prefix_for("admin@h"),
                              ["sudo", "-n", "/usr/local/bin/gb-actions", "helper"],
                              token_source=lambda: ar.Secret(LOGIN),
                              github_factory=lambda tok: ar.GitHub(tok, transport=gh), run=rec.ssh, out=out)
        self.assertEqual(ar.OK, rc)
        self.assertEqual(["acme/private-app removed", "acme/gone not-registered", "acme/galaxy-brain removed"],
                         out.getvalue().splitlines())
        self.assertEqual(3, len([c for c in gh.calls if c[1].endswith("/actions/runners/remove-token")]))
        self.assertEqual(["remove", "--repo", "acme/private-app"], rec.calls[0]["argv"][-3:])
        self.assertTrue(all(c["stdin"] == REMOVE_TOKEN.encode() for c in rec.calls))
        assert_no_sentinel(self, rec.argv_text(), out.getvalue())

    def test_laptop_remove_dry_run_mints_nothing(self):
        gh = FakeGitHub()
        rec = Recorder()
        out = io.StringIO()
        ar.laptop_remove(["acme/private-app"], ["ssh", "h"], ["gb-actions", "helper"],
                         token_source=lambda: ar.Secret(LOGIN), github_factory=lambda tok: ar.GitHub(tok, transport=gh),
                         run=rec.ssh, out=out, dry_run=True)
        self.assertEqual(("acme/private-app would-remove\n", [], []), (out.getvalue(), gh.posts(), rec.calls))


class PrerequisitesTest(unittest.TestCase):

    def test_node_ffmpeg_and_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            cfg["helper"].update(ffmpeg_path="/opt/ffmpeg-lgpl/bin/ffmpeg", ffmpeg_version="7.1.1")
            s = ar.helper_settings(cfg)
            answers = {"node": (0, "v22.11.0\n"), s["ffmpeg_path"]: (0, "ffmpeg version 7.1.1-lgpl Copyright\n")}
            res = ar.prerequisites(s, capture=lambda argv: answers[argv[0]], meminfo=lambda: MEMINFO)
            self.assertEqual((True, True, True, 3417), (res["node_ok"], res["ffmpeg_ok"], res["mem_ok"],
                                                        res["mem_available_mb"]))
            answers = {"node": (0, "v20.1.0\n"), s["ffmpeg_path"]: (0, "ffmpeg version 6.0\n")}
            res = ar.prerequisites(s, capture=lambda argv: answers[argv[0]],
                                   meminfo=lambda: "MemAvailable: 1000000 kB\n")
            self.assertEqual((False, False, False), (res["node_ok"], res["ffmpeg_ok"], res["mem_ok"]))



# ------------------------------------------------------------------- amendment 3a: personal (user-owned) repos

CLEAN_WF = "name: ci\non:\n  push:\n  pull_request:\njobs:\n  t:\n    runs-on: [self-hosted, linux, host-a]\n"


class PersonalRepoGateTest(unittest.TestCase):
    """GitHub will not turn forking off on a personal private repo, so for a USER-owned repo the gate checks the
    owner, the fork-PR setting, the collaborators and the workflows instead; an ORG repo still needs forking off."""

    def setUp(self):
        self.gh = FakeGitHub({
            "%s/app" % ME_LOGIN: {"private": True, "visibility": "private", "fork": False, "allow_forking": True,
                                   "owner": USER, "full_name": "%s/app" % ME_LOGIN},
            "acme/orgapp": {"private": True, "visibility": "private", "fork": False, "allow_forking": True,
                            "owner": ORG},
            "someone/app": {"private": True, "visibility": "private", "fork": False, "allow_forking": True,
                            "owner": {"login": "someone", "type": "User"}},
            "%s/noowner" % ME_LOGIN: {"private": True, "visibility": "private", "fork": False,
                                       "allow_forking": False},
        })
        self.gh.workflows["%s/app" % ME_LOGIN] = {".github/workflows/ci.yml": CLEAN_WF}
        self.client = ar.GitHub(ar.Secret(PAT), transport=self.gh)
        self.repo = "%s/app" % ME_LOGIN

    def refused(self, repo=None, owner=ME_LOGIN):
        with self.assertRaises(ar.Refused) as cm:
            ar.check_repo(self.client, repo or self.repo, owner)
        return cm.exception.word

    def test_a_clean_personal_repo_with_forking_on_passes(self):
        ar.check_repo(self.client, self.repo, ME_LOGIN)
        ar.check_repo(self.client, self.repo, ME_LOGIN.upper())
        self.gh.workflows[self.repo] = {}
        ar.check_repo(self.client, self.repo, ME_LOGIN)
        del self.gh.workflows[self.repo]          # no .github/workflows at all (404)
        ar.check_repo(self.client, self.repo, ME_LOGIN)
        self.assertEqual([], self.gh.posts())

    def test_an_org_repo_with_forking_on_still_refuses(self):
        self.assertEqual("forking-allowed", self.refused("acme/orgapp"))

    def test_owner_must_be_the_personal_owner_and_known(self):
        self.assertEqual("not-personal-owner", self.refused("someone/app"))
        self.assertEqual("personal-owner-unset", self.refused(owner=None))
        self.assertEqual("owner-unknown", self.refused("%s/noowner" % ME_LOGIN))

    def test_an_outside_collaborator_refuses_with_an_alert(self):
        self.gh.collab[self.repo] = [ME_LOGIN, "stranger"]
        with self.assertRaises(ar.Refused) as cm:
            ar.check_repo(self.client, self.repo, ME_LOGIN)
        self.assertEqual("outside-collaborator", cm.exception.word)
        self.assertIn("ALERT", str(cm.exception))
        self.assertNotIn("stranger", str(cm.exception))
        self.gh.collab[self.repo] = [("x%d" % i) for i in range(100)]       # a full page cannot be judged
        self.assertEqual("collaborators-unknown", self.refused())

    def test_the_fork_pr_setting_must_read_off(self):
        self.gh.fork_pr[self.repo] = {"run_workflows_from_fork_pull_requests": True}
        self.assertEqual("fork-pr-workflows-on", self.refused())
        self.gh.fork_pr[self.repo] = {}
        self.assertEqual("fork-pr-workflows-on", self.refused())
        del self.gh.fork_pr[self.repo]
        self.gh.fork_pr_missing.add(self.repo)
        self.assertEqual("fork-pr-setting-unknown", self.refused())

    def test_pull_request_target_refuses(self):
        self.gh.workflows[self.repo][".github/workflows/prt.yml"] = (
            "on:\n  pull_request_target:\njobs:\n  x:\n    runs-on: ubuntu-latest\n")
        self.assertEqual("pull-request-target", self.refused())

    def test_workflow_run_that_checks_out_pr_code_refuses_and_a_plain_one_passes(self):
        wf = self.gh.workflows[self.repo]
        wf[".github/workflows/after.yml"] = "on:\n  workflow_run:\n    workflows: [ci]\njobs:\n  x:\n    steps: []\n"
        ar.check_repo(self.client, self.repo, ME_LOGIN)
        for ref in ("github.event.workflow_run.head_sha", "github.event.workflow_run.head_branch",
                    "github.event.workflow_run.pull_requests[0].number"):
            wf[".github/workflows/after.yml"] = (
                "on:\n  workflow_run:\n    workflows: [ci]\njobs:\n  x:\n    steps:\n"
                "      - uses: actions/checkout@v4\n        with:\n          ref: ${{ %s }}\n" % ref)
            self.assertEqual("workflow-run-pr-checkout", self.refused(), ref)

    def test_the_laptop_path_uses_the_operators_own_login_and_refuses_before_minting(self):
        self.gh.collab[self.repo] = [ME_LOGIN, "stranger"]
        rec = Recorder(rcs={"check": 3})
        out = io.StringIO()
        rc = ar.laptop_register([self.repo], ar.ssh_prefix_for("admin@h"), ["gb-actions", "helper"],
                                token_source=lambda: ar.Secret(LOGIN),
                                github_factory=lambda tok: ar.GitHub(tok, transport=self.gh), run=rec.ssh, out=out)
        self.assertEqual((ar.REFUSED, "ALERT %s outside-collaborator: a collaborator besides the owner\n"
                                      "%s refused-outside-collaborator\n" % (self.repo, self.repo)),
                         (rc, out.getvalue()))
        self.assertEqual(([], []), (self.gh.posts(), rec.calls))
        del self.gh.collab[self.repo]
        out = io.StringIO()
        ar.laptop_register([self.repo], ar.ssh_prefix_for("admin@h"), ["gb-actions", "helper"],
                           token_source=lambda: ar.Secret(LOGIN),
                           github_factory=lambda tok: ar.GitHub(tok, transport=self.gh), run=rec.ssh, out=out)
        self.assertEqual("%s registered\n" % self.repo, out.getvalue())

    def test_workflow_problem_text_rules(self):
        self.assertIsNone(ar.workflow_problem(CLEAN_WF))
        self.assertIsNone(ar.workflow_problem("on: [workflow_run]\n"))
        self.assertEqual("pull-request-target", ar.workflow_problem("# pull_request_target\n"))
# ------------------------------------------------------------------------------- path A: the holder's minter

ME = "S-1-5-21-1111111111-2222222222-3333333333-1001"
OTHER = "S-1-5-21-1111111111-2222222222-3333333333-1002"
#: Get-Acl's SDDL for a PAT file locked to its holder (inheritance off, the holder, SYSTEM, Administrators)
SDDL_OK = "O:%sG:%sD:PAI(A;;FA;;;%s)(A;;FA;;;SY)(A;;FA;;;BA)" % (ME, ME, ME)
SSH = ["C:\\Windows\\System32\\OpenSSH\\ssh.exe", "-T", "-o", "BatchMode=yes", "--"]


def holder_cfg(allow=("acme/private-app",), **poller):
    p = {"enabled": True, "interval": 30, "max_backoff": 600}
    p.update(poller)
    return {"enabled": True, "allow_repos": list(allow),
            "minter": {"pat_file": "C:\\holder\\.config\\fleet\\gh-runner-registration", "holder": "windows-user"},
            "hosts": {"host-a": {"os": "linux", "ssh": SSH + ["gh-admin@host-a"]},
                      "host-b": {"os": "linux", "ssh": SSH + ["gh-admin@host-b"], "extra_labels": ["big"]}},
            "poller": p}


class WindowsAclTest(unittest.TestCase):
    """The holder's PAT file (and its config) may grant nothing to anyone but the holder, SYSTEM, Administrators."""

    def test_the_rule_on_fixture_sddl(self):
        ok = (SDDL_OK, "O:BAG:SYD:PAI(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1200a9;;;%s)" % ME,
              "O:%sG:%sD:P(A;;FA;;;%s)(D;;FA;;;WD)" % (ME, ME, ME),
              "O:%sG:%sD:PAI(A;;FA;;;%s)(A;OICIIO;FA;;;BU)" % (ME, ME, ME))
        bad = {"O:%sG:%sD:AI(A;;FA;;;%s)(A;ID;0x1200a9;;;BU)" % (ME, ME, ME): "readable-by-others",
               "O:%sG:%sD:PAI(A;;FA;;;%s)(A;;FA;;;%s)" % (ME, ME, ME, OTHER): "readable-by-others",
               "O:%sG:%sD:PAI(A;;FA;;;%s)(A;;FR;;;WD)" % (ME, ME, ME): "readable-by-others",
               "O:%sG:%sD:PAI(A;;FA;;;%s)(A;;FR;;;AU)" % (ME, ME, ME): "readable-by-others",
               "O:%sG:%sD:PAI(A;;FA;;;%s)" % (OTHER, OTHER, ME): "wrong-owner",
               "O:%sG:%sD:NO_ACCESS_CONTROL" % (ME, ME): "everyone",
               "O:%sG:%sD:PAI(OA;;FA;;;%s)" % (ME, ME, ME): "unreadable",
               "": "unreadable", "garbage": "unreadable"}
        for sddl in ok:
            self.assertIsNone(ar.windows_acl_problem(ME, sddl), sddl)
        for sddl, word in bad.items():
            self.assertEqual(word, ar.windows_acl_problem(ME, sddl), sddl)
        self.assertEqual("unreadable", ar.windows_acl_problem("", SDDL_OK))

    def test_the_reader_parses_powershell_and_fails_closed(self):
        class R(object):
            def __init__(self, rc, out):
                self.returncode, self.stdout = rc, out
        seen = []

        def run(argv, **kw):
            seen.append(argv)
            return R(0, ("%s\r\n%s\r\n" % (ME, SDDL_OK)).encode())
        self.assertEqual((ME, SDDL_OK), ar.read_windows_acl("C:\\p'x", runner=run))
        self.assertIn("Get-Acl -LiteralPath 'C:\\p''x'", seen[0][-1])
        self.assertEqual(("", ""), ar.read_windows_acl("C:\\p", runner=lambda a, **k: R(1, b"")))
        self.assertEqual(("", ""), ar.read_windows_acl("C:\\p", runner=lambda a, **k: R(0, b"only-one\n")))

    def test_the_pat_file_check_for_a_windows_holder(self):
        st = lambda p: FakeStat(uid=0, mode=0o100666)                       # noqa: E731 - Windows' synthetic mode
        ar.check_pat_file("C:\\p", "windows-user", lstat=st, acl_reader=lambda p: (ME, SDDL_OK))
        for reader in (lambda p: (ME, "O:%sG:%sD:AI(A;;FA;;;%s)(A;ID;FR;;;BU)" % (ME, ME, ME)),
                       lambda p: ("", "")):
            with self.assertRaises(ar.Refused) as cm:
                ar.check_pat_file("C:\\p", "windows-user", lstat=st, acl_reader=reader)
            self.assertEqual("pat-insecure", cm.exception.word)

    def test_a_windows_config_needs_the_same_acl(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "c.json")
            with open(p, "w") as h:
                json.dump({"enabled": True}, h)
            self.assertTrue(ar.load_config(p, windows=True, acl_reader=lambda x: (ME, SDDL_OK))["enabled"])
            with self.assertRaises(ar.Refused) as cm:
                ar.load_config(p, windows=True,
                               acl_reader=lambda x: (ME, "O:%sG:%sD:(A;;FA;;;%s)(A;;FM;;;BU)" % (ME, ME, ME)))
            self.assertEqual("config-insecure", cm.exception.word)


class PosixPatFileTest(unittest.TestCase):

    def test_root_owner_mode_600_and_a_regular_file(self):
        ar.check_pat_file("/p", "posix-root", lstat=lambda p: FakeStat())
        for st in (FakeStat(uid=1000), FakeStat(mode=0o100640), FakeStat(mode=0o100644), FakeStat(mode=0o100400),
                   FakeStat(mode=0o120600)):
            with self.assertRaises(ar.Refused) as cm:
                ar.check_pat_file("/p", "posix-root", lstat=lambda p, st=st: st)
            self.assertEqual("pat-insecure", cm.exception.word)

    def test_missing_unknown_holder_and_bad_content(self):
        with self.assertRaises(ar.Refused) as cm:
            ar.check_pat_file("/nope", "posix-root", lstat=lambda p: (_ for _ in ()).throw(OSError()))
        self.assertEqual("pat-missing", cm.exception.word)
        with self.assertRaises(ar.Refused):
            ar.check_pat_file("/p", "anyone", lstat=lambda p: FakeStat())
        cfg = holder_cfg()
        cfg["minter"]["holder"] = "posix-root"
        for content in ("", "two words"):
            with self.assertRaises(ar.Refused):
                ar.read_pat(cfg, lstat=lambda p: FakeStat(), opener=lambda *a, **k: io.StringIO(content))
        self.assertEqual(PAT, ar.read_pat(cfg, lstat=lambda p: FakeStat(),
                                          opener=lambda *a, **k: io.StringIO(PAT + "\n")).reveal())


class MinterTest(unittest.TestCase):

    def mint(self, repo="acme/private-app", host="host-a", gh=None, rec=None, cfg=None):
        gh = gh or FakeGitHub()
        rec = rec or Recorder(rcs={"--jit-idle": 0})
        reads = []

        def pat_reader(c):
            reads.append(1)
            return ar.Secret(PAT)
        out = ar.mint(cfg or holder_cfg(), repo, host, run=rec.ssh, pat_reader=pat_reader,
                      github_factory=lambda tok: ar.GitHub(tok, transport=gh), clock=lambda: 1700000000)
        return out, gh, rec, reads

    def test_one_jit_minted_and_piped_over_ssh_stdin_with_no_secret_in_argv(self):
        (word, rc), gh, rec, _ = self.mint()
        self.assertEqual(("started", ar.OK), (word, rc))
        self.assertEqual([("jit", "acme/private-app", "host-a-jit-1700000000", ("self-hosted", "linux", "host-a"))],
                         gh.minted)
        reg = rec.calls[-1]
        self.assertEqual(SSH + ["gh-admin@host-a", "sudo", "-n", "/usr/local/bin/gb-actions", "helper", "register",
                                "--repo", "acme/private-app", "--kind", "jit"], reg["argv"])
        self.assertEqual(JIT_CODE.encode(), reg["stdin"])
        assert_no_sentinel(self, rec.argv_text())
        self.assertEqual("Bearer " + PAT, [c for c in gh.calls if c[0] == "POST"][0][2]["Authorization"])

    def test_a_busy_host_gets_no_mint_and_no_pat_read(self):
        (word, rc), gh, rec, reads = self.mint(rec=Recorder(rcs={"--jit-idle": 75}))
        self.assertEqual(("busy", ar.TEMPFAIL, [], []), (word, rc, gh.minted, reads))

    def test_the_gates_run_before_any_mint(self):
        gh = FakeGitHub({"acme/pub": {"private": False, "visibility": "public", "fork": False, "allow_forking": False, "owner": ORG},
                         "acme/fork": {"private": True, "visibility": "private", "fork": True, "allow_forking": False, "owner": ORG},
                         "acme/forkable": {"private": True, "visibility": "private", "fork": False,
                                           "allow_forking": True, "owner": ORG}})
        cfg = holder_cfg(allow=("acme/pub", "acme/fork", "acme/forkable", "acme/galaxy-brain", "acme/katra"))
        for repo, word, pat_read in (("acme/pub", "public", True), ("acme/fork", "fork", True),
                                     ("acme/forkable", "forking-allowed", True),
                                     ("acme/galaxy-brain", "excluded", False), ("acme/katra", "excluded", False),
                                     ("acme/unlisted", "not-allowlisted", False)):
            with self.assertRaises(ar.Refused) as cm:
                _, _, rec, reads = self.mint(repo=repo, gh=gh, cfg=cfg)
            self.assertEqual(word, cm.exception.word, repo)
        self.assertEqual([], gh.posts())

    def test_a_personal_repo_goes_through_the_personal_gate(self):
        repo = "%s/app" % ME_LOGIN
        gh = FakeGitHub({repo: {"private": True, "visibility": "private", "fork": False, "allow_forking": True,
                                "owner": USER}})
        cfg = holder_cfg(allow=(repo,))
        cfg["personal_owner"] = ME_LOGIN
        (word, rc), _, _, _ = self.mint(repo=repo, gh=gh, cfg=cfg)
        self.assertEqual("started", word)
        gh.collab[repo] = [ME_LOGIN, "stranger"]
        with self.assertRaises(ar.Refused) as cm:
            self.mint(repo=repo, gh=gh, cfg=cfg)
        self.assertEqual("outside-collaborator", cm.exception.word)
        self.assertEqual(1, len(gh.minted))

    def test_a_host_must_be_linux_and_its_ssh_non_interactive(self):
        for host in ({"os": "windows", "ssh": SSH + ["a@b"]}, {"os": "linux", "ssh": ["ssh", "a@b"]},
                     {"os": "linux", "ssh": ["ssh", "-o", "BatchMode=yes", "a@b"]},
                     {"os": "linux", "ssh": ["ssh", "-o", "BatchMode=yes", "--", "-oProxyCommand=x"]},
                     {"os": "linux", "ssh": SSH + ["a@b"], "helper": ["sudo", "$(id)"]}):
            cfg = holder_cfg()
            cfg["hosts"]["host-a"] = host
            with self.assertRaises(ar.Refused):
                self.mint(cfg=cfg)
        with self.assertRaises(ar.Refused) as cm:
            self.mint(host="nope")
        self.assertEqual("unknown-host", cm.exception.word)

    def test_the_cli_prints_only_repo_host_and_outcome(self):
        mod = _load_bin()
        saved = ar.mint
        ar.mint = lambda cfg, repo, host: ("started", ar.OK)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                p = os.path.join(tmp, "c.json")
                with open(p, "w") as h:
                    json.dump(holder_cfg(), h)
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = mod.main(["--config", p, "mint", "--repo", "acme/private-app", "--host", "host-a"])
        finally:
            ar.mint = saved
        self.assertEqual((ar.OK, "acme/private-app host-a started\n"), (rc, out.getvalue()))

    def test_queue_asks_only_about_repos_that_pass_the_gate(self):
        gh = FakeGitHub({"acme/private-app": {"private": True, "visibility": "private", "fork": False,
                                              "allow_forking": False, "owner": ORG},
                         "acme/pub": {"private": False, "visibility": "public", "fork": False, "allow_forking": False, "owner": ORG}},
                        jobs={"acme/private-app": [{"id": 11, "run_id": 1, "status": "queued",
                                                    "labels": ["self-hosted", "linux"]},
                                                   {"id": 12, "run_id": 1, "status": "in_progress", "labels": []}],
                              "acme/pub": [{"id": 13, "run_id": 2, "status": "queued", "labels": ["self-hosted"]}]})
        out = ar.queue(holder_cfg(allow=("acme/private-app", "acme/pub", "acme/katra")),
                       github_factory=lambda tok: ar.GitHub(tok, transport=gh), pat_reader=lambda c: ar.Secret(PAT))
        self.assertEqual({"jobs": [{"id": 11, "run_id": 1, "labels": ["self-hosted", "linux"]}]},
                         out["acme/private-app"])
        self.assertEqual(({"refused": "public"}, {"refused": "excluded"}), (out["acme/pub"], out["acme/katra"]))
        self.assertFalse([c for c in gh.calls if "/repos/acme/pub/actions" in c[1]])
        assert_no_sentinel(self, json.dumps(out))


# ----------------------------------------------------------------------------------------- path A: the poller

class BusyAfterRegister(Recorder):
    """A runner host: idle until a one-job runner is registered on it, busy after (until `free()`)."""

    def __init__(self):
        Recorder.__init__(self)
        self.busy = False

    def ssh(self, argv, data):
        self.calls.append({"argv": list(argv), "stdin": data, "env": {}})
        if "--jit-idle" in argv:
            return 75 if self.busy else 0
        if "register" in argv:
            self.busy = True
        return 0

    def free(self):
        self.busy = False


def queued(*ids, labels=("self-hosted", "linux")):
    return [{"id": i, "run_id": 100 + i, "status": "queued", "labels": list(labels)} for i in ids]


class PollerTest(unittest.TestCase):

    def setUp(self):
        self.log = []
        self.cfg = holder_cfg()

    def minter(self, gh, rec):
        return ar.LocalMinter(self.cfg, github_factory=lambda tok: ar.GitHub(tok, transport=gh), run=rec.ssh,
                              pat_reader=lambda c: ar.Secret(PAT))

    def test_off_unless_poller_enabled_is_true(self):
        for p in (None, {}, {"enabled": False}, {"enabled": "yes"}):
            cfg = holder_cfg()
            if p is None:
                del cfg["poller"]
            else:
                cfg["poller"] = p
            gh = FakeGitHub(jobs={"acme/private-app": queued(1)})
            with self.assertRaises(ar.Refused) as cm:
                ar.poll_once(cfg, self.minter(gh, Recorder()), ar.PollState(), self.log.append, 0)
            self.assertEqual(("disabled", []), (cm.exception.word, gh.calls))

    def test_exactly_one_jit_per_queued_job_across_cycles(self):
        # the job stays queued past the in-flight TTL (a slow runner start): the host, busy with its runner, is
        # what stops a second one once the in-flight entry has lapsed
        self.cfg["poller"]["inflight_ttl"] = 60
        gh = FakeGitHub(jobs={"acme/private-app": queued(1)})
        rec = BusyAfterRegister()
        st = ar.PollState()
        for i in range(5):
            ar.poll_once(self.cfg, self.minter(gh, rec), st, self.log.append, 1000 + i * 31)
        self.assertEqual(1, len(gh.minted))
        self.assertEqual(1, len([c for c in rec.calls if "register" in c["argv"]]))
        assert_no_sentinel(self, "\n".join(self.log), rec.argv_text())

    def test_once_runs_keep_their_memory_in_the_state_file(self):
        # within the in-flight TTL, only the persisted per-job record (with an idle host) stops a second mint
        self.cfg["poller"]["inflight_ttl"] = 600
        gh = FakeGitHub(jobs={"acme/private-app": queued(1)})
        rec = Recorder(rcs={"--jit-idle": 0})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "poll-state.json")
            for i in range(4):
                st = ar.load_state(path)
                ar.run_poller(self.cfg, self.minter(gh, rec), self.log.append, cycles=1, state=st,
                              clock=lambda i=i: 1000 + i * 31)
                ar.save_state(path, st)
            with open(path) as h:
                text = h.read()
        self.assertEqual(1, len(gh.minted))
        assert_no_sentinel(self, text)
        with self.assertRaises(ValueError):                         # strict: never a quietly empty state
            ar.PollState.from_json({"minted": "junk"})

    def test_at_most_one_in_flight_per_host_and_labels_pick_the_host(self):
        gh = FakeGitHub(jobs={"acme/private-app": queued(1, 2) + queued(3, labels=("self-hosted", "linux", "big"))})
        m = self.minter(gh, Recorder(rcs={"--jit-idle": 0}))
        st = ar.PollState()
        self.assertEqual(2, ar.poll_once(self.cfg, m, st, self.log.append, 1000))
        self.assertEqual({"host-a": 1, "host-b": 3}, dict((h, v[0]) for h, v in st.inflight.items()))
        self.assertEqual(0, ar.poll_once(self.cfg, m, st, self.log.append, 1031))
        gh.jobs["acme/private-app"] = queued(2)
        self.assertEqual(1, ar.poll_once(self.cfg, m, st, self.log.append, 1062))
        self.assertEqual([1, 2, 3], sorted(st.minted))

    def test_a_job_no_host_matches_is_logged_once_and_not_minted(self):
        gh = FakeGitHub(jobs={"acme/private-app": queued(1, labels=("self-hosted", "linux", "gpu")) +
                              queued(2, labels=("ubuntu-latest",))})
        st = ar.PollState()
        for i in range(3):
            ar.poll_once(self.cfg, self.minter(gh, Recorder()), st, self.log.append, 1000 + i * 31)
        self.assertEqual([], gh.minted)
        self.assertEqual(2, len([l for l in self.log if "no host" in l]))

    def test_a_5xx_on_one_repo_skips_that_repo_only(self):
        """One repo's server error does not stop the re-check of the others (only a rate limit backs off)."""
        cfg = holder_cfg(allow=("acme/private-app", "acme/second"))
        gh = FakeGitHub({"acme/private-app": {"private": True, "visibility": "private", "fork": False,
                                              "allow_forking": False, "owner": ORG},
                         "acme/second": {"private": True, "visibility": "private", "fork": False,
                                         "allow_forking": False, "owner": ORG}},
                        jobs={"acme/second": queued(4)})
        gh.fail["/repos/acme/private-app"] = 502
        m = ar.LocalMinter(cfg, github_factory=lambda tok: ar.GitHub(tok, transport=gh),
                           run=Recorder(rcs={"--jit-idle": 0}).ssh, pat_reader=lambda c: ar.Secret(PAT))
        st = ar.PollState()
        ar.poll_once(cfg, m, st, self.log.append, 1000)
        self.assertEqual((0, 1, {"acme/private-app": 1}), (st.backoff, len(gh.minted), st.unreadable))

    def test_backoff_on_rate_limits_then_recovery(self):
        for status in (403, 429):
            gh = FakeGitHub(jobs={"acme/private-app": queued(1)})
            gh.fail["/actions/runs"] = status
            m = self.minter(gh, Recorder(rcs={"--jit-idle": 0}))
            st = ar.PollState()
            ar.poll_once(self.cfg, m, st, self.log.append, 1000)
            first = st.backoff
            self.assertGreaterEqual(first, 30)
            n = len(gh.calls)
            ar.poll_once(self.cfg, m, st, self.log.append, 1001)
            self.assertEqual(n, len(gh.calls), "a call inside the backoff")
            ar.poll_once(self.cfg, m, st, self.log.append, st.next_at)
            self.assertEqual(min(600, first * 2), st.backoff, status)
            del gh.fail["/actions/runs"]
            ar.poll_once(self.cfg, m, st, self.log.append, st.next_at)
            self.assertEqual((0, 1), (st.backoff, len(gh.minted)), status)

    def test_backoff_is_capped_and_honours_retry_after(self):
        gh = FakeGitHub()
        gh.fail["/repos/"] = 429
        m = self.minter(gh, Recorder())
        st = ar.PollState()
        now = 0
        for _ in range(10):
            ar.poll_once(self.cfg, m, st, self.log.append, now)
            now = st.next_at
        self.assertEqual(600, st.backoff)

        class Slow(object):
            def queue(self):
                raise ar.ApiError(429, 500)
        st = ar.PollState()
        ar.poll_once(self.cfg, Slow(), st, self.log.append, 0)
        self.assertEqual(500, st.backoff)

    def test_a_busy_host_is_retried_without_double_minting(self):
        gh = FakeGitHub(jobs={"acme/private-app": queued(1)})
        rec = Recorder(rcs={"--jit-idle": 75})
        st = ar.PollState()
        ar.poll_once(self.cfg, self.minter(gh, rec), st, self.log.append, 1000)
        ar.poll_once(self.cfg, self.minter(gh, rec), st, self.log.append, 1031)
        self.assertEqual([], gh.minted)
        rec.rcs["--jit-idle"] = 0
        ar.poll_once(self.cfg, self.minter(gh, rec), st, self.log.append, 1062)
        self.assertEqual(1, len(gh.minted))
        self.assertEqual(1, len([l for l in self.log if "busy" in l]))

    def test_the_sudo_minter_argv_and_its_error_mapping(self):
        calls = []

        class R(object):
            def __init__(self, rc, out):
                self.returncode, self.stdout = rc, out
        answers = [R(0, b'{"acme/private-app": {"jobs": []}}'), R(0, b""),
                   R(75, b'{"error": "api", "status": 429, "retry_after": 9}')]

        def run(argv):
            calls.append(argv)
            return answers.pop(0)
        m = ar.SudoMinter(["sudo", "-n", "/usr/local/bin/gb-actions"], runner=run)
        self.assertEqual({"acme/private-app": {"jobs": []}}, m.queue())
        self.assertEqual(0, m.mint("acme/private-app", "host-a"))
        with self.assertRaises(ar.ApiError) as cm:
            m.queue()
        self.assertEqual((429, 9), (cm.exception.status, cm.exception.retry_after))
        self.assertEqual(["sudo", "-n", "/usr/local/bin/gb-actions", "mint", "--repo", "acme/private-app",
                          "--host", "host-a"], calls[1])

    def test_the_poll_cli_picks_the_local_minter_for_a_windows_holder(self):
        mod = _load_bin()
        self.assertIsInstance(mod.poll_minter(holder_cfg()), ar.LocalMinter)
        cfg = holder_cfg()
        cfg["minter"]["holder"] = "posix-root"
        self.assertIsInstance(mod.poll_minter(cfg), ar.SudoMinter)



# --------------------------------------------------------- F1/F2: the continuous re-check and the ALERT line

class RecheckTest(unittest.TestCase):
    """Every poll cycle re-runs the gate for every allowlisted (and watched) repo, jobs or not. A condition that
    stops holding deregisters every runner of the repo through the API (one-job or registered by path B), prints
    one ALERT line naming the repo and the condition, and stops minting until the operator unblocks it."""

    def setUp(self):
        self.repo = "%s/toolkit" % ME_LOGIN
        self.gh = FakeGitHub({self.repo: {"private": True, "visibility": "private", "fork": False,
                                          "allow_forking": True, "owner": USER},
                              "acme/private-app": {"private": True, "visibility": "private", "fork": False,
                                                   "allow_forking": False, "owner": ORG}})
        self.cfg = holder_cfg(allow=(self.repo, "acme/private-app"))
        self.cfg["personal_owner"] = ME_LOGIN
        self.log = []
        self.rec = Recorder(rcs={"--jit-idle": 0})
        self.m = ar.LocalMinter(self.cfg, github_factory=lambda tok: ar.GitHub(tok, transport=self.gh),
                                run=self.rec.ssh, pat_reader=lambda c: ar.Secret(PAT))

    def cycle(self, st, now):
        return ar.poll_once(self.cfg, self.m, st, self.log.append, now)

    def test_a_path_b_runner_is_deleted_and_alerted_when_an_outsider_is_added(self):
        # registered by the laptop path on a runner host: in GitHub's list, never minted by this poller
        self.gh.runners[self.repo] = [{"id": 501, "name": "host-b-operator-login--toolkit"}]
        self.gh.runners["acme/private-app"] = [{"id": 777, "name": "host-a-acme--private-app"}]
        st = ar.PollState()
        self.cycle(st, 1000)
        self.assertEqual(([], {}), (self.gh.deleted, st.blocked))
        self.gh.collab[self.repo] = [ME_LOGIN, "stranger"]
        self.cycle(st, 1061)
        self.assertEqual([(self.repo, 501)], self.gh.deleted)
        alerts = [l for l in self.log if l.startswith("ALERT ")]
        self.assertEqual(1, len(alerts))
        self.assertTrue(alerts[0].startswith("ALERT %s outside-collaborator:" % self.repo), alerts[0])
        self.assertIn("runners deregistered: 1", alerts[0])
        self.assertNotIn("stranger", "\n".join(self.log))
        self.assertEqual("outside-collaborator", st.blocked[self.repo][0])
        self.cycle(st, 1122)                     # still failing: no second alert, no second delete
        self.assertEqual((1, 1), (len([l for l in self.log if l.startswith("ALERT ")]), len(self.gh.deleted)))
        assert_no_sentinel(self, "\n".join(self.log))

    def test_each_condition_that_stops_holding_deregisters(self):
        changes = {
            "public": lambda: self.gh.repos[self.repo].update(private=False, visibility="public"),
            "internal": lambda: self.gh.repos[self.repo].update(visibility="internal"),
            "fork": lambda: self.gh.repos[self.repo].update(fork=True),
            "fork-pr-workflows-on": lambda: self.gh.fork_pr.update(
                {self.repo: {"run_workflows_from_fork_pull_requests": True}}),
            "pull-request-target": lambda: self.gh.workflows.update(
                {self.repo: {".github/workflows/x.yml": "on: pull_request_target\n"}}),
            "workflow-run-pr-checkout": lambda: self.gh.workflows.update(
                {self.repo: {".github/workflows/x.yml": "on: workflow_run\nref: ${{ github.event.workflow_run.head_sha }}\n"}}),
        }
        for word, change in changes.items():
            self.setUp()
            self.gh.runners[self.repo] = [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
            change()
            st = ar.PollState()
            self.cycle(st, 1000)
            self.assertEqual([(self.repo, 1), (self.repo, 2)], self.gh.deleted, word)
            self.assertEqual(word, st.blocked[self.repo][0])
            self.assertIn(ar.alert_line(self.repo, word), "\n".join(self.log))

    def test_a_blocked_repo_is_not_minted_for_until_unblocked(self):
        self.gh.jobs[self.repo] = queued(9)
        self.gh.collab[self.repo] = [ME_LOGIN, "stranger"]
        st = ar.PollState()
        self.cycle(st, 1000)
        del self.gh.collab[self.repo]           # the condition holds again: still blocked, by design
        self.cycle(st, 1061)
        self.assertEqual([], self.gh.minted)
        self.assertTrue(ar.unblock(st, self.repo))
        self.cycle(st, 1122)
        self.assertEqual(1, len(self.gh.minted))
        self.assertFalse(ar.unblock(st, self.repo))

    def test_a_block_survives_once_runs(self):
        self.gh.collab[self.repo] = [ME_LOGIN, "stranger"]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "s.json")
            st = ar.load_state(path)
            self.cycle(st, 1000)
            ar.save_state(path, st)
            del self.gh.collab[self.repo]
            self.gh.jobs[self.repo] = queued(9)
            st = ar.load_state(path)
            self.cycle(st, 1061)
        self.assertEqual(([], self.repo), (self.gh.minted, list(st.blocked)[0]))

    def test_an_unreadable_condition_skips_the_cycle_without_deregistering(self):
        self.gh.runners[self.repo] = [{"id": 1, "name": "a"}]
        self.gh.fork_pr_missing.add(self.repo)
        self.gh.jobs[self.repo] = queued(9)
        st = ar.PollState()
        self.cycle(st, 1000)
        self.assertEqual(([], {}, []), (self.gh.deleted, st.blocked, self.gh.minted))
        self.assertFalse([l for l in self.log if l.startswith("ALERT ")])

    def test_the_recheck_runs_every_cycle_with_no_jobs_and_at_least_every_15_minutes(self):
        st = ar.PollState()
        for i in range(3):
            self.cycle(st, 1000 + i * 61)
        self.assertEqual(3, len([c for c in self.gh.calls if c[1] == "/repos/%s" % self.repo]))
        cfg = holder_cfg(interval=3600, max_backoff=7200)
        ps = ar.poller_settings(cfg)
        self.assertEqual((900, 900), (ps["interval"], ps["max_backoff"]))

    def test_a_watched_repo_outside_the_allowlist_is_rechecked_never_minted(self):
        other = "acme/legacy"
        self.gh.repos[other] = {"private": True, "visibility": "private", "fork": False, "allow_forking": False,
                                "owner": ORG}
        self.gh.jobs[other] = queued(5)
        self.gh.runners[other] = [{"id": 3, "name": "old"}]
        self.cfg["watch_repos"] = [other]
        st = ar.PollState()
        self.cycle(st, 1000)
        self.assertEqual(([], []), (self.gh.minted, self.gh.deleted))
        self.gh.repos[other]["allow_forking"] = True
        self.cycle(st, 1061)
        self.assertEqual([(other, 3)], self.gh.deleted)
        self.assertIn(ar.alert_line(other, "forking-allowed"), "\n".join(self.log))

    def test_the_mint_re_runs_the_gate_right_before_minting(self):
        self.gh.collab[self.repo] = [ME_LOGIN, "stranger"]
        with self.assertRaises(ar.Refused) as cm:
            ar.mint(self.cfg, self.repo, "host-a", run=self.rec.ssh, pat_reader=lambda c: ar.Secret(PAT),
                    github_factory=lambda tok: ar.GitHub(tok, transport=self.gh))
        self.assertEqual(("outside-collaborator", [], True),
                         (cm.exception.word, self.gh.minted, cm.exception.alert))

    def test_the_cli_prints_the_alert_line_on_a_refused_mint(self):
        mod = _load_bin()
        saved = ar.mint

        def refuse(cfg, repo, host):
            exc = ar.Refused("outside-collaborator", "x")
            exc.alert = True
            raise exc
        ar.mint = refuse
        try:
            with tempfile.TemporaryDirectory() as tmp:
                p = os.path.join(tmp, "c.json")
                with open(p, "w") as h:
                    json.dump(holder_cfg(), h)
                out = io.StringIO()
                with redirect_stdout(out), redirect_stderr(io.StringIO()):
                    rc = mod.main(["--config", p, "mint", "--repo", "acme/private-app", "--host", "host-a"])
        finally:
            ar.mint = saved
        self.assertEqual(ar.REFUSED, rc)
        self.assertEqual("ALERT acme/private-app outside-collaborator: a collaborator besides the owner\n"
                         "refused-outside-collaborator\n", out.getvalue())

    def test_deregister_lists_and_deletes_and_the_sudo_form(self):
        self.gh.runners["acme/galaxy-brain"] = [{"id": 8, "name": "falcon"}]
        with self.assertRaises(ar.Refused) as cm:                       # L6: only a repo the holder lists
            ar.deregister(self.cfg, "acme/galaxy-brain", github_factory=lambda tok: ar.GitHub(tok, transport=self.gh),
                          pat_reader=lambda c: ar.Secret(PAT))
        self.assertEqual(("not-listed", []), (cm.exception.word, self.gh.deleted))
        self.cfg["watch_repos"] = ["acme/galaxy-brain"]
        n = ar.deregister(self.cfg, "acme/galaxy-brain", github_factory=lambda tok: ar.GitHub(tok, transport=self.gh),
                          pat_reader=lambda c: ar.Secret(PAT))
        self.assertEqual((1, [("acme/galaxy-brain", 8)]), (n, self.gh.deleted))

        class R(object):
            returncode, stdout = 0, b"acme/x deregistered 2\n"
        calls = []
        m = ar.SudoMinter(["sudo", "-n", "/usr/local/bin/gb-actions"], runner=lambda a: calls.append(a) or R())
        self.assertEqual(2, m.deregister("acme/x"))
        self.assertEqual(["sudo", "-n", "/usr/local/bin/gb-actions", "deregister", "--repo", "acme/x"], calls[0])



# ----------------------------------------------------- the option-A review: C1 (fabric pipeline), C3, C4, C6, T1

class FakePipe(object):
    """The minter's stdout as the relay sees it: handing it on is allowed, reading it is the failure."""

    def __init__(self):
        self.closed = False

    def read(self, *a):
        raise AssertionError("the fabric side read the one-job code")

    readline = readlines = read

    def close(self):
        self.closed = True


class FakeProc(object):
    def __init__(self, argv, rc, **kw):
        self.argv, self.rc, self.kw = argv, rc, kw
        self.stdout = FakePipe() if kw.get("stdout") == subprocess.PIPE else None

    def wait(self, timeout=None):
        return self.rc

    def kill(self):
        pass


def fabric_cfg():
    cfg = holder_cfg()
    del cfg["minter"]
    del cfg["allow_repos"]                 # U4: the lists live in the holder's config
    cfg["holder"] = {"ssh": ["ssh", "-T", "-o", "BatchMode=yes", "--", "holder@win-box"],
                     "command": ["gb-actions.cmd"]}
    cfg["hosts"]["host-a"]["ssh"] = ["ssh", "-T", "-o", "BatchMode=yes", "--", "gh-admin@host-a"]
    return cfg


class RelayMinterTest(unittest.TestCase):

    def relay(self, rcs=(0, 0), idle=0):
        procs = []

        def popen(argv, **kw):
            p = FakeProc(argv, rcs[len(procs)], **kw)
            procs.append(p)
            return p
        rec = Recorder(rcs={"--jit-idle": idle})
        return ar.RelayMinter(fabric_cfg(), popen=popen, run=rec.ssh), procs, rec

    def test_the_code_crosses_only_a_pipe_between_two_ssh_processes(self):
        m, procs, rec = self.relay()
        self.assertEqual(ar.OK, m.mint("acme/private-app", "host-a"))
        minter, helper = procs
        self.assertEqual(["ssh", "-T", "-o", "BatchMode=yes", "--", "holder@win-box", "gb-actions.cmd", "mint",
                          "--stdout", "--repo", "acme/private-app", "--host", "host-a"], minter.argv)
        self.assertEqual(["ssh", "-T", "-o", "BatchMode=yes", "--", "gh-admin@host-a", "sudo", "-n",
                          "/usr/local/bin/gb-actions", "helper", "register", "--repo", "acme/private-app", "--kind",
                          "jit"], helper.argv)
        self.assertIs(minter.stdout, helper.kw["stdin"])           # handed over, never read (FakePipe.read raises)
        self.assertTrue(minter.stdout.closed)
        self.assertEqual((subprocess.DEVNULL, subprocess.DEVNULL), (minter.kw["stderr"], helper.kw["stderr"]))
        self.assertEqual(["check", "--jit-idle"], rec.calls[0]["argv"][-2:])
        assert_no_sentinel(self, minter.argv, helper.argv)

    def test_a_busy_host_starts_no_minter(self):
        m, procs, rec = self.relay(idle=75)
        self.assertEqual((ar.TEMPFAIL, []), (m.mint("acme/private-app", "host-a"), procs))

    def test_outcomes_map_from_both_ends(self):
        # (the minter's exit, the helper's exit) -> what the poller sees
        for rcs, want in (((0, 2), ar.REFUSED), ((0, 75), ar.TEMPFAIL), ((0, 255), ar.FAILED),
                          ((2, 0), ar.REFUSED), ((75, 0), ar.TEMPFAIL), ((255, 0), ar.FAILED), ((1, 2), ar.FAILED)):
            m, procs, rec = self.relay(rcs=(rcs[0], rcs[1]))
            # procs[0] is the minter (started first), procs[1] the helper
            self.assertEqual(want, m.mint("acme/private-app", "host-a"), rcs)

    def test_queue_and_deregister_go_to_the_holder_and_the_fabric_poller_picks_the_relay(self):
        calls = []

        class R(object):
            def __init__(self, out):
                self.returncode, self.stdout = 0, out
        outs = [b'{"acme/private-app": {"jobs": []}}', b"acme/private-app deregistered 1\n"]
        m = ar.RelayMinter(fabric_cfg(), runner=lambda a: calls.append(a) or R(outs.pop(0)))
        self.assertEqual({"acme/private-app": {"jobs": []}}, m.queue())
        self.assertEqual(1, m.deregister("acme/private-app"))
        self.assertEqual(["queue"], calls[0][-1:])
        self.assertEqual(["deregister", "--repo", "acme/private-app"], calls[1][-3:])
        self.assertEqual("holder@win-box", calls[0][5])
        self.assertIsInstance(_load_bin().poll_minter(fabric_cfg()), ar.RelayMinter)

    def test_a_holder_ssh_that_could_prompt_refuses(self):
        cfg = fabric_cfg()
        cfg["holder"]["ssh"] = ["ssh", "holder@win-box"]
        with self.assertRaises(ar.Refused):
            ar.RelayMinter(cfg)


class MintStdoutTest(unittest.TestCase):
    """C1, the holder's half: the code to stdout and nothing else; no ssh at all."""

    def cfg(self):
        cfg = holder_cfg()
        cfg["hosts"] = {"host-a": {"os": "linux"}}            # the holder knows labels, not how to reach hosts
        return cfg

    def test_only_the_code_on_stdout(self):
        gh = FakeGitHub()
        out = io.BytesIO()
        word = ar.mint_stdout(self.cfg(), "acme/private-app", "host-a", out, isatty=lambda: False,
                              github_factory=lambda tok: ar.GitHub(tok, transport=gh),
                              pat_reader=lambda c: ar.Secret(PAT), clock=lambda: 1700000000)
        self.assertEqual(("minted", JIT_CODE.encode()), (word, out.getvalue()))
        self.assertEqual([("jit", "acme/private-app", "host-a-jit-1700000000", ("self-hosted", "linux", "host-a"))],
                         gh.minted)

    def test_a_terminal_and_every_refusal_write_nothing(self):
        gh = FakeGitHub({"acme/pub": {"private": False, "visibility": "public", "fork": False,
                                      "allow_forking": False, "owner": ORG}})
        cfg = self.cfg()
        cfg["allow_repos"] = ["acme/private-app", "acme/pub", "acme/katra"]
        cases = (("acme/private-app", "host-a", True, "stdout-is-a-tty"), ("acme/pub", "host-a", False, "public"),
                 ("acme/katra", "host-a", False, "excluded"), ("acme/other", "host-a", False, "not-allowlisted"),
                 ("acme/private-app", "nope", False, "unknown-host"))
        for repo, host, tty, word in cases:
            out = io.BytesIO()
            with self.assertRaises(ar.Refused) as cm:
                ar.mint_stdout(cfg, repo, host, out, isatty=lambda tty=tty: tty,
                               github_factory=lambda tok: ar.GitHub(tok, transport=gh),
                               pat_reader=lambda c: ar.Secret(PAT))
            self.assertEqual((word, b""), (cm.exception.word, out.getvalue()), repo)
        self.assertEqual([], gh.posts())

    def test_the_cli_writes_the_code_and_nothing_else(self):
        mod = _load_bin()
        saved = ar.mint_stdout
        ar.mint_stdout = lambda cfg, repo, host, out: out.write(JIT_CODE.encode()) and "minted"

        class Out(object):
            def __init__(self):
                self.buffer = io.BytesIO()

            def write(self, s):
                self.buffer.write(s.encode())

            def flush(self):
                pass
        out = Out()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                p = os.path.join(tmp, "c.json")
                with open(p, "w") as h:
                    json.dump(self.cfg(), h)
                real = sys.stdout
                sys.stdout = out
                try:
                    rc = mod.main(["--config", p, "mint", "--stdout", "--repo", "acme/private-app", "--host",
                                   "host-a"])
                finally:
                    sys.stdout = real
        finally:
            ar.mint_stdout = saved
        self.assertEqual((ar.OK, JIT_CODE.encode()), (rc, out.buffer.getvalue()))


class HolderTest(unittest.TestCase):

    def test_holder_check_records_the_account_and_never_the_content(self):
        cfg = holder_cfg()
        cfg["minter"]["holder_account"] = "win-box\\pat-holder"
        out = ar.holder_check(cfg, lstat=lambda p: FakeStat(mode=0o100666), acl_reader=lambda p: (ME, SDDL_OK))
        self.assertEqual({"holder": "windows-user", "holder_account": "win-box\\pat-holder",
                          "pat_file": cfg["minter"]["pat_file"], "api": ar.DEFAULT_API, "pat_file_check": "ok"}, out)
        out = ar.holder_check(cfg, lstat=lambda p: FakeStat(mode=0o100666), acl_reader=lambda p: ("", ""))
        self.assertEqual("pat-insecure", out["pat_file_check"])
        assert_no_sentinel(self, json.dumps(out))

    def test_powershell_is_called_by_absolute_path(self):
        self.assertEqual("C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
                         ar.powershell_path({"SystemRoot": "C:\\Windows"}))
        self.assertEqual("D:\\WinNT\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
                         ar.powershell_path({"SystemRoot": "D:\\WinNT"}))
        for bad in ({}, {"SystemRoot": ".\\x"}, {"SystemRoot": "C:\\a;b"}):
            self.assertEqual("C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe", ar.powershell_path(bad))
        seen = []
        ar.read_windows_acl("C:\\p", runner=lambda argv, **k: seen.append(argv) or type("R", (), {
            "returncode": 1, "stdout": b""})())
        self.assertEqual(ar.powershell_path(), seen[0][0])
        self.assertTrue(seen[0][0].endswith("\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"))

    def test_recheck_prints_one_verdict_per_repo_and_deregisters_on_an_alert(self):
        gh = FakeGitHub({"acme/private-app": {"private": True, "visibility": "private", "fork": False,
                                              "allow_forking": False, "owner": ORG},
                         "acme/gone-public": {"private": False, "visibility": "public", "fork": False,
                                              "allow_forking": False, "owner": ORG}})
        gh.runners["acme/gone-public"] = [{"id": 4, "name": "x"}]
        out = io.StringIO()
        rc = ar.recheck(holder_cfg(allow=("acme/private-app", "acme/gone-public")), out,
                        github_factory=lambda tok: ar.GitHub(tok, transport=gh), pat_reader=lambda c: ar.Secret(PAT))
        self.assertEqual(ar.REFUSED, rc)
        self.assertEqual(["ALERT acme/gone-public public: the repo is public; runners deregistered: 1",
                          "acme/private-app ok"], out.getvalue().splitlines())
        self.assertEqual([("acme/gone-public", 4)], gh.deleted)

    def test_poll_once_needs_a_state_file(self):
        mod = _load_bin()
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "c.json")
            with open(p, "w") as h:
                json.dump(holder_cfg(), h)
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                rc = mod.main(["--config", p, "poll", "--once"])
        self.assertEqual((ar.REFUSED, "refused-bad-config\n"), (rc, out.getvalue()))


class PatNeverEscapesTest(unittest.TestCase):
    """T1, the review's two surviving faults: the PAT never reaches a child's environment, and never a message."""

    def test_no_child_environment_holds_the_pat(self):
        envs = []

        def run(argv, data):
            envs.append(dict(os.environ))
            return 0
        gh = FakeGitHub()
        ar.mint(holder_cfg(), "acme/private-app", "host-a", run=run, pat_reader=lambda c: ar.Secret(PAT),
                github_factory=lambda tok: ar.GitHub(tok, transport=gh))
        self.assertEqual(2, len(envs))
        for env in envs + [dict(os.environ)]:
            assert_no_sentinel(self, json.dumps(env))

    def test_no_refusal_or_error_carries_the_pat(self):
        cfg = holder_cfg()
        cfg["minter"]["holder"] = "posix-root"
        for content in (PAT + " " + PAT, PAT + "\n" + PAT, ""):
            with self.assertRaises(ar.Refused) as cm:
                ar.read_pat(cfg, lstat=lambda p: FakeStat(), opener=lambda *a, **k: io.StringIO(content))
            assert_no_sentinel(self, str(cm.exception), repr(cm.exception), cm.exception.detail)

        def bad_open(*a, **k):
            raise UnicodeDecodeError("ascii", PAT.encode(), 0, 1, "planted")
        with self.assertRaises(ar.Refused) as cm:
            ar.read_pat(cfg, lstat=lambda p: FakeStat(), opener=bad_open)
        assert_no_sentinel(self, str(cm.exception), cm.exception.detail)
        gh = FakeGitHub()
        gh.fail["/repos/"] = 500
        with self.assertRaises(ar.ApiError) as cm:
            ar.GitHub(ar.Secret(PAT), transport=gh).repo("acme/private-app")
        assert_no_sentinel(self, str(cm.exception), repr(cm.exception))



# ------------------------------------------- U1-U4 and L5: before the fabric poller is enabled (review of 60226419)

class UnreadableAndRetryTest(unittest.TestCase):

    def setUp(self):
        self.repo = "acme/private-app"
        self.gh = FakeGitHub({self.repo: {"private": True, "visibility": "private", "fork": False,
                                          "allow_forking": False, "owner": ORG}})
        self.cfg = holder_cfg()
        self.log = []
        self.m = ar.LocalMinter(self.cfg, github_factory=lambda tok: ar.GitHub(tok, transport=self.gh),
                                run=Recorder(rcs={"--jit-idle": 0}).ssh, pat_reader=lambda c: ar.Secret(PAT))

    def alerts(self):
        return [l for l in self.log if l.startswith("ALERT ")]

    def test_u1_four_unreadable_cycles_alert_once_and_a_clean_read_resets(self):
        self.gh.fail["/repos/%s" % self.repo] = 502
        self.gh.runners[self.repo] = [{"id": 1, "name": "a"}]
        st = ar.PollState()
        for i in range(3):
            ar.poll_once(self.cfg, self.m, st, self.log.append, 1000 + i * 61)
        self.assertEqual([], self.alerts())
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1300)
        self.assertEqual(["ALERT %s unreadable: not re-checked for 4 cycles (api-error-502); nothing deregistered"
                          % self.repo], self.alerts())
        for i in range(4):
            ar.poll_once(self.cfg, self.m, st, self.log.append, 1400 + i * 61)
        self.assertEqual(2, len(self.alerts()))                     # again at 8, not every cycle
        self.assertEqual([], self.gh.deleted)                       # an unreadable repo is never deregistered
        with tempfile.TemporaryDirectory() as tmp:                  # the count survives --once runs
            p = os.path.join(tmp, "s.json")
            ar.save_state(p, st)
            self.assertEqual(8, ar.load_state(p).unreadable[self.repo])
        del self.gh.fail["/repos/%s" % self.repo]
        ar.poll_once(self.cfg, self.m, st, self.log.append, 2000)
        self.assertNotIn(self.repo, st.unreadable)

    def test_u1_a_whole_queue_that_cannot_be_read_alerts_too(self):
        class Down(object):
            def __init__(self):
                self.n = 0

            def queue(self):
                self.n += 1
                if self.n == 6:
                    raise ar.Refused("pat-insecure", "x")
                raise ar.ApiError(0)
        st = ar.PollState()
        down = Down()
        now = 0
        for _ in range(8):
            ar.poll_once(self.cfg, down, st, self.log.append, now)
            now = st.next_at
        self.assertEqual(["ALERT queue unreadable: no repo re-checked for 4 cycles",
                          "ALERT queue unreadable: no repo re-checked for 8 cycles"], self.alerts())
        self.assertIn("queue unavailable (refused-pat-insecure)", "\n".join(self.log))
        ar.poll_once(self.cfg, self.m, st, self.log.append, now)
        self.assertEqual(0, st.queue_unreadable)

    def test_u2_a_failed_delete_is_retried_every_cycle_and_the_alert_repeats(self):
        self.gh.repos[self.repo]["private"] = False
        self.gh.repos[self.repo]["visibility"] = "public"
        self.gh.runners[self.repo] = [{"id": 7, "name": "b-runner"}]
        self.gh.fail["/actions/runners"] = 500                      # list (and delete) fail
        st = ar.PollState()
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1000)
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1061)
        self.assertEqual(([], None), (self.gh.deleted, st.blocked[self.repo][2]))
        self.assertGreaterEqual(len(self.alerts()), 2)
        self.assertTrue(all("retrying every cycle" in l for l in self.alerts()))
        del self.gh.fail["/actions/runners"]
        self.cfg["allow_repos"] = []                                # even once it has left the allowlist
        self.cfg["watch_repos"] = [self.repo]                       # (the holder deletes only for repos it lists)
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1122)
        self.assertEqual(([(self.repo, 7)], 1), (self.gh.deleted, st.blocked[self.repo][2]))
        self.assertIn("runners deregistered: 1 (on retry)", self.alerts()[-1])
        n = len(self.alerts())
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1183)
        self.assertEqual(n, len(self.alerts()))                     # done: no more repeats
        self.assertEqual(1, len(self.gh.deleted))

    def test_t2_recheck_never_deletes_on_an_unreadable_condition(self):
        self.gh.runners[self.repo] = [{"id": 1, "name": "a"}]
        self.gh.fail["/repos/%s" % self.repo] = 502
        out = io.StringIO()
        rc = ar.recheck(self.cfg, out, github_factory=lambda tok: ar.GitHub(tok, transport=self.gh),
                        pat_reader=lambda c: ar.Secret(PAT))
        self.assertEqual((ar.OK, "%s unreadable-api-error-502\n" % self.repo, []),
                         (rc, out.getvalue(), self.gh.deleted))
        personal = "%s/app" % ME_LOGIN
        self.gh.repos[personal] = {"private": True, "visibility": "private", "fork": False, "allow_forking": True,
                                   "owner": USER}
        self.gh.fork_pr_missing.add(personal)
        self.gh.runners[personal] = [{"id": 2, "name": "b"}]
        cfg = holder_cfg(allow=(personal,))
        cfg["personal_owner"] = ME_LOGIN
        out = io.StringIO()
        ar.recheck(cfg, out, github_factory=lambda tok: ar.GitHub(tok, transport=self.gh),
                   pat_reader=lambda c: ar.Secret(PAT))
        self.assertEqual(("%s unreadable-fork-pr-setting-unknown\n" % personal, []), (out.getvalue(), self.gh.deleted))

    def test_u4_fabric_carries_no_lists_and_learns_watched_repos_from_the_holder(self):
        for key in ("watch_repos", "allow_repos"):
            cfg = fabric_cfg()
            cfg[key] = ["acme/x"]
            with self.assertRaises(ar.Refused) as cm:
                ar.RelayMinter(cfg)
            self.assertEqual("bad-config", cm.exception.word)
        calls = []

        class R(object):
            def __init__(self, out):
                self.returncode, self.stdout = 0, out
        outs = [b'{"acme/legacy": {"refused": "outside-collaborator"}}', b"acme/legacy deregistered 2\n"]
        m = ar.RelayMinter(fabric_cfg(), runner=lambda a: calls.append(a) or R(outs.pop(0)))
        st = ar.PollState()
        log = []
        ar.poll_once(fabric_cfg(), m, st, log.append, 1000)
        self.assertEqual(["deregister", "--repo", "acme/legacy"], calls[1][-3:])
        self.assertEqual(2, st.blocked["acme/legacy"][2])
        self.assertTrue(log[0].startswith("ALERT acme/legacy outside-collaborator:"))

    def test_l5_a_refused_mint_alerts_and_re_checks_at_once(self):
        class Refusing(object):
            def queue(inner):
                return {self.repo: {"jobs": queued(3)}}

            def mint(inner, repo, host):
                return ar.REFUSED
        st = ar.PollState()
        ar.poll_once(self.cfg, Refusing(), st, self.log.append, 1000)
        self.assertEqual(1000, st.next_at)
        self.assertTrue(self.alerts()[0].startswith("ALERT %s mint-refused:" % self.repo))

    def test_l5_mint_stdout_refusals_never_touch_stdout(self):
        mod = _load_bin()
        saved = ar.mint_stdout

        def refuse(cfg, repo, host, out):
            exc = ar.Refused("public", "x")
            exc.alert = True
            raise exc
        ar.mint_stdout = refuse

        class Out(object):
            def __init__(self):
                self.buffer = io.BytesIO()
                self.text = io.StringIO()

            def write(self, s):
                self.text.write(s)

            def flush(self):
                pass
        out, err = Out(), io.StringIO()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                p = os.path.join(tmp, "c.json")
                with open(p, "w") as h:
                    json.dump(holder_cfg(), h)
                real = sys.stdout
                sys.stdout = out
                try:
                    with redirect_stderr(err):
                        rc = mod.main(["--config", p, "mint", "--stdout", "--repo", "acme/private-app", "--host",
                                       "host-a"])
                finally:
                    sys.stdout = real
        finally:
            ar.mint_stdout = saved
        self.assertEqual((ar.REFUSED, b"", ""), (rc, out.buffer.getvalue(), out.text.getvalue()))
        self.assertIn("ALERT acme/private-app public: the repo is public", err.getvalue())
        self.assertIn("refused-public", err.getvalue())



# ------------------------------------------------------------------ C2 (no starvation) and C5 (reap idle one-job)

class NoStarvationTest(unittest.TestCase):

    def setUp(self):
        self.cfg = holder_cfg()
        self.cfg["poller"]["inflight_ttl"] = 120
        self.cfg["hosts"] = {"host-a": self.cfg["hosts"]["host-a"]}
        self.log = []

    def minter(self, gh, host):
        return ar.LocalMinter(self.cfg, github_factory=lambda tok: ar.GitHub(tok, transport=gh), run=host.ssh,
                              pat_reader=lambda c: ar.Secret(PAT))

    def test_the_runner_takes_the_other_job_and_the_first_still_gets_one_within_one_ttl(self):
        gh = FakeGitHub(jobs={"acme/private-app": queued(1, 2)})
        host = BusyAfterRegister()
        m = self.minter(gh, host)
        st = ar.PollState()
        ar.poll_once(self.cfg, m, st, self.log.append, 1000)          # minted "for" job 1
        gh.jobs["acme/private-app"] = queued(1)                        # ...but the runner took job 2
        host.free()                                                    # and finished it
        for now in (1031, 1062, 1093):
            ar.poll_once(self.cfg, m, st, self.log.append, now)        # job 1 waits out the in-flight TTL
        self.assertEqual(1, len(gh.minted))
        ar.poll_once(self.cfg, m, st, self.log.append, 1124)           # past one TTL: job 1 gets a runner
        self.assertEqual(2, len(gh.minted))

    def test_a_job_with_a_runner_on_one_host_gets_none_on_another(self):
        """The per-job record: while job 1's runner is in flight on host-a, an idle host-b does not get a second."""
        cfg = holder_cfg()                                             # host-a and host-b both match plain linux jobs
        gh = FakeGitHub(jobs={"acme/private-app": queued(1)})
        m = ar.LocalMinter(cfg, github_factory=lambda tok: ar.GitHub(tok, transport=gh),
                           run=Recorder(rcs={"--jit-idle": 0}).ssh, pat_reader=lambda c: ar.Secret(PAT))
        st = ar.PollState()
        for now in (1000, 1031, 1062):
            ar.poll_once(cfg, m, st, self.log.append, now)
        self.assertEqual(1, len(gh.minted))

    def test_a_failed_mint_retries_with_backoff_not_never(self):
        class Flaky(object):
            def __init__(self):
                self.calls = []

            def queue(inner):
                return {"acme/private-app": {"jobs": queued(1)}}

            def mint(inner, repo, host):
                inner.calls.append(1)
                return ar.FAILED if len(inner.calls) < 3 else ar.OK

            def deregister(inner, repo):
                return 0
        m = Flaky()
        st = ar.PollState()
        times = [1000 + 31 * i for i in range(7)]                     # up to the in-flight TTL after the success
        for now in times:
            ar.poll_once(self.cfg, m, st, self.log.append, now)
        self.assertEqual(3, len(m.calls))                              # retried, not once and never again
        self.assertEqual({}, st.retry)                                  # cleared by the success
        self.assertIn(1, st.minted)
        waits = [l for l in self.log if "retry in" in l]
        self.assertEqual(["retry in 30s", "retry in 60s"], [w[w.index("retry in"):] for w in waits])


class ReapIdleJitTest(unittest.TestCase):

    def check(self, marker=False, since_s=100.0, uptime=2000.0, stop_rc=0, idle_max=900):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            cfg["helper"]["jit_idle_max"] = idle_max
            s = ar.helper_settings(cfg)
            mark = os.path.join(s["home"], ".gb-actions-job-started")
            calls = []

            def run(argv):
                calls.append(argv)
                if argv[:2] == ["systemctl", "stop"]:
                    return stop_rc
                if "gb-actions-jit@jit.service" in argv:
                    return 0                                            # active
                return 1

            def capture(argv):
                if argv[:2] == ["systemctl", "show"]:
                    return 0, "%d\n" % int(since_s * 1e6)
                return 1, ""
            state = ar.helper_check(cfg, foreign=NO_SCAN, run=run, exists=lambda p: marker and p == mark, listdir=lambda d: [],
                                    capture=capture, meminfo=lambda: "", uptime=lambda: uptime)
            return state, calls

    def test_an_idle_one_job_runner_past_the_limit_is_stopped(self):
        state, calls = self.check()
        self.assertEqual((True, False), (state["jit_reaped"], state["jit_busy"]))
        self.assertIn(["systemctl", "stop", "gb-actions-jit@jit.service"], calls)

    def test_a_runner_with_a_job_or_young_or_failing_to_stop_is_left_busy(self):
        for kw in ({"marker": True}, {"since_s": 1500.0}, {"stop_rc": 1}, {"idle_max": 5000}):
            state, calls = self.check(**kw)
            self.assertEqual((False, True), (state["jit_reaped"], state["jit_busy"]), kw)
            if "stop_rc" not in kw:
                self.assertNotIn(["systemctl", "stop", "gb-actions-jit@jit.service"], calls, kw)

    @unittest.skipIf(os.name == "nt", "the hook is POSIX sh")
    def test_the_started_hook_marks_that_a_job_began(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            s = ar.helper_settings(cfg)
            os.makedirs(s["home"])
            hook = os.path.join(tmp, "started.sh")
            with open(hook, "w") as h:
                h.write(ar.linux_files(s)[os.path.join(s["root"], "bin", "job-started.sh")][0])
            self.assertEqual(0, subprocess.call(["sh", hook]))          # no heavy lock configured
            self.assertTrue(os.path.exists(os.path.join(s["home"], ".gb-actions-job-started")))



# ------------------------------------------- holder ssh: bounded, and a failure is an unreadable cycle (60226419 rev.)

class HolderSshFailureTest(unittest.TestCase):

    def relay(self, behave):
        """A RelayMinter whose holder calls go through `behave(argv)`: return an object, or raise."""
        return ar.RelayMinter(fabric_cfg(), runner=behave)

    def test_a_hung_or_failing_holder_is_an_unreadable_cycle_and_the_loop_goes_on(self):
        class R(object):
            def __init__(self, rc, out):
                self.returncode, self.stdout = rc, out
        good = R(0, b'{"acme/private-app": {"jobs": []}}')

        def hang(argv):
            raise subprocess.TimeoutExpired(argv, 300)

        def fail(argv):
            return R(255, b"")
        for bad in (hang, fail):
            calls = []
            mode = {"bad": False}

            def runner(argv, bad=bad):
                calls.append(argv)
                return bad(argv) if mode["bad"] else good
            m = self.relay(runner)
            st = ar.PollState()
            log = []
            ar.poll_once(fabric_cfg(), m, st, log.append, 0)          # a good read: the repo becomes known
            self.assertEqual(["acme/private-app"], st.known_repos)
            mode["bad"] = True
            now = st.next_at
            for _ in range(4):
                ar.poll_once(fabric_cfg(), m, st, log.append, now)     # never raises, never stalls
                now = st.next_at
            self.assertEqual((4, 4), (st.queue_unreadable, st.unreadable["acme/private-app"]), bad.__name__)
            self.assertIn("ALERT acme/private-app unreadable: not re-checked for 4 cycles", "\n".join(log))
            self.assertFalse([c for c in calls if "deregister" in c], bad.__name__)
            mode["bad"] = False
            ar.poll_once(fabric_cfg(), m, st, log.append, now)
            self.assertEqual((0, {}), (st.queue_unreadable, st.unreadable))

    def test_each_holder_call_maps_a_hang_to_a_safe_answer(self):
        def hang(argv):
            raise subprocess.TimeoutExpired(argv, 1)
        m = self.relay(hang)
        with self.assertRaises(ar.ApiError):
            m.queue()
        self.assertIsNone(m.deregister("acme/x"))
        self.assertEqual(ar.FAILED, ar.SudoMinter(["sudo", "gb-actions"], runner=hang).mint("acme/x", "host-a"))
        self.assertEqual(300, ar.RelayMinter(fabric_cfg()).timeout)
        cfg = fabric_cfg()
        cfg["holder"]["timeout"] = 60
        self.assertEqual(60, ar.RelayMinter(cfg).timeout)

    def test_the_relay_mint_survives_a_minter_that_cannot_start(self):
        def popen(argv, **kw):
            raise OSError("no ssh")
        m = ar.RelayMinter(fabric_cfg(), popen=popen, run=Recorder(rcs={"--jit-idle": 0}).ssh)
        self.assertEqual(ar.FAILED, m.mint("acme/private-app", "host-a"))

    def test_u2_a_retry_that_fails_again_keeps_the_block(self):
        gh = FakeGitHub({"acme/private-app": {"private": False, "visibility": "public", "fork": False,
                                              "allow_forking": False, "owner": ORG}},
                        jobs={"acme/private-app": queued(5)})
        gh.runners["acme/private-app"] = [{"id": 9, "name": "r"}]
        gh.fail["/actions/runners"] = 500
        cfg = holder_cfg()
        m = ar.LocalMinter(cfg, github_factory=lambda tok: ar.GitHub(tok, transport=gh),
                           run=Recorder(rcs={"--jit-idle": 0}).ssh, pat_reader=lambda c: ar.Secret(PAT))
        st = ar.PollState()
        log = []
        for now in (1000, 1061, 1122, 1183):
            ar.poll_once(cfg, m, st, log.append, now)
            self.assertIn("acme/private-app", st.blocked, now)         # still blocked after every failed retry
            self.assertIsNone(st.blocked["acme/private-app"][2], now)
        gh.repos["acme/private-app"].update(private=True, visibility="private")   # holds again: still blocked
        ar.poll_once(cfg, m, st, log.append, 1244)
        self.assertIn("acme/private-app", st.blocked)
        self.assertEqual([], gh.minted)
        self.assertEqual(5, len([l for l in log if l.startswith("ALERT acme/private-app")]))



# ----------------------------------------- T4: a holder that really hangs (real processes, not mocked returns)

FAKE_SSH = r"""
import os, sys, time
# argv: [-o, BatchMode=yes, --, target, word...]; behaviour from the record directory beside this script
here = os.path.dirname(os.path.abspath(__file__))
words = sys.argv[sys.argv.index("--") + 2:]
role = os.path.basename(__file__)
def note(line):
    with open(os.path.join(here, role + ".log"), "a") as h:
        h.write(line + "\n")
if role == "holder.py":
    note("start " + " ".join(words))
    time.sleep(float(open(os.path.join(here, "sleep")).read()))
    note("woke " + " ".join(words))
    if "queue" in words:
        sys.stdout.write('{"acme/private-app": {"jobs": []}}')
    sys.exit(0)
if "--jit-idle" in words:
    note("idle check")
    if os.path.exists(os.path.join(here, "idle-hangs")):
        time.sleep(float(open(os.path.join(here, "sleep")).read()))
        note("idle woke")
    sys.exit(0)
if "register" in words:
    note("register started")
    data = sys.stdin.buffer.read()
    note("register read %d bytes" % len(data))
    sys.exit(0)
sys.exit(0)
"""


@unittest.skipIf(os.name == "nt", "POSIX processes")
class RealHangTest(unittest.TestCase):

    TIMEOUT = 1
    SLEEP = 5

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        for name in ("holder.py", "host.py"):
            with open(os.path.join(self.dir, name), "w") as h:
                h.write(FAKE_SSH)
        with open(os.path.join(self.dir, "sleep"), "w") as h:
            h.write(str(self.SLEEP))
        self.cfg = fabric_cfg()
        self.cfg["holder"] = {"ssh": [sys.executable, os.path.join(self.dir, "holder.py"), "-o", "BatchMode=yes",
                                      "--", "holder@win-box"], "command": ["gb-actions.cmd"], "timeout": self.TIMEOUT}
        self.cfg["hosts"] = {"host-a": {"os": "linux", "ssh": [sys.executable, os.path.join(self.dir, "host.py"),
                                                               "-o", "BatchMode=yes", "--", "gh-admin@host-a"]}}
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()
        self._tmp.cleanup()

    def popen(self, *a, **kw):
        p = subprocess.Popen(*a, **kw)
        self.procs.append(p)
        return p

    def log(self, role):
        try:
            with open(os.path.join(self.dir, role + ".log")) as h:
                return h.read()
        except OSError:
            return ""

    def test_a_hung_queue_is_an_unreadable_cycle_and_the_loop_goes_on(self):
        m = ar.RelayMinter(self.cfg)
        st = ar.PollState()
        st.known_repos = ["acme/private-app"]
        lines = []
        t0 = time.time()
        ar.poll_once(self.cfg, m, st, lines.append, 0)
        self.assertLess(time.time() - t0, self.SLEEP - 1, "the queue call was not bounded by holder.timeout")
        self.assertEqual((1, 1), (st.queue_unreadable, st.unreadable["acme/private-app"]))
        self.assertIn("queue unavailable", lines[0])
        t1 = time.time()
        ar.poll_once(self.cfg, m, st, lines.append, st.next_at)         # the loop goes on to the next cycle
        self.assertLess(time.time() - t1, self.SLEEP - 1)
        self.assertEqual((2, 2), (st.queue_unreadable, st.unreadable["acme/private-app"]))
        self.assertNotIn("deregister", self.log("holder.py"))
        self.assertNotIn("woke", self.log("holder.py"))                  # killed, not left to finish

    def test_a_hung_deregister_keeps_the_block_and_returns(self):
        m = ar.RelayMinter(self.cfg)
        st = ar.PollState()
        st.blocked["acme/private-app"] = ["public", 0, None]
        with open(os.path.join(self.dir, "sleep"), "w") as h:
            h.write(str(self.SLEEP))
        lines = []
        t0 = time.time()
        ar.poll_once(self.cfg, m, st, lines.append, 0)                   # deregister retry (hangs), then queue (hangs)
        self.assertLess(time.time() - t0, 2 * self.SLEEP - 2, "the deregister call was not bounded")
        self.assertEqual(None, st.blocked["acme/private-app"][2])
        self.assertTrue(any("retrying every cycle" in l for l in lines))
        self.assertIn("start gb-actions.cmd deregister --repo acme/private-app", self.log("holder.py"))
        self.assertNotIn("woke gb-actions.cmd deregister", self.log("holder.py"))

    def test_a_hung_mint_tears_the_pipe_down_and_the_host_gets_no_code(self):
        m = ar.RelayMinter(self.cfg, popen=self.popen)
        t0 = time.time()
        rc = m.mint("acme/private-app", "host-a")
        elapsed = time.time() - t0
        self.assertEqual(ar.FAILED, rc)
        self.assertLess(elapsed, self.SLEEP - 1, "the mint was not bounded by holder.timeout")
        self.assertEqual(2, len(self.procs))
        for p in self.procs:
            self.assertIsNotNone(p.poll(), "a process of the pipe was left running")
            self.assertIsNotNone(p.returncode)                           # reaped: no zombie
        self.assertNotIn("woke", self.log("holder.py"))
        self.assertNotIn("register read", self.log("host.py"))           # killed before any code arrived
        self.assertIn("register started", self.log("host.py"))

    def test_a_hung_idle_check_mints_nothing_and_is_counted(self):
        open(os.path.join(self.dir, "idle-hangs"), "w").close()
        m = ar.RelayMinter(self.cfg, popen=self.popen)
        t0 = time.time()
        rc = m.mint("acme/private-app", "host-a")
        self.assertLess(time.time() - t0, self.SLEEP - 1, "the idle check was not bounded by holder.timeout")
        self.assertEqual((ar.FAILED, []), (rc, self.procs))             # no minter, no register started
        self.assertIn("idle check", self.log("host.py"))
        self.assertNotIn("idle woke", self.log("host.py"))
        self.assertEqual("", self.log("holder.py"))

        class Wrapped(object):
            def queue(inner):
                return {"acme/private-app": {"jobs": queued(1)}}

            def mint(inner, repo, host):
                return m.mint(repo, host)

            def deregister(inner, repo):
                return 0
        st = ar.PollState()
        lines = []
        ar.poll_once(self.cfg, Wrapped(), st, lines.append, 0)          # the cycle goes on and counts it
        self.assertEqual(1, st.retry[1][0])
        self.assertNotIn(1, st.minted)
        self.assertTrue(lines[-1].startswith("cycle ok:"))

    def test_a_hung_deregister_over_two_cycles_keeps_the_block(self):
        m = ar.RelayMinter(self.cfg)
        st = ar.PollState()
        st.blocked["acme/private-app"] = ["public", 0, None]
        lines = []
        now = 0
        for _ in range(2):
            ar.poll_once(self.cfg, m, st, lines.append, now)
            now = st.next_at
        self.assertEqual(None, st.blocked["acme/private-app"][2])
        self.assertEqual(2, len([l for l in lines if "retrying every cycle" in l]))
        self.assertEqual(2, self.log("holder.py").count("start gb-actions.cmd deregister"))


    def test_a_hung_mint_in_the_poller_is_retried_with_backoff(self):
        m = ar.RelayMinter(self.cfg, popen=self.popen)

        st = ar.PollState()
        lines = []

        class Wrapped(object):
            def queue(inner):
                return {"acme/private-app": {"jobs": queued(1)}}

            def mint(inner, repo, host):
                return m.mint(repo, host)

            def deregister(inner, repo):
                return 0
        t0 = time.time()
        ar.poll_once(self.cfg, Wrapped(), st, lines.append, 0)
        self.assertLess(time.time() - t0, self.SLEEP - 1)
        self.assertIn(1, st.retry)
        self.assertTrue(any("failed (exit 4); retry in" in l for l in lines))



# ------------------------------------- after enabling: state saved every loop cycle, liveness, the review's lows

class LoopStateTest(unittest.TestCase):

    def setUp(self):
        self.gh = FakeGitHub({"acme/private-app": {"private": True, "visibility": "private", "fork": False,
                                                   "allow_forking": False, "owner": ORG},
                              "acme/pub": {"private": False, "visibility": "public", "fork": False,
                                           "allow_forking": False, "owner": ORG},
                              "acme/flaky": {"private": True, "visibility": "private", "fork": False,
                                             "allow_forking": False, "owner": ORG}},
                             jobs={"acme/private-app": queued(1)})
        self.gh.fail["/repos/acme/flaky"] = 502
        self.cfg = holder_cfg(allow=("acme/private-app", "acme/pub", "acme/flaky"), interval=60)
        self.m = ar.LocalMinter(self.cfg, github_factory=lambda tok: ar.GitHub(tok, transport=self.gh),
                                run=BusyAfterRegister().ssh, pat_reader=lambda c: ar.Secret(PAT))

    def test_a_loop_that_never_returns_saves_after_every_cycle_and_a_restart_keeps_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "poll-state.json")
            clock = [1000.0]
            saved = []

            def save(st):
                ar.save_state(path, st)
                saved.append(st.cycles)

            def sleep(s):
                clock[0] += 31
            ar.run_poller(self.cfg, self.m, lambda line: None, sleep=sleep, clock=lambda: clock[0], cycles=6,
                          on_cycle=save)
            self.assertEqual([1, 2, 3], saved)                         # a save per cycle that ran, not per tick
            if os.name != "nt":
                self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
            restarted = ar.load_state(path)                            # the process restarts here
            self.assertEqual([], [f for f in os.listdir(tmp) if f.endswith(".tmp")])   # atomic: no leftovers
        self.assertIn("acme/pub", restarted.blocked)
        self.assertEqual(3, restarted.unreadable["acme/flaky"])
        self.assertIn(("acme/flaky", "api-error-502"), restarted.said)
        self.assertEqual(1, restarted.inflight["host-a"][0])
        self.assertEqual(sorted(["acme/private-app", "acme/pub", "acme/flaky"]), restarted.known_repos)

    def test_the_cli_loop_saves_through_on_cycle(self):
        mod = _load_bin()
        seen = {}
        saved = ar.run_poller

        def fake(cfg, minter, log, cycles=None, state=None, on_cycle=None):
            seen["cycles"], seen["on_cycle"] = cycles, on_cycle
            st = state or ar.PollState()
            st.blocked["acme/pub"] = ["public", 1, 0]
            on_cycle(st)
            return st
        ar.run_poller = fake
        try:
            with tempfile.TemporaryDirectory() as tmp:
                sf = os.path.join(tmp, "s.json")
                cfg = holder_cfg(state_file=sf)
                p = os.path.join(tmp, "c.json")
                with open(p, "w") as h:
                    json.dump(cfg, h)
                with redirect_stderr(io.StringIO()):
                    rc = mod.main(["--config", p, "poll"])             # loop mode: run_poller never returns for real
                self.assertEqual((ar.OK, None), (rc, seen["cycles"]))
                self.assertIn("acme/pub", ar.load_state(sf).blocked)
        finally:
            ar.run_poller = saved

    def test_every_cycle_logs_one_liveness_line(self):
        lines = []
        st = ar.PollState()
        ar.poll_once(self.cfg, self.m, st, lines.append, 1000)
        self.assertEqual("cycle ok: 3 repos, 1 queued jobs, 1 unreadable, 1 blocked, 1 minted", lines[-1])
        lines = []
        ar.poll_once(self.cfg, self.m, st, lines.append, 1001)          # inside the interval: no cycle, no line
        self.assertEqual([], lines)
        ar.poll_once(self.cfg, self.m, st, lines.append, 2000)
        self.assertEqual(["cycle ok: 3 repos, 1 queued jobs, 1 unreadable, 1 blocked, 0 minted"],
                         [l for l in lines if l.startswith("cycle ok")])
        assert_no_sentinel(self, "\n".join(lines))

    def test_known_repos_survive_the_state_file(self):
        st = ar.PollState()
        st.known_repos = ["acme/a", "acme/b"]
        self.assertEqual(["acme/a", "acme/b"], ar.PollState.from_json(st.to_json()).known_repos)


class ReviewLowGapsTest(unittest.TestCase):

    def test_a_helper_that_cannot_start_closes_the_pipe_and_fails(self):
        procs = []

        def popen(argv, **kw):
            if "register" in argv:
                raise OSError("no ssh")
            p = FakeProc(argv, 0, **kw)
            procs.append(p)
            return p
        m = ar.RelayMinter(fabric_cfg(), popen=popen, run=Recorder(rcs={"--jit-idle": 0}).ssh)
        self.assertEqual(ar.FAILED, m.mint("acme/private-app", "host-a"))
        self.assertTrue(procs[0].stdout.closed)

    def test_the_mint_backoff_is_capped_at_900s(self):
        class Failing(object):
            def queue(inner):
                return {"acme/private-app": {"jobs": queued(1)}}

            def mint(inner, repo, host):
                return ar.FAILED
        st = ar.PollState()
        cfg = holder_cfg()
        now = 0
        for _ in range(12):
            ar.poll_once(cfg, Failing(), st, lambda l: None, now)
            now = max(st.next_at, st.retry.get(1, [0, 0])[1])
        n, not_before = st.retry[1]
        self.assertGreaterEqual(n, 7)
        self.assertLessEqual(not_before - (now - 0), 900)
        waits = []
        st = ar.PollState()
        now = 0
        for _ in range(12):
            before = st.retry.get(1, [0, 0])[0]
            ar.poll_once(cfg, Failing(), st, lambda l: None, now)
            if st.retry.get(1, [0, 0])[0] != before:
                waits.append(st.retry[1][1] - now)
            now = max(st.next_at, st.retry.get(1, [0, 0])[1])
        self.assertEqual([30, 60, 120, 240, 480, 900, 900], waits[:7])

    def test_a_refused_mint_is_retried_not_dropped(self):
        calls = []

        class Refusing(object):
            def queue(inner):
                return {"acme/private-app": {"jobs": queued(1)}}

            def mint(inner, repo, host):
                calls.append(1)
                return ar.REFUSED if len(calls) == 1 else ar.OK
        st = ar.PollState()
        cfg = holder_cfg()
        for now in (0, 1, 31, 62):
            ar.poll_once(cfg, Refusing(), st, lambda l: None, now)
        self.assertEqual(2, len(calls))
        self.assertIn(1, st.minted)

    def test_a_malformed_repo_from_the_state_file_never_reaches_the_holder(self):
        calls = []
        m = ar.RelayMinter(fabric_cfg(), runner=lambda a: calls.append(a))
        for bad in ("acme/x;rm -rf", "-x/y", "acme"):
            self.assertIsNone(m.deregister(bad))
        self.assertEqual([], calls)

    @unittest.skipIf(os.name == "nt", "the hook is POSIX sh")
    def test_the_started_hook_fails_the_job_when_it_cannot_mark_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = helper_cfg(tmp)
            s = ar.helper_settings(cfg)                                 # the home does not exist: no mark possible
            hook = os.path.join(tmp, "started.sh")
            with open(hook, "w") as h:
                h.write(ar.linux_files(s)[os.path.join(s["root"], "bin", "job-started.sh")][0])
            r = subprocess.run(["sh", hook], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            self.assertEqual(1, r.returncode)
            self.assertIn(b"cannot mark the job started", r.stderr)



# --------------------------------------------------- a damaged state file fails CLOSED (review of 0df644b7)

class StateFailsClosedTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "poll-state.json")
        self.gh = FakeGitHub({"acme/private-app": {"private": True, "visibility": "private", "fork": False,
                                                   "allow_forking": False, "owner": ORG},
                              "acme/second": {"private": True, "visibility": "private", "fork": False,
                                              "allow_forking": False, "owner": ORG}},
                             jobs={"acme/private-app": queued(1)})
        self.cfg = holder_cfg(allow=("acme/private-app", "acme/second"))
        self.m = ar.LocalMinter(self.cfg, github_factory=lambda tok: ar.GitHub(tok, transport=self.gh),
                                run=BusyAfterRegister().ssh, pat_reader=lambda c: ar.Secret(PAT))
        self.log = []

    def tearDown(self):
        self._tmp.cleanup()

    def blocked_state(self):
        st = ar.PollState()
        st.blocked["acme/private-app"] = ["outside-collaborator", 5, 1]     # a human must unblock this one
        st.unreadable["acme/second"] = 3
        return st

    def alerts(self):
        return [l for l in self.log if l.startswith("ALERT state")]

    def test_a_first_run_with_neither_file_starts_clean(self):
        st = ar.load_state(self.path)
        self.assertEqual(({}, False, None), (st.blocked, st.broken, st.problem))
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1000)
        self.assertEqual(([], 1), (self.alerts(), len(self.gh.minted)))

    def test_every_save_keeps_a_last_good_copy_at_0600(self):
        ar.save_state(self.path, self.blocked_state())
        self.assertTrue(os.path.exists(self.path + ".good"))
        if os.name != "nt":
            self.assertEqual(0o600, stat.S_IMODE(os.stat(self.path + ".good").st_mode))
        self.assertIn("acme/private-app", ar.load_state(self.path + ".good").blocked)

    def test_a_truncated_state_loads_the_good_copy_and_keeps_its_blocks(self):
        ar.save_state(self.path, self.blocked_state())
        with open(self.path, "r+") as h:
            h.truncate(17)                                              # cut mid-write by a crash or a full disk
        st = ar.load_state(self.path)
        self.assertEqual(("outside-collaborator", 3), (st.blocked["acme/private-app"][0], st.unreadable["acme/second"]))
        self.assertIn("unusable", st.problem)
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1000)
        self.assertEqual(1, len(self.alerts()))
        self.assertEqual([], self.gh.minted)                            # still blocked: no mint for it
        ar.save_state(self.path, st)                                    # a clean save resolves it
        self.assertIsNone(st.problem)
        ar.poll_once(self.cfg, self.m, st, self.log.append, 2000)
        self.assertEqual(1, len(self.alerts()))

    def test_a_missing_or_invalid_state_with_a_good_copy_uses_the_copy(self):
        ar.save_state(self.path, self.blocked_state())
        os.unlink(self.path)
        st = ar.load_state(self.path)
        self.assertIn("missing", st.problem)
        self.assertIn("acme/private-app", st.blocked)
        for damaged in ('{"blocked": {"acme/private-app": "yes"}}', '{"minted": {"x": 1}}', "[]", "\x00\xff garbage",
                        '{"blocked": {"no-slash": ["public", 1, 0]}}'):
            with open(self.path, "w", encoding="latin-1") as h:
                h.write(damaged)
            st = ar.load_state(self.path)
            self.assertIn("acme/private-app", st.blocked, damaged)
            self.assertIsNotNone(st.problem, damaged)

    def test_both_unusable_holds_every_repo_blocked_with_an_alert_until_a_clean_cycle(self):
        ar.save_state(self.path, self.blocked_state())
        with open(self.path) as h:
            cut = h.read().index("acme/private-app") + len("acme/private-app") + 3
        for p in (self.path, self.path + ".good"):
            with open(p, "r+") as h:
                h.truncate(cut)                                        # both cut, the repo name still legible
        st = ar.load_state(self.path)
        self.assertTrue(st.broken)
        self.assertIn("acme/private-app", st.known_repos)              # recovered from the fragments
        self.gh.fail["/repos/acme/second"] = 502                       # one repo unreadable: not a clean cycle
        for now in (1000, 1031):
            ar.poll_once(self.cfg, self.m, st, self.log.append, now)
        self.assertEqual(2, len(self.alerts()))                        # an ALERT every cycle while broken
        self.assertTrue(all("every repo held blocked" in a for a in self.alerts()))
        self.assertEqual(([], []), (self.gh.minted, self.gh.deleted))  # never clean, never deleted
        self.assertEqual("state-lost", st.blocked["acme/second"][0])
        self.assertGreaterEqual(st.unreadable["acme/private-app"], 2)
        ar.save_state(self.path, st)                                   # a broken state never becomes the good copy
        with open(self.path + ".good", "rb") as h:
            self.assertEqual(cut, len(h.read()))
        del self.gh.fail["/repos/acme/second"]
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1062)      # the clean cycle: holds lifted, no mint yet
        self.assertEqual((False, {}, []), (st.broken, st.blocked, self.gh.minted))
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1093)      # minting resumes
        self.assertEqual(1, len(self.gh.minted))
        self.assertEqual(3, len(self.alerts()))                        # the clean cycle opened with it; none after


    def test_a_held_repo_that_turns_public_still_has_its_runners_deleted(self):
        """The hold is NO MINT only: a condition that reads as failed deletes and ALERTs in every load mode."""
        ar.save_state(self.path, self.blocked_state())
        for p in (self.path, self.path + ".good"):
            with open(p, "w") as h:
                h.write("{ garbage")                                   # both state files unusable
        st = ar.load_state(self.path)
        self.assertTrue(st.broken)
        self.gh.fail["/repos/acme/second"] = 502                       # keep the cycle unclean: the hold stays
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1000)
        self.assertEqual("state-lost", st.blocked["acme/private-app"][0])
        self.gh.runners["acme/private-app"] = [{"id": 31, "name": "host-a-jit-1"}, {"id": 32, "name": "b-reg"}]
        self.gh.repos["acme/private-app"].update(private=False, visibility="public")
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1031)
        self.assertEqual([("acme/private-app", 31), ("acme/private-app", 32)], self.gh.deleted)
        self.assertTrue(any(l.startswith("ALERT acme/private-app public:") and "runners deregistered: 2" in l
                            for l in self.log))
        self.assertEqual(["public", 2], [st.blocked["acme/private-app"][0], st.blocked["acme/private-app"][2]])
        self.assertEqual([], self.gh.minted)
        del self.gh.fail["/repos/acme/second"]
        self.gh.repos["acme/private-app"].update(private=True, visibility="private")
        for now in (1062, 1093):                                        # the clean cycle lifts the state-lost
            ar.poll_once(self.cfg, self.m, st, self.log.append, now)    # hold, never the real ALERT block
        self.assertEqual("public", st.blocked["acme/private-app"][0])
        self.assertEqual([], self.gh.minted)

    def test_a_good_copy_fallback_still_deletes_on_a_failed_condition(self):
        st0 = ar.PollState()
        ar.save_state(self.path, st0)
        with open(self.path, "w") as h:
            h.write("{ truncated")
        st = ar.load_state(self.path)
        self.assertIsNotNone(st.problem)
        self.gh.runners["acme/second"] = [{"id": 41, "name": "x"}]
        self.gh.collab["acme/second"] = ["acme", "stranger"]
        self.gh.repos["acme/second"]["owner"] = {"login": ME_LOGIN, "type": "User"}
        self.gh.repos["acme/second"]["allow_forking"] = True
        self.cfg["personal_owner"] = ME_LOGIN
        ar.poll_once(self.cfg, self.m, st, self.log.append, 1000)
        self.assertEqual([("acme/second", 41)], self.gh.deleted)
        self.assertEqual("outside-collaborator", st.blocked["acme/second"][0])



# ----------------------------------------- what the plans may chown, and system files a non-root account owns

def _under(path, tree):
    path = os.path.normpath(path)                    # a ../.. escape is judged where it lands
    return path == tree or path.startswith(tree.rstrip("/") + "/")


class PlanScopeTest(unittest.TestCase):
    """Every chown/chmod/mkdir a plan makes is inside the runner root, the runner home or the env dir (the home's
    parent only created if missing, as root); every file written is in the root or one of the two unit files."""

    UNITS = ("/etc/systemd/system/gb-actions-jit@.service", "/etc/systemd/system/gb-actions-runner@.service",
             "/etc/systemd/system/gb-actions-scan.service", "/etc/systemd/system/gb-actions-scan.timer")

    def settings(self):
        return ar.helper_settings({"enabled": True, "allow_repos": ["acme/private-app"],
                                   "helper": {"host": "host-a", "os": "linux", "runner_version": "2.321.0",
                                              "runner_sha256": SHA256}})

    DROPIN = re.compile(r"^/etc/systemd/system/gb-actions-runner@repo-[a-z0-9-]+\.service\.d(/gb-actions-slot\.conf)?$")

    def problems(self, s, steps):
        allowed = (s["root"], s["home"], s["envdir"], s["homes"])
        bad = []
        for kind, target, opts in steps:
            if kind == "run" and target[0] in ("chown", "chmod"):
                for path in [a for a in target[1:] if a.startswith("/")]:
                    if not any(_under(path, a) for a in allowed):
                        bad.append(" ".join(target))
            elif kind == "mkdir":
                ok = any(_under(target, a) for a in allowed) or (target == os.path.dirname(s["home"])
                                                                  and opts.get("if_missing")) or self.DROPIN.match(target)
                if not ok:
                    bad.append("mkdir " + target)
            elif kind in ("write", "copytree", "rmtree", "secret-file", "slot-home"):
                dest = opts.get("dest", target) if kind == "copytree" else target
                if not (any(_under(dest, a) for a in allowed) or dest in self.UNITS or self.DROPIN.match(dest)):
                    bad.append("%s %s" % (kind, dest))
            elif kind == "run" and target[0] == "tar":
                if "--no-same-owner" not in target:
                    bad.append("tar without --no-same-owner")
        return bad

    def test_every_plan_stays_in_its_trees(self):
        s = self.settings()
        entry = {"repo": "acme/private-app", "user": ar.slot_user("acme/private-app"), "uid": 1201,
                 "home": ar.slot_home(s, "acme/private-app"), "docker": False}
        plans = {"install": ar.install_plan(s), "register": ar.register_plan(s, "acme/private-app", "registration"),
                 "re-register": ar.register_plan(s, "acme/private-app", "registration", entry=entry, new_user=False),
                 "jit": ar.register_plan(s, "acme/private-app", "jit"), "remove": ar.remove_plan(s, "acme/private-app"),
                 "remove-slot": ar.remove_plan(s, "acme/private-app", entry=entry, slots_after={})}
        for name, steps in plans.items():
            self.assertEqual([], self.problems(s, steps), name)

    def test_the_check_itself_catches_a_chown_of_a_system_tree(self):
        s = self.settings()
        for planted in (("run", ["chown", "-R", "gh-runner", "/usr/local"], {}),
                        ("run", ["chown", "-R", "gh-admin:gh-admin", "/opt/gh-actions/../../usr/local/bin"], {}),
                        ("run", ["chmod", "-R", "a+w", "/usr/local/lib"], {}),
                        ("run", ["tar", "-xzf", "x.tgz", "-C", s["root"]], {})):
            self.assertTrue(self.problems(s, ar.install_plan(s) + [planted]), planted)

    def test_an_install_stopped_at_any_step_chowns_no_system_path(self):
        s = self.settings()
        steps = ar.install_plan(s)

        class Stop(Exception):
            pass

        class Recording(ar.Executor):
            def __init__(self, stop_at):
                ar.Executor.__init__(self)
                self.stop_at, self.done = stop_at, []

            def execute(self, steps):
                for i, step in enumerate(steps):
                    if i == self.stop_at:
                        raise Stop()
                    self.done.append(step)
        for k in range(len(steps) + 1):
            e = Recording(k)
            try:
                e.execute(steps)
            except Stop:
                pass
            chowned = [st for st in e.done if st[0] == "run" and st[1][0] == "chown"]
            for st in chowned:
                owner = st[1][-2]
                path = st[1][-1]
                if not owner.startswith("root"):
                    self.assertTrue(_under(path, s["home"]) or _under(path, s["root"]), (k, st))


class ForeignOwnedScanTest(unittest.TestCase):

    def settings(self):
        return ar.helper_settings({"enabled": True, "helper": {"host": "h", "os": "linux", "admin_user": "gh-admin"}})

    def test_the_scan_argv_is_one_filesystem_prunes_the_root_and_names_both_uids_and_orphans(self):
        s = self.settings()
        argv = ar.foreign_scan_argv(s, [999, 1101], exists=lambda p: p != "/opt")
        self.assertEqual(["find", "/usr", "/etc", "-xdev", "(", "-path", "/opt/gh-actions", "-prune", ")", "-o",
                          "(", "-uid", "999", "-o", "-uid", "1101", "-o", "-nouser", ")", "-print"], argv)
        self.assertIsNone(ar.foreign_scan_argv(s, [], exists=lambda p: False))

    def test_a_report_names_the_count_and_the_first_paths_and_never_root(self):
        s = self.settings()
        uids = {"gh-runner": 999, "gh-admin": 1101}
        seen = []

        def find(argv):
            seen.append(argv)
            return (["/usr/local/bin/node", "/usr/local/lib/x", "/etc/x", "/usr/local", "/usr/local/y",
                     "/usr/local/z"], "complete")
        out = ar.foreign_owned_system_files(s, uid_of=lambda u: uids.get(u), find=find, exists=lambda p: True)
        self.assertEqual((6, False, ["/usr/local/bin/node", "/usr/local/lib/x", "/etc/x", "/usr/local",
                                     "/usr/local/y"]), (out["count"], out["more"], out["first"]))
        self.assertIn("1101", seen[0])
        root_only = ar.foreign_owned_system_files(s, uid_of=lambda u: 0, find=find, exists=lambda p: True)
        self.assertEqual(["find", "/usr", "/opt", "/etc"], seen[1][:4])
        self.assertNotIn("-uid", seen[1])                               # uid 0 is never a "foreign" owner
        self.assertEqual(6, root_only["count"])
        many = ar.foreign_owned_system_files(s, uid_of=lambda u: None, find=lambda a: (["/usr/x"] * 51, "limit"),
                                             exists=lambda p: True)
        self.assertEqual(("complete", 50, True), (many["status"], many["count"], many["more"]))
        for status in ("timeout", "failed"):                            # never a 0 it did not earn
            out = ar.foreign_owned_system_files(s, uid_of=lambda u: None, find=lambda a, st=status: ([], st),
                                                exists=lambda p: True)
            self.assertEqual(("incomplete", status), (out["status"], out["reason"]))
            self.assertNotIn("count", out)

    @unittest.skipIf(os.name == "nt", "POSIX find")
    def test_the_bounded_find_stops_early_and_reaps_its_process(self):
        t0 = time.time()
        lines, status = ar._bounded_find(["seq", "1", "200000"], limit=10, timeout=20)
        self.assertLess(time.time() - t0, 10)
        self.assertEqual((11, "limit"), (len(lines), status))
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "mine"), "w").close()
            lines, status = ar._bounded_find(["find", tmp, "-xdev", "-uid", str(os.getuid()), "-print"])
            self.assertEqual("complete", status)
            self.assertIn(os.path.join(tmp, "mine"), lines)
        self.assertEqual(([], "failed"), ar._bounded_find(["false"]))
        self.assertEqual(([], "failed"), ar._bounded_find(["/nonexistent/find"]))

    def test_helper_check_scans_only_when_asked_and_reports_the_cache_with_its_age(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def foreign(s):
                calls.append(1)
                return {"status": "complete", "count": 1, "more": False, "first": ["/usr/local/bin/x"],
                        "scanned_at": 1000}
            kw = dict(run=lambda argv: 1, exists=lambda p: False, listdir=lambda d: [],
                      capture=lambda argv: (1, ""), meminfo=lambda: "", foreign=foreign)
            state = ar.helper_check(helper_cfg(tmp), clock=lambda: 1500, **kw)
            self.assertEqual(("never-scanned", []), (state["foreign_owned_system_files"]["status"], calls))
            state = ar.helper_check(helper_cfg(tmp), scan=True, clock=lambda: 1000, **kw)
            self.assertEqual((1, ["/usr/local/bin/x"], 0), (len(calls), state["foreign_owned_system_files"]["first"],
                                                            state["foreign_owned_system_files"]["age_s"]))
            s = ar.helper_settings(helper_cfg(tmp))
            if os.name != "nt":
                self.assertEqual(0o600, stat.S_IMODE(os.stat(ar.scan_cache_path(s)).st_mode))
            state = ar.helper_check(helper_cfg(tmp), clock=lambda: 1100, **kw)      # plain check: the cache
            self.assertEqual((1, 100, 1), (len(calls), state["foreign_owned_system_files"]["age_s"],
                                           state["foreign_owned_system_files"]["count"]))
            self.assertNotIn("stale", state["foreign_owned_system_files"])
            state = ar.helper_check(helper_cfg(tmp), clock=lambda: 1000 + 27 * 3600, **kw)
            self.assertTrue(state["foreign_owned_system_files"]["stale"])
        with self.assertRaises(ar.Refused):
            ar.helper_settings({"helper": {"host": "h", "os": "linux", "admin_user": "bad name"}})


    @unittest.skipIf(os.name == "nt", "POSIX process groups")
    def test_a_find_that_hangs_silently_is_killed_at_the_cap_with_its_children(self):
        t0 = time.time()
        lines, status = ar._bounded_find(["sh", "-c", "sleep 13 & sleep 14; wait"], timeout=1)
        self.assertLess(time.time() - t0, 8, "the cap was not enforced")
        self.assertEqual(([], "timeout"), (lines, status))
        time.sleep(0.3)
        ps = subprocess.run(["ps", "-eo", "args"], stdout=subprocess.PIPE).stdout.decode().splitlines()
        self.assertEqual([], [l for l in ps if l.strip() in ("sleep 13", "sleep 14")],
                         "a process of the scan's group survived")
        s = self.settings()
        res = ar.foreign_owned_system_files(s, uid_of=lambda u: None,
                                            find=lambda a: ar._bounded_find(["sh", "-c", "sleep 12"], timeout=1),
                                            exists=lambda p: True)
        self.assertEqual(("incomplete", "timeout"), (res["status"], res["reason"]))

    def test_the_pre_mint_path_never_scans(self):
        saved = ar.foreign_owned_system_files

        def boom(*a, **k):
            raise AssertionError("the scan ran on the pre-mint path")
        ar.foreign_owned_system_files = boom
        try:
            with tempfile.TemporaryDirectory() as tmp:
                busy = ar.jit_idle_state(helper_cfg(tmp), run=lambda argv: 1, capture=lambda a: (1, ""),
                                         exists=lambda p: False)
                self.assertFalse(busy)
                # and plain check reads the cache, never scans
                ar.helper_check(helper_cfg(tmp), run=lambda argv: 1, exists=lambda p: False, listdir=lambda d: [],
                                capture=lambda argv: (1, ""), meminfo=lambda: "")
                mod = _load_bin()
                calls = []
                saved_idle, saved_check = ar.jit_idle_state, ar.helper_check
                ar.jit_idle_state = lambda cfg: calls.append("idle") or False
                ar.helper_check = lambda *a, **k: calls.append("check")
                try:
                    p = os.path.join(tmp, "c.json")
                    with open(p, "w") as h:
                        json.dump(helper_cfg(tmp), h)
                    rc = mod.main(["--config", p, "helper", "check", "--jit-idle"])
                finally:
                    ar.jit_idle_state, ar.helper_check = saved_idle, saved_check
                self.assertEqual((ar.OK, ["idle"]), (rc, calls))
        finally:
            ar.foreign_owned_system_files = saved

    def test_the_install_adds_a_daily_scan_timer(self):
        s = ar.helper_settings({"helper": {"host": "h", "os": "linux", "runner_version": "2.321.0",
                                           "runner_sha256": SHA256}})
        files = ar.linux_files(s)
        unit = files["/etc/systemd/system/gb-actions-scan.service"][0]
        lines = unit.splitlines()
        # it runs ONLY the scan: not the whole check (no probes, no reap)
        self.assertEqual(["ExecStart=/usr/local/bin/gb-actions --config /etc/gb-actions/config.json helper scan"],
                         [l for l in lines if l.startswith("ExecStart")])
        # the census must see the real /home, /root and /tmp: read-only, never hidden
        self.assertNotIn("PrivateTmp=yes", lines)
        self.assertNotIn("ProtectHome=yes", lines)
        self.assertIn("TimeoutStartSec=%d" % (60 + 3600 + 300), lines)
        for d in ("Type=oneshot", "Nice=19", "IOSchedulingClass=idle", "NoNewPrivileges=yes",
                  "PrivateDevices=yes", "ProtectHome=read-only", "ProtectSystem=strict",
                  "ReadWritePaths=/opt/gh-actions/state", "PrivateNetwork=yes", "IPAddressDeny=any",
                  "RestrictAddressFamilies=AF_UNIX", "MemoryMax=256M", "MemorySwapMax=0", "CPUQuota=50%",
                  "TasksMax=16"):
            self.assertIn(d, lines)
        self.assertEqual(["ReadWritePaths=/opt/gh-actions/state"], [l for l in lines if l.startswith("ReadWrite")])
        self.assertNotIn("check", [w for l in lines if l.startswith("ExecStart") for w in l.split()])
        self.assertIn("OnCalendar=daily", files["/etc/systemd/system/gb-actions-scan.timer"][0])
        self.assertIn(["systemctl", "enable", "--now", "gb-actions-scan.timer"],
                      [st[1] for st in ar.install_plan(s) if st[0] == "run"])


    def test_the_scan_only_entry_point_scans_and_does_nothing_else(self):
        saved = (ar.foreign_owned_system_files, ar.helper_check, ar.jit_idle_state, ar.prerequisites,
                 ar.reap_idle_jit, ar.uid_census)
        census = {"version": 1, "complete": True, "finished_at": int(time.time()), "roots": ["/"], "xdev": True,
                  "uids": [0, 1000], "gids": [0, 1000]}
        ar.uid_census = lambda s: dict(census)

        def boom(*a, **k):
            raise AssertionError("helper scan touched more than the scan")
        ar.helper_check = ar.jit_idle_state = ar.prerequisites = ar.reap_idle_jit = boom
        ar.foreign_owned_system_files = lambda s: {"status": "complete", "count": 0, "more": False, "first": [],
                                                   "scanned_at": 1000}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = helper_cfg(tmp)
                p = os.path.join(tmp, "c.json")
                with open(p, "w") as h:
                    json.dump(cfg, h)
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = _load_bin().main(["--config", p, "helper", "scan"])
                self.assertEqual(ar.OK, rc)
                said = json.loads(out.getvalue())
                self.assertEqual(("complete", "complete", 2), (said["status"], said["uid_census"]["status"],
                                                               said["uid_census"]["uids"]))
                s = ar.helper_settings(cfg)
                self.assertTrue(os.path.exists(ar.scan_cache_path(s)))
                self.assertEqual({0, 1000}, ar.read_uid_census(s)["uids"])        # usable by the uid check
                self.assertEqual(0o600, stat.S_IMODE(os.stat(ar.uid_census_path(s)).st_mode))
                # a census that times out says so, exits 2, and leaves no complete census behind
                ar.uid_census = lambda s: {"version": 1, "complete": False, "reason": "timeout", "finished_at": 1}
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(ar.REFUSED, _load_bin().main(["--config", p, "helper", "scan"]))
                self.assertEqual({"status": "incomplete", "reason": "timeout"},
                                 json.loads(out.getvalue())["uid_census"])
                self.assertIsNone(ar.read_uid_census(s))
                ar.uid_census = lambda s: dict(census)
                ar.foreign_owned_system_files = lambda s: {"status": "incomplete", "reason": "timeout",
                                                           "found_so_far": 0, "first": [], "scanned_at": 1}
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(ar.REFUSED, _load_bin().main(["--config", p, "helper", "scan"]))
                # helper.uid_census false (farm-a, 2026-12-04): no walk of /, exit 0, and a complete census from
                # before the switch does not outlive it: the uid check walks / itself
                ar.foreign_owned_system_files = lambda s: {"status": "complete", "count": 0, "more": False,
                                                           "first": [], "scanned_at": 1000}
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(ar.OK, _load_bin().main(["--config", p, "helper", "scan"]))
                self.assertIsNotNone(ar.read_uid_census(s))
                ar.uid_census = boom
                cfg["helper"]["uid_census"] = False
                with open(p, "w") as h:
                    json.dump(cfg, h)
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(ar.OK, _load_bin().main(["--config", p, "helper", "scan"]))
                self.assertEqual({"status": "disabled"}, json.loads(out.getvalue())["uid_census"])
                self.assertIsNone(ar.read_uid_census(s))
                # ...so a new slot's uid check walks / itself (the disabled marker is never a census)
                if os.name != "nt":                         # a passwd database to check the uid against
                    import grp
                    import pwd
                    free = 59999 - 13
                    while True:                             # a uid no account or group has, so the walk runs
                        try:
                            pwd.getpwuid(free)
                        except KeyError:
                            try:
                                grp.getgrgid(free)
                            except KeyError:
                                break
                        free -= 1
                    walked = []
                    acc = ar.SystemAccounts(find=lambda *a, **k: walked.append(a[0]) or ([], "complete"),
                                            census=lambda: ar.read_uid_census(s))
                    acc.uid_taken(free)
                    self.assertEqual(("find", 1), (acc.cleared_by, len(walked)))
                # explicit true is the default, and flipping back to true walks and writes a usable census again
                ar.uid_census = lambda s: dict(census)
                cfg["helper"]["uid_census"] = True
                with open(p, "w") as h:
                    json.dump(cfg, h)
                self.assertTrue(ar.helper_settings(cfg)["uid_census"])
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(ar.OK, _load_bin().main(["--config", p, "helper", "scan"]))
                self.assertEqual("complete", json.loads(out.getvalue())["uid_census"]["status"])
                self.assertEqual({0, 1000}, ar.read_uid_census(s)["uids"])
                for bad in ("false", 0, None):
                    cfg["helper"]["uid_census"] = bad
                    with self.assertRaises(ar.Refused, msg=bad):
                        ar.helper_settings(cfg)
        finally:
            (ar.foreign_owned_system_files, ar.helper_check, ar.jit_idle_state, ar.prerequisites,
             ar.reap_idle_jit, ar.uid_census) = saved



class HttpsFetchTakesOnlyAStringTest(unittest.TestCase):
    """Daisy's B2 residual on 56e5b84f: _https_fetch follows GitHub's release redirect, so it must never carry a
    header. A Request built elsewhere (it could hold an Authorization) is refused before anything is opened."""

    def test_a_request_is_refused_before_any_network(self):
        import urllib.request
        from unittest import mock
        req = urllib.request.Request("https://example.invalid/x", headers={"Authorization": "Bearer t"})
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("opened")):
            with self.assertRaises(ar.Refused) as cm:
                next(ar._https_fetch(req))      # a generator: the guard runs at the first read
        self.assertEqual("bad-config", cm.exception.word)

    def test_a_non_https_string_is_still_refused(self):
        with self.assertRaises(ar.Refused):
            next(ar._https_fetch("http://example.invalid/x"))

if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(os.name == "nt", "a POSIX find stand-in")
class VanishedFilesTest(unittest.TestCase):
    """`find / -xdev` on a busy host exits 1 when a file goes between listing and visiting; that alone is not a
    failed scan. Anything else still is, and a timeout is still a timeout."""

    @unittest.skipUnless(sys.platform.startswith("linux"), "reads /proc")
    def test_an_interrupted_walk_is_killed_not_left_running(self):
        # Bosun D2 on bb541f3e: an error mid-walk (here a bad timeout makes the wait raise) kills the group
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = os.path.join(tmp, "pid")
            with self.assertRaises(TypeError):
                ar._bounded_find(["sh", "-c", 'echo $$ > "%s"; exec sleep 30' % pidfile, "sh"], timeout="soon")
            for _ in range(30):              # unkilled, sh writes it at once
                if os.path.exists(pidfile) and open(pidfile).read().strip():
                    break
                time.sleep(0.1)
            text = open(pidfile).read().strip() if os.path.exists(pidfile) else ""
            if not text:
                return                       # killed before sh could finish saying its pid: not left running
            pid = int(text)
            for _ in range(50):
                try:
                    with open("/proc/%d/stat" % pid) as h:
                        state = h.read().rsplit(")", 1)[1].split()[0]
                except OSError:
                    state = "gone"
                if state in ("gone", "Z", "X"):
                    break
                time.sleep(0.1)
            self.assertIn(state, ("gone", "Z", "X"))

    def fake(self, err, rc=1, out="", sleep=0):
        script = "%s printf '%%s' %s; printf '%%s' %s >&2; exit %d" % (
            "sleep %d;" % sleep if sleep else "", shlex.quote(out), shlex.quote(err), rc)
        return ["sh", "-c", script]

    def test_only_vanished_files_is_complete(self):
        vanished = "find: '/var/tmp/x1': No such file or directory\nfind: '/proc/77/fd': No such file or directory\n"
        self.assertEqual(([], "complete"), ar._bounded_find(self.fake(vanished), limit=0, vanish_ok=True))
        self.assertEqual(([], "failed"), ar._bounded_find(self.fake(vanished), limit=0))     # not asked: unchanged
        for err in ("find: '/root/x': Permission denied\n",
                    vanished + "find: '/srv': Input/output error\n",
                    "",
                    "something else\n"):
            self.assertEqual(([], "failed"), ar._bounded_find(self.fake(err), limit=0, vanish_ok=True), err)
        self.assertEqual(([], "failed"), ar._bounded_find(self.fake(vanished, rc=2), limit=0, vanish_ok=True))
        many = "find: '/x': No such file or directory\n" * 300
        self.assertEqual(([], "failed"), ar._bounded_find(self.fake(many), limit=0, vanish_ok=True))
        lines, status = ar._bounded_find(self.fake(vanished, out="/usr/local/x\n"), limit=0, vanish_ok=True)
        self.assertEqual("limit", status)                     # a hit is a hit
        self.assertEqual(([], "timeout"), ar._bounded_find(self.fake(vanished, sleep=5), limit=0, timeout=1,
                                                           vanish_ok=True))
        # the census folds `uid gid` lines into two sets, with the same vanished-files rule and its own timeout
        census_out = "0 0\n1000 1000\n1201 50\n0 0\n"
        self.assertEqual(({0, 1000, 1201}, {0, 50, 1000}, "complete"),
                         ar._census_find(self.fake(vanished, out=census_out), timeout=20))
        self.assertEqual("failed", ar._census_find(self.fake("find: '/r': Permission denied\n", out=census_out),
                                                   timeout=20)[2])
        self.assertEqual("failed", ar._census_find(self.fake("", rc=0, out="0 0\nnot a pair\n"), timeout=20)[2])
        self.assertEqual("timeout", ar._census_find(self.fake("", rc=0, out=census_out, sleep=5), timeout=1)[2])
        with tempfile.TemporaryDirectory() as tmp:
            s = ar.helper_settings(helper_cfg(tmp))
            s["uid_census_timeout"] = 1
            done = ar.uid_census(s, argv=self.fake("", rc=0, out=census_out), clock=lambda: 77)
            self.assertEqual((True, ["/"], True, [0, 1000, 1201], [0, 50, 1000], 77),
                             (done["complete"], done["roots"], done["xdev"], done["uids"], done["gids"],
                              done["finished_at"]))
            late = ar.uid_census(s, argv=self.fake("", rc=0, out=census_out, sleep=5))
            self.assertEqual((False, "timeout"), (late["complete"], late["reason"]))
            self.assertNotIn("uids", late)
            seen = []
            saved = ar._census_find
            ar._census_find = lambda argv, timeout: seen.append((argv, timeout)) or (set(), set(), "failed")
            try:
                s["uid_census_timeout"] = 4321
                self.assertFalse(ar.uid_census(s)["complete"])
            finally:
                ar._census_find = saved
            self.assertEqual([(["find", "/", "-xdev", "-printf", "%U %G\\n"], 4321)], seen)

    def test_the_uid_check_asks_for_it_and_a_timeout_still_refuses(self):
        asked = []

        def find(argv, limit, timeout, vanish_ok=False):
            asked.append(vanish_ok)
            return [], "complete"
        free = 59999 - 11
        try:
            import grp
            import pwd
        except ImportError:
            self.skipTest("no passwd database")
        while True:
            try:
                pwd.getpwuid(free)
            except KeyError:
                try:
                    grp.getgrgid(free)
                except KeyError:
                    break
            free -= 1
        self.assertFalse(ar.SystemAccounts(find=find).uid_taken(free))
        self.assertEqual([True], asked)
        with self.assertRaises(ar.Refused):
            ar.SystemAccounts(find=lambda *a, **k: ([], "timeout")).uid_taken(free)
