"""Tests for admission-envelope submission (`galaxybrain/submit.py`).

Every side effect is injected — the bus read, the append, the post, the ref resolver — so the
admit/refuse orchestration, the audit-before-post ordering, and the budget gate are asserted
without a bus, git, or a daemon.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import submit

R = "fsession/laptop/cc-pilot"
SHA = "b" * 40


def envelope_doc():
    return {
        "version": 1, "project": "orchard", "requesters": [R],
        "operations": {
            "suite": {
                "repo": "/repo", "ref": "HEAD",
                "command": ["python3", "-m", "pytest"],
                "requires": [], "needs": [], "targets": ["SHA256:zekQ"],
                "artifact": "report.txt", "timeout_s": 1800,
            },
        },
        "budget": {"max_concurrent": 2, "max_per_hour": 20, "max_timeout_s": 1800},
    }


class SubmitTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fabric-submit-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        with open(os.path.join(self.dir, "orchard.json"), "w") as f:
            f.write(json.dumps(envelope_doc()))
        self.appended = []
        self.posted = []
        self.bus_events = []

    def _read_from(self, _offset, _max_bytes=None):
        # Returns the whole fake bus at new_offset 0, so submit's chunk loop processes it once and
        # stops (new_offset <= offset). The real bus.read_from advances the offset per chunk.
        return "\n".join(json.dumps(e) for e in self.bus_events), 0

    def _append(self, ev):
        self.appended.append(ev)
        self.bus_events.append(ev)
        return True

    def _post(self, **kw):
        self.posted.append(kw)
        return {"outcome": "queued", "job_id": kw.get("job_id"),
                "assignee": {"name": "laptop"}}

    def _resolver(self, _repo, ref):
        return (SHA, "") if ref in ("HEAD", SHA) else ("", "no such ref")

    def _submit(self, requester=R, operation="suite"):
        return submit.submit(
            requester, operation, envelopes_dir=self.dir, resolve_ref=self._resolver,
            now=10_000, post_fn=self._post, read_from=self._read_from, append=self._append,
            lock_path=os.path.join(self.dir, "lock"))

    def test_admitted_posts_with_requester_and_targets(self):
        res = self._submit()
        self.assertEqual("admitted", res["outcome_envelope"])
        self.assertEqual(1, len(self.posted))
        post = self.posted[0]
        self.assertEqual(R, post["requester"])                # session identity on the job
        self.assertEqual(["SHA256:zekQ"], post["targets"])    # pinned target pool
        self.assertEqual(SHA, post["ref"])                    # ref resolved to a full sha
        self.assertEqual(["python3", "-m", "pytest"], post["command"])
        self.assertEqual([], post["requires"])                # operator's, never the session's

    def test_the_audit_hash_is_over_the_full_operation_never_the_bus_form(self):
        """Review C4: `auth_sha256` is computed from the operator's operation BEFORE dispatch,
        so whether dispatch later moves a large argv off the bus (CONTRACT §4.1a) cannot
        change it: the same operation hashes the same whatever `post_fn` puts on the line."""
        import hashlib
        first = self._submit()
        self.posted[:] = []
        self._post = lambda **kw: {"outcome": "queued", "job_id": kw.get("job_id"),
                                   "assignee": {"name": "laptop"},
                                   "command_ref": {"sha256": "a" * 64, "bytes": 1, "head": ""}}
        second = self._submit()
        self.assertEqual(first["auth_sha256"], second["auth_sha256"])
        want = hashlib.sha256(json.dumps(
            {"op": "suite", "repo": "/repo", "ref": SHA,
             "command": ["python3", "-m", "pytest"], "needs": [], "requires": [],
             "targets": ["SHA256:zekQ"]}, sort_keys=True).encode("utf-8")).hexdigest()
        self.assertEqual(want, first["auth_sha256"])

    def test_admit_event_is_appended_before_the_post_and_bound_to_the_job(self):
        res = self._submit()
        self.assertEqual(1, len(self.appended))
        ev = self.appended[0]
        self.assertEqual("envelope-admitted", ev["state"])
        self.assertEqual(res["job_id"], ev["env"]["job_id"])   # bound to the job
        self.assertIn("auth_sha256", ev["env"])
        self.assertEqual("orchard", ev["env"]["project"])
        # the audit event has its OWN subject namespace, NOT the session's fsession timeline,
        # so a session-state fold never reads a running session as refused (TUI-session finding).
        from galaxybrain import events as events_mod
        self.assertTrue(ev["session"].startswith("envelope/"))
        self.assertFalse(ev["session"].startswith("fsession/"))
        self.assertEqual(R, ev["env"]["requester"])            # requester still attributable
        self.assertEqual([], events_mod.validate(ev))          # a well-formed bus event

    def test_unknown_operation_refused_and_not_posted(self):
        res = self._submit(operation="deploy")
        self.assertEqual("refused", res["outcome"])
        self.assertEqual("operation", res["rule"])
        self.assertEqual([], self.posted)
        self.assertEqual("envelope-refused", self.appended[0]["state"])

    def test_unauthorised_requester_refused(self):
        res = self._submit(requester="fsession/laptop/intruder")
        self.assertEqual("refused", res["outcome"])
        self.assertEqual("resolve", res["rule"])
        self.assertEqual([], self.posted)

    def test_conductor_requester_refused_here(self):
        # `submit` is the SESSION door; the conductor uses `gb post` directly.
        res = self._submit(requester="conductor")
        self.assertEqual("refused", res["outcome"])
        self.assertEqual("requester", res["rule"])

    def test_budget_concurrency_refuses(self):
        # Seed the bus with 2 in-flight jobs by this requester -> at the max_concurrent of 2.
        self.bus_events = [
            {"state": "job-queued", "ts": 9999, "job": {"job_id": "j1", "requester": R}},
            {"state": "job-queued", "ts": 9999, "job": {"job_id": "j2", "requester": R}},
        ]
        res = self._submit()
        self.assertEqual("concurrency", res["rule"])
        self.assertEqual([], self.posted)

    def test_ref_error_refuses_before_post(self):
        d = envelope_doc()
        d["operations"]["suite"]["ref"] = "nope"
        with open(os.path.join(self.dir, "orchard.json"), "w") as f:
            f.write(json.dumps(d))
        res = self._submit()
        self.assertEqual("ref", res["rule"])
        self.assertEqual([], self.posted)

    def test_refused_reason_is_capped(self):
        submit.submit(
            "fsession/laptop/intruder", "suite", envelopes_dir=self.dir,
            resolve_ref=self._resolver, now=10_000, post_fn=self._post,
            read_from=self._read_from, append=self._append,
            lock_path=os.path.join(self.dir, "lock"))
        self.assertLessEqual(len(self.appended[0]["env"]["reason"]), 300)


if __name__ == "__main__":
    unittest.main()
