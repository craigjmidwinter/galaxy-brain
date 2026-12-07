"""Tests for `gb up`'s orchestration (`galaxybrain/fabup.py`).

The submit path is exercised with fake dispatch calls and a fake resolver, so the ordering,
the project-label tagging, ref resolution, dry-run and the refusal/ref-error rows are all
asserted without a bus or a network. `resolve_ref` is tested against a real disposable git repo.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import fabup, projectfile


def pf_from(data):
    pf = projectfile.parse(data)
    assert pf.ok, pf.problems
    return pf


SHA = "a" * 40


class Submit(unittest.TestCase):
    def setUp(self):
        self.sessions = []
        self.jobs = []

    def _rs(self, **kw):
        self.sessions.append(kw)
        return {"outcome": "requested", "name": kw["name"], "runner": "laptop"}

    def _pj(self, **kw):
        self.jobs.append(kw)
        return {"outcome": "queued", "job_id": "20260101-000000-abc123",
                "assignee": {"name": "laptop"}}

    def _fixed_resolver(self, _repo, ref):
        return (SHA, "") if ref in ("HEAD", SHA) else ("", "no such ref %r" % ref)

    def _pf(self):
        return pf_from({
            "version": 1, "project": "orchard",
            "sessions": [{"name": "manager", "command": ["bash"]}],
            "jobs": [{"name": "suite", "artifact": "r.txt", "ref": "HEAD",
                      "command": ["npm", "test"]}],
        })

    def test_both_submitted_and_project_labelled(self):
        rows = fabup.submit(self._pf(), ".", self._rs, self._pj, resolver=self._fixed_resolver)
        self.assertEqual(["session", "job"], [r["kind"] for r in rows])
        self.assertEqual("requested", rows[0]["outcome"])
        self.assertEqual("queued", rows[1]["outcome"])
        # the session was tagged with the project label
        self.assertEqual("orchard", self.sessions[0]["labels"][fabup.PROJECT_LABEL])
        # the job's ref was resolved to a full sha before posting
        self.assertEqual(SHA, self.jobs[0]["ref"])

    def test_dry_run_submits_nothing(self):
        rows = fabup.submit(self._pf(), ".", self._rs, self._pj,
                            resolver=self._fixed_resolver, dry_run=True)
        self.assertEqual([], self.sessions)
        self.assertEqual([], self.jobs)
        self.assertTrue(all(r["outcome"] == "dry-run" for r in rows))

    def test_only_sessions(self):
        rows = fabup.submit(self._pf(), ".", self._rs, self._pj,
                            resolver=self._fixed_resolver, only="sessions")
        self.assertEqual(["session"], [r["kind"] for r in rows])
        self.assertEqual([], self.jobs)

    def test_extra_selectors_augment_every_entry(self):
        fabup.submit(self._pf(), ".", self._rs, self._pj, resolver=self._fixed_resolver,
                     extra_selectors={"host": "laptop"})
        self.assertEqual("laptop", self.sessions[0]["selectors"]["host"])
        self.assertEqual("laptop", self.jobs[0]["selectors"]["host"])

    def test_ref_error_is_a_row_not_a_crash_and_skips_the_post(self):
        pf = pf_from({"version": 1, "project": "p",
                      "jobs": [{"artifact": "r", "ref": "nope", "command": ["x"]}]})
        rows = fabup.submit(pf, ".", self._rs, self._pj, resolver=self._fixed_resolver)
        self.assertEqual("ref-error", rows[0]["outcome"])
        self.assertEqual([], self.jobs)

    def test_a_refusal_is_captured_as_a_row(self):
        class Refused(Exception):
            problems = ["bad selector", "no such runner"]

        def boom(**_kw):
            raise Refused()

        rows = fabup.submit(self._pf(), ".", boom, self._pj, resolver=self._fixed_resolver,
                            only="sessions")
        self.assertEqual("refused", rows[0]["outcome"])
        self.assertIn("bad selector", rows[0]["detail"])


class ResolveRef(unittest.TestCase):
    def setUp(self):
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        self.tmp = tempfile.mkdtemp(prefix="fabup-ref-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._git(["init", "-q", "-b", "main"])
        with open(os.path.join(self.tmp, "f"), "w") as f:
            f.write("x\n")
        self._git(["add", "f"])
        self._git(["-c", "commit.gpgsign=false", "-c", "user.name=t",
                   "-c", "user.email=t@t.invalid", "commit", "-q", "-m", "one"])
        self.sha = self._git(["rev-parse", "HEAD"])

    def _git(self, args):
        return subprocess.run(["git", "-C", self.tmp] + args, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE).stdout.decode().strip()

    def test_head_resolves_to_the_full_sha(self):
        sha, err = fabup.resolve_ref(self.tmp, "HEAD")
        self.assertEqual("", err)
        self.assertEqual(self.sha, sha)

    def test_a_full_sha_passes_through(self):
        sha, err = fabup.resolve_ref(self.tmp, self.sha)
        self.assertEqual((self.sha, ""), (sha, err))

    def test_unknown_ref_is_an_error_not_a_crash(self):
        sha, err = fabup.resolve_ref(self.tmp, "no-such-branch")
        self.assertEqual("", sha)
        self.assertIn("could not resolve", err)


class Teardown(unittest.TestCase):
    def test_project_sessions_filters_by_label(self):
        recs = [
            {"name": "a", "labels": {"project": "orchard"}},
            {"name": "b", "labels": {"project": "other"}},
            {"name": "c", "labels": {}},
            {"name": "d", "labels": {"project": "orchard", "role": "manager"}},
        ]
        got = fabup.project_sessions(lambda: recs, "orchard")
        self.assertEqual(["a", "d"], [r["name"] for r in got])

    def test_project_sessions_tolerates_empty_and_missing_labels(self):
        self.assertEqual([], fabup.project_sessions(lambda: [], "p"))
        self.assertEqual([], fabup.project_sessions(lambda: None, "p"))

    def test_teardown_ends_each_and_reports(self):
        ended = []

        def end_fn(name, reason):
            ended.append((name, reason))
            return {"name": name, "runner": "laptop", "killed": True}

        rows = fabup.teardown([{"name": "a", "labels": {}}, {"name": "b", "labels": {}}],
                              end_fn, reason="r")
        self.assertEqual([("a", "r"), ("b", "r")], ended)
        self.assertTrue(all(r["outcome"] == "ended" for r in rows))
        self.assertTrue(all(r["detail"] == "killed" for r in rows))

    def test_teardown_reports_already_ended_and_errors_without_crashing(self):
        def end_fn(name, _reason):
            if name == "boom":
                raise RuntimeError("no such session")
            return {"name": name, "already_ended": True, "killed": False}

        rows = fabup.teardown([{"name": "gone"}, {"name": "boom"}], end_fn)
        by = {r["name"]: r for r in rows}
        self.assertEqual("already-ended", by["gone"]["outcome"])
        self.assertEqual("error", by["boom"]["outcome"])
        self.assertIn("no such session", by["boom"]["detail"])


if __name__ == "__main__":
    unittest.main()
