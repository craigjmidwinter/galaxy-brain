"""`gb agents` is the language-neutral export of the canonical agent registry.

The consumers that motivated this command cannot import Python, so these tests drive the real
CLI entry point and pin its JSON wire shape.  A temporary third kind is registered through the
same public registry door as shipped kinds: if the command ever grows a copied vendor list, that
test fails even though the two kinds present today would continue to look correct.

Every state and credential path is redirected into a `mkdtemp`.  In particular, the Claude
credentials override prevents its probe from consulting the developer's file or Keychain, and
the temporary HOME keeps Codex's existence-only auth probe away from `~/.codex/auth.json`.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader

from galaxybrain import agents

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FORBIDDEN_CREDENTIAL_WORDS = ("token", "secret", "password", "bearer")


def load_cli():
    """Load the extensionless CLI without leaving bytecode in the source checkout."""
    path = os.path.join(REPO_ROOT, "bin", "gb")
    loader = SourceFileLoader("gb_cli_agents_test", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


def strings_in(value):
    """Yield every key and scalar value, so a nested credential-shaped field cannot hide."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield str(key)
            for item in strings_in(child):
                yield item
    elif isinstance(value, (list, tuple)):
        for child in value:
            for item in strings_in(child):
                yield item
    else:
        yield str(value)


class CliAgentsTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-cli-agents-")
        self.keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS",
                     "GB_AGENT_CREDENTIALS", "FABRIC_AGENT_CREDENTIALS", "HOME")
        self.saved_env = dict((key, os.environ.get(key)) for key in self.keys)
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "bus.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "bus.jsonl")
        credentials = os.path.join(self.tmp, "claude-credentials.json")
        os.environ["GB_AGENT_CREDENTIALS"] = credentials
        os.environ["FABRIC_AGENT_CREDENTIALS"] = credentials
        os.environ["HOME"] = self.tmp
        self.cli = load_cli()

    def tearDown(self):
        for key, value in self.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, argv):
        saved = (sys.stdout, sys.stderr)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        try:
            code = self.cli.main(argv)
            return code, sys.stdout.getvalue(), sys.stderr.getvalue()
        finally:
            sys.stdout, sys.stderr = saved

    def register_for_test(self, kind):
        """Register a disposable kind and restore the registry even after an assertion fails."""
        self.assertNotIn(kind.name, agents.kinds())
        agents.register(kind)
        self.addCleanup(agents._KINDS.pop, kind.name, None)

    def test_json_contains_every_registered_kind_and_only_the_public_auth_shape(self):
        code, stdout, stderr = self.run_cli(["agents", "--json"])
        payload = json.loads(stdout)

        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        self.assertEqual(set(agents.kinds()), set(payload["kinds"]))
        self.assertEqual({"kinds"}, set(payload))
        for name in agents.kinds():
            block = payload["kinds"][name]
            self.assertEqual(agents.get(name).binary, block["binary"])
            self.assertEqual({"binary", "present", "auth"}, set(block))
            self.assertEqual({"state", "source"}, set(block["auth"]))

    def test_json_contains_no_credential_shaped_key_or_value(self):
        code, stdout, _stderr = self.run_cli(["agents", "--json"])
        payload = json.loads(stdout)

        self.assertEqual(0, code)
        for item in strings_in(payload):
            lowered = item.lower()
            for forbidden in FORBIDDEN_CREDENTIAL_WORDS:
                self.assertNotIn(forbidden, lowered, "%r contains %r" % (item, forbidden))

    def test_an_absent_binary_is_a_measurement_and_exits_zero(self):
        binary = "gb-test-binary-that-cannot-exist-8f6d2a"
        kind = agents.AgentKind(
            "absent-test-agent", binary, lambda prompt: [binary, prompt],
            lambda which: {"present": bool(which(binary)),
                           "auth": {"state": "absent", "source": "test-probe"}},
            lambda block, timeout_s, now: (False, "test kind"))
        self.register_for_test(kind)

        code, stdout, stderr = self.run_cli(["agents", "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        self.assertFalse(payload["kinds"][kind.name]["present"])

    def test_a_newly_registered_kind_appears_without_cli_changes(self):
        calls = []

        def probe(_which):
            calls.append("probed")
            return {"present": True,
                    "auth": {"state": "present", "source": "registry-test"}}

        kind = agents.AgentKind(
            "third-test-agent", "third-agent", lambda prompt: ["third-agent", prompt],
            probe, lambda block, timeout_s, now: (True, "test kind"))
        self.register_for_test(kind)

        code, stdout, _stderr = self.run_cli(["agents", "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertIn(kind.name, payload["kinds"])
        self.assertEqual("third-agent", payload["kinds"][kind.name]["binary"])
        self.assertEqual(["probed"], calls)

    def test_human_output_has_one_row_per_kind(self):
        code, stdout, stderr = self.run_cli(["agents"])
        lines = stdout.splitlines()

        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        self.assertEqual(len(agents.kinds()) + 1, len(lines))
        for name in agents.kinds():
            self.assertEqual(1, sum(1 for line in lines[1:] if line.split()[0] == name))

    def test_help_describes_the_read_only_measurement_and_json_interface(self):
        saved = (sys.stdout, sys.stderr)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        try:
            with self.assertRaises(SystemExit) as raised:
                self.cli.main(["agents", "--help"])
            stdout, stderr = sys.stdout.getvalue(), sys.stderr.getvalue()
        finally:
            sys.stdout, sys.stderr = saved

        self.assertEqual(0, raised.exception.code)
        self.assertIn("read-only presence", stdout)
        self.assertIn("auth measurements", stdout)
        self.assertIn("--json", stdout)
        self.assertEqual("", stderr)


if __name__ == "__main__":
    unittest.main()
