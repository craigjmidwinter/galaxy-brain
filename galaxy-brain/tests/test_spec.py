"""Tests for galaxybrain.spec — the spec is refused, or it is a dispatch.

Every test sets FABRIC_STATE to a mkdtemp (CONTRACT §0.2). spec.py touches no files, but the
rule has no exceptions: a module that later grows a read of state_home() must not be the
thing that discovers it wrote into alice's live ~/.fabric.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from galaxybrain import spec as spec_mod
from galaxybrain.spec import JobSpec, SpecError

SHA = "0123456789abcdef0123456789abcdef01234567"
JOB_ID = "20260817-120000-abc123"


def good():
    """A minimal spec that must parse. Every negative test mutates exactly one field."""
    return {
        "job_id": JOB_ID,
        "requester": "conductor",
        "assignee": {"name": "host-a", "fingerprint": "SHA256:AAAABBBBCCCC"},
        "repo": "/tmp/disposable.git",
        "ref": SHA,
        "prompt": "do the thing",
        "prompt_file": "",
        "selectors": {"os": "linux"},
        "requires": ["command -v git"],
        "needs": ["GITHUB_TOKEN"],
        "artifact": "out/result.json",
        "timeout_s": 600,
        "restart": "never",
    }


class SpecTestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-spec-")
        # BOTH spellings saved and restored. setUp sets both because `GB_*` wins; a tearDown
        # that restored only the legacy one left `GB_STATE` pointing at the directory it had
        # just deleted, for every later test in the process.
        self._saved = os.environ.get("FABRIC_STATE")
        self._saved_gb = os.environ.get("GB_STATE")
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp

    def tearDown(self):
        for key, value in (("FABRIC_STATE", self._saved), ("GB_STATE", self._saved_gb)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def problems_for(self, obj):
        with self.assertRaises(SpecError) as caught:
            spec_mod.parse(obj)
        return caught.exception.problems

    def assertProblem(self, obj, needle):
        joined = "\n".join(self.problems_for(obj))
        self.assertIn(needle, joined)


class TestHappyPath(SpecTestCase):

    def test_parses(self):
        s = spec_mod.parse(good())
        self.assertIsInstance(s, JobSpec)
        self.assertEqual(s.job_id, JOB_ID)
        self.assertEqual(s.ref, SHA)
        self.assertEqual(s.timeout_s, 600)
        self.assertEqual(s.needs, ["GITHUB_TOKEN"])
        self.assertEqual(spec_mod.validate(s), [])

    def test_round_trip_is_stable(self):
        s = spec_mod.parse(good())
        again = spec_mod.parse(s.to_dict())
        self.assertEqual(s.to_dict(), again.to_dict())
        self.assertEqual(s.sha256(), again.sha256())
        self.assertEqual(len(s.sha256()), 64)

    def test_to_dict_has_every_key(self):
        d = spec_mod.parse(good()).to_dict()
        self.assertEqual(sorted(d.keys()), sorted(spec_mod.SPEC_KEYS))

    def test_prompt_file_alternative(self):
        obj = good()
        obj["prompt"] = ""
        obj["prompt_file"] = "prompts/job.md"
        self.assertEqual(spec_mod.parse(obj).prompt_file, "prompts/job.md")

    def test_selectorless_spec_is_allowed(self):
        # "I do not care where" is legal; D-20's assignee validation is what keeps it safe.
        obj = good()
        obj["selectors"] = {}
        self.assertEqual(spec_mod.parse(obj).selectors, {})

    def test_validate_accepts_a_dict_too(self):
        self.assertEqual(spec_mod.validate(good()), [])

    def test_uppercase_sha_is_normalized_not_refused(self):
        # git prints lowercase; an uppercase-but-correct sha must not be reported as a
        # checkout mismatch later.
        obj = good()
        obj["ref"] = SHA.upper()
        self.assertEqual(spec_mod.parse(obj).ref, SHA)

    def test_constructor_never_raises_on_garbage(self):
        s = JobSpec(job_id=17, assignee="nope", selectors=None, timeout_s="600")
        self.assertTrue(spec_mod.validate(s))


class TestRef(SpecTestCase):

    def test_branch_name_is_refused(self):
        obj = good()
        obj["ref"] = "main"
        self.assertProblem(obj, "40-hex commit sha")

    def test_branchy_ref_names_are_refused(self):
        for bad in ("refs/heads/main", "HEAD", "v1.2.3", "origin/main"):
            obj = good()
            obj["ref"] = bad
            self.assertProblem(obj, "40-hex commit sha")

    def test_short_sha_is_refused(self):
        obj = good()
        obj["ref"] = SHA[:12]
        self.assertProblem(obj, "40-hex commit sha")

    def test_non_hex_forty_chars_is_refused(self):
        obj = good()
        obj["ref"] = "z" * 40
        self.assertProblem(obj, "40-hex commit sha")

    def test_missing_ref_is_refused(self):
        obj = good()
        obj["ref"] = ""
        self.assertProblem(obj, "40-hex commit sha")


class TestRequester(SpecTestCase):

    def test_only_conductor(self):
        for bad in ("session/foo", "runner/host-a", "alice", "", "Conductor"):
            obj = good()
            obj["requester"] = bad
            self.assertProblem(obj, "requester must be 'conductor'")

    def test_no_flag_or_allowlist_exists_to_widen_it(self):
        # A disabled code path is the thing CONTRACT §4.1 forbids; assert the wall is a
        # single constant with no alternative spelling anywhere in the module.
        self.assertEqual(spec_mod.CONDUCTOR, "conductor")
        with open(spec_mod.__file__, "r", encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn("REQUESTERS", source)
        self.assertNotIn("allow_sessions", source)


class TestRepoMustNotCarryCredentials(SpecTestCase):
    """A repo URL is copied verbatim onto an append-only, forever-replayed bus.

    Found 2026-08-17 by the error-catalogue audit: an https URL with a userinfo field passed
    every check and landed in the `job-queued` payload, and could reappear inside git's stderr
    in `job-failed.detail`. That is the governing invariant (PROPOSALS §2.3) failing in the one
    field nobody had thought of as a credential — which is the whole reason `needs:` carries
    NAMES. A URL is not an exemption from that rule.
    """

    SECRET = "ghp_LiveTokenValue123"

    def repo_problems(self, repo):
        obj = good()
        obj["repo"] = repo
        return [p for p in spec_mod.validate(JobSpec.from_dict(obj)) if "repo" in p]

    def test_userinfo_with_a_password_is_refused(self):
        self.assertTrue(
            self.repo_problems("https://user:%s@github.com/org/repo.git" % self.SECRET))

    def test_userinfo_without_a_password_is_refused(self):
        self.assertTrue(self.repo_problems("https://%s@github.com/org/repo.git" % self.SECRET))

    def test_the_refusal_never_echoes_the_secret(self):
        """The check must not become the leak it exists to prevent."""
        for problem in self.repo_problems("https://u:%s@github.com/o/r.git" % self.SECRET):
            self.assertNotIn(self.SECRET, problem)
            self.assertNotIn("ghp_", problem)

    def test_parse_refuses_it_too(self):
        obj = good()
        obj["repo"] = "https://u:%s@github.com/o/r.git" % self.SECRET
        with self.assertRaises(SpecError):
            spec_mod.parse(obj)

    def test_scp_style_ssh_remote_is_allowed(self):
        """`git@github.com:org/repo.git` is the CORRECT way to name an ssh remote.

        Refusing it would push authors toward the https-with-token form this check exists to
        stop, and a security check that makes the insecure option easier is worse than none.
        """
        self.assertEqual([], self.repo_problems("git@github.com:org/repo.git"))

    def test_ordinary_https_and_local_paths_are_allowed(self):
        self.assertEqual([], self.repo_problems("https://github.com/org/repo.git"))
        self.assertEqual([], self.repo_problems("/srv/repos/thing.git"))

    def test_an_at_sign_in_the_path_is_not_userinfo(self):
        """Only the authority counts — a tag or scoped name may legitimately contain `@`."""
        self.assertEqual([], self.repo_problems("https://github.com/org/repo@v2.git"))


class TestNeeds(SpecTestCase):

    def test_lowercase_name_is_refused(self):
        obj = good()
        obj["needs"] = ["github_token"]
        self.assertProblem(obj, "needs[0]")

    def test_leading_digit_and_dash_are_refused(self):
        for bad in ("1TOKEN", "GITHUB-TOKEN", "GITHUB TOKEN", "", "_TOKEN"):
            obj = good()
            obj["needs"] = [bad]
            self.assertProblem(obj, "needs[0]")

    def test_a_value_shaped_entry_is_refused_and_never_echoed(self):
        # This is the disclosure boundary: the error itself can reach the bus.
        secret = "GITHUB_TOKEN=ghp_deadbeefdeadbeefdeadbeef"
        obj = good()
        obj["needs"] = ["ANTHROPIC_API_KEY", secret]
        problems = self.problems_for(obj)
        joined = "\n".join(problems)
        self.assertIn("needs[1]", joined)
        self.assertNotIn("ghp_deadbeefdeadbeefdeadbeef", joined)
        self.assertNotIn(secret, joined)

    def test_bare_secret_value_is_refused_and_never_echoed(self):
        obj = good()
        obj["needs"] = ["sk-ant-0123456789"]
        joined = "\n".join(self.problems_for(obj))
        self.assertNotIn("sk-ant-0123456789", joined)

    def test_non_list_is_refused(self):
        obj = good()
        obj["needs"] = "GITHUB_TOKEN"
        self.assertProblem(obj, "needs must be a list")

    def test_duplicate_name_is_reported(self):
        obj = good()
        obj["needs"] = ["A_TOKEN", "A_TOKEN"]
        self.assertProblem(obj, "duplicates an earlier name")

    def test_empty_needs_is_fine(self):
        obj = good()
        obj["needs"] = []
        self.assertEqual(spec_mod.validate(obj), [])


class TestArtifact(SpecTestCase):

    def test_absolute_is_refused(self):
        obj = good()
        obj["artifact"] = "/tmp/result.json"
        self.assertProblem(obj, "artifact must be relative")

    def test_dotdot_component_is_refused(self):
        obj = good()
        obj["artifact"] = "out/../../etc/passwd"
        self.assertProblem(obj, "'..' component")

    def test_leading_dotdot_is_refused(self):
        obj = good()
        obj["artifact"] = "../escape.json"
        self.assertProblem(obj, "'..' component")

    def test_empty_is_refused(self):
        obj = good()
        obj["artifact"] = ""
        self.assertProblem(obj, "artifact must be a non-empty relative path")

    def test_directory_is_refused(self):
        obj = good()
        obj["artifact"] = "out/"
        self.assertProblem(obj, "must name a file")

    def test_windows_drive_letter_is_refused(self):
        obj = good()
        obj["artifact"] = "C:\\out\\result.json"
        self.assertProblem(obj, "drive-letter path")

    def test_backslash_dotdot_is_refused(self):
        obj = good()
        obj["artifact"] = "out\\..\\..\\secrets"
        self.assertProblem(obj, "'..' component")

    def test_a_plain_name_is_fine(self):
        obj = good()
        obj["artifact"] = "result.json"
        self.assertEqual(spec_mod.validate(obj), [])


class TestPrompt(SpecTestCase):

    def test_both_is_refused(self):
        obj = good()
        obj["prompt_file"] = "p.md"
        self.assertProblem(obj, "2 are")

    def test_neither_is_refused(self):
        obj = good()
        obj["prompt"] = ""
        self.assertProblem(obj, "none is")

    def test_whitespace_only_prompt_counts_as_absent(self):
        obj = good()
        obj["prompt"] = "   \n  "
        self.assertProblem(obj, "none is")

    def test_absolute_prompt_file_is_refused(self):
        # An absolute prompt_file would let a spec read ~/.claude/.credentials.json into an
        # agent prompt.
        obj = good()
        obj["prompt"] = ""
        obj["prompt_file"] = "/home/you/.claude/.credentials.json"
        self.assertProblem(obj, "prompt_file must be relative")

    def test_escaping_prompt_file_is_refused(self):
        obj = good()
        obj["prompt"] = ""
        obj["prompt_file"] = "../../.claude/.credentials.json"
        self.assertProblem(obj, "'..' component")

    def test_prompt_interior_whitespace_survives(self):
        obj = good()
        obj["prompt"] = "\nline one\n    indented\n"
        self.assertEqual(spec_mod.parse(obj).prompt, "line one\n    indented")


class TestSelectors(SpecTestCase):

    def test_boolean_value_is_refused(self):
        obj = good()
        obj["selectors"] = {"docker": True}
        self.assertProblem(obj, "must be a string")

    def test_integer_value_is_refused(self):
        obj = good()
        obj["selectors"] = {"cores": 8}
        self.assertProblem(obj, "must be a string")

    def test_unroundtrippable_value_is_refused(self):
        for bad in ("a,b", "a=b", "has space", ""):
            obj = good()
            obj["selectors"] = {"os": bad}
            self.assertProblem(obj, "value must be non-empty")

    def test_bad_key_is_refused(self):
        obj = good()
        obj["selectors"] = {"-os": "linux"}
        self.assertProblem(obj, "selector key must match")

    def test_non_dict_is_refused(self):
        obj = good()
        obj["selectors"] = ["os=linux"]
        self.assertProblem(obj, "selectors must be an object")


class TestRequires(SpecTestCase):

    def test_non_list_is_refused(self):
        obj = good()
        obj["requires"] = "command -v stockfish"
        self.assertProblem(obj, "requires must be a list")

    def test_empty_entry_is_refused(self):
        obj = good()
        obj["requires"] = ["  "]
        self.assertProblem(obj, "requires[0]")

    def test_multiline_probe_is_refused(self):
        obj = good()
        obj["requires"] = ["command -v git\nrm -rf /"]
        self.assertProblem(obj, "single line")


class TestScalars(SpecTestCase):

    def test_job_id_shape(self):
        for bad in ("", "job-1", "2026-08-17-120000-abc123", "20260817-120000-ABC123"):
            obj = good()
            obj["job_id"] = bad
            self.assertProblem(obj, "job_id must be")

    def test_timeout_bounds(self):
        for bad in (0, -1, 86401, 999999):
            obj = good()
            obj["timeout_s"] = bad
            self.assertProblem(obj, "timeout_s must be in 1..86400")

    def test_timeout_type(self):
        for bad in ("600", 600.0, None, True):
            obj = good()
            obj["timeout_s"] = bad
            self.assertProblem(obj, "timeout_s must be an int")

    def test_timeout_is_required(self):
        obj = good()
        del obj["timeout_s"]
        self.assertProblem(obj, "timeout_s must be in 1..86400")

    def test_restart_only_never(self):
        for bad in ("always", "on-failure", "", "Never"):
            obj = good()
            obj["restart"] = bad
            self.assertProblem(obj, "restart must be one of")

    def test_repo_required(self):
        obj = good()
        obj["repo"] = ""
        self.assertProblem(obj, "repo must be a non-empty string")


class TestAssignee(SpecTestCase):

    def test_missing_assignee(self):
        obj = good()
        obj["assignee"] = None
        self.assertProblem(obj, "assignee must be an object")

    def test_missing_fingerprint(self):
        obj = good()
        obj["assignee"] = {"name": "host-a"}
        self.assertProblem(obj, "assignee.fingerprint must be a non-empty string")

    def test_whitespace_in_name_is_refused(self):
        obj = good()
        obj["assignee"] = {"name": "space seed", "fingerprint": "SHA256:AAA"}
        self.assertProblem(obj, "must contain no whitespace")

    def test_unknown_assignee_key(self):
        obj = good()
        obj["assignee"] = {"name": "host-a", "fingerprint": "SHA256:AAA", "labels": {}}
        self.assertProblem(obj, "assignee has unknown keys")


class TestStructure(SpecTestCase):

    def test_unknown_key_is_refused(self):
        obj = good()
        obj["timeout"] = 600
        self.assertProblem(obj, "unknown key: timeout")

    def test_version_mismatch_is_refused(self):
        obj = good()
        obj["version"] = 2
        self.assertProblem(obj, "version must be 1")

    def test_version_mismatch_on_a_direct_jobspec_too(self):
        s = JobSpec(version=2, **good())
        self.assertIn("version must be 1", "\n".join(spec_mod.validate(s)))

    def test_absent_version_defaults(self):
        obj = good()
        self.assertNotIn("version", obj)
        self.assertEqual(spec_mod.parse(obj).version, spec_mod.SPEC_VERSION)

    def test_non_object_is_one_honest_problem(self):
        for bad in ([], "spec", 7, None):
            problems = self.problems_for(bad)
            self.assertEqual(len(problems), 1)
            self.assertIn("must be a JSON object", problems[0])

    def test_every_problem_is_reported_not_the_first(self):
        obj = {
            "job_id": "nope",
            "requester": "session/foo",
            "assignee": {},
            "repo": "",
            "ref": "main",
            "prompt": "",
            "prompt_file": "",
            "selectors": {"docker": True},
            "requires": [""],
            "needs": ["lower"],
            "artifact": "/abs/out",
            "timeout_s": 0,
            "restart": "always",
            "typo_key": 1,
        }
        problems = self.problems_for(obj)
        for needle in ("job_id", "requester", "assignee", "repo", "ref", "prompt",
                       "selector", "requires[0]", "needs[0]", "artifact", "timeout_s",
                       "restart", "unknown key"):
            self.assertIn(needle, "\n".join(problems), needle)
        self.assertGreaterEqual(len(problems), 12)

    def test_spec_error_shape(self):
        with self.assertRaises(SpecError) as caught:
            spec_mod.parse({"job_id": "nope"})
        err = caught.exception
        self.assertIsInstance(err.problems, list)
        self.assertGreater(len(err.problems), 1)
        self.assertEqual(str(err).count("\n"), len(err.problems) - 1)

    def test_error_lines_are_single_lines(self):
        obj = good()
        obj["repo"] = "line one\nline two"
        for line in self.problems_for(obj):
            self.assertNotIn("\n", line)

    def test_long_bad_value_is_truncated_in_the_message(self):
        obj = good()
        obj["ref"] = "b" * 500
        for line in self.problems_for(obj):
            self.assertLess(len(line), 300)


class RequesterIsAFormatGateTest(unittest.TestCase):
    """`spec_mod.is_valid_requester` accepts two shapes, and the docs must not claim it accepts one.

    WHY THIS EXISTS. Until 2026-08-25 four places — `AGENTS.md`'s invariant list, `README.md`'s
    security section, and CONTRACT §4.1 and §10 — stated that a job's `requester` "must be the
    literal `conductor`" and that anything else is "refused at parse". The narrow OQ4 answer
    had already widened it to also accept a session subject, with authorization moved to the
    admission envelope at post time. The prose outlived the code.

    That is worse than ordinary drift because of WHERE it was: CONTRACT §10 used the old
    absolute as the REASON a route was safe ("this surface cannot become sessions-as-requesters
    by accident"). A safety argument resting on a premise the code no longer honours is how a
    reviewer approves the wrong thing.

    So: pin the two accepted shapes, and assert the specific false absolute has not come back.
    """

    REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def test_the_conductor_is_accepted(self):
        self.assertTrue(spec_mod.is_valid_requester("conductor"))

    def test_a_well_formed_session_subject_is_accepted(self):
        self.assertTrue(spec_mod.is_valid_requester("fsession/host-a/chess"))
        self.assertTrue(spec_mod.is_valid_requester("fsession/laptop/a-b_c"))

    def test_everything_else_is_still_refused(self):
        for bad in ("", "Conductor", "conductor ", "session/x/y", "fsession//y",
                    "fsession/runner/", "fsession/runner/-bad", "fsession/a/b/c",
                    "fsession/has space/name", None, 7, b"conductor"):
            self.assertFalse(spec_mod.is_valid_requester(bad), "accepted %r" % (bad,))

    def test_the_docs_do_not_reassert_the_absolute_the_code_outgrew(self):
        """A format gate that accepts two shapes must not be documented as accepting one.

        Deliberately narrow: it looks for the specific sentence shape that was wrong, not for
        any mention of `conductor` — the word is correct in most of its uses and a test that
        forbade it would be unmaintainable noise.
        """
        stale = [
            'requester` must be the literal `"conductor"',
            'requester` must be `"conductor"`. Anything else is refused at parse',
            'refuses any `requester` but `"conductor"`',
        ]
        offenders = []
        for name in ("AGENTS.md", "README.md", os.path.join("docs", "CONTRACT.md")):
            path = os.path.join(self.REPO, name)
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            for phrase in stale:
                if phrase in text:
                    offenders.append("%s: %s" % (name, phrase))
        self.assertEqual([], offenders,
                         "these state an absolute `spec_mod.is_valid_requester` does not enforce; "
                         "authorization for a session subject is the envelope's, at post "
                         "time:\n  " + "\n  ".join(offenders))


class NonObjectInputIsRefusedTest(unittest.TestCase):
    """`parse` and `validate` on something that is not a mapping.

    Both refusals existed and no test reached them — found by
    `tests/unreached_raises.py`, which asks the interpreter which `raise` lines the suite never
    executes. Reachable, just untested: the same question found three genuinely UNREACHABLE
    guards in `yamlsubset.py`, so "no test reaches it" is worth resolving either way.
    """

    def test_parse_refuses_a_non_object(self):
        for value in ([1, 2], "a string", None, 7):
            with self.assertRaises(SpecError) as caught:
                spec_mod.parse(value)
            self.assertIn("spec must be a JSON object", caught.exception.problems[0])
            self.assertIn(type(value).__name__, caught.exception.problems[0],
                          "the refusal should name what it got")

    def test_from_dict_refuses_a_non_object(self):
        """A SECOND site with the same message, which the first draft of this class missed.

        Testing `parse` covered line 602; `JobSpec.from_dict` raises the identical string at
        line 190 and was still unreached. Two call sites, one message — exactly the shape that
        made an earlier injection-based proof wrong (5c24a4d). The tool named the line, not the
        text, which is why the gap was visible at all.
        """
        for value in ([1, 2], "a string", None, 7):
            with self.assertRaises(SpecError) as caught:
                JobSpec.from_dict(value)
            self.assertIn("spec must be a JSON object", caught.exception.problems[0])

    def test_validate_refuses_a_non_object(self):
        for value in ([1, 2], "a string", 7):
            with self.assertRaises(SpecError) as caught:
                spec_mod.validate(value)
            self.assertIn("spec must be a JobSpec or a JSON object",
                          caught.exception.problems[0])



def command_good(argv=None):
    """A minimal COMMAND spec (wire form) — the shape a large argv rides."""
    obj = good()
    obj["prompt"] = ""
    obj["command"] = list(argv) if argv is not None else ["python3", "-c", "print(1)"]
    return obj


def elided(argv=None):
    """`(bus payload, body bytes)` for a command spec, as dispatch puts it on job-queued."""
    full = spec_mod.parse(command_good(argv)).to_dict()
    ref, body = spec_mod.command_ref_for(full["command"])
    payload = dict(full)
    del payload["command"]
    payload["command_ref"] = ref
    return payload, body, full


class CommandRefTest(SpecTestCase):
    """DESIGN-job-queued-argv-cap-2026-11-27: a large argv rides the bus as `command_ref`.

    `command_ref` is a BUS-ONLY key: `split_queued` accepts it on a job-queued payload, and
    every other door (`parse`, `validate`) still refuses it as unknown, so `gb post` and every
    caller keep submitting a plain `command`.
    """

    def test_the_body_is_the_canonical_ascii_json_argv_and_the_ref_describes_it(self):
        """C1: B = json.dumps(argv, ensure_ascii=True, separators=(",", ":")).encode()."""
        import json
        argv = ["bash", "-lc", "echo caf\u00e9 \u20ac \U0001F600"]
        ref, body = spec_mod.command_ref_for(argv)
        self.assertEqual(json.dumps(argv, ensure_ascii=True, separators=(",", ":")).encode(),
                         body)
        body.decode("ascii")
        self.assertEqual(argv, json.loads(body.decode("utf-8")), "non-ASCII round-trips exactly")
        self.assertEqual(len(body), ref["bytes"])
        self.assertEqual(__import__("hashlib").sha256(body).hexdigest(), ref["sha256"])
        self.assertEqual(body.decode("utf-8"), ref["head"])

    def test_head_is_at_most_512_bytes_and_cut_on_a_utf8_boundary(self):
        # Two-byte and three-byte characters straddling byte 512 in every alignment.
        for pad in range(0, 4):
            argv = ["x" * pad + "é€" * 400]
            ref, body = spec_mod.command_ref_for(argv)
            head = ref["head"].encode("utf-8")
            self.assertLessEqual(len(head), spec_mod.COMMAND_REF_HEAD_MAX)
            self.assertEqual(body[:spec_mod.COMMAND_REF_HEAD_MAX], head, "head is B[:512]")
            self.assertTrue(body.startswith(head), "the head is a byte prefix of the body")
            head.decode("utf-8")              # strict: a split character would raise here

    def test_a_valid_ref_has_no_problems(self):
        ref, _body = spec_mod.command_ref_for(["a"] * 2000)
        self.assertEqual([], spec_mod.command_ref_problems(ref))

    def test_a_malformed_ref_is_refused(self):
        ref, _body = spec_mod.command_ref_for(["a"] * 2000)
        bad = [
            dict(ref, sha256="g" * 64),
            dict(ref, sha256="A" * 64),
            dict(ref, sha256="a" * 63),
            dict(ref, sha256="../../etc/passwd"),
            dict(ref, bytes=-1),
            dict(ref, bytes=0),
            dict(ref, bytes=True),
            dict(ref, bytes="12"),
            dict(ref, bytes=spec_mod.JOB_BODY_MAX_BYTES + 1),
            dict(ref, head="h" * (spec_mod.COMMAND_REF_HEAD_MAX + 1)),
            dict(ref, head="é" * 257),             # 514 bytes, 257 characters
            dict(ref, head=7),
            dict(ref, extra="x"),
            "not an object",
        ]
        for value in bad:
            self.assertTrue(spec_mod.command_ref_problems(value), value)
        missing = dict(ref)
        del missing["sha256"]
        self.assertTrue(spec_mod.command_ref_problems(missing))

    def test_command_ref_is_refused_outside_a_bus_payload(self):
        payload, _body, _full = elided(["a"] * 2000)
        problems = self.problems_for(payload)
        self.assertTrue(any("command_ref" in p and "bus" in p for p in problems), problems)
        self.assertTrue(spec_mod.validate(payload))

    def test_split_queued_returns_the_ref_from_a_bus_payload(self):
        payload, _body, _full = elided(["a"] * 2000)
        self.assertEqual(payload["command_ref"], spec_mod.split_queued(payload))

    def test_split_queued_passes_an_old_full_line_through_unchanged(self):
        """An existing job-queued line with a full `command` still parses and runs."""
        full = spec_mod.parse(command_good()).to_dict()
        self.assertIsNone(spec_mod.split_queued(full))
        self.assertIsNone(spec_mod.split_queued(good()))

    def test_an_empty_command_beside_command_ref_is_refused(self):
        """Security review N7: exactly one means ABSENT, so even `command: []` beside the ref is refused."""
        payload, _body, _full = elided(["a"] * 2000)
        payload = dict(payload, command=[])
        with self.assertRaises(spec_mod.SpecError):
            spec_mod.split_queued(payload)

    def test_both_command_and_command_ref_is_refused(self):
        payload, _body, full = elided(["a"] * 2000)
        payload["command"] = full["command"]
        with self.assertRaises(SpecError) as caught:
            spec_mod.split_queued(payload)
        self.assertTrue(any("both" in p for p in caught.exception.problems),
                        caught.exception.problems)

    def test_a_prompt_beside_a_command_ref_is_refused(self):
        payload, _body, _full = elided(["a"] * 2000)
        payload["prompt"] = "and also an agent"
        with self.assertRaises(SpecError):
            spec_mod.split_queued(payload)

    def test_a_malformed_ref_on_the_bus_is_refused(self):
        payload, _body, _full = elided(["a"] * 2000)
        payload["command_ref"] = dict(payload["command_ref"], bytes=-5)
        with self.assertRaises(SpecError):
            spec_mod.split_queued(payload)

    def test_unknown_keys_are_still_refused_beside_a_ref(self):
        payload, _body, _full = elided(["a"] * 2000)
        payload["timeout"] = 5
        with self.assertRaises(SpecError) as caught:
            spec_mod.split_queued(payload)
        self.assertTrue(any("unknown key" in p for p in caught.exception.problems))

    def test_the_rest_of_the_spec_is_still_judged_beside_a_ref(self):
        payload, _body, _full = elided(["a"] * 2000)
        payload["ref"] = "main"
        with self.assertRaises(SpecError) as caught:
            spec_mod.split_queued(payload)
        self.assertTrue(any("40-hex" in p for p in caught.exception.problems))

    def test_check_command_body_returns_the_exact_argv(self):
        argv = ["bash", "-lc", "echo " + "é" * 3000]
        payload, body, full = elided(argv)
        self.assertEqual(argv, spec_mod.check_command_body(payload["command_ref"], body))

    def test_rebuilt_spec_hashes_equal_to_the_full_spec(self):
        argv = ["x"] * 3000
        payload, body, full = elided(argv)
        got = spec_mod.check_command_body(payload["command_ref"], body)
        rebuilt = spec_mod.rebuild_queued(payload, got)
        self.assertNotIn("command_ref", rebuilt)
        self.assertEqual(full, spec_mod.parse(rebuilt).to_dict())
        self.assertEqual(spec_mod.parse(full).sha256(), spec_mod.parse(rebuilt).sha256())

    def test_a_body_that_does_not_match_the_ref_is_refused(self):
        payload, body, _full = elided(["x"] * 3000)
        ref = payload["command_ref"]
        tampered = body.replace(b'"x"', b'"y"', 1)
        cases = [
            (tampered, spec_mod.BODY_SHA_MISMATCH),                   # same length, wrong sha
            (body + b" ", spec_mod.BODY_BYTES_MISMATCH),              # wrong length
            (body[:-1], spec_mod.BODY_BYTES_MISMATCH),
        ]
        for raw, reason in cases:
            with self.assertRaises(spec_mod.CommandBodyError) as caught:
                spec_mod.check_command_body(ref, raw)
            self.assertEqual(reason, caught.exception.reason)

    def test_a_body_over_the_cap_is_refused_before_it_is_hashed(self):
        payload, _body, _full = elided(["x"] * 3000)
        raw = b"[" + b'"a",' * (spec_mod.JOB_BODY_MAX_BYTES // 4) + b'"a"]'
        with self.assertRaises(spec_mod.CommandBodyError) as caught:
            spec_mod.check_command_body(payload["command_ref"], raw)
        self.assertEqual(spec_mod.BODY_OVER_CAP, caught.exception.reason)

    def test_a_matching_body_that_is_not_an_argv_is_refused(self):
        for raw in (b'"a string"', b"[]", b'[""]', b"[1, 2]", b"not json"):
            import hashlib
            ref = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
                   "head": raw.decode("utf-8")}
            with self.assertRaises(spec_mod.CommandBodyError, msg=raw) as caught:
                spec_mod.check_command_body(ref, raw)
            self.assertEqual(spec_mod.BODY_NOT_ARGV, caught.exception.reason)

    def test_a_head_that_is_not_a_prefix_of_the_body_is_refused(self):
        payload, body, _full = elided(["x"] * 3000)
        ref = dict(payload["command_ref"], head="[\"rm\"")
        with self.assertRaises(spec_mod.CommandBodyError) as caught:
            spec_mod.check_command_body(ref, body)
        self.assertEqual(spec_mod.BODY_HEAD_MISMATCH, caught.exception.reason)

    def test_a_body_reserialised_with_other_spacing_is_refused(self):
        """C1: the sha is over the bytes as read, before any parse — same argv, other bytes."""
        import json
        argv = ["caf\u00e9"] + ["x"] * 3000
        payload, body, _full = elided(argv)
        for other in (json.dumps(argv).encode("ascii"),
                      json.dumps(argv, ensure_ascii=False, separators=(",", ":")).encode()):
            self.assertNotEqual(body, other)
            self.assertEqual(argv, json.loads(other.decode("utf-8")))
            with self.assertRaises(spec_mod.CommandBodyError):
                spec_mod.check_command_body(payload["command_ref"], other)

    def test_should_elide_only_over_the_threshold(self):
        small = ["a"] * 10
        self.assertFalse(spec_mod.should_elide(small))
        big = ["a" * 5000]
        self.assertTrue(spec_mod.should_elide(big))
        _ref, body = spec_mod.command_ref_for(big)
        self.assertGreater(len(body), spec_mod.ARGV_INLINE_MAX)
        exact = ["a" * (spec_mod.ARGV_INLINE_MAX - 4)]           # '["' + a*N + '"]'
        self.assertEqual(spec_mod.ARGV_INLINE_MAX, len(spec_mod.command_body(exact)))
        self.assertFalse(spec_mod.should_elide(exact), "the threshold is OVER 4096, not at")
        self.assertFalse(spec_mod.should_elide(None))
        self.assertFalse(spec_mod.should_elide("a string"))


if __name__ == "__main__":
    unittest.main()
