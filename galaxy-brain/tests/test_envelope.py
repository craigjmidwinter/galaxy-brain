"""Tests for the admission envelope (operation model). Pure/total — no bus, no git, no daemon.

These assert the SHAPES it accepts, the malformed input it refuses by name, the requester->
envelope resolution, the budget fold, and the check. The security posture (cooperative bound +
audit, not a boundary on single-UID) is a documented property, not something a unit test can
assert; what the tests lock down is that the operation model gives the session NO field to
smuggle a hostile repo/ref/command/requires through.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import galaxybrain
from galaxybrain import envelope, submit


def good():
    return {
        "version": 1,
        "project": "orchard",
        "requesters": ["fsession/laptop/cc-pilot"],
        "operations": {
            "suite": {
                "repo": "/home/you/workspace/orchard",
                "ref": "HEAD",
                "command": ["python3", "-m", "pytest", "-q"],
                "requires": [],
                "needs": [],
                "targets": ["SHA256:zekQ"],
                "artifact": "test-report.txt",
                "timeout_s": 1800,
            },
        },
        "budget": {"max_concurrent": 2, "max_per_hour": 20, "max_timeout_s": 1800},
    }


class ParseAndExpand(unittest.TestCase):
    def test_valid(self):
        env = envelope.parse(good())
        self.assertTrue(env.ok, env.problems)
        self.assertIn("suite", env.operations)
        self.assertEqual(["fsession/laptop/cc-pilot"], env.requesters)

    def test_expand_is_all_operator_fields(self):
        env = envelope.parse(good())
        kw = envelope.expand(env.operations["suite"])
        self.assertEqual("/home/you/workspace/orchard", kw["repo"])
        self.assertEqual(["python3", "-m", "pytest", "-q"], kw["command"])
        self.assertEqual([], kw["requires"])          # CRITICAL 1: operator's, default empty
        self.assertEqual(["SHA256:zekQ"], kw["targets"])  # CRITICAL 2 / HIGH 5: pinned targets
        self.assertEqual("test-report.txt", kw["artifact"])

    def test_missing_targets_refused(self):
        d = good()
        del d["operations"]["suite"]["targets"]
        self.assertTrue(any("targets" in p for p in envelope.parse(d).problems))

    def test_missing_repo_refused(self):
        d = good()
        del d["operations"]["suite"]["repo"]
        self.assertTrue(any("repo" in p for p in envelope.parse(d).problems))

    def test_bad_requester_subject_refused(self):
        d = good()
        d["requesters"] = ["not-a-subject"]
        self.assertTrue(any("session subject" in p for p in envelope.parse(d).problems))

    def test_operation_timeout_over_budget_refused(self):
        d = good()
        d["operations"]["suite"]["timeout_s"] = 999999
        self.assertTrue(envelope.parse(d).problems)

    def test_budget_required(self):
        d = good()
        del d["budget"]
        self.assertTrue(any("budget" in p for p in envelope.parse(d).problems))

    def test_unknown_operation_key_refused(self):
        d = good()
        d["operations"]["suite"]["env"] = {"X": "1"}   # no arbitrary env injection
        self.assertTrue(any("unknown key" in p for p in envelope.parse(d).problems))


class Resolve(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-env-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, name, data):
        import json
        with open(os.path.join(self.tmp, name), "w", encoding="utf-8") as f:
            f.write(json.dumps(data))

    def test_resolves_the_one_envelope(self):
        self._write("orchard.json", good())
        env, reason = envelope.resolve("fsession/laptop/cc-pilot", self.tmp)
        self.assertEqual("", reason)
        self.assertEqual("orchard", env.project)

    def test_unknown_requester_refused(self):
        self._write("orchard.json", good())
        env, reason = envelope.resolve("fsession/laptop/other", self.tmp)
        self.assertIsNone(env)
        self.assertIn("no admission envelope authorises", reason)

    def test_ambiguous_requester_refused(self):
        self._write("a.json", good())
        d = good()
        d["project"] = "second"
        self._write("b.json", d)
        env, reason = envelope.resolve("fsession/laptop/cc-pilot", self.tmp)
        self.assertIsNone(env)
        self.assertIn("listed in 2 envelopes", reason)

    def test_malformed_envelope_that_lists_requester_refuses(self):
        d = good()
        del d["budget"]
        self._write("orchard.json", d)
        env, reason = envelope.resolve("fsession/laptop/cc-pilot", self.tmp)
        self.assertIsNone(env)
        self.assertIn("malformed", reason)

    def test_symlink_is_not_a_regular_file(self):
        target = os.path.join(self.tmp, "real.json")
        import json
        with open(target, "w") as f:
            f.write(json.dumps(good()))
        link = os.path.join(self.tmp, "link.json")
        try:
            os.symlink(target, link)
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows Developer Mode/symlink privilege is unavailable")
            raise
        self.assertFalse(envelope.load(link).ok)


class UsageAndCheck(unittest.TestCase):
    def _ev(self, state, jid, ts, requester=None):
        job = {"job_id": jid}
        if requester is not None:
            job["requester"] = requester
        return {"state": state, "ts": ts, "job": job}

    def test_usage_counts_concurrent_and_rate_by_requester(self):
        R = "fsession/laptop/cc-pilot"
        events = [
            self._ev("job-queued", "j1", 1000, R),
            self._ev("job-running", "j1", 1001),
            self._ev("job-queued", "j2", 1000, R),
            self._ev("job-done", "j2", 1002),
            self._ev("job-queued", "j3", 100, R),     # old (outside the hour if now=5000)
            self._ev("job-queued", "jX", 1000, "fsession/laptop/other"),  # not ours
        ]
        u = envelope.usage_for(events, [R], now=1500)
        # j1 latest=running (non-terminal), j2 latest=done (terminal), j3 latest=queued
        # (non-terminal) -> concurrent = j1 + j3 = 2. jX belongs to another requester.
        self.assertEqual(2, u.concurrent)
        # j1, j2, j3 were all queued within now-3600 (the window reaches below 0) -> last_hour 3.
        self.assertEqual(3, u.last_hour)

    def test_a_forgery_notice_naming_a_live_job_leaves_concurrent_unchanged(self):
        """A'' review C1: a runner's notice that it refused a forged line (job-refused, recorded: false) names
        whatever job_id the forger chose. It must not end a genuine live job in the budget fold."""
        R = "fsession/laptop/cc-pilot"
        events = [self._ev("job-queued", "j1", 1000, R), self._ev("job-running", "j1", 1001)]
        before = envelope.usage_for(events, [R], now=1500).concurrent
        notice = self._ev("job-refused", "j1", 1002)
        notice["job"].update({"recorded": False, "signature": "unsigned", "refused_unverified": 1, "folded": 0})
        self.assertEqual(1, before)
        self.assertEqual(before, envelope.usage_for(events + [notice], [R], now=1500).concurrent)
        genuine = self._ev("job-refused", "j1", 1003)
        self.assertEqual(0, envelope.usage_for(events + [notice, genuine], [R], now=1500).concurrent)

    def test_usage_dedups_by_job_id(self):
        R = "fsession/laptop/cc-pilot"
        events = [
            self._ev("job-queued", "j1", 1000, R),
            self._ev("job-queued", "j1", 1000, R),   # a mirrored duplicate
        ]
        self.assertEqual(1, envelope.usage_for(events, [R], now=1500).last_hour)

    def test_an_elided_job_queued_line_counts_exactly_like_a_full_one(self):
        """Review C4: the budget fold reads `job_id` and `requester` only, so a line whose
        argv rides as `command_ref` (argv cap, CONTRACT §4.1a) is counted the same."""
        R = "fsession/laptop/cc-pilot"
        full = self._ev("job-queued", "j1", 1000, R)
        full["job"]["command"] = ["x"] * 3000
        elided = self._ev("job-queued", "j2", 1000, R)
        elided["job"]["command_ref"] = {"sha256": "a" * 64, "bytes": 9000, "head": "["}
        u = envelope.usage_for([full, elided], [R], now=1500)
        self.assertEqual((2, 2), (u.concurrent, u.last_hour))

    def test_check_admits_within_budget(self):
        env = envelope.parse(good())
        d = envelope.check(env, "fsession/laptop/cc-pilot", "suite", envelope.Usage(0, 0))
        self.assertTrue(d.admitted, d.reason)

    def test_check_refuses_unlisted_requester(self):
        env = envelope.parse(good())
        d = envelope.check(env, "fsession/laptop/nope", "suite", envelope.Usage(0, 0))
        self.assertFalse(d.admitted)
        self.assertEqual("requester", d.rule)

    def test_check_refuses_unknown_operation(self):
        env = envelope.parse(good())
        d = envelope.check(env, "fsession/laptop/cc-pilot", "deploy", envelope.Usage(0, 0))
        self.assertEqual("operation", d.rule)

    def test_check_refuses_over_concurrency(self):
        env = envelope.parse(good())
        d = envelope.check(env, "fsession/laptop/cc-pilot", "suite", envelope.Usage(2, 0))
        self.assertEqual("concurrency", d.rule)

    def test_check_refuses_over_rate(self):
        env = envelope.parse(good())
        d = envelope.check(env, "fsession/laptop/cc-pilot", "suite", envelope.Usage(0, 20))
        self.assertEqual("rate", d.rule)


class DefaultLocationAndCeilingTest(unittest.TestCase):
    """The two functions the suite never entered, and why neither was an accident.

    `envelopes_dir()` is never reached because every test passes an explicit directory — so
    the DEFAULT location of the admission envelopes, the thing `submit` falls back to on a
    real runner, was the one path nothing exercised. It was also missing from
    `docs/INSTALL.md`'s state layout, while `admission.lock` — the lock that protects it —
    was documented: the lock for the thing without the thing.

    `Envelope.max_timeout_s()` was never reached because it was DEAD. Its siblings
    `max_concurrent()` and `max_per_hour()` are both called from `spend_check`; this one was
    not called anywhere, and `_validate` instead repeated `budget.get("max_timeout_s",
    MAX_TIMEOUT_S)` inline. Two readings of one value, free to drift.
    """

    def test_the_default_directory_is_under_the_state_home(self):
        self.assertEqual(os.path.join("/state", envelope.DEFAULT_DIRNAME),
                         envelope.envelopes_dir("/state"))

    def test_the_default_directory_is_computed_never_created(self):
        """Asking where envelopes live must not create authority that was not there.

        An empty `envelopes/` conjured by a reader is indistinguishable from an operator who
        deliberately granted nothing — but it also means the directory now exists, and the
        next thing to write into it faces no "who made this?" question.
        """
        tmp = tempfile.mkdtemp(prefix="gb-envdir-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = envelope.envelopes_dir(tmp)
        self.assertFalse(os.path.exists(path), "envelopes_dir() created the directory")

    def test_submit_falls_back_to_that_directory(self):
        """The fallback is the whole reason the function exists; nothing tested it.

        `submit` takes no state-home argument — it reads `state_home()`, so the redirect has
        to go through the environment, and through BOTH spellings (CONTRACT §0 rule 2: `GB_*`
        wins wherever both are read, so setting one leaves the other pointing at real state).
        """
        tmp = tempfile.mkdtemp(prefix="gb-envfallback-")
        self.addCleanup(shutil.rmtree, tmp, True)
        saved = galaxybrain.redirect_state(tmp)
        self.addCleanup(galaxybrain.restore_env, saved)

        seen = []
        real = submit.envelope_mod.resolve
        submit.envelope_mod.resolve = lambda requester, d: seen.append(d) or (None, "none")
        self.addCleanup(setattr, submit.envelope_mod, "resolve", real)

        result = submit.submit("fsession/runner/name", "op",
                               resolve_ref=lambda repo, ref: ("0" * 40, ""),
                               now=0, append=lambda ev: True)
        self.assertEqual("refused", result["outcome"])      # no envelope exists; that is fine
        self.assertTrue(seen, "submit never resolved an envelope")
        self.assertEqual(envelope.envelopes_dir(tmp), seen[0],
                         "submit did not fall back to the documented default location")

    # --- the shared ceiling ------------------------------------------------

    def test_an_absent_budget_ceiling_falls_back_to_the_module_maximum(self):
        self.assertEqual(envelope.MAX_TIMEOUT_S, envelope.budget_max_timeout_s({}))

    def test_a_stated_ceiling_wins(self):
        self.assertEqual(90, envelope.budget_max_timeout_s({"max_timeout_s": 90}))

    def test_the_accessor_reads_the_shared_ceiling(self):
        for budget in ({}, {"max_timeout_s": 1}, {"max_timeout_s": envelope.MAX_TIMEOUT_S}):
            env = envelope.Envelope(project="p", requesters=[], operations={},
                                    budget=budget, problems=[], path="")
            self.assertEqual(envelope.budget_max_timeout_s(budget), env.max_timeout_s(),
                             "the accessor and the shared default disagree for %r" % (budget,))

    def test_a_budget_without_a_ceiling_is_REFUSED_not_defaulted(self):
        """The reason the shared fallback is unreachable for any valid envelope.

        My first version of this test assumed the opposite — that omitting `max_timeout_s`
        would fall back to `MAX_TIMEOUT_S` — and it failed against the real code, which is how
        the requirement surfaced. Pinned here because it is the property that makes the
        fallback defensive rather than load-bearing: an operator cannot get the maximum ceiling
        by saying nothing, they have to write the number down.
        """
        data = good()
        del data["budget"]["max_timeout_s"]
        problems = [p for p in envelope.parse(data).problems if "max_timeout_s" in p]
        self.assertTrue(problems, "a budget with no ceiling was accepted and silently "
                                  "defaulted to the module maximum")
        self.assertIn(str(envelope.MAX_TIMEOUT_S), problems[0],
                      "the refusal should name the maximum it will accept")

    def test_the_validator_judges_operations_against_the_budget_s_own_ceiling(self):
        """Not against a constant. An operation at the stated ceiling passes, one over fails,
        and the refusal quotes the operator's number rather than the module's."""
        stated = 1800
        data = good()
        data["budget"]["max_timeout_s"] = stated

        data["operations"]["suite"]["timeout_s"] = stated
        self.assertEqual([], [p for p in envelope.parse(data).problems if "max_timeout_s" in p],
                         "an operation AT the stated ceiling was refused")

        data["operations"]["suite"]["timeout_s"] = stated + 1
        offending = [p for p in envelope.parse(data).problems if "max_timeout_s" in p]
        self.assertTrue(offending, "an operation over the stated ceiling was accepted")
        self.assertIn(str(stated), offending[0],
                      "the refusal quoted something other than the operator's own ceiling")
        self.assertNotIn(str(envelope.MAX_TIMEOUT_S), offending[0],
                         "the refusal quoted the module maximum instead of the budget's")


if __name__ == "__main__":
    unittest.main()
