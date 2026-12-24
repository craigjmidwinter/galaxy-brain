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


EXAMPLE = os.path.join(REPO_ROOT, "examples", "fabric-lanes.yml")

EXAMPLE_AS_JSON = {
    "version": 1,
    "project": "demo-proj",
    "remote": "git@github.com:example/demo-proj.git",
    "runbook": "RUNBOOK.md",
    "roles": {"builder": {"instructions": "roles/builder.md", "harness": "claude",
                          "model": "claude-sonnet-5", "priority": "internal"}},
    "sessions": [{"name": "demo-build-1", "kind": "lane", "role": "builder",
                  "lane": {"push": "none", "ttl": "14d", "idle_reap": "24h"}}],
}

AUTHORITY = ("branches", "budget", "may_run", "permission_mode", "worker", "host", "node", "key",
             "deploy_key")

AUTHORITY_TAIL = " is authority and comes from a grant or the operator's policy, not the project file"


def lanes_file():
    return json.loads(json.dumps(EXAMPLE_AS_JSON))


class LaneExample(unittest.TestCase):
    def test_example_loads(self):
        pf = projectfile.load(EXAMPLE)
        self.assertTrue(pf.ok, pf.problems)
        (lane,) = pf.lanes()
        self.assertEqual("demo-build-1", lane["name"])
        self.assertEqual("demo-proj--demo-build-1", lane["session"])
        self.assertEqual("builder", lane["role"])
        for key in ("select", "labels"):
            self.assertEqual({}, lane[key])
        for key in ("requires", "needs"):
            self.assertEqual([], lane[key])
        self.assertEqual({"push": "none", "template": "", "ref": "HEAD", "worktree_owner": "self",
                          "ttl": "14d", "idle_reap": "24h", "on_merged": "keep",
                          "isolation": "none"}, lane["lane"])
        self.assertEqual([], pf.session_requests())
        self.assertEqual("git@github.com:example/demo-proj.git", pf.remote)
        self.assertEqual("RUNBOOK.md", pf.runbook)
        self.assertEqual("agent", pf.roles["builder"]["worker_class"])
        self.assertEqual({}, pf.lifecycle)

    def test_the_same_example_as_json_loads_identically(self):
        a = projectfile.load(EXAMPLE)
        b = projectfile.loads(json.dumps(EXAMPLE_AS_JSON))
        a.path = b.path = ""
        self.assertEqual(a.__dict__, b.__dict__)

    def test_up_still_requests_the_other_sessions(self):
        data = lanes_file()
        data["sessions"].append({"name": "manager", "role": "builder"})
        pf = projectfile.parse(data)
        self.assertTrue(pf.ok, pf.problems)
        self.assertEqual(["manager"], [r["name"] for r in pf.session_requests()])

    def test_lifecycle_custom_state_and_full_lane(self):
        data = lanes_file()
        row = {"places": False, "reaps_idle": True, "evicts": False, "quiet": True}
        data["lifecycle"] = {"states": {"paused": row}}
        data["sessions"].append({"name": "second", "kind": "lane", "role": "builder", "lane": {
            "push": "branch", "template": "feature", "isolation": "docker", "ref": "main",
            "worktree_owner": "demo-build-1", "on_merged": "reap"}})
        pf = projectfile.parse(data)
        self.assertTrue(pf.ok, pf.problems)
        self.assertEqual({"states": {"paused": row}}, pf.lifecycle)
        self.assertEqual("demo-build-1", pf.lanes()[1]["lane"]["worktree_owner"])


class LaneRefusals(unittest.TestCase):
    def assertProblem(self, data, prefix):
        probs = projectfile.parse(data).problems
        self.assertTrue(any(p.startswith(prefix) for p in probs), (prefix, probs))

    def test_remote(self):
        for bad in ("http://x/y", "git@h:a b", "file:///x", 7, "https://" + "a" * 300,
                    "https://x\n"):
            data = lanes_file()
            data["remote"] = bad
            self.assertProblem(data, "remote must be a git URL (git@host:path, ssh:// or "
                                     "https://), got %r" % (bad,))
        for good_url in ("ssh://git@h/a.git", "https://h/a.git"):
            data = lanes_file()
            data["remote"] = good_url
            self.assertTrue(projectfile.parse(data).ok)

    def test_remote_with_credentials_is_refused_without_quoting_it(self):
        message = "remote must not carry credentials (user:password@ or token@ in the URL)"
        for bad in ("https://s3cret@h/x.git", "https://user:s3cret@h/x.git",
                    "ssh://user:s3cret@h/x.git", "HTTPS://s3cret@h/x.git",
                    "http://s3cret@h/x.git", "https://s3cret@h/x y",
                    "https://s3cret@h/" + "a" * 300, ["https://s3cret@h/x.git"]):
            data = lanes_file()
            data["remote"] = bad
            probs = projectfile.parse(data).problems
            self.assertIn(message, probs)
            self.assertNotIn("s3cret", " ".join(probs))
        for good in ("ssh://git@host/x.git", "ssh://git@host:22/x.git", "git@host:x.git",
                     "https://h/x@y.git"):
            data = lanes_file()
            data["remote"] = good
            self.assertTrue(projectfile.parse(data).ok, good)

    def test_remote_with_query_fragment_or_control_is_refused_without_quoting_it(self):
        message = "remote must be a plain git URL without a query, fragment or control characters"
        for bad in ("https://h/x.git?access_token=SECRET", "https://h/x.git#frag",
                    "ssh://h/x.git?t=SECRET", "https://h/x\x1b]0;pwn\x07.git", "https://h\u00e9.example/x.git") + (
                    "git@h:x.git?access_token=SECRET", "https://h/x y?t=SECRET",
                    "https://h/" + "a" * 300 + "?t=SECRET", ["https://h/x.git?t=SECRET"],
                    ["https://h/\x1b.git"]):
            data = lanes_file()
            data["remote"] = bad
            probs = projectfile.parse(data).problems
            self.assertIn(message, probs, repr(bad))
            for text in ("SECRET", "#frag", "pwn", "x1b", "\x1b", "\u00e9"):
                self.assertNotIn(text, " ".join(probs), repr(bad))

    def test_runbook_and_instructions_paths(self):
        for bad in ("/etc/x", "C:x", "a/../b", "..", "a\\b", "a" * 201, "", 3):
            data = lanes_file()
            data["runbook"] = bad
            self.assertProblem(data, "runbook must be a relative path inside the repo, got %r"
                               % (bad,))
            data = lanes_file()
            data["roles"]["builder"]["instructions"] = bad
            self.assertProblem(data, "roles.builder: instructions must be a relative path "
                                     "inside the repo, got %r" % (bad,))

    def test_role_fields(self):
        for key, bad in (("harness", "vim"), ("model", "a b"), ("worker_class", "Big"),
                         ("priority", "low"), ("surprise", 1)):
            data = lanes_file()
            data["roles"]["builder"][key] = bad
            probs = projectfile.parse(data).problems
            self.assertTrue(any(p.startswith("roles.builder: ") and key in p for p in probs),
                            probs)
        data = lanes_file()
        del data["roles"]["builder"]["instructions"]
        self.assertProblem(data, "roles.builder: instructions is required")
        data = lanes_file()
        data["roles"]["bad name"] = {"instructions": "a"}
        self.assertProblem(data, "roles: name must be a slug")

    def test_authority_keys_in_a_role_a_lane_and_a_lane_session(self):
        for key in AUTHORITY:
            for where, pick in (("roles.builder", lambda d: d["roles"]["builder"]),
                                ("sessions[0].lane", lambda d: d["sessions"][0]["lane"]),
                                ("sessions[0]", lambda d: d["sessions"][0])):
                data = lanes_file()
                pick(data)[key] = "x"
                probs = projectfile.parse(data).problems
                self.assertEqual(["%s: %r%s" % (where, key, AUTHORITY_TAIL)], probs)

    def test_lifecycle(self):
        row = {"places": True, "reaps_idle": False, "evicts": False, "quiet": False}
        for name in ("active", "dormant", "archived"):
            data = lanes_file()
            data["lifecycle"] = {"states": {name: row}}
            self.assertProblem(data, "lifecycle.states: %r is built in" % name)
        for bad, prefix in (
                ({"states": {"p": dict(row, quiet="no")}}, "lifecycle.states.p: quiet "),
                ({"states": {"p": {"places": True}}}, "lifecycle.states.p: reaps_idle "),
                ({"states": {"p": dict(row, extra=True)}}, "lifecycle.states.p: unknown key"),
                ({"states": {}, "x": 1}, "lifecycle: unknown key 'x'"),
                ({}, "lifecycle: states is required"),
                ([], "lifecycle must be a mapping")):
            data = lanes_file()
            data["lifecycle"] = bad
            self.assertProblem(data, prefix)

    def test_role_reference(self):
        data = lanes_file()
        data["sessions"][0]["role"] = "nobody"
        self.assertProblem(data, "sessions[0]: role must name a declared role, got 'nobody'")
        del data["sessions"][0]["role"]
        self.assertProblem(data, "sessions[0]: kind lane needs a role")

    def test_lane_needs_remote(self):
        data = lanes_file()
        del data["remote"]
        self.assertProblem(data, "sessions[0]: kind lane needs a top-level remote")

    def test_lane_command_and_cwd(self):
        for key, value in (("command", ["x"]), ("cwd", "/tmp")):
            data = lanes_file()
            data["sessions"][0][key] = value
            self.assertProblem(data, "sessions[0]: a lane's command and cwd are derived, "
                                     "remove %r" % key)

    def test_lane_on_another_kind(self):
        data = lanes_file()
        data["sessions"] = [{"name": "m", "lane": {}}]
        self.assertProblem(data, "sessions[0]: lane is only allowed on a kind lane session")

    def test_lane_values(self):
        for key, bad in (("push", "all"), ("ref", " "), ("ttl", "0d"), ("ttl", "1w"),
                         ("idle_reap", "10000h"), ("on_merged", "x"), ("isolation", "vm"),
                         ("surprise", 1)):
            data = lanes_file()
            data["sessions"][0]["lane"][key] = bad
            probs = projectfile.parse(data).problems
            self.assertTrue(any(p.startswith("sessions[0].lane: ") and key in p for p in probs),
                            probs)

    def test_push_branch_and_template(self):
        data = lanes_file()
        data["sessions"][0]["lane"].update(push="branch", isolation="uid")
        self.assertProblem(data, "sessions[0]: push branch needs a template")
        data["sessions"][0]["lane"].update(template="t", isolation="none")
        self.assertProblem(data, "sessions[0]: push branch needs isolation uid or docker")
        data = lanes_file()
        data["sessions"][0]["lane"]["template"] = "t"
        self.assertProblem(data, "sessions[0]: template is only allowed with push branch")

    def test_worktree_owner(self):
        for owner in ("manager", "nobody", "demo-build-1"):
            data = lanes_file()
            data["sessions"].append({"name": "manager"})
            data["sessions"][0]["lane"]["worktree_owner"] = owner
            self.assertProblem(data, "sessions[0].lane: worktree_owner must be self or the name "
                                     "of another lane session in this file, got %r" % owner)

    def test_lane_session_name(self):
        for name in ("a" * 54, "a--b"):
            data = lanes_file()
            data["sessions"][0]["name"] = name
            self.assertProblem(data, "sessions[0]: lane session name demo-proj--%s must be at "
                                     "most 64 characters" % name)
        data = lanes_file()
        data["sessions"][0]["name"] = "a" * 53
        self.assertTrue(projectfile.parse(data).ok)


if __name__ == "__main__":
    unittest.main()
