"""Tests for the pluggable agent registry (`galaxybrain/agents.py`) and its wiring.

The registry is pure over injected `which`/health, so presence, auth, the per-kind argv, and
the placement verdict are all asserted without a `claude`/`codex` binary or a running daemon.
The wiring assertions pin the two invariants the pass promised: the CLAUDE argv is byte-for-byte
what it was before agent-agnosticism, and a non-claude agent is refused at placement when it is
absent — reason named.
"""
from __future__ import annotations

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import agents, dispatch, runner, spec as spec_mod


def which_none(_binary):
    return None


def which_all(binary):
    return "/usr/bin/" + binary


class Registry(unittest.TestCase):
    def test_the_two_shipped_kinds_are_registered(self):
        self.assertEqual(["claude", "codex"], agents.kinds())
        self.assertEqual("claude", agents.DEFAULT)

    def test_claude_invoke_is_the_exact_legacy_argv(self):
        # The promise: adopting the registry changes claude's argv by nothing at all.
        self.assertEqual(["claude", "-p", "hello", "--permission-mode", "acceptEdits"],
                         agents.invoke("claude", "hello"))

    def test_codex_invoke_is_the_noninteractive_form(self):
        self.assertEqual(
            ["codex", "exec", "--skip-git-repo-check",
             "--dangerously-bypass-approvals-and-sandbox", "hello"],
            agents.invoke("codex", "hello"))

    def test_invoke_unknown_kind_raises_naming_the_known_set(self):
        with self.assertRaises(KeyError):
            agents.invoke("grok", "hi")

    def test_probe_all_reports_presence_off_injected_which(self):
        present = agents.probe_all(which_all)
        self.assertTrue(present["claude"]["present"])
        self.assertTrue(present["codex"]["present"])
        absent = agents.probe_all(which_none)
        self.assertFalse(absent["claude"]["present"])
        self.assertFalse(absent["codex"]["present"])


class Judge(unittest.TestCase):
    def _health(self, agents_block):
        return {"agents": agents_block}

    def test_codex_present_and_authed_is_approved(self):
        ok, reason = agents.judge(
            "codex", self._health({"codex": {"present": True, "auth": {"state": "present"}}}), 60)
        self.assertTrue(ok, reason)

    def test_codex_present_but_not_logged_in_is_refused(self):
        ok, reason = agents.judge(
            "codex", self._health({"codex": {"present": True, "auth": {"state": "absent"}}}), 60)
        self.assertFalse(ok)
        self.assertIn("not logged in", reason)

    def test_codex_absent_is_refused_naming_the_fix(self):
        ok, reason = agents.judge(
            "codex", self._health({"codex": {"present": False, "auth": {"state": "absent"}}}), 60)
        self.assertFalse(ok)
        self.assertIn("not present", reason)

    def test_unmeasured_agent_is_refused_never_approved(self):
        # The §16.14 asymmetry generalised: no health at all -> refuse, not pass.
        ok, reason = agents.judge("codex", None, 60)
        self.assertFalse(ok)
        ok2, _ = agents.judge("codex", {}, 60)          # health present, agents block missing
        self.assertFalse(ok2)

    def test_unknown_kind_is_refused(self):
        ok, reason = agents.judge("grok", self._health({}), 60)
        self.assertFalse(ok)
        self.assertIn("grok", reason)


class DefaultArgvWiring(unittest.TestCase):
    def _spec(self, **over):
        f = dict(job_id="a" * 6, requester="conductor", repo="/r", ref="HEAD",
                 artifact="o.txt", timeout_s=60, assignee={"name": "laptop"})
        f.update(over)
        return spec_mod.JobSpec(**f)

    def test_claude_prompt_argv_is_unchanged(self):
        s = self._spec(prompt="do it")
        self.assertEqual(["claude", "-p", "do it", "--permission-mode", "acceptEdits"],
                         runner.default_argv(s, "/tmp/wt"))

    def test_empty_agent_defaults_to_claude(self):
        s = self._spec(prompt="x", agent="")
        self.assertEqual("claude", runner.default_argv(s, "/tmp/wt")[0])

    def test_codex_prompt_argv_uses_the_registry(self):
        s = self._spec(prompt="x", agent="codex")
        self.assertEqual(agents.invoke("codex", "x"), runner.default_argv(s, "/tmp/wt"))

    def test_permission_mode_constants_agree(self):
        # One policy, named once: the runner's constant and the registry's must not drift.
        self.assertEqual(runner.AGENT_PERMISSION_MODE, agents.CLAUDE_PERMISSION_MODE)


class SpecValidation(unittest.TestCase):
    def _spec(self, **over):
        f = dict(job_id="a" * 6, requester="conductor", repo="/r", ref="HEAD",
                 artifact="o.txt", timeout_s=60, assignee={"name": "laptop"})
        f.update(over)
        return spec_mod.JobSpec(**f)

    def test_known_agent_on_prompt_job_is_valid(self):
        self.assertEqual([], [p for p in spec_mod.validate(self._spec(prompt="x", agent="codex"))
                              if "agent" in p])

    def test_unknown_agent_is_refused_by_name(self):
        problems = [p for p in spec_mod.validate(self._spec(prompt="x", agent="grok"))
                    if "unknown agent" in p]
        self.assertEqual(1, len(problems))

    def test_agent_on_command_job_is_refused(self):
        problems = [p for p in spec_mod.validate(self._spec(command=["pytest"], agent="codex"))
                    if "command job" in p]
        self.assertEqual(1, len(problems))

    def test_agent_round_trips_through_the_wire_form(self):
        d = self._spec(prompt="x", agent="codex").to_dict()
        self.assertEqual("codex", d["agent"])
        self.assertEqual("codex", spec_mod.JobSpec.from_dict(d).agent)


class PlacementGate(unittest.TestCase):
    FP = "SHA256:AAAAHOSTXAAAAAAAAHOSTXAAAAAAAAHOSTXAAAAA"

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix="fabric-agents-place-")
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "bus.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "bus.jsonl")

    def _req(self, **over):
        f = dict(repo=os.path.join(self.tmp, "d.git"), ref="a" * 40, prompt="go",
                 selectors={"os": "linux"}, artifact="o.md", timeout_s=600)
        f.update(over)
        return dispatch.Request(**f)

    def _inv(self):
        return {self.FP: {"name": "host-a", "labels": {"os": "linux"}}}

    def _health(self, codex_block):
        return {"agent_auth": {"present": True, "state": "unverifiable"},
                "agents": {"codex": codex_block,
                           "claude": {"present": True, "auth": {"state": "unverifiable"}}}}

    def test_codex_authed_target_is_queued_via_target_health(self):
        r = dispatch.place(self._req(agent="codex"), inventory=self._inv(),
                           health=self._health({"present": True, "auth": {"state": "present"}}))
        self.assertEqual("queued", r["outcome"])
        self.assertEqual("target-health", r["auth_source"])

    def test_codex_absent_target_is_unassigned_reason_named(self):
        r = dispatch.place(self._req(agent="codex"), inventory=self._inv(),
                           health=self._health({"present": False, "auth": {"state": "absent"}}))
        self.assertEqual("unassigned", r["outcome"])
        self.assertIn("codex", r["auth"])

    def test_no_health_for_nonclaude_agent_refuses_when_absent_locally(self):
        # Inject a probe that reports codex absent on THIS machine -> refused, not approved.
        original = agents.probe_all
        agents.probe_all = lambda which=None: {"codex": {"present": False,
                                                         "auth": {"state": "absent"}}}
        try:
            r = dispatch.place(self._req(agent="codex"), inventory=self._inv())
            self.assertEqual("unassigned", r["outcome"])
            self.assertEqual("local-agent-probe", r.get("auth_source"))
        finally:
            agents.probe_all = original


if __name__ == "__main__":
    unittest.main()
