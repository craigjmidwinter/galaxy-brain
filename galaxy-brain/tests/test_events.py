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


if __name__ == "__main__":
    unittest.main()
