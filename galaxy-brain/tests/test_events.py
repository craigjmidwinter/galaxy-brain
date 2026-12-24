"""Every event constructor refuses a state outside its own family.

`events.ALL_STATES` is four families — job, session, fabric, envelope — and each constructor
accepts only its own. Four `raise ValueError` guards enforce that, and NONE of them was
executed by any test (`tests/unreached_raises.py`, measured across the five modules that
actually exercise `events`).

They are the vocabulary gate on an APPEND-ONLY bus. A typo'd or cross-family state written
through a constructor cannot be taken back, and every consumer switching on `state` — including
the cockpit UI in another repo — would meet a word that is in no documented family.

The cross-family cases matter as much as the typos: `session_event("job-done", ...)` is a
plausible copy-paste, and the subject/payload shape it would produce is wrong for the state it
carries.
"""
from __future__ import annotations

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import events  # noqa: E402


class EventStateVocabularyTest(unittest.TestCase):

    #: (constructor, a state from ANOTHER family, the words its refusal must use)
    CASES = (
        ("job_event", "session-started", "not a job state"),
        ("session_event", "job-done", "not a session state"),
        ("fabric_event", "job-done", "not a fabric state"),
        ("envelope_event", "job-done", "not an envelope state"),
    )

    def _call(self, name, state):
        fn = getattr(events, name)
        if name == "job_event":
            return fn(state, "20260825-000000-aaaaaa", {}, "m", "conductor")
        if name == "session_event":
            return fn(state, "runner", "s1", {}, "m", "conductor")
        if name == "fabric_event":
            return fn(state, "runner", {}, "m", "conductor")
        return fn(state, "fsession/r/s1", {}, "m", "conductor")

    def test_a_state_from_another_family_is_refused(self):
        for name, foreign, words in self.CASES:
            with self.assertRaises(ValueError) as caught:
                self._call(name, foreign)
            self.assertIn(words, str(caught.exception),
                          "%s(%r) was refused with the wrong message" % (name, foreign))

    def test_an_unknown_state_is_refused(self):
        for name, _foreign, words in self.CASES:
            for bogus in ("job-exploded", "", None, 7):
                with self.assertRaises(ValueError) as caught:
                    self._call(name, bogus)
                self.assertIn(words, str(caught.exception),
                              "%s(%r) was not refused" % (name, bogus))

    def test_each_constructor_accepts_its_own_family(self):
        """The other direction, so the guards cannot be satisfied by refusing everything."""
        for name, family in (("job_event", events.JOB_STATES),
                             ("session_event", events.SESSION_STATES),
                             ("fabric_event", events.FABRIC_STATES),
                             ("envelope_event", events.ENVELOPE_STATES)):
            for state in family:
                event = self._call(name, state)
                self.assertEqual(state, event["state"],
                                 "%s refused its own state %r" % (name, state))
                self.assertEqual([], events.validate(event),
                                 "%s(%r) built an event that does not validate"
                                 % (name, state))



class MsgReasonsMatchTheRunnerTest(unittest.TestCase):
    """events.MSG_REASONS is the closed list of codes a runner's msg may name, and the federation's msg templates
    (federation.FOREIGN_MSG_TEMPLATES) match over exactly that list. So it must be the runner's OWN list: a code the runner
    starts using without adding it here is shown as "refused"/"failed" on every machine, and a code listed here that the
    runner no longer produces widens the templates for nothing. (The reviewer's nit on 7df423ff: keep them in sync.)

    The runner's codes are read from its source, not from a copy: every `reason` passed to Runner.refuse,
    refuse_session, fail and finish_unstarted, every `"reason"` and `"signature"` literal in a dict there, and, where
    the runner passes a code it got from elsewhere, the codes that source can return (spec.CommandBodyError's reasons,
    remotesig.verify_exec and exec_freshness). A reason expression this test does not know fails it, naming the
    line, so a new kind of call site is decided here rather than silently skipped."""

    # call -> index of `reason` among its positional arguments (after self)
    CALLS = {"refuse": 1, "refuse_session": 1, "fail": 2, "finish_unstarted": 2}

    @staticmethod
    def _source(module):
        with open(module.__file__, encoding="utf-8") as f:
            return f.read()

    def _returned_codes(self, tree, func_names, module):
        """Every string a function in `func_names` returns: a literal, `"lit", x`, or a module constant."""
        import ast
        out = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in func_names:
                for ret in ast.walk(node):
                    if not isinstance(ret, ast.Return) or ret.value is None:
                        continue
                    todo = [ret.value.elts[0] if isinstance(ret.value, ast.Tuple) else ret.value]
                    while todo:
                        val = todo.pop()
                        if isinstance(val, ast.IfExp):
                            todo.extend((val.body, val.orelse))
                        elif isinstance(val, ast.Constant) and isinstance(val.value, str):
                            out.add(val.value)
                        elif isinstance(val, ast.Name):
                            out.add(getattr(module, val.id))
                        else:
                            self.fail("%s returns an expression this test cannot read (line %d)"
                                      % (node.name, ret.lineno))
        out.discard("")
        return out

    def runner_codes(self):
        import ast
        from galaxybrain import remotesig, runner, spec

        verify_codes = self._returned_codes(ast.parse(self._source(remotesig)), ("verify_exec",), remotesig)
        fresh_codes = self._returned_codes(ast.parse(self._source(remotesig)), ("exec_freshness",), remotesig)
        body_codes = set()
        for node in ast.walk(ast.parse(self._source(spec))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "CommandBodyError":
                body_codes.add(getattr(spec, node.args[0].id))
        self.assertEqual(set(spec.BODY_REASONS), body_codes, "every CommandBodyError reason is one of BODY_REASONS")

        def described(expr):
            if isinstance(expr, ast.Name):
                return expr.id
            if isinstance(expr, ast.Attribute):
                return "%s.%s" % (described(expr.value), expr.attr)
            if isinstance(expr, ast.Call):
                return described(expr.func) + "()"
            if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mod):
                first = expr.right.elts[0] if isinstance(expr.right, ast.Tuple) else expr.right
                return "%%(%s)" % described(first)
            return type(expr).__name__

        # Reason expressions that are not a literal, and the codes each can carry into msg (via msg_reason, which also
        # reads the payload's `signature`). A NEW expression fails below until it is listed here.
        known = {
            "exc.reason": body_codes,                                   # spec.CommandBodyError
            "BODY_MISSING": {runner.BODY_MISSING},
            "BODY_FETCH_FAILED": {runner.BODY_FETCH_FAILED},
            "spec_mod.BODY_OVER_CAP": {spec.BODY_OVER_CAP},
            "self.stale_reason()": fresh_codes,                         # a sentence; its code rides `signature`
            "%(remotesig.SEEN_SET_FULL)": {remotesig.SEEN_SET_FULL},    # a sentence; its code rides `signature`
            "text": verify_codes,                                       # refuse_unverified's sentence; `signature` code
            # abort_spawned(..., reason, ...): its two callers in start() pass these literals
            "reason": {"child record unprotected", "child record failed"},
            # _apply_reconciled(outcome, fail_reason=...): the default and the cancel path's
            "fail_reason": {"process gone at reconciliation", "cancelled"},
        }
        # `signature` values in a payload dict that are not literals (msg_reason reads the code from there)
        signature_known = {
            "reason": verify_codes,                                     # refuse_unverified(kind, reason): verify_exec's
            "stale": fresh_codes,                                       # exec_freshness's
            "remotesig.STALE_SIGNATURE": {remotesig.STALE_SIGNATURE},
            "remotesig.SEEN_SET_FULL": {remotesig.SEEN_SET_FULL},
        }
        codes, unknown = set(), []

        def take(expr, where, table):
            if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
                codes.add(expr.value)
            elif described(expr) in table:
                codes.update(table[described(expr)])
            else:
                unknown.append("%s at runner.py:%d" % (described(expr), where))

        for node in ast.walk(ast.parse(self._source(runner))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "self"
                    and node.func.attr in self.CALLS):
                i = self.CALLS[node.func.attr]
                reason = node.args[i] if len(node.args) > i else next(
                    (kw.value for kw in node.keywords if kw.arg == "reason"), None)
                self.assertIsNotNone(reason, "a %s call without a reason at line %d" % (node.func.attr, node.lineno))
                take(reason, node.lineno, known)
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if not isinstance(key, ast.Constant):
                        continue
                    if key.value == "reason" and isinstance(value, ast.Constant) and value.value:
                        take(value, node.lineno, {})        # a record's literal reason (the cancel path)
                    elif key.value == "signature" and not (isinstance(value, ast.Constant) and not value.value):
                        take(value, node.lineno, signature_known)
        self.assertEqual([], unknown, "reason expressions this test does not know: list their codes in `known`")
        return codes

    def test_msg_reasons_is_exactly_the_runners_codes(self):
        theirs = self.runner_codes()
        ours = set(events.MSG_REASONS)
        self.assertEqual(len(ours), len(events.MSG_REASONS), "MSG_REASONS has a duplicate")
        self.assertEqual(set(), theirs - ours, "codes the runner produces that MSG_REASONS lacks (msg would say "
                                               "refused/failed on every machine)")
        self.assertEqual(set(), ours - theirs, "codes MSG_REASONS lists that the runner never produces")

    def test_every_code_fits_the_templates_slot(self):
        """A code is printable ASCII words or a hyphenated token: it can sit in a template without widening it."""
        import re
        for code in events.MSG_REASONS:
            self.assertRegex(code, re.compile(r"[a-z][a-z0-9 -]{0,63}\Z"), code)

if __name__ == "__main__":
    unittest.main()
