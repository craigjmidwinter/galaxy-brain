"""`is_fabric_event` and the completeness of `ALL_STATES`.

`is_fabric_event` had no tests and, more surprisingly, has **no callers in this repository**.
`federation.py`'s module docstring cites it as "the consumer's cheap filter", which is what it
is: a published helper for a mirror or a UI outside this tree. That makes it exactly the kind
of function whose regressions this project would never notice on its own — nothing here breaks
when it starts answering wrong.

The interesting part is not the predicate, it is what it depends on:

    ALL_STATES = JOB_STATES + SESSION_STATES + FABRIC_STATES + ENVELOPE_STATES

Four families, concatenated by hand. Add a fifth and forget that line and TWO things happen
quietly: `validate` starts rejecting those events as an unknown state, and `is_fabric_event`
returns False for them — so a mirror using it as a filter DROPS real events and reports
nothing wrong. That is a data-loss shape, the same family as a rotation a size check cannot
see, reached through a forgotten `+` instead of a timing window.

So the guard below is not "the predicate works". It is: every state this module names anywhere
must be reachable through `ALL_STATES`, discovered by reflection rather than from a list a
future editor would have to remember to update.
"""
from __future__ import annotations

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import events  # noqa: E402


def state_families():
    """Every module-level `*_STATES` tuple except `ALL_STATES` itself, by reflection.

    Subsets like `TERMINAL_JOB_STATES` and `CANCEL_STATES` are included deliberately — they
    are drawn from `JOB_STATES`, so they are already inside `ALL_STATES` and cost nothing to
    check, and a subset that drifts out of its parent is worth catching too.
    """
    return dict((name, tuple(getattr(events, name)))
                for name in dir(events)
                if name.endswith("STATES") and name != "ALL_STATES"
                and isinstance(getattr(events, name), tuple))


class AllStatesIsCompleteTest(unittest.TestCase):

    def test_reflection_finds_the_families_at_all(self):
        """A vacuous guard is worse than no guard: prove the discovery works first."""
        families = state_families()
        self.assertGreaterEqual(len(families), 4,
                                "only found %s — the reflection is wrong, not the module"
                                % sorted(families))
        for expected in ("JOB_STATES", "SESSION_STATES", "FABRIC_STATES", "ENVELOPE_STATES"):
            self.assertIn(expected, families)

    def test_every_named_state_is_reachable_through_ALL_STATES(self):
        """The one that catches a fifth family added without extending the concatenation."""
        known = set(events.ALL_STATES)
        orphans = {}
        for name, values in state_families().items():
            missing = sorted(set(values) - known)
            if missing:
                orphans[name] = missing
        self.assertEqual({}, orphans,
                         "states named by this module that ALL_STATES cannot reach. "
                         "`validate` will refuse them as unknown and `is_fabric_event` will "
                         "filter them out, so a mirror drops them silently: %s" % orphans)

    def test_ALL_STATES_has_no_duplicates(self):
        """A duplicate means two families overlap — which is either a copy-paste or a state
        that has quietly acquired two meanings."""
        self.assertEqual(len(events.ALL_STATES), len(set(events.ALL_STATES)),
                         "ALL_STATES repeats a state")


class IsFabricEventTest(unittest.TestCase):

    def test_true_for_a_state_from_every_family(self):
        for name, values in state_families().items():
            self.assertTrue(events.is_fabric_event({"state": values[0]}),
                            "%s[0] = %r is not recognised as a fabric event"
                            % (name, values[0]))

    def test_false_for_a_state_this_vocabulary_does_not_define(self):
        self.assertFalse(events.is_fabric_event({"state": "job-teleported"}))

    def test_false_for_a_dict_with_no_state(self):
        self.assertFalse(events.is_fabric_event({"msg": "hello", "ts": 1}))

    def test_false_rather_than_raising_for_things_that_are_not_dicts(self):
        """It filters a bus, and a bus is replayed forever in front of anyone. A line that
        parsed to a list or a bare string must be answered, not raised on."""
        for junk in (None, [], "job-queued", 7, ("job-queued",), object()):
            self.assertFalse(events.is_fabric_event(junk), repr(junk))

    def test_it_agrees_with_validate_about_what_the_vocabulary_contains(self):
        """Two readers of the same vocabulary. `validate` refuses an unknown state; this
        predicate returns False for one. They must not disagree about which states those are.
        """
        for state in events.ALL_STATES:
            self.assertTrue(events.is_fabric_event({"state": state}), state)
            problems = events.validate({"state": state})
            self.assertFalse(any("unknown state" in p for p in problems),
                             "%s is in ALL_STATES but validate calls it unknown" % state)


if __name__ == "__main__":
    unittest.main()
