"""galaxybrain/laneup.py and `gb lane up`: every side effect is a fake in `deps`."""
import copy
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from galaxybrain import (bus, dispatch, events, lanecli, laneup, lanes, projectfile,  # noqa: E402
                         projectops)

NOW = 1798000000
SHA = "a" * 40
FILE_SHA = "0123abcd" + "f" * 56
PATH = "/srv/gb/.fabric/projects-work/proj/alpha"
REQ = "r-00000000000a"
PROMPT = ("You are lane alpha of project proj. Read docs/dev.md, then RUNBOOK.md. Work on branch "
          "lane/alpha/work. This lane does not push; hand work back as the runbook says.")


def project_doc(**lane_overrides):
    alpha = {"push": "none", "ttl": "2h"}
    alpha.update(lane_overrides)
    return {
        "version": 1, "project": "proj", "remote": "https://example.com/proj.git",
        "runbook": "RUNBOOK.md",
        "roles": {"dev": {"instructions": "docs/dev.md", "worker_class": "agent",
                          "model": "opus"},
                  "cx": {"instructions": "docs/cx.md", "harness": "codex"}},
        "sessions": [
            {"name": "alpha", "kind": "lane", "role": "dev", "lane": alpha},
            {"name": "beta", "kind": "lane", "role": "dev",
             "lane": {"worktree_owner": "alpha"}},
            {"name": "gamma", "kind": "lane", "role": "cx"},
        ],
    }


def policy(isolation="none", mode="default"):
    return {"version": 1,
            "classes": {"agent": {"select": {"os": "linux"}, "isolation": isolation,
                                  "permission_mode": mode, "may_run": ["proj"], "max_lanes": 4,
                                  "floors": {"disk_free_bytes": 10, "mem_available_bytes": 10}}},
            "defaults": {"ttl": "8h", "idle_reap": "2h", "max_ttl": "24h"}}


INVENTORY = {"fp1": {"name": "n1", "labels": {"os": "linux"}},
             "fp2": {"name": "n2", "labels": {"os": "linux"}}}
HEALTH = {"n1": {"ts": NOW - 10, "mem_available_bytes": 1000, "disk_free_bytes": 1000},
          "n2": {"ts": NOW - 10, "mem_available_bytes": 500, "disk_free_bytes": 500}}


def opened(node="n1", path=PATH, repo_config=(), created=True, req_id="r-0000000000aa",
           mirrored=True):
    ev = events.project_event("project-opened", "proj", {
        "id": "proj", "name": "alpha", "req_id": req_id, "sha": SHA, "created": created,
        "branch": "lane/alpha/work", "path": path, "repo_config": list(repo_config)},
        "opened", "runner/%s" % node)
    if mirrored:
        ev["origin"] = node
    return ev


def answer(state, rule="", req_id="r-0000000000aa", node="n1"):
    payload = {"id": "proj", "name": "alpha", "req_id": req_id}
    if rule:
        payload.update(rule=rule, rules=[rule])
    ev = events.project_event(state, "proj", payload, state, "runner/%s" % node)
    ev["origin"] = node
    return ev


def started(node="n1", spec_sha="s" * 64, name="proj--alpha"):
    ev = events.session_event("session-started", node, name, {"spec_sha256": spec_sha},
                              "session started", events.runner_subject(node))
    ev["origin"] = node
    return ev


class Fakes(object):
    """The deps, recording what was asked for."""

    def __init__(self, doc=None, record=None, folded=None, states=None, pol=None):
        self.doc = doc or project_doc()
        self.record = record if record is not None else {
            "id": "proj", "remote": "https://example.com/proj.git", "file_sha256": FILE_SHA,
            "repo_config_ack": []}
        self.folded = folded or {}
        self.states = states or {}
        self.policy = pol if pol is not None else policy()
        self.appended = []
        self.opens, self.sessions, self.evicts, self.waits = [], [], [], []
        self.open_answer = opened()
        self.open_raises = None
        self.session_result = {"outcome": "requested", "runner": "n1", "spec_sha256": "s" * 64}
        self.session_answer = started()
        self.evict_answer = answer("project-evicted")

    def get_project(self, pid):
        if pid != "proj":
            return None
        return dict(self.record), projectfile.parse(copy.deepcopy(self.doc))

    def request_open(self, project, name, remote, ref, branch, assignee, inventory=None):
        if self.open_raises:
            raise projectops.ProjectOpsError(self.open_raises)
        self.opens.append((project, name, remote, ref, branch, assignee))
        return {"proj": {"req_id": "r-0000000000aa"}}

    def request_evict(self, project, name, assignee, inventory=None, dry=False):
        self.evicts.append((project, name, assignee, dry))
        return {"proj": {"req_id": "r-0000000000bb"}}

    def request_session(self, **kwargs):
        self.sessions.append(kwargs)
        return dict(self.session_result)

    def wait_for(self, states, req_id, timeout_s):
        self.waits.append((tuple(states), req_id))
        if req_id == "r-0000000000aa":
            return self.open_answer
        return self.evict_answer

    def wait_session(self, session, node, spec_sha256, mark, timeout_s):
        self.waits.append((session, node, spec_sha256, mark))
        return self.session_answer

    def append(self, ev):
        self.assertless(ev)
        self.appended.append(ev)

    @staticmethod
    def assertless(ev):
        problems = events.validate(ev)
        if problems:
            raise AssertionError(problems)

    def deps(self):
        return {
            "get_project": self.get_project,
            "read_states": lambda: self.states,
            "read_lanes": lambda: self.folded,
            "load_policy": lambda: (self.policy, []),
            "read_inventory": lambda: INVENTORY,
            "read_health": lambda inv: HEALTH,
            "request_open": self.request_open,
            "request_session": self.request_session,
            "request_evict": self.request_evict,
            "wait_for": self.wait_for,
            "wait_session": self.wait_session,
            "bus_mark": lambda: 123,
            "append": self.append,
            "now": lambda: NOW,
            "new_req_id": lambda: REQ,
        }

    def states_appended(self):
        return [ev["state"] for ev in self.appended]


def owner_record(state="running", node="n2", path="/x/projects-work/proj/alpha"):
    return {"lane": "proj/alpha", "state": state, "node": node, "path": path, "sha": SHA}


class PlanRefusals(unittest.TestCase):
    def refused(self, fakes, name="alpha", node=None, task=None):
        p = laneup.plan("proj", name, node, task, fakes.deps())
        self.assertIn("refused", p)
        self.assertEqual(fakes.appended, [])
        return p["refused"]

    def test_unknown_project(self):
        f = Fakes()
        self.assertEqual(laneup.plan("nope", "alpha", None, None, f.deps())["refused"],
                         "unknown-project")

    def test_unknown_lane(self):
        self.assertEqual(self.refused(Fakes(), name="zeta"), "unknown-lane")

    def test_pinned_file_problem(self):
        doc = project_doc()
        doc["bogus"] = 1
        self.assertEqual(self.refused(Fakes(doc=doc)), "pinned-file")

    def test_project_state(self):
        f = Fakes(states={"proj": {"state": "stasis"}})
        self.assertEqual(self.refused(f), "project-state")
        f = Fakes(states={"proj": {"state": "undeclared"}})
        self.assertEqual(self.refused(f), "project-state")

    def test_already(self):
        for state in lanes.LIVE_STATES:
            f = Fakes(folded={"proj/alpha": {"state": state}})
            self.assertEqual(self.refused(f), "already", state)

    def test_failed_or_reaped_may_go_up_again(self):
        for state in ("reaped", "failed:session"):
            f = Fakes(folded={"proj/alpha": {"state": state, "node": "n1"}})
            self.assertNotIn("refused", laneup.plan("proj", "alpha", None, None, f.deps()))

    def test_not_built(self):
        doc = project_doc(push="branch", template="tpl", isolation="uid")
        self.assertEqual(self.refused(Fakes(doc=doc)), "not-built")
        doc = project_doc(isolation="uid")
        self.assertEqual(self.refused(Fakes(doc=doc)), "not-built")

    def test_owner_not_running(self):
        self.assertEqual(self.refused(Fakes(), name="beta"), "owner-not-running")
        f = Fakes(folded={"proj/alpha": owner_record(state="seeding")})
        self.assertEqual(self.refused(f, name="beta"), "owner-not-running")

    def test_owner_node(self):
        f = Fakes(folded={"proj/alpha": owner_record()})
        self.assertEqual(self.refused(f, name="beta", node="n1"), "owner-node")

    def test_bad_task(self):
        for task in ("/etc/passwd", "../x", "a/../../b", "C:/x", "a\\b"):
            self.assertEqual(self.refused(Fakes(), task=task), "bad-task", task)


class Run(unittest.TestCase):
    def up(self, fakes, name="alpha", node=None, task=None, dry_run=False):
        p = laneup.plan("proj", name, node, task, fakes.deps(), by="bosun")
        self.assertNotIn("refused", p)
        return laneup.run(p, fakes.deps(), dry_run=dry_run, wait_s=5)

    def failed(self, result, fakes, step, rule):
        self.assertEqual((result["exit"], result["step"], result["rule"]), (1, step, rule))
        last = fakes.appended[-1]
        self.assertEqual(last["state"], "lane-up-failed")
        self.assertEqual((last["lane"]["step"], last["lane"]["rule"], last["lane"]["req_id"]),
                         (step, rule, REQ))

    def test_happy_path(self):
        f = Fakes()
        r = self.up(f)
        self.assertEqual(r["exit"], 0)
        self.assertEqual(f.states_appended(), ["lane-requested", "lane-up"])
        req, up = (ev["lane"] for ev in f.appended)
        self.assertEqual(req["node"], "n1")                   # more headroom than n2
        self.assertEqual(req["spec_sha8"], "0123abcd")
        self.assertEqual(req["ttl_until"], NOW + 7200)
        self.assertEqual(req["idle_reap_s"], 7200)
        self.assertEqual(req["clearance_id"], "")
        self.assertEqual((req["by"], req["req_id"], req["role"]), ("bosun", REQ, "dev"))
        self.assertEqual(up, {"lane": "proj/alpha", "node": "n1", "session": "proj--alpha",
                              "path": PATH, "sha": SHA, "req_id": REQ})
        self.assertEqual(f.opens, [("proj", "alpha", "https://example.com/proj.git", "HEAD",
                                    "lane/alpha/work", "n1")])
        self.assertEqual(f.sessions, [{
            "name": "proj--alpha", "kind": "pinned",
            "command": ["claude", "--model=opus", "--permission-mode", "default", PROMPT],
            "cwd": PATH, "labels": {"project": "proj", "lane": "1", "role": "dev"},
            "selectors": {"node": "n1"}, "harness": "claude"}])
        self.assertEqual(f.waits[0], (("project-opened", "project-open-refused"),
                                      "r-0000000000aa"))
        self.assertEqual(f.waits[1], ("proj--alpha", "n1", "s" * 64, 123))
        self.assertEqual(f.evicts, [])
        # the fold reads the run as a running lane
        folded = lanes.fold(f.appended, now=NOW)
        self.assertEqual(folded["proj/alpha"]["state"], "running")
        self.assertEqual(folded["proj/alpha"]["path"], PATH)

    def test_node_option_is_honoured(self):
        f = Fakes()
        f.session_result["runner"] = "n2"
        f.open_answer = opened(node="n2")
        f.session_answer = started(node="n2")
        r = self.up(f, node="n2")
        self.assertEqual((r["exit"], r["node"]), (0, "n2"))

    def test_task_in_prompt(self):
        f = Fakes()
        self.up(f, task="tasks/t1.md")
        self.assertEqual(f.sessions[0]["command"][-1], PROMPT.replace(
            "RUNBOOK.md.", "RUNBOOK.md, then tasks/t1.md."))

    def test_argv_codex_and_no_runbook(self):
        doc = project_doc()
        del doc["runbook"]
        f = Fakes(doc=doc)
        f.session_answer = started(name="proj--gamma")
        f.open_answer = opened(path=PATH.replace("alpha", "gamma"))
        r = self.up(f, name="gamma")
        self.assertEqual(r["exit"], 0)
        self.assertEqual(r["argv"], [
            "codex", "You are lane gamma of project proj. Read docs/cx.md. Work on branch "
            "lane/gamma/work. This lane does not push; hand work back as the runbook says."])
        self.assertEqual(f.sessions[0]["harness"], "codex")

    def test_argv_helpers_byte_for_byte(self):
        self.assertEqual(laneup.harness_argv("claude", "", "default", "P"),
                         ["claude", "--permission-mode", "default", "P"])
        self.assertEqual(laneup.harness_argv("codex", "gpt-5", "auto", "P"),
                         ["codex", "--model=gpt-5", "P"])
        self.assertEqual(laneup.harness_argv("claude", "opus", "default", "P"),
                         ["claude", "--model=opus", "--permission-mode", "default", "P"])
        self.assertEqual(laneup.prompt_for("p", "n", "i.md"),
                         "You are lane n of project p. Read i.md. Work on branch lane/n/work. "
                         "This lane does not push; hand work back as the runbook says.")

    def test_a_model_that_reads_as_a_flag_is_refused_and_nothing_is_requested(self):
        for model in ("-x", "--foo", ".x", "_x", ":x"):
            for name, role in (("alpha", "dev"), ("gamma", "cx")):
                doc = project_doc()
                doc["roles"][role]["model"] = model
                f = Fakes(doc=doc)
                p = laneup.plan("proj", name, None, None, f.deps())
                self.assertEqual(p.get("refused"), "pinned-file", (model, name, p))
                self.assertIn("model must start", p["detail"])
                self.assertEqual((f.sessions, f.opens, f.appended), ([], [], []), model)

    def test_dry_run_appends_nothing(self):
        f = Fakes()
        r = self.up(f, dry_run=True)
        self.assertEqual((r["exit"], r["node"], r["ttl_until"]), (0, "n1", NOW + 7200))
        self.assertEqual(r["argv"][0], "claude")
        self.assertEqual((f.appended, f.opens, f.sessions), ([], [], []))

    def test_policy_failure(self):
        f = Fakes(pol={})
        f.policy = None
        r = self.up(f)
        self.failed(r, f, "policy", "no-policy")
        self.assertEqual(f.states_appended(), ["lane-up-failed"])
        self.assertEqual(f.opens, [])

    def test_policy_no_node(self):
        f = Fakes()
        r = self.up(f, node="n9")
        self.failed(r, f, "policy", "no-node-matches")

    def test_isolation_mismatch(self):
        f = Fakes(pol=policy(isolation="uid"))
        r = self.up(f)
        self.failed(r, f, "policy", "isolation-mismatch")
        self.assertEqual(f.states_appended(), ["lane-up-failed"])

    def test_open_no_answer(self):
        f = Fakes()
        f.open_answer = None
        r = self.up(f)
        self.failed(r, f, "open", "no-answer")
        self.assertEqual(f.states_appended(), ["lane-requested", "lane-up-failed"])
        self.assertEqual((f.sessions, f.evicts), ([], []))

    def test_open_refused(self):
        f = Fakes()
        f.open_answer = answer("project-open-refused", rule="clone-failed")
        r = self.up(f)
        self.failed(r, f, "open", "refused")
        self.assertIn("clone-failed", r["detail"])
        self.assertEqual(f.evicts, [])

    def test_open_not_requested(self):
        f = Fakes()
        f.open_raises = "unsigned"
        self.failed(self.up(f), f, "open", "unsigned")

    def test_open_answer_from_another_node(self):
        f = Fakes()
        f.open_answer = opened(node="n2")
        self.failed(self.up(f), f, "open", "bad-answer")
        f = Fakes()
        f.open_answer = opened(path="/tmp/elsewhere")
        self.failed(self.up(f), f, "open", "bad-answer")

    def test_repo_config_unacknowledged_rolls_back(self):
        f = Fakes()
        f.record["repo_config_ack"] = [".claude"]
        f.open_answer = opened(repo_config=[".claude", "AGENTS.md"])
        r = self.up(f)
        self.failed(r, f, "repo-config", "unacknowledged")
        self.assertEqual(f.evicts, [("proj", "alpha", "n1", False)])
        self.assertEqual(r["rollback"], "evicted")
        self.assertEqual(f.sessions, [])

    def test_repo_config_acknowledged(self):
        f = Fakes()
        f.record["repo_config_ack"] = [".claude", "AGENTS.md"]
        f.open_answer = opened(repo_config=[".claude", "AGENTS.md"])
        self.assertEqual(self.up(f)["exit"], 0)

    def test_rollback_skipped_for_a_copy_this_run_did_not_create(self):
        f = Fakes()
        f.open_answer = opened(repo_config=[".mcp.json"], created=False)
        r = self.up(f)
        self.failed(r, f, "repo-config", "unacknowledged")
        self.assertEqual((f.evicts, r["rollback"]), ([], ""))

    def test_session_refused_rolls_back(self):
        f = Fakes()
        ev = events.session_event("session-refused", "n1", "proj--alpha",
                                  {"outcome": "refused"}, "refused", "runner/n1")
        f.session_answer = ev
        f.evict_answer = answer("project-evict-refused", rule="session-live",
                                req_id="r-0000000000bb")
        r = self.up(f)
        self.failed(r, f, "session", "refused")
        self.assertEqual(f.evicts, [("proj", "alpha", "n1", False)])
        self.assertEqual(r["rollback"], "refused:session-live")

    def test_session_no_answer_rolls_back(self):
        f = Fakes()
        f.session_answer = None
        f.evict_answer = None
        r = self.up(f)
        self.failed(r, f, "session", "no-answer")
        self.assertEqual(r["rollback"], "no-answer")
        self.assertEqual(f.states_appended(), ["lane-requested", "lane-up-failed"])

    def test_session_unassigned(self):
        f = Fakes()
        f.session_result = {"outcome": "unassigned", "runner": ""}
        self.failed(self.up(f), f, "session", "unassigned")
        self.assertEqual(len(f.evicts), 1)

    def test_session_bad_request(self):
        f = Fakes()

        def boom(**kwargs):
            raise dispatch.DispatchRefused(["x"])
        deps = f.deps()
        deps["request_session"] = boom
        p = laneup.plan("proj", "alpha", None, None, deps)
        r = laneup.run(p, deps, wait_s=5)
        self.failed(r, f, "session", "bad-request")

    def test_team_lane_uses_owner_path_and_sends_no_open(self):
        owner_path = "/x/projects-work/proj/alpha"
        f = Fakes(folded={"proj/alpha": owner_record(node="n2", path=owner_path)})
        f.session_result["runner"] = "n2"
        f.session_answer = started(node="n2", name="proj--beta")
        r = self.up(f, name="beta")
        self.assertEqual(r["exit"], 0)
        self.assertEqual(f.opens, [])
        self.assertEqual(f.sessions[0]["cwd"], owner_path)
        self.assertEqual(f.sessions[0]["selectors"], {"node": "n2"})
        up = f.appended[-1]["lane"]
        self.assertEqual((up["path"], up["sha"], up["node"]), (owner_path, SHA, "n2"))
        self.assertEqual(f.appended[0]["lane"]["worktree_owner"], "alpha")

    def test_team_lane_session_failure_never_evicts(self):
        f = Fakes(folded={"proj/alpha": owner_record()})
        f.session_result["runner"] = "n2"
        f.session_answer = None
        r = self.up(f, name="beta")
        self.failed(r, f, "session", "no-answer")
        self.assertEqual(f.evicts, [])


class SessionMatching(unittest.TestCase):
    def test_session_answer(self):
        m = laneup.session_answer
        self.assertEqual(m(started(), "proj--alpha", "n1", "s" * 64), "started")
        self.assertIsNone(m(started(), "proj--alpha", "n1", "t" * 64))     # another request
        self.assertIsNone(m(started(), "proj--alpha", "n1", ""))
        self.assertIsNone(m(started(node="n2"), "proj--alpha", "n1", "s" * 64))
        forged = started()
        forged["origin"] = "n2"                                           # another peer's line
        self.assertIsNone(m(forged, "proj--alpha", "n1", "s" * 64))
        refused = events.session_event("session-refused", "n1", "proj--alpha", {}, "r", "x")
        self.assertEqual(m(refused, "proj--alpha", "n1", "s" * 64), "refused")
        retry = events.session_event("session-refused", "n1", "proj--alpha",
                                     {"retryable": True}, "r", "x")
        self.assertIsNone(m(retry, "proj--alpha", "n1", "s" * 64))

    def test_wait_session_reads_past_the_mark(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "events.jsonl")
            with mock.patch.dict(os.environ, {"GB_STATE": tmp, "GB_BUS": path,
                                              "FABRIC_STATE": tmp, "FABRIC_BUS": path}):
                self.assertTrue(bus.append(started()))                   # an earlier answer
                mark = bus.size()
                self.assertIsNone(laneup.wait_session("proj--alpha", "n1", "s" * 64, mark, 0,
                                                      sleep=lambda s: None))
                self.assertTrue(bus.append(started()))
                ev = laneup.wait_session("proj--alpha", "n1", "s" * 64, mark, 0,
                                         sleep=lambda s: None)
                self.assertEqual(ev["state"], "session-started")


class Cli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bus = os.path.join(tmp.name, "events.jsonl")
        env = mock.patch.dict(os.environ, {"GB_STATE": tmp.name, "GB_BUS": self.bus,
                                           "FABRIC_STATE": tmp.name, "FABRIC_BUS": self.bus})
        env.start()
        self.addCleanup(env.stop)
        for name, value in (("is_conductor", True), ("now", NOW)):
            patcher = mock.patch.object(lanecli, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.fakes = Fakes()
        deps = self.fakes.deps()
        for key in ("read_lanes", "append", "now"):
            del deps[key]                       # lanecli's own helpers: the real temp bus

        def up_deps():
            merged = laneup.default_deps()
            merged.update(read_lanes=lanecli.read_lanes, append=lanecli.append_event,
                          now=lanecli.now)
            merged.update(deps)
            return merged
        patcher = mock.patch.object(lanecli, "up_deps", side_effect=up_deps)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = lanecli.main(list(argv), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def bus_states(self):
        if not os.path.exists(self.bus):
            return []
        with open(self.bus) as f:
            return [json.loads(line)["state"] for line in f if line.strip()]

    def test_up_prints_the_note_last(self):
        code, out, err = self.run_cli("up", "proj/alpha", "--by", "bosun")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines()[-1], laneup.NOTE)
        self.assertEqual(self.bus_states(), ["lane-requested", "lane-up"])
        # a second up is refused: the lane is running
        code, out, err = self.run_cli("up", "proj/alpha")
        self.assertEqual(code, 2)
        self.assertIn("gb lane: refused (already)", err)
        self.assertEqual(self.bus_states(), ["lane-requested", "lane-up"])

    def test_refusal_exit_2(self):
        code, out, err = self.run_cli("up", "proj/zeta")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("gb lane: refused (unknown-lane)", err)
        self.assertEqual(self.bus_states(), [])

    def test_dry_run(self):
        code, out, err = self.run_cli("up", "proj/alpha", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("node: n1", out)
        self.assertIn("projects-work/proj/alpha", out)
        self.assertEqual(self.bus_states(), [])

    def test_step_failure_exit_1(self):
        self.fakes.session_answer = None
        code, out, err = self.run_cli("up", "proj/alpha", "--json")
        self.assertEqual(code, 1)
        result = json.loads(out)
        self.assertEqual((result["step"], result["rule"], result["rollback"]),
                         ("session", "no-answer", "evicted"))
        self.assertEqual(self.bus_states(), ["lane-requested", "lane-up-failed"])

    def test_not_conductor(self):
        with mock.patch.object(lanecli, "is_conductor", return_value=False):
            code, _out, err = self.run_cli("up", "proj/alpha")
        self.assertEqual(code, 2)
        self.assertEqual(self.bus_states(), [])


if __name__ == "__main__":
    unittest.main()
