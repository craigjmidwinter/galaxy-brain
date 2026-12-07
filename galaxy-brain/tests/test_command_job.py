"""Command jobs — a job that runs a declared argv (a test suite, a build) instead of `claude`.

The first real user workload (getvect's suite) is a command, not a prompt, and the fabric's
job model was agent-only. This proves the three layers a command job touches: the spec's
prompt/prompt_file/command xor, dispatch skipping the agent-auth gate (a command needs no
`claude`), and the runner spawning the declared argv rather than an agent.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from galaxybrain import dispatch, runner as runner_mod, spec as spec_mod

SHA = "a" * 40
FP = "SHA256:AAAACMDAAAACMDAAAACMDAAAACMDAAAACMDAAAAC"


def linux_inv():
    return {FP: {"name": "vmbox", "labels": {"os": "linux"}}}


class SpecXor(unittest.TestCase):
    def _spec(self, **kw):
        base = dict(job_id="20260818-120000-abcdef", requester="conductor",
                    assignee={"name": "vmbox", "fingerprint": FP},
                    repo="/r", ref=SHA, artifact="report.txt", timeout_s=600,
                    selectors={}, requires=[], needs=[])
        base.update(kw)
        return spec_mod.JobSpec(**base)

    def test_a_command_job_is_valid_with_no_prompt(self):
        s = self._spec(command=["npm", "test"])
        self.assertEqual([], spec_mod.validate(s))
        self.assertTrue(s.is_command())

    def test_prompt_and_command_together_are_refused(self):
        s = self._spec(prompt="do it", command=["npm", "test"])
        self.assertTrue(any("2 are" in p for p in spec_mod.validate(s)))

    def test_command_as_a_shell_string_is_refused(self):
        s = self._spec(command="npm test && rm -rf /")
        self.assertTrue(any("argv list" in p for p in spec_mod.validate(s)))

    def test_empty_command_is_refused(self):
        s = self._spec(command=[])
        # empty list -> not a command and no prompt -> "none is"
        self.assertTrue(any("none is" in p for p in spec_mod.validate(s)))

    def test_command_survives_dict_round_trip(self):
        s = self._spec(command=["node", "scripts/run-tests.mjs"])
        again = spec_mod.JobSpec.from_dict(s.to_dict())
        self.assertEqual(["node", "scripts/run-tests.mjs"], again.command)
        self.assertTrue(again.is_command())
        self.assertIn("command", s.to_dict())


class DispatchSkipsAuth(unittest.TestCase):
    def setUp(self):
        # Isolate FABRIC_STATE/FABRIC_BUS into a throwaway dir: `dispatch.place` appends a
        # `job-queued` event, and without this the placements below leaked onto the REAL cockpit
        # bus every test run (CONTRACT §0.2 — a test must not write outside its mkdtemp).
        self.tmp = tempfile.mkdtemp(prefix="fabric-cmdjob-")
        self.saved = {k: os.environ.get(k) for k in ("FABRIC_STATE", "FABRIC_BUS")}
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_command_job_places_without_agent_auth(self):
        """The gate that refuses a runner with no `claude` must NOT fire for a command job:
        auth_source says so, and a fake auth checker that would REFUSE is never consulted."""
        def refuse(_timeout, _target):
            raise AssertionError("the agent-auth gate ran for a command job")
        req = dispatch.Request(repo="/r", ref=SHA, command=["npm", "test"],
                               selectors={"os": "linux"}, artifact="report.txt", timeout_s=600)
        result = dispatch.place(req, inventory=linux_inv(), auth_check=refuse)
        self.assertEqual("queued", result["outcome"])
        self.assertIn("command job", result["auth_source"])

    def test_agent_job_still_faces_the_gate(self):
        seen = {}
        def gate(_timeout, target):
            seen["ran"] = True
            return True, "ok"
        req = dispatch.Request(repo="/r", ref=SHA, prompt="do it",
                               selectors={"os": "linux"}, artifact="report.txt", timeout_s=600)
        dispatch.place(req, inventory=linux_inv(), auth_check=gate)
        self.assertTrue(seen.get("ran"), "the agent-auth gate must still run for an agent job")


class RunnerArgv(unittest.TestCase):
    def _spec(self, **kw):
        base = dict(job_id="20260818-120000-abcdef", requester="conductor",
                    assignee={"name": "vmbox", "fingerprint": FP},
                    repo="/r", ref=SHA, artifact="report.txt", timeout_s=600,
                    selectors={}, requires=[], needs=[])
        base.update(kw)
        return spec_mod.JobSpec(**base)

    def test_command_job_argv_is_the_command_itself_no_claude(self):
        s = self._spec(command=["bash", "-lc", "npm ci && npm test"])
        argv = runner_mod.default_argv(s, "/tmp/wt")
        self.assertEqual(["bash", "-lc", "npm ci && npm test"], argv)
        self.assertNotIn("claude", argv)

    def test_agent_job_argv_is_still_claude(self):
        s = self._spec(prompt="write output")
        argv = runner_mod.default_argv(s, "/tmp/wt")
        self.assertEqual("claude", argv[0])
        self.assertIn("--permission-mode", argv)


class UnclaimableAssigneeGuard(unittest.TestCase):
    """`place` refuses an assignee that is not an admitted runner (durable fix, 2026-08-18).

    A job addressed to a machine the operator never admitted (C-6) is unclaimable by
    construction — no such runner tails the conductor — so it would sit queued forever. This is
    the guard against the exact orphan a leaky test once posted (`vmbox`). The gate only fires
    once admissions exist; an empty admitted-peers cannot say "not admitted" and never blocks.
    """
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-guard-")
        self.saved = {k: os.environ.get(k) for k in ("FABRIC_STATE", "FABRIC_BUS")}
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")

    def tearDown(self):
        for k, v in self.saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self):
        return dispatch.Request(repo="/r", ref=SHA, command=["npm", "test"],
                                selectors={"os": "linux"}, artifact="report.txt", timeout_s=600)

    def test_unadmitted_assignee_is_refused_at_post_time(self):
        # admitted-peers exists but does NOT contain vmbox's fingerprint -> unclaimable -> refused
        result = dispatch.place(self._req(), inventory=linux_inv(),
                                admitted={"SHA256:SOMEONEELSE": "other-box"})
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("not an admitted runner", result["reason"])
        self.assertIn("unclaimable", result["reason"])
        self.assertIn("vmbox", result["reason"])

    def test_admitted_assignee_places(self):
        result = dispatch.place(self._req(), inventory=linux_inv(),
                                admitted={FP: "vmbox"})
        self.assertEqual("queued", result["outcome"])

    def test_empty_admissions_do_not_gate(self):
        # a fresh conductor with no admissions cannot say "not admitted" -> placement proceeds
        result = dispatch.place(self._req(), inventory=linux_inv(), admitted={})
        self.assertEqual("queued", result["outcome"])


if __name__ == "__main__":
    unittest.main()
