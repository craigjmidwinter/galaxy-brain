"""Tests for the project file loader (`.fabric.yml` / `.fabric.json` -> ProjectFile).

Pure and total: every acceptance here runs without a fabric, a bus, or git. The loader turns a
project's declarations into the exact kwargs `dispatch.request_session` / `dispatch.post` expect,
and refuses malformed input by NAMING the problem rather than raising or guessing.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import projectfile


def good():
    return {
        "version": 1,
        "project": "orchard",
        "sessions": [
            {"name": "manager", "select": {"os": "linux"}, "needs": ["ANTHROPIC_API_KEY"],
             "command": ["bash", "-lc", "exec orchard-manager"]},
        ],
        "jobs": [
            {"name": "suite", "repo": ".", "ref": "HEAD", "select": {"os": "linux"},
             "requires": ["node --version"], "artifact": "test-report.txt",
             "timeout": 1800, "command": ["npm", "test"]},
        ],
    }


class ParseHappyPath(unittest.TestCase):
    def test_valid_file_is_ok(self):
        pf = projectfile.parse(good())
        self.assertTrue(pf.ok, pf.problems)
        self.assertEqual("orchard", pf.project)
        self.assertEqual(1, len(pf.sessions))
        self.assertEqual(1, len(pf.jobs))

    def test_session_requests_map_to_dispatch_kwargs(self):
        pf = projectfile.parse(good())
        (req,) = pf.session_requests()
        self.assertEqual("manager", req["name"])
        self.assertEqual("pinned", req["kind"])          # defaulted
        self.assertEqual({"os": "linux"}, req["selectors"])   # select -> selectors
        self.assertEqual(["ANTHROPIC_API_KEY"], req["needs"])
        self.assertEqual(["bash", "-lc", "exec orchard-manager"], req["command"])

    def test_job_posts_map_to_dispatch_kwargs(self):
        pf = projectfile.parse(good())
        (post,) = pf.job_posts()
        self.assertEqual(".", post["repo"])
        self.assertEqual("HEAD", post["ref"])            # left for the CLI to resolve to a sha
        self.assertEqual({"os": "linux"}, post["selectors"])
        self.assertEqual(1800, post["timeout_s"])        # timeout -> timeout_s
        self.assertEqual(["npm", "test"], post["command"])
        self.assertNotIn("prompt", post)

    def test_defaults(self):
        pf = projectfile.parse({"version": 1, "project": "p",
                                "jobs": [{"artifact": "a", "command": ["x"]}]})
        self.assertTrue(pf.ok, pf.problems)
        (post,) = pf.job_posts()
        self.assertEqual(".", post["repo"])
        self.assertEqual("HEAD", post["ref"])
        self.assertEqual(projectfile.DEFAULT_TIMEOUT_S, post["timeout_s"])

    def test_agent_job_uses_prompt(self):
        pf = projectfile.parse({"version": 1, "project": "p",
                                "jobs": [{"artifact": "a", "prompt": "do the thing"}]})
        self.assertTrue(pf.ok, pf.problems)
        (post,) = pf.job_posts()
        self.assertEqual("do the thing", post["prompt"])
        self.assertNotIn("command", post)

    def test_agent_field_on_prompt_job_flows_to_the_post(self):
        pf = projectfile.parse({"version": 1, "project": "p",
                                "jobs": [{"artifact": "a", "prompt": "x", "agent": "codex"}]})
        self.assertTrue(pf.ok, pf.problems)
        (post,) = pf.job_posts()
        self.assertEqual("codex", post["agent"])

    def test_absent_agent_leaves_the_post_key_off(self):
        # "" -> claude by default; job_posts omits the key so the pre-agnostic wire form is
        # unchanged for every job that never named an agent.
        pf = projectfile.parse({"version": 1, "project": "p",
                                "jobs": [{"artifact": "a", "prompt": "x"}]})
        (post,) = pf.job_posts()
        self.assertNotIn("agent", post)


class ParseRefusals(unittest.TestCase):
    def _problems(self, data):
        return projectfile.parse(data).problems

    def test_wrong_version(self):
        self.assertTrue(any("version" in p for p in self._problems(
            {"version": 2, "project": "p", "jobs": [{"artifact": "a", "command": ["x"]}]})))

    def test_bad_project_slug(self):
        self.assertTrue(any("project" in p for p in self._problems(
            {"version": 1, "project": "not a slug!", "jobs": [{"artifact": "a",
                                                               "command": ["x"]}]})))

    def test_unknown_top_key(self):
        self.assertTrue(any("services" in p for p in self._problems(
            {"version": 1, "project": "p", "services": {},
             "jobs": [{"artifact": "a", "command": ["x"]}]})))

    def test_command_string_is_refused(self):
        probs = self._problems({"version": 1, "project": "p",
                                "jobs": [{"artifact": "a", "command": "npm test"}]})
        self.assertTrue(any("argv" in p.lower() for p in probs), probs)

    def test_agent_on_command_job_is_refused(self):
        probs = self._problems({"version": 1, "project": "p",
                                "jobs": [{"artifact": "a", "command": ["x"], "agent": "codex"}]})
        self.assertTrue(any("agent" in p and "command job" in p for p in probs), probs)

    def test_command_and_prompt_are_mutually_exclusive(self):
        probs = self._problems({"version": 1, "project": "p",
                                "jobs": [{"artifact": "a", "command": ["x"], "prompt": "y"}]})
        self.assertTrue(any("exactly one" in p for p in probs), probs)

    def test_job_needs_command_or_prompt(self):
        probs = self._problems({"version": 1, "project": "p", "jobs": [{"artifact": "a"}]})
        self.assertTrue(any("command" in p and "prompt" in p for p in probs), probs)

    def test_job_needs_artifact(self):
        probs = self._problems({"version": 1, "project": "p",
                                "jobs": [{"command": ["x"]}]})
        self.assertTrue(any("artifact" in p for p in probs), probs)

    def test_timeout_out_of_range(self):
        probs = self._problems({"version": 1, "project": "p",
                                "jobs": [{"artifact": "a", "command": ["x"],
                                          "timeout": 999999}]})
        self.assertTrue(any("timeout" in p for p in probs), probs)

    def test_bad_session_name(self):
        probs = self._problems({"version": 1, "project": "p",
                                "sessions": [{"name": "bad name", "command": ["x"]}]})
        self.assertTrue(any("name" in p for p in probs), probs)

    def test_bad_session_kind(self):
        probs = self._problems({"version": 1, "project": "p",
                                "sessions": [{"name": "s", "kind": "weird"}]})
        self.assertTrue(any("kind" in p for p in probs), probs)

    def test_empty_declares_nothing(self):
        probs = self._problems({"version": 1, "project": "p"})
        self.assertTrue(any("at least one" in p for p in probs), probs)

    def test_top_level_not_a_mapping(self):
        self.assertTrue(projectfile.parse([1, 2, 3]).problems)


class LoadFromDisk(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-projectfile-")

    def _write(self, name, content):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path

    def test_load_json_content(self):
        path = self._write(".fabric.json", json.dumps(good()))
        pf = projectfile.load(path)
        self.assertTrue(pf.ok, pf.problems)
        self.assertEqual("orchard", pf.project)

    def test_yml_with_json_content_loads(self):
        # A .fabric.yml whose content is JSON parses today (YAML-subset parser pending §3).
        path = self._write(".fabric.yml", json.dumps(good()))
        self.assertTrue(projectfile.load(path).ok)

    def test_yaml_content_loads(self):
        yml = ("version: 1\n"
               "project: orchard\n"
               "jobs:\n"
               "  - name: suite\n"
               "    artifact: test-report.txt\n"
               "    requires:\n"
               "      - node --version\n"
               "    command: [\"npm\", \"test\"]\n")
        pf = projectfile.load(self._write(".fabric.yml", yml))
        self.assertTrue(pf.ok, pf.problems)
        self.assertEqual("orchard", pf.project)
        (post,) = pf.job_posts()
        self.assertEqual(["npm", "test"], post["command"])
        self.assertEqual(["node --version"], post["requires"])

    def test_unsupported_yaml_is_a_clear_problem_not_a_crash(self):
        # A block scalar is refused by name, not mis-parsed.
        pf = projectfile.load(self._write(".fabric.yml",
                                          "version: 1\nproject: p\nnote: |\n  multi\n  line\n"))
        self.assertFalse(pf.ok)
        self.assertTrue(any("could not parse" in p for p in pf.problems), pf.problems)

    def test_missing_file_is_a_problem_not_a_crash(self):
        pf = projectfile.load(os.path.join(self.tmp, "nope.json"))
        self.assertTrue(any("cannot read" in p for p in pf.problems))

    def test_empty_file(self):
        path = self._write(".fabric.json", "   ")
        self.assertTrue(any("empty" in p for p in projectfile.load(path).problems))

    def test_default_path_finds_the_file(self):
        self._write(".fabric.json", json.dumps(good()))
        self.assertTrue(projectfile.default_path(self.tmp).endswith(".fabric.json"))
        self.assertEqual("", projectfile.default_path(tempfile.mkdtemp()))


if __name__ == "__main__":
    unittest.main()
