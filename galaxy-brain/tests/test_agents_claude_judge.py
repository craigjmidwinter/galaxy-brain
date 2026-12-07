"""`_claude_judge` — the DEFAULT agent's placement verdict, and it had no tests.

Found by tracing: `_codex_judge` is entered by the suite and `_claude_judge` never is. Every
test in `test_agents.Judge` passes `"codex"`. So the agent this project runs by default — the
one `DEFAULT = "claude"` names — was the untested half of the pair, while
`docs/HARNESS-PARITY-NOTES.md` cites `tests/test_agents.py` as covering "invoke form, both auth
states, and the placement refusals". True for codex. Backwards for claude.

Two things worth pinning beyond the plain refusals:

1. **THE TWO AGENTS DO NOT SHARE AN AUTH VOCABULARY.** `{"state": "present"}` is how codex
   reports health and is approved for codex. Handed to claude's judge it is REFUSED — claude's
   auth flows through `creds.auth_ok_from_health`, which knows
   `verified-ok/verified-expired/unverifiable/absent/malformed` and refuses anything else
   rather than guessing. Anyone writing a claude test by copying the codex one gets a passing
   test that proves the opposite of what it says.

2. **THE MIRROR MUST NOT DRIFT.** `_claude_judge`'s own comment says it "reuses the ONE pure
   verdict (CONTRACT §16.14) the top-level gate uses — no second auth rule to drift." Nothing
   enforced that. `test_the_verdict_is_exactly_creds_verdict` does: for every state creds
   knows, the judge's answer must be `creds.auth_ok_from_health`'s answer, reason included.
"""
from __future__ import annotations

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import agents, creds  # noqa: E402

TIMEOUT = 60
#: Every state `creds.auth_ok_from_health` documents itself as knowing.
KNOWN_STATES = ("verified-ok", "verified-expired", "unverifiable", "absent", "malformed")


def health(block):
    return {"agents": {"claude": block}}


class ClaudeJudgeTest(unittest.TestCase):

    # --- the refusals ------------------------------------------------------

    def test_no_agents_block_at_all_is_refused_not_approved(self):
        """CONTRACT §16.14's asymmetry: unmeasured is refused, never waved through."""
        ok, reason = agents.judge("claude", {"agents": {}}, TIMEOUT)
        self.assertFalse(ok)
        self.assertIn("not present", reason)

    def test_absent_binary_is_refused_naming_the_runner(self):
        ok, reason = agents.judge("claude", health({"present": False, "auth": {}}), TIMEOUT)
        self.assertFalse(ok)
        self.assertIn("claude is not present on this runner", reason)

    def test_present_but_no_credentials_names_the_fix(self):
        """A refusal a reader cannot act on is a refusal that wastes a trip to the machine."""
        ok, reason = agents.judge(
            "claude", health({"present": True, "auth": {"state": "absent"}}), TIMEOUT)
        self.assertFalse(ok)
        self.assertIn("run `claude` interactively", reason)
        self.assertIn("never distributes agent auth", reason)

    # --- the vocabulary trap ----------------------------------------------

    def test_codex_s_auth_vocabulary_is_refused_rather_than_guessed(self):
        """`{"state": "present"}` is codex's spelling and means "logged in" over there.

        Claude's judge must not silently accept it. Refusing an unrecognised state is the whole
        §16.14 posture: a conductor that guesses at an unknown health string places a job on a
        machine that cannot run it, and the failure surfaces as a dead job rather than a
        refusal naming the cause.
        """
        ok, reason = agents.judge(
            "claude", health({"present": True, "auth": {"state": "present"}}), TIMEOUT)
        self.assertFalse(ok, "claude accepted codex's auth vocabulary")
        self.assertIn("unknown state", reason)
        for known in KNOWN_STATES:
            self.assertIn(known, reason, "the refusal should name what it does accept")

    # --- the anti-drift guard, which is the point of this file -------------

    def test_the_verdict_is_exactly_creds_verdict(self):
        """`_claude_judge`'s comment promises no second auth rule. This is that promise.

        Any divergence here means two auth rules exist and one of them is wrong — the exact
        failure the mirror was written to avoid.
        """
        for state in KNOWN_STATES + ("present", "nonsense", ""):
            for extra in ({}, {"expires_at": 4000000000}):
                auth = dict({"state": state}, **extra)
                mirrored = agents.judge("claude", health({"present": True, "auth": auth}),
                                        TIMEOUT)
                direct = creds.auth_ok_from_health(auth, TIMEOUT, None)
                self.assertEqual(direct, mirrored,
                                 "claude's judge diverged from creds.auth_ok_from_health on "
                                 "%r — there are now two auth rules" % (auth,))

    def test_an_unverifiable_expiry_still_places(self):
        """CONTRACT §16.13: presence is provable without reading the secret, expiry is not.

        Refusing here would ground a machine that is in fact logged in, so this approves and
        records the caveat instead. It is the one True in the whole table, which makes it the
        one most likely to be lost by a "tighten the auth check" change.
        """
        ok, reason = agents.judge(
            "claude", health({"present": True, "auth": {"state": "unverifiable"}}), TIMEOUT)
        self.assertTrue(ok, reason)
        self.assertIn("UNVERIFIABLE", reason)

    def test_a_good_token_places_and_says_until_when(self):
        ok, reason = agents.judge(
            "claude",
            health({"present": True,
                    "auth": {"state": "verified-ok", "expires_at": 4000000000}}),
            TIMEOUT)
        self.assertTrue(ok, reason)
        self.assertIn("good until", reason)

    def test_no_reason_anywhere_leaks_a_credential_value(self):
        """CONTRACT: credentials travel by name only — never a value, including in a refusal."""
        secret = "sk-ant-do-not-print-me"
        for state in KNOWN_STATES:
            auth = {"state": state, "token": secret, "access_token": secret}
            _ok, reason = agents.judge("claude", health({"present": True, "auth": auth}),
                                       TIMEOUT)
            self.assertNotIn(secret, reason, "a refusal quoted the credential value")


class RegistryTest(unittest.TestCase):
    """`get` and `present` — the two registry accessors the suite never entered."""

    def test_get_returns_the_kind_and_None_for_a_stranger(self):
        self.assertIsNotNone(agents.get("claude"))
        self.assertEqual("claude", agents.get("claude").name)
        self.assertIsNone(agents.get("grok"),
                          "an unknown kind must be None, not a default that silently runs")

    def test_present_asks_the_resolver_for_the_binary_by_name(self):
        kind = agents.get("claude")
        asked = []
        self.assertTrue(kind.present(which=lambda b: asked.append(b) or "/usr/bin/claude"))
        self.assertEqual(["claude"], asked)
        self.assertFalse(kind.present(which=lambda b: None))

    def test_the_default_agent_is_registered(self):
        self.assertIn(agents.DEFAULT, agents.kinds())


if __name__ == "__main__":
    unittest.main()
