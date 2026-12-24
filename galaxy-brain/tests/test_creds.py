"""Tests for galaxybrain.creds — negative cases first, because the failures are unrevokable.

Every test runs inside its own `tempfile.mkdtemp()` with `FABRIC_STATE` pointed at it, and
`FABRIC_AGENT_CREDENTIALS` pointed at a fixture inside it (CONTRACT §0 rule 2). Nothing here
reads the developer's real `~/.claude/.credentials.json` and nothing writes `~/.fabric` or
`~/.cockpit` — a test that reads a live credentials file is one edit away from one that
writes it.

The last test is the one that matters most: two distinctive sentinels are planted where real
secrets would be, and no string this module returns or raises may contain either.
"""
from __future__ import annotations

import builtins
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

from galaxybrain import creds, secretstore

# Deliberately token-shaped, so a substring search for it is a search for the real thing.
CRED_SENTINEL = "sk-ant-oat01-FABRICSENTINEL-DO-NOT-LEAK-9f8e7d6c5b4a"
REFRESH_SENTINEL = "sk-ant-ort01-FABRICSENTINEL-REFRESH-1a2b3c4d5e6f"
ENV_SENTINEL = "CANARYVALUE-8bb1f2c3-never-leaves-runner-env"

# Wall clock at import, used by the "nothing in a real home was touched" guard below.
_STARTED = time.time()

# The real measured field, PROPOSALS §2.1 / CONTRACT §6: epoch MILLISECONDS.
MEASURED_REFRESH_MS = 1786264770702
MEASURED_REFRESH_S = 1786264770          # 2026-08-09 08:39:30 UTC


class CredsTestCase(unittest.TestCase):
    """Base: a private state dir, restored env, no real paths touched."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-creds-test-")
        self._env = dict(os.environ)
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        # Point agent-auth resolution at the tmpdir by default, so a bug that ignores an
        # explicit path still cannot reach a real credentials file. This is ALSO what stops
        # every test in this file from probing alice's real Keychain: with the path named,
        # `keychain_credentials_present` refuses to run `security` at all.
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "absent.json")
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        self._patched = []
        # tempfile directories in this harness inherit the Codex sandbox groups. Those are
        # intentionally rejected by the production ACL checker, while these tests exercise
        # parsing and whitelist semantics. ACL behavior has its own injected tests below.
        if os.name == "nt":
            self.patch(creds, "_windows_acl_private", lambda path: True)

    def tearDown(self):
        for holder, name, original in reversed(self._patched):
            setattr(holder, name, original)
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def patch(self, holder, name, value):
        """Replace an attribute for one test, restored in tearDown."""
        self._patched.append((holder, name, getattr(holder, name)))
        setattr(holder, name, value)

    # --- fixtures -----------------------------------------------------------------

    def write_env_file(self, text, mode=0o600):
        path = os.path.join(self.tmp, "runner.env")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(path, mode)
        return path

    def write_creds(self, expires_ms=None, refresh_ms=None, subscription="max",
                    name="creds.json", body=None):
        path = os.path.join(self.tmp, name)
        if body is None:
            rec = {"accessToken": CRED_SENTINEL, "refreshToken": REFRESH_SENTINEL,
                   "scopes": ["user:inference", "user:profile"],
                   "subscriptionType": subscription, "rateLimitTier": "default_max"}
            if expires_ms is not None:
                rec["expiresAt"] = expires_ms
            if refresh_ms is not None:
                rec["refreshTokenExpiresAt"] = refresh_ms
            body = json.dumps({"claudeAiOauth": rec})
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(path, 0o600)
        os.environ["FABRIC_AGENT_CREDENTIALS"] = path
        return path


class TestWindowsAclProbe(unittest.TestCase):
    def result(self, code):
        return type("Result", (), {"returncode": code})()

    def test_only_zero_from_the_native_acl_query_is_private(self):
        self.assertTrue(creds._windows_acl_private(
            r"C:\state\runner.env", runner=lambda *args, **kwargs: self.result(0)))
        self.assertFalse(creds._windows_acl_private(
            r"C:\state\runner.env", runner=lambda *args, **kwargs: self.result(2)))

    def test_acl_query_inspects_metadata_without_file_contents(self):
        seen = {}
        def run(argv, **kwargs):
            seen["argv"] = argv
            seen["kwargs"] = kwargs
            return self.result(0)
        self.assertTrue(creds._windows_acl_private(r"C:\state\runner.env", runner=run))
        command = " ".join(seen["argv"])
        self.assertIn("Get-Acl", command)
        self.assertIn("runner.env", command)
        self.assertEqual(subprocess.DEVNULL, seen["kwargs"]["stdout"])

    def test_acl_query_fails_closed_when_powershell_cannot_run(self):
        def broken(*args, **kwargs):
            raise OSError("missing")
        self.assertFalse(creds._windows_acl_private(r"C:\state\runner.env", runner=broken))


class TestRunnerEnvRefusal(CredsTestCase):
    """Negative case first: a credential file with the wrong mode is not read at all."""

    @unittest.skipIf(os.name == "nt", "POSIX mode bits")
    def test_0644_is_refused_and_error_names_the_mode_only(self):
        self.write_env_file("SECRET_TOKEN={0}\n".format(ENV_SENTINEL), mode=0o644)
        with self.assertRaises(creds.InsecureCredentialFile) as ctx:
            creds.read_runner_env()
        msg = str(ctx.exception)
        self.assertIn("0644", msg)
        self.assertIn("0600", msg)
        self.assertNotIn(ENV_SENTINEL, msg)
        self.assertNotIn("SECRET_TOKEN", msg)   # not even the key, let alone the value
        self.assertEqual(ctx.exception.mode, 0o644)

    @unittest.skipIf(os.name == "nt", "POSIX mode bits")
    def test_group_readable_0640_is_also_refused(self):
        self.write_env_file("A=1\n", mode=0o640)
        with self.assertRaises(creds.InsecureCredentialFile):
            creds.read_runner_env()

    @unittest.skipIf(os.name == "nt", "POSIX mode bits")
    def test_world_writable_0666_is_refused(self):
        self.write_env_file("A=1\n", mode=0o666)
        with self.assertRaises(creds.InsecureCredentialFile):
            creds.read_runner_env()

    @unittest.skipIf(os.name == "nt", "POSIX mode bits")
    def test_env_for_propagates_the_refusal_rather_than_returning_empty(self):
        # The dangerous failure would be treating an insecure file as "no credentials" and
        # then refusing the job for the wrong reason. It must surface as the mode problem.
        self.write_env_file("A={0}\n".format(ENV_SENTINEL), mode=0o644)
        with self.assertRaises(creds.InsecureCredentialFile):
            creds.env_for(["A"])

    def test_0600_is_accepted(self):
        self.write_env_file("A=1\n", mode=0o600)
        self.assertEqual(creds.read_runner_env(), {"A": "1"})

    def test_absent_file_is_empty_not_an_error(self):
        self.assertEqual(creds.read_runner_env(), {})


class TestEnvForWhitelist(CredsTestCase):
    """`needs:` is a whitelist. Undeclared names must be ABSENT, not empty."""

    def setUp(self):
        CredsTestCase.setUp(self)
        self.write_env_file(
            "A=alpha\nB=bravo\nC={0}\n".format(ENV_SENTINEL))

    def test_only_the_requested_name_is_returned(self):
        got = creds.env_for(["A"])
        self.assertEqual(got, {"A": "alpha"})
        self.assertNotIn("B", got)
        self.assertNotIn("C", got)
        self.assertEqual(sorted(got.keys()), ["A"])

    def test_undeclared_values_appear_nowhere_in_the_result(self):
        got = creds.env_for(["A"])
        self.assertNotIn(ENV_SENTINEL, repr(got))
        self.assertNotIn("bravo", repr(got))

    def test_empty_needs_returns_empty_mapping(self):
        self.assertEqual(creds.env_for([]), {})
        self.assertEqual(creds.env_for(None), {})

    def test_multiple_names(self):
        self.assertEqual(creds.env_for(["A", "B"]), {"A": "alpha", "B": "bravo"})

    def test_missing_name_raises_with_the_name_and_no_value(self):
        with self.assertRaises(creds.MissingCredential) as ctx:
            creds.env_for(["A", "NOPE"])
        msg = str(ctx.exception)
        self.assertIn("NOPE", msg)
        self.assertNotIn(ENV_SENTINEL, msg)
        self.assertNotIn("alpha", msg)
        self.assertNotIn("bravo", msg)
        self.assertEqual(ctx.exception.name, "NOPE")

    def test_missing_credential_is_a_credential_error(self):
        self.assertTrue(issubclass(creds.MissingCredential, creds.CredentialError))

    def test_runner_env_beats_base_env(self):
        # What alice provisioned wins over whatever the daemon happens to be holding.
        got = creds.env_for(["A"], {"A": "from-base"})
        self.assertEqual(got, {"A": "alpha"})

    def test_base_env_can_satisfy_a_name_the_file_lacks(self):
        got = creds.env_for(["D"], {"D": "from-base", "UNRELATED": ENV_SENTINEL})
        self.assertEqual(got, {"D": "from-base"})
        self.assertNotIn("UNRELATED", got)

    def test_lowercase_or_malformed_name_is_rejected_by_shape(self):
        for bad in ["lower", "1LEADING", "HAS-DASH", ""]:
            with self.assertRaises(creds.CredentialError):
                creds.env_for([bad])

    def test_result_is_a_fresh_mapping(self):
        first = creds.env_for(["A"])
        first["A"] = "mutated"
        self.assertEqual(creds.env_for(["A"]), {"A": "alpha"})


class TestEnvForSecretStore(CredsTestCase):
    """The store answers only a caller that names a project the secret is exposed to (H13)."""

    STORED = "STORESENTINEL-77aa55cc"

    def setUp(self):
        CredsTestCase.setUp(self)
        secretstore.put("cartesia-api-key", (self.STORED + "\n").encode("ascii"))

    def missing(self, **kw):
        with self.assertRaises(creds.MissingCredential) as ctx:
            creds.env_for(["CARTESIA_API_KEY"], **kw)
        self.assertNotIn(self.STORED, str(ctx.exception))

    def test_exposed_to_the_job_project_is_found(self):
        secretstore.expose("cartesia-api-key", ["alpha"])
        self.assertEqual(creds.env_for(["CARTESIA_API_KEY"], project="alpha"),
                         {"CARTESIA_API_KEY": self.STORED})

    def test_star_exposes_to_any_project(self):
        secretstore.expose("cartesia-api-key", ["*"])
        self.assertEqual(creds.env_for(["CARTESIA_API_KEY"], project="zeta"),
                         {"CARTESIA_API_KEY": self.STORED})

    def test_no_expose_file_is_missing(self):
        self.missing(project="alpha")

    def test_unlisted_project_is_missing(self):
        secretstore.expose("cartesia-api-key", ["alpha"])
        self.missing(project="beta")
        self.missing(project="alph")

    def test_no_label_is_missing_even_when_exposed_to_all(self):
        secretstore.expose("cartesia-api-key", ["*"])
        self.missing()
        self.missing(project="")

    def test_a_loose_expose_file_exposes_nothing(self):
        if os.name == "nt":
            self.skipTest("POSIX mode bits")
        secretstore.expose("cartesia-api-key", ["alpha"])
        os.chmod(os.path.join(self.tmp, "secrets", "cartesia-api-key.expose"), 0o644)
        self.missing(project="alpha")

    def test_runner_env_wins(self):
        self.write_env_file("CARTESIA_API_KEY=from-runner-env\n")
        secretstore.expose("cartesia-api-key", ["*"])
        self.assertEqual(creds.env_for(["CARTESIA_API_KEY"], project="alpha"),
                         {"CARTESIA_API_KEY": "from-runner-env"})

    def test_two_secrets_answering_one_name_are_refused(self):
        secretstore.put("cartesia.api.key", b"other")
        secretstore.expose("cartesia-api-key", ["*"])
        secretstore.expose("cartesia.api.key", ["*"])
        with self.assertRaises(creds.CredentialError) as ctx:
            creds.env_for(["CARTESIA_API_KEY"], project="alpha")
        self.assertNotIn(self.STORED, str(ctx.exception))


class TestEnvParsing(CredsTestCase):
    """No shell evaluation, but the shapes a human actually writes must parse."""

    def test_comments_blanks_export_and_quotes(self):
        self.write_env_file(
            "# a comment about the token below\n"
            "\n"
            "   \n"
            "PLAIN=plainvalue\n"
            "export EXPORTED=exportedvalue\n"
            "  export SPACED = spacedvalue \n"
            'DQUOTED="double value with spaces"\n'
            "SQUOTED='single value'\n"
            "EMPTY=\n"
            "# trailing comment\n")
        got = creds.read_runner_env()
        self.assertEqual(got["PLAIN"], "plainvalue")
        self.assertEqual(got["EXPORTED"], "exportedvalue")
        self.assertEqual(got["SPACED"], "spacedvalue")
        self.assertEqual(got["DQUOTED"], "double value with spaces")
        self.assertEqual(got["SQUOTED"], "single value")
        self.assertEqual(got["EMPTY"], "")

    def test_no_shell_evaluation_of_any_kind(self):
        self.write_env_file(
            "LITERAL_DOLLAR=$HOME/not-expanded\n"
            "COMMAND_SUB=$(id -u)\n"
            "BACKTICK=`id -u`\n"
            "SEMI=a;b\n")
        got = creds.read_runner_env()
        self.assertEqual(got["LITERAL_DOLLAR"], "$HOME/not-expanded")
        self.assertEqual(got["COMMAND_SUB"], "$(id -u)")
        self.assertEqual(got["BACKTICK"], "`id -u`")
        self.assertEqual(got["SEMI"], "a;b")

    def test_value_containing_equals_and_hash_survives_whole(self):
        # A base64 token ends in '='; truncating at a '#' would silently corrupt a secret.
        self.write_env_file("TOKEN=abc=def==\nHASHY=pa#ssword\n")
        got = creds.read_runner_env()
        self.assertEqual(got["TOKEN"], "abc=def==")
        self.assertEqual(got["HASHY"], "pa#ssword")

    def test_malformed_lines_are_skipped_not_raised(self):
        self.write_env_file("GOOD=1\nthis line has no equals sign\n=novalue\n9BAD=x\nALSO=2\n")
        self.assertEqual(creds.read_runner_env(), {"GOOD": "1", "ALSO": "2"})

    def test_later_line_wins(self):
        self.write_env_file("K=first\nK=second\n")
        self.assertEqual(creds.read_runner_env()["K"], "second")

    def test_explicit_path_argument(self):
        p = os.path.join(self.tmp, "other.env")
        with open(p, "w", encoding="utf-8") as f:
            f.write("OTHER=yes\n")
        os.chmod(p, 0o600)
        self.assertEqual(creds.read_runner_env(p), {"OTHER": "yes"})

    def test_runner_env_path_is_under_state_home(self):
        self.assertEqual(creds.runner_env_path(), os.path.join(self.tmp, "runner.env"))


class TestAgentAuthExpiry(CredsTestCase):
    """Timestamps only, milliseconds converted, never a token."""

    def test_measured_millisecond_value_converts_to_2026_08_09(self):
        self.write_creds(expires_ms=1786000000000, refresh_ms=MEASURED_REFRESH_MS)
        info = creds.agent_auth_expiry()
        self.assertTrue(info["present"])
        self.assertEqual(info["refresh_expires_at"], MEASURED_REFRESH_S)
        self.assertEqual(
            time.strftime("%Y-%m-%d", time.gmtime(info["refresh_expires_at"])), "2026-08-09")

    def test_returns_exactly_the_seven_documented_keys(self):
        """The shape grew by three when §16.13 replaced the boolean with a named state.

        `state` and `source` are the ruling ("which state, and how was it determined"); `path`
        is here because `auth_ok_from_health` is pure and must be able to name the file a human
        has to fix on a machine it cannot read.
        """
        self.write_creds(expires_ms=1786000000000, refresh_ms=MEASURED_REFRESH_MS)
        info = creds.agent_auth_expiry()
        self.assertEqual(sorted(info.keys()),
                         ["expires_at", "path", "present", "refresh_expires_at", "source",
                          "state", "subscription"])
        self.assertEqual(info["subscription"], "max")
        self.assertEqual(creds.SOURCE_FILE, info["source"])

    def test_never_returns_a_token_even_truncated_or_measured(self):
        self.write_creds(expires_ms=1786000000000, refresh_ms=MEASURED_REFRESH_MS)
        info = creds.agent_auth_expiry()
        # `path` is swept separately and excluded from the length assertion below: it is a
        # mkdtemp path, so its random component could contain the digits of a secret's length
        # by chance, and a flaky sentinel test is a sentinel test that gets deleted.
        self.assertEqual(os.environ["FABRIC_AGENT_CREDENTIALS"], info["path"])
        scrubbed = dict(info)
        scrubbed.pop("path")
        blob = repr(scrubbed)
        for text in (blob, repr(info["path"])):
            self.assertNotIn(CRED_SENTINEL, text)
            self.assertNotIn(REFRESH_SENTINEL, text)
            self.assertNotIn(CRED_SENTINEL[:12], text)      # not even truncated
            self.assertNotIn("accessToken", text)
            self.assertNotIn("refreshToken", text)
        self.assertNotIn(str(len(CRED_SENTINEL)), blob)      # not even a length

    def test_absent_file(self):
        p = os.path.join(self.tmp, "nope.json")
        os.environ["FABRIC_AGENT_CREDENTIALS"] = p
        self.assertEqual(creds.agent_auth_expiry(),
                         {"present": False, "expires_at": None,
                          "refresh_expires_at": None, "subscription": "",
                          "state": creds.STATE_ABSENT, "source": creds.SOURCE_NONE,
                          "path": p})

    def test_malformed_json_is_absent_not_an_exception(self):
        self.write_creds(body="{not json at all,,,")
        self.assertFalse(creds.agent_auth_expiry()["present"])

    def test_json_that_is_not_an_object(self):
        self.write_creds(body='["a list"]')
        self.assertFalse(creds.agent_auth_expiry()["present"])

    def test_missing_keys_are_none_not_an_exception(self):
        self.write_creds(body=json.dumps({"claudeAiOauth": {"accessToken": CRED_SENTINEL}}))
        info = creds.agent_auth_expiry()
        self.assertTrue(info["present"])
        self.assertIsNone(info["expires_at"])
        self.assertIsNone(info["refresh_expires_at"])
        self.assertEqual(info["subscription"], "")

    def test_missing_wrapper_key(self):
        self.write_creds(body=json.dumps({"somethingElse": {}}))
        self.assertFalse(creds.agent_auth_expiry()["present"])

    def test_hoisted_record_without_the_wrapper_is_tolerated(self):
        self.write_creds(body=json.dumps({"expiresAt": MEASURED_REFRESH_MS,
                                          "refreshTokenExpiresAt": MEASURED_REFRESH_MS,
                                          "accessToken": CRED_SENTINEL}))
        info = creds.agent_auth_expiry()
        self.assertTrue(info["present"])
        self.assertEqual(info["expires_at"], MEASURED_REFRESH_S)

    @unittest.skipIf(os.name == "nt", "POSIX mode bits")
    def test_unreadable_file_is_absent_not_an_exception(self):
        p = self.write_creds(expires_ms=MEASURED_REFRESH_MS, refresh_ms=MEASURED_REFRESH_MS)
        os.chmod(p, 0o000)
        try:
            info = creds.agent_auth_expiry()
        finally:
            os.chmod(p, 0o600)
        if getattr(os, "geteuid", lambda: 1)() == 0:
            self.skipTest("root reads anything; the unreadable branch is untestable as root")
        self.assertFalse(info["present"])

    def test_junk_timestamp_types_do_not_crash(self):
        self.write_creds(body=json.dumps({"claudeAiOauth": {
            "expiresAt": "not a number", "refreshTokenExpiresAt": None,
            "subscriptionType": 7}}))
        info = creds.agent_auth_expiry()
        self.assertTrue(info["present"])
        self.assertIsNone(info["expires_at"])
        self.assertIsNone(info["refresh_expires_at"])
        self.assertEqual(info["subscription"], "")

    def test_seconds_are_left_alone(self):
        # Defensive branch: if the CLI ever writes seconds, do not divide again.
        self.write_creds(body=json.dumps({"claudeAiOauth": {
            "expiresAt": MEASURED_REFRESH_S, "refreshTokenExpiresAt": MEASURED_REFRESH_S}}))
        self.assertEqual(creds.agent_auth_expiry()["expires_at"], MEASURED_REFRESH_S)

    def test_explicit_path_beats_the_environment(self):
        good = self.write_creds(expires_ms=MEASURED_REFRESH_MS, refresh_ms=MEASURED_REFRESH_MS,
                                name="explicit.json")
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "nope.json")
        self.assertTrue(creds.agent_auth_expiry(good)["present"])

    def test_default_path_never_resolves_to_a_real_home_file_in_tests(self):
        # Guards the guard: if this ever pointed at ~/.claude, every test above would be
        # reading alice's live credentials.
        self.assertTrue(creds.agent_credentials_path().startswith(self.tmp))


class TestAgentAuthOkFor(CredsTestCase):
    """The placement gate. Measured motivation: host-a's refresh token died 2026-08-09."""

    NOW = MEASURED_REFRESH_S + 8 * 86400          # 2026-08-17, the day of measurement

    def test_the_measured_host_a_state_is_refused_and_names_the_date(self):
        self.write_creds(expires_ms=1785000000000, refresh_ms=MEASURED_REFRESH_MS)
        ok, reason = creds.agent_auth_ok_for(3600, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("2026-08-09", reason)
        self.assertIn("expired", reason)
        self.assertIn("claude", reason)
        self.assertNotIn(CRED_SENTINEL, reason)
        self.assertNotIn(REFRESH_SENTINEL, reason)

    def test_healthy_credentials_are_ok(self):
        self.write_creds(expires_ms=(self.NOW + 7200) * 1000,
                         refresh_ms=(self.NOW + 60 * 86400) * 1000)
        ok, reason = creds.agent_auth_ok_for(3600, now=self.NOW)
        self.assertTrue(ok)
        self.assertTrue(reason)

    def test_absent_file_is_not_ok_with_an_actionable_reason(self):
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "nope.json")
        ok, reason = creds.agent_auth_ok_for(60, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("claude", reason)
        self.assertIn("log in", reason)
        self.assertIn("nope.json", reason)      # names WHICH file a human must create

    def test_refresh_expiring_inside_the_timeout_is_refused_naming_the_timeout(self):
        self.write_creds(expires_ms=(self.NOW + 300) * 1000,
                         refresh_ms=(self.NOW + 1800) * 1000)
        ok, reason = creds.agent_auth_ok_for(3600, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("3600", reason)
        self.assertIn("timeout", reason)

    def test_refresh_outliving_the_timeout_by_a_margin_is_ok(self):
        self.write_creds(expires_ms=(self.NOW + 300) * 1000,
                         refresh_ms=(self.NOW + 7200) * 1000)
        self.assertTrue(creds.agent_auth_ok_for(3600, now=self.NOW)[0])

    def test_expired_access_token_with_healthy_refresh_is_ok(self):
        # The CLI refreshes itself; refusing on this would refuse every healthy runner hourly.
        self.write_creds(expires_ms=(self.NOW - 600) * 1000,
                         refresh_ms=(self.NOW + 60 * 86400) * 1000)
        ok, reason = creds.agent_auth_ok_for(3600, now=self.NOW)
        self.assertTrue(ok)
        self.assertIn("refresh", reason)

    def test_access_token_expiring_inside_timeout_with_healthy_refresh_is_ok(self):
        self.write_creds(expires_ms=(self.NOW + 60) * 1000,
                         refresh_ms=(self.NOW + 60 * 86400) * 1000)
        self.assertTrue(creds.agent_auth_ok_for(3600, now=self.NOW)[0])

    def test_no_timestamps_at_all_is_refused(self):
        self.write_creds(body=json.dumps({"claudeAiOauth": {"accessToken": CRED_SENTINEL}}))
        ok, reason = creds.agent_auth_ok_for(600, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("cannot be verified", reason)
        self.assertNotIn(CRED_SENTINEL, reason)

    def test_no_refresh_expiry_recorded_is_judged_strictly_on_the_access_token(self):
        self.write_creds(body=json.dumps({"claudeAiOauth": {
            "accessToken": CRED_SENTINEL, "expiresAt": (self.NOW + 600) * 1000}}))
        ok, reason = creds.agent_auth_ok_for(3600, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("no refresh expiry", reason)
        ok2, _ = creds.agent_auth_ok_for(60, now=self.NOW)
        self.assertTrue(ok2)

    def test_expired_access_and_no_refresh_expiry_is_refused(self):
        # The token material is part of the fixture's meaning, not decoration: an expiry beside
        # an EMPTY token is `unverifiable`, not `verified-expired` (measured on host-a
        # 2026-08-17 — see `creds._has_token_material`). This test is about a real record whose
        # access token has genuinely expired, so the record must actually carry one.
        self.write_creds(body=json.dumps({"claudeAiOauth": {
            "accessToken": CRED_SENTINEL, "refreshToken": REFRESH_SENTINEL,
            "expiresAt": (self.NOW - 60) * 1000}}))
        ok, reason = creds.agent_auth_ok_for(60, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("expired", reason)

    def test_zero_and_junk_timeouts_do_not_crash(self):
        self.write_creds(expires_ms=(self.NOW + 7200) * 1000,
                         refresh_ms=(self.NOW + 60 * 86400) * 1000)
        for t in [0, -5, "600", None]:
            ok, reason = creds.agent_auth_ok_for(t, now=self.NOW)
            self.assertTrue(ok, reason)

    def test_now_defaults_to_wall_clock_without_crashing(self):
        self.write_creds(expires_ms=1000, refresh_ms=1000)      # long dead in any timezone
        ok, reason = creds.agent_auth_ok_for(60)
        self.assertFalse(ok)
        self.assertIn("expired", reason)


class TestTheThreeStates(CredsTestCase):
    """CONTRACT §16.13: three states, not two — each reached deliberately.

    The measured problem this exists for: on this Mac `~/.claude/.credentials.json` does not
    exist while the Keychain item does, so a file-only reader called a fully logged-in machine
    "not present" and the placement gate would have refused every job on the conductor's own
    box. A boolean cannot express that, so the state is named and so is how it was determined.
    """

    NOW = MEASURED_REFRESH_S + 8 * 86400          # 2026-08-17, the day of measurement

    def absent_path(self):
        p = os.path.join(self.tmp, "nope.json")
        os.environ["FABRIC_AGENT_CREDENTIALS"] = p
        return p

    def test_verified_ok_is_read_from_a_file_with_a_live_expiry(self):
        self.write_creds(expires_ms=(self.NOW + 3600) * 1000,
                         refresh_ms=(self.NOW + 60 * 86400) * 1000)
        info = creds.agent_auth_expiry(now=self.NOW)
        self.assertEqual(creds.STATE_VERIFIED_OK, info["state"])
        self.assertEqual(creds.SOURCE_FILE, info["source"])
        self.assertTrue(info["present"])
        ok, reason = creds.auth_ok_from_health(info, 3600, now=self.NOW)
        self.assertTrue(ok, reason)

    def test_the_measured_linux_fixture_is_verified_expired_and_names_2026_08_09(self):
        """The one that started all of this: host-a's refresh token, verbatim.

        `refreshTokenExpiresAt: 1786264770702` is the value read off that machine on
        2026-08-17. It is epoch MILLISECONDS; read as seconds it lands in the year 58585 and
        the gate cheerfully approves the exact dead credential it exists to catch.
        """
        self.write_creds(expires_ms=1785000000000, refresh_ms=MEASURED_REFRESH_MS)
        info = creds.agent_auth_expiry(now=self.NOW)
        self.assertEqual(creds.STATE_VERIFIED_EXPIRED, info["state"])
        self.assertEqual(creds.SOURCE_FILE, info["source"])
        self.assertEqual(MEASURED_REFRESH_S, info["refresh_expires_at"])
        ok, reason = creds.auth_ok_from_health(info, 3600, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("2026-08-09", reason)
        self.assertIn("expired", reason)
        self.assertIn("claude", reason)
        self.assertNotIn(CRED_SENTINEL, reason)
        self.assertNotIn(REFRESH_SENTINEL, reason)

    def test_darwin_with_a_keychain_item_is_unverifiable_and_placement_is_permitted(self):
        """§16.13's whole point: presence provable, expiry not, and the job still places.

        The `security` call is stubbed — no test in this repository touches alice's real
        Keychain — and the stub returns exit 0, which is the only signal the real probe reads.
        """
        self.absent_path()
        info = creds.agent_auth_expiry(now=self.NOW, keychain=lambda: True)
        self.assertEqual(creds.STATE_UNVERIFIABLE, info["state"])
        self.assertEqual(creds.SOURCE_KEYCHAIN, info["source"])
        self.assertTrue(info["present"])            # presence IS provable
        self.assertIsNone(info["expires_at"])       # the expiry is NOT
        self.assertIsNone(info["refresh_expires_at"])

        for timeout_s in (60, 3600, 86400):
            ok, reason = creds.auth_ok_from_health(info, timeout_s, now=self.NOW)
            self.assertTrue(ok, "unverifiable must PERMIT placement (§16.13): %s" % reason)
            self.assertIn("UNVERIFIABLE", reason)               # the reason is recorded
            self.assertIn(creds.SOURCE_KEYCHAIN, reason)        # ...and says how it was reached
            self.assertIn("§16.13", reason)

    def test_absent_everywhere_is_a_refusal_with_an_actionable_reason(self):
        p = self.absent_path()
        info = creds.agent_auth_expiry(now=self.NOW, keychain=lambda: False)
        self.assertEqual(creds.STATE_ABSENT, info["state"])
        self.assertEqual(creds.SOURCE_NONE, info["source"])
        self.assertFalse(info["present"])
        ok, reason = creds.auth_ok_from_health(info, 3600, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn(p, reason)            # WHICH file a human must create
        self.assertIn("claude", reason)
        self.assertIn("log in", reason)

    def test_absent_stays_distinct_from_unverifiable(self):
        """§16.13 says so explicitly, and the two have opposite consequences."""
        self.absent_path()
        absent = creds.agent_auth_expiry(now=self.NOW, keychain=lambda: False)
        unverifiable = creds.agent_auth_expiry(now=self.NOW, keychain=lambda: True)
        self.assertNotEqual(absent["state"], unverifiable["state"])
        self.assertFalse(creds.auth_ok_from_health(absent, 60, now=self.NOW)[0])
        self.assertTrue(creds.auth_ok_from_health(unverifiable, 60, now=self.NOW)[0])

    def test_a_record_with_no_timestamps_is_malformed_and_still_refused(self):
        """Not folded into `unverifiable`, because `unverifiable` permits.

        A Keychain is a supported configuration; a credentials record with no expiry in it is a
        fault with a fix. Folding them together would silently convert this refusal into a pass.
        """
        self.write_creds(body=json.dumps({"claudeAiOauth": {"accessToken": CRED_SENTINEL}}))
        info = creds.agent_auth_expiry(now=self.NOW)
        self.assertEqual(creds.STATE_MALFORMED, info["state"])
        self.assertTrue(info["present"])
        ok, reason = creds.auth_ok_from_health(info, 600, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("cannot be verified", reason)
        self.assertNotIn(CRED_SENTINEL, reason)

    @unittest.skipIf(os.name == "nt", "POSIX mode bits")
    def test_an_unreadable_file_falls_through_to_the_keychain(self):
        """"The file is not there" and "the file is unreadable" are the same evidence.

        Neither rules out the Keychain holding the record, so neither may hard-code `absent`.
        """
        p = self.write_creds(expires_ms=MEASURED_REFRESH_MS, refresh_ms=MEASURED_REFRESH_MS)
        os.chmod(p, 0o000)
        try:
            info = creds.agent_auth_expiry(now=self.NOW, keychain=lambda: True)
        finally:
            os.chmod(p, 0o600)
        if getattr(os, "geteuid", lambda: 1)() == 0:
            self.skipTest("root reads anything; the unreadable branch is untestable as root")
        self.assertEqual(creds.STATE_UNVERIFIABLE, info["state"])

    def test_every_state_is_one_of_the_declared_ones(self):
        """A state nobody declared is a state no consumer can branch on."""
        self.absent_path()
        seen = {creds.agent_auth_expiry(now=self.NOW, keychain=lambda: False)["state"],
                creds.agent_auth_expiry(now=self.NOW, keychain=lambda: True)["state"]}
        self.write_creds(expires_ms=(self.NOW + 99999) * 1000,
                         refresh_ms=(self.NOW + 99999) * 1000)
        seen.add(creds.agent_auth_expiry(now=self.NOW)["state"])
        self.write_creds(expires_ms=1000, refresh_ms=1000, name="dead.json")
        seen.add(creds.agent_auth_expiry(now=self.NOW)["state"])
        # `malformed` means "a record carrying a credential, with no usable expiry" — so it
        # needs token material. An empty record with no timestamps is `unverifiable` instead
        # (the measured host-a shape), which is asserted separately below.
        self.write_creds(body=json.dumps({"claudeAiOauth": {
            "accessToken": CRED_SENTINEL}}), name="empty.json")
        seen.add(creds.agent_auth_expiry(now=self.NOW)["state"])
        self.assertEqual(set(creds.ALL_STATES), seen)
        self.assertEqual((creds.STATE_VERIFIED_OK, creds.STATE_UNVERIFIABLE),
                         creds.PLACEMENT_PERMITTED_STATES)

    def test_an_emptied_record_is_unverifiable_not_expired(self):
        """The measured host-a shape, 2026-08-17 — and the correction it forced.

        The file on that machine held `accessToken: ""`, `refreshToken: ""`, `expiresAt: 0`, and
        a `refreshTokenExpiresAt` eight days in the past. The original reading of this repo
        concluded from that timestamp alone that the machine "cannot run `claude -p` at all".
        It was wrong: two `claude` processes were running on that box at the moment of the
        re-probe, and alice reported login working.

        The timestamp was real; the inference was not. A past expiry beside an EMPTY token
        describes a token that is no longer in the file, so it is not evidence about whether the
        CLI can authenticate. Classifying it `verified-expired` refused placement on a working
        machine — the same false refusal this module already rejects for darwin.
        """
        self.write_creds(body=json.dumps({"claudeAiOauth": {
            "accessToken": "", "refreshToken": "", "expiresAt": 0,
            "refreshTokenExpiresAt": 1786264770702,      # 2026-08-09, genuinely past
            "subscriptionType": "max", "rateLimitTier": "default_claude_max_20x"}}),
            name="host_a_measured.json")
        info = creds.agent_auth_expiry(now=self.NOW)
        self.assertEqual(creds.STATE_UNVERIFIABLE, info["state"])
        self.assertTrue(info["present"], "the file exists and was read")
        ok, reason = creds.auth_ok_from_health(info, 3600, now=self.NOW)
        self.assertTrue(ok, "placement must NOT be refused on this shape: %s" % reason)
        self.assertIn("unverifiable", reason.lower())
        self.assertIn("credentials-file", reason,
                      "the source is the file — we read it, it just is not carrying the "
                      "credential; saying 'keychain' here would be a different claim")

        # And the contrast that keeps the check meaningful: the SAME past timestamp with real
        # token material still refuses. The fix narrowed the claim; it did not remove it.
        self.write_creds(expires_ms=1000, refresh_ms=1786264770702, name="really_dead.json")
        dead = creds.agent_auth_expiry(now=self.NOW)
        self.assertEqual(creds.STATE_VERIFIED_EXPIRED, dead["state"])
        self.assertFalse(creds.auth_ok_from_health(dead, 3600, now=self.NOW)[0])


class TestKeychainPresenceProbe(CredsTestCase):
    """The darwin presence probe: exit status only, no `-w`, and never the real Keychain.

    Every test here either injects a probe or stubs `subprocess.Popen`, so `security` is never
    actually run against alice's login keychain — and `platform_name` is injected so the
    assertions mean the same thing on host-a (linux) as on this Mac.
    """

    def test_exit_zero_on_darwin_means_present(self):
        seen = []

        def probe(service):
            seen.append(service)
            return 0

        self.assertTrue(creds.keychain_credentials_present(probe=probe,
                                                           platform_name="darwin"))
        self.assertEqual([creds.KEYCHAIN_SERVICE], seen)

    def test_a_nonzero_exit_means_absent(self):
        for status in (1, 44, 128, None):
            self.assertFalse(creds.keychain_credentials_present(
                probe=lambda service: status, platform_name="darwin"),
                "exit %r must not read as present" % (status,))

    def test_no_probe_runs_off_darwin(self):
        def explode(service):
            raise AssertionError("there is no Keychain on linux; nothing may be run")

        for plat in ("linux", "linux2", "win32", "freebsd13"):
            self.assertFalse(creds.keychain_credentials_present(probe=explode,
                                                               platform_name=plat))

    def test_a_named_credentials_path_suppresses_the_real_probe(self):
        """The guard that keeps every test in this repository off the real Keychain.

        `FABRIC_AGENT_CREDENTIALS` is set for every test here, so the real `security` call must
        never be reached; this asserts it by making the reach itself an error.
        """
        def explode(service, timeout_s=None):
            raise AssertionError("a named credentials path must suppress the real probe")

        self.patch(creds, "_security_exit_status", explode)
        self.assertTrue(creds.credentials_path_was_named())
        self.assertFalse(creds.keychain_credentials_present(platform_name="darwin"))

        os.environ.pop("FABRIC_AGENT_CREDENTIALS")
        os.environ["CLAUDE_CONFIG_DIR"] = self.tmp
        self.assertTrue(creds.credentials_path_was_named())
        self.assertFalse(creds.keychain_credentials_present(platform_name="darwin"))

    def test_the_probe_never_passes_dash_w_and_captures_no_output(self):
        """`-w` is the flag that would print the secret. Its absence is the invariant."""
        recorded = {}

        class FakePopen(object):
            def __init__(self, argv, **kwargs):
                recorded["argv"] = list(argv)
                recorded["kwargs"] = dict(kwargs)

            def wait(self, timeout=None):
                return 0

        self.patch(subprocess, "Popen", FakePopen)
        self.assertEqual(0, creds._security_exit_status(creds.KEYCHAIN_SERVICE))
        argv = recorded["argv"]
        self.assertNotIn("-w", argv)
        self.assertEqual(["find-generic-password", "-s", creds.KEYCHAIN_SERVICE], argv[1:])
        self.assertTrue(argv[0].endswith("security"))
        # Nothing is captured: captured output is where an account name (or worse) ends up.
        self.assertEqual(subprocess.DEVNULL, recorded["kwargs"]["stdout"])
        self.assertEqual(subprocess.DEVNULL, recorded["kwargs"]["stderr"])
        self.assertEqual(subprocess.DEVNULL, recorded["kwargs"]["stdin"])

    def test_a_probe_that_cannot_run_is_absence_not_an_exception(self):
        def boom(argv, **kwargs):
            raise OSError(2, "no such file")

        self.patch(subprocess, "Popen", boom)
        self.assertIsNone(creds._security_exit_status(creds.KEYCHAIN_SERVICE))

    def test_a_hanging_probe_is_killed_and_reads_as_absence(self):
        killed = []

        class Hanging(object):
            def __init__(self, argv, **kwargs):
                pass

            def wait(self, timeout=None):
                raise subprocess.TimeoutExpired("security", timeout or 0)

            def kill(self):
                killed.append(True)

        self.patch(subprocess, "Popen", Hanging)
        self.assertIsNone(creds._security_exit_status(creds.KEYCHAIN_SERVICE, timeout_s=0.01))
        self.assertEqual([True], killed)


class TestAuthOkFromHealthIsPure(CredsTestCase):
    """CONTRACT §16.14: one pure rule over a health payload, shared by all three consumers.

    Pure is not a style preference here. `agent_auth_ok_for` can only ever describe the machine
    it runs on, yet CONTRACT §6 requires the conductor to refuse placement on a RUNNER whose
    auth expires inside the job's timeout. A function that reads a file cannot answer that
    question; one that judges a payload can.
    """

    NOW = MEASURED_REFRESH_S + 8 * 86400

    def payload(self, **over):
        auth = {"present": True, "expires_at": self.NOW + 3600,
                "refresh_expires_at": self.NOW + 60 * 86400, "subscription": "max",
                "state": creds.STATE_VERIFIED_OK, "source": creds.SOURCE_FILE,
                "path": "/home/you/.claude/.credentials.json"}
        auth.update(over)
        return {"runner": "host-a", "agent_auth": auth}

    def test_it_touches_no_file_and_runs_no_subprocess(self):
        """Asserted by making every impure act an error, not by reading the code and hoping."""
        def no_open(*args, **kwargs):
            raise AssertionError("auth_ok_from_health opened a file")

        def no_popen(*args, **kwargs):
            raise AssertionError("auth_ok_from_health ran a subprocess")

        def no_path(*args, **kwargs):
            raise AssertionError("auth_ok_from_health resolved a local credentials path")

        def no_keychain(*args, **kwargs):
            raise AssertionError("auth_ok_from_health probed the Keychain")

        self.patch(builtins, "open", no_open)
        self.patch(subprocess, "Popen", no_popen)
        self.patch(os, "stat", no_path)
        self.patch(creds, "agent_credentials_path", no_path)
        self.patch(creds, "keychain_credentials_present", no_keychain)
        self.patch(creds, "_security_exit_status", no_popen)

        for state in creds.ALL_STATES:
            ok, reason = creds.auth_ok_from_health(self.payload(state=state), 3600,
                                                  now=self.NOW)
            self.assertIsInstance(ok, bool)
            self.assertTrue(reason)
        # `now=None` must not reach a file either — it reads the clock, which is not IO we ban.
        self.assertIsInstance(creds.auth_ok_from_health(self.payload(), 60)[0], bool)

    def test_it_accepts_a_whole_health_payload_or_just_the_agent_auth_section(self):
        full = self.payload(state=creds.STATE_VERIFIED_EXPIRED,
                            refresh_expires_at=MEASURED_REFRESH_S)
        section = full["agent_auth"]
        self.assertEqual(creds.auth_ok_from_health(section, 600, now=self.NOW)[0],
                         creds.auth_ok_from_health(full, 600, now=self.NOW)[0])

    def test_a_reason_about_a_remote_runner_names_that_runner(self):
        """The failure this gate exists to prevent is a verdict about the wrong machine."""
        ok, reason = creds.auth_ok_from_health(
            self.payload(state=creds.STATE_VERIFIED_EXPIRED,
                         refresh_expires_at=MEASURED_REFRESH_S), 600, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("host-a", reason)
        self.assertIn("2026-08-09", reason)

    def test_the_horizon_rule_is_the_same_one_agent_auth_ok_for_applies(self):
        info = self.payload(refresh_expires_at=self.NOW + 1800,
                            expires_at=self.NOW + 300)
        ok, reason = creds.auth_ok_from_health(info, 3600, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("timeout_s=3600", reason)
        self.assertTrue(creds.auth_ok_from_health(info, 60, now=self.NOW)[0])

    def test_a_payload_from_an_older_runner_without_a_state_is_derived(self):
        """A mid-upgrade fleet degrades to the old behaviour instead of becoming unplaceable."""
        auth = self.payload()["agent_auth"]
        auth.pop("state")
        auth.pop("source")
        self.assertTrue(creds.auth_ok_from_health(auth, 3600, now=self.NOW)[0])
        auth["refresh_expires_at"] = MEASURED_REFRESH_S
        auth["expires_at"] = MEASURED_REFRESH_S
        ok, reason = creds.auth_ok_from_health(auth, 3600, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("2026-08-09", reason)

    def test_an_old_payload_can_never_be_read_as_unverifiable(self):
        """`unverifiable` is a claim only a reader that probed the Keychain may make."""
        ok, reason = creds.auth_ok_from_health(
            {"present": True, "expires_at": None, "refresh_expires_at": None}, 60,
            now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("cannot be verified", reason)

    def test_an_unknown_state_is_refused_rather_than_guessed(self):
        ok, reason = creds.auth_ok_from_health(self.payload(state="probably-fine"), 60,
                                              now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("unknown state", reason)

    def test_a_state_that_contradicts_its_own_timestamps_is_refused(self):
        ok, reason = creds.auth_ok_from_health(
            self.payload(state=creds.STATE_VERIFIED_EXPIRED,
                         refresh_expires_at=self.NOW + 99999, expires_at=self.NOW + 99999),
            60, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("refusing rather than guessing", reason)

    def test_junk_inputs_return_a_refusal_instead_of_raising(self):
        for junk in (None, "", 7, [], {"agent_auth": "nope"}):
            ok, reason = creds.auth_ok_from_health(junk, 3600, now=self.NOW)
            self.assertFalse(ok)
            self.assertTrue(reason)

    def test_a_missing_path_still_produces_a_readable_reason(self):
        """A payload from a runner that reports no path must not render "no credentials at ''"."""
        ok, reason = creds.auth_ok_from_health(
            {"agent_auth": {"state": creds.STATE_ABSENT, "present": False}}, 60, now=self.NOW)
        self.assertFalse(ok)
        self.assertIn("credentials file", reason)
        self.assertNotIn("at :", reason)

    def test_agent_auth_ok_for_is_the_same_rule_over_the_local_machine(self):
        """The duplicate ladder is deleted, so this is a delegation and not a coincidence."""
        self.write_creds(expires_ms=1785000000000, refresh_ms=MEASURED_REFRESH_MS)
        info = creds.agent_auth_expiry(now=self.NOW)
        self.assertEqual(creds.auth_ok_from_health(info, 1800, now=self.NOW),
                         creds.agent_auth_ok_for(1800, now=self.NOW))


class TestNothingLeaksASentinel(CredsTestCase):
    """The whole module, swept for two planted sentinels.

    A secret that reaches a return value or an exception string reaches a log, and a log
    reaches the bus, and the bus is append-only and replayed forever. So: plant a
    token-shaped sentinel in the credentials file and a canary in `runner.env` under a name no
    job declares, then call everything and assert neither sentinel appears in any string this
    module produces — returns and exception text alike.

    `read_runner_env` is excluded by design and named here so the exclusion is deliberate: it
    IS the file reader, and `env_for` is the door. What is asserted about it is that its
    values reach nothing else.
    """

    def setUp(self):
        CredsTestCase.setUp(self)
        self.write_env_file(
            "DECLARED=declared-value\n"
            "CANARY={0}\n".format(ENV_SENTINEL))
        self.write_creds(expires_ms=MEASURED_REFRESH_MS, refresh_ms=MEASURED_REFRESH_MS)

    def _sweep(self, blob, where):
        for sentinel in (CRED_SENTINEL, REFRESH_SENTINEL, ENV_SENTINEL):
            self.assertNotIn(sentinel, blob, "{0} leaked a sentinel".format(where))
        # Also the distinctive middle of each, in case something truncates before returning.
        for frag in ("FABRICSENTINEL", "CANARYVALUE"):
            self.assertNotIn(frag, blob, "{0} leaked a sentinel fragment".format(where))

    def test_no_return_value_or_error_string_contains_a_sentinel(self):
        now = MEASURED_REFRESH_S + 8 * 86400

        self._sweep(repr(creds.agent_auth_expiry()), "agent_auth_expiry()")
        self._sweep(repr(creds.agent_auth_ok_for(3600, now=now)), "agent_auth_ok_for()")
        self._sweep(repr(creds.agent_auth_ok_for(3600)), "agent_auth_ok_for(now=None)")

        # The §16.14 rule, over every state, including the ones built from a hostile payload.
        info = creds.agent_auth_expiry()
        for state in creds.ALL_STATES:
            probe = dict(info)
            probe["state"] = state
            self._sweep(repr(creds.auth_ok_from_health(probe, 3600, now=now)),
                        "auth_ok_from_health(%s)" % state)
        self._sweep(repr(creds.auth_ok_from_health(
            {"runner": "host-a", "agent_auth": info}, 60, now=now)),
            "auth_ok_from_health(health payload)")
        # A payload that smuggles the token in as an extra field must not echo it either: the
        # rule reads named keys, never "everything the peer sent".
        hostile = dict(info)
        hostile["accessToken"] = CRED_SENTINEL
        hostile["token"] = ENV_SENTINEL
        self._sweep(repr(creds.auth_ok_from_health(hostile, 60, now=now)),
                    "auth_ok_from_health(hostile payload)")
        self._sweep(repr(creds.keychain_credentials_present(probe=lambda s: 0,
                                                           platform_name="darwin")),
                    "keychain_credentials_present()")
        self._sweep(repr(creds.agent_credentials_path()), "agent_credentials_path()")
        self._sweep(repr(creds.runner_env_path()), "runner_env_path()")

        # env_for hands back only what was declared; the canary is not declared.
        self._sweep(repr(creds.env_for(["DECLARED"])), "env_for(['DECLARED'])")
        self._sweep(repr(creds.env_for([])), "env_for([])")

        # Exception strings are the sneakiest surface: they get logged verbatim.
        with self.assertRaises(creds.MissingCredential) as ctx:
            creds.env_for(["ABSENT_NAME"])
        self._sweep(str(ctx.exception), "MissingCredential")
        self._sweep(repr(ctx.exception), "repr(MissingCredential)")

        with self.assertRaises(creds.CredentialError) as ctx2:
            creds.env_for(["bad-shape"])
        self._sweep(str(ctx2.exception), "CredentialError(name shape)")

        if os.name != "nt":
            os.chmod(os.path.join(self.tmp, "runner.env"), 0o644)
            with self.assertRaises(creds.InsecureCredentialFile) as ctx3:
                creds.env_for(["DECLARED"])
            self._sweep(str(ctx3.exception), "InsecureCredentialFile")

    def test_the_canary_is_really_in_the_file(self):
        # Guards the sweep: without this, a typo in the fixture would make every assertion
        # above pass for the wrong reason.
        self.assertEqual(creds.read_runner_env()["CANARY"], ENV_SENTINEL)
        with open(os.environ["FABRIC_AGENT_CREDENTIALS"], "r", encoding="utf-8") as f:
            self.assertIn(CRED_SENTINEL, f.read())


class TestNoTestWritesOutsideTmp(CredsTestCase):
    """Rule 2 of CONTRACT §0, asserted rather than assumed."""

    def test_state_home_is_inside_the_tmpdir(self):
        from galaxybrain import state_home
        self.assertTrue(state_home().startswith(self.tmp))

    def test_no_credential_file_in_a_real_home_was_touched_by_this_run(self):
        # If these exist they are alice's; what is asserted is that nothing in this process
        # created or modified them. `_STARTED` is captured at import, so the comparison is
        # against this test run and not an arbitrary age window.
        for p in ["~/.fabric/runner.env", "~/.cockpit/runner.env",
                  "~/.claude/.credentials.json"]:
            full = os.path.expanduser(p)
            if not os.path.exists(full):
                continue
            self.assertLess(os.path.getmtime(full), _STARTED,
                            "a test appears to have written {0}".format(full))


class AnUnreadableCredentialFileSaysSoTest(unittest.TestCase):
    """A present-but-unreadable `runner.env` gets the errno, not silence.

    The code says why in place: "an unreadable-but-present credential file means every
    `needs:` will refuse, and the operator deserves the errno rather than a mystery." Without
    it, every credential-requiring job would be refused with no indication that the cause is a
    mode bit on one file. Untested until now (`tests/unreached_raises.py`).
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-creds-unreadable-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_the_errno_reaches_the_operator(self):
        """The trigger has to pass the MODE check first, which `chmod 000` does not.

        `read_runner_env` refuses a file whose mode is not 0600 with `InsecureCredentialFile`
        BEFORE it reads, so the obvious unreadable-file trigger never reaches the read at all —
        it exercises a different guard. A directory at 0600 passes the mode check and then
        fails to open, which is the only shape that lands on this branch.
        """
        if os.name == "nt":
            self.skipTest("POSIX mode bits")
        path = os.path.join(self.tmp, "runner.env")
        os.makedirs(path)
        os.chmod(path, 0o600)

        with self.assertRaises(creds.CredentialError) as caught:
            creds.read_runner_env(path)
        message = str(caught.exception)
        self.assertIn("cannot read", message)
        self.assertIn("errno", message,
                      "the operator needs the errno, not just 'cannot read'")


if __name__ == "__main__":
    unittest.main()
