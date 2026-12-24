"""`gb`'s pass-through verbs: each hands its words to a module that may not be installed.

Stubs go in `sys.modules`, never into `galaxybrain/`; a `None` entry there is how a module is made
missing, so these hold once the real modules exist.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import sys
import tempfile
import types
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

VERBS = (("project", "projectcli", []), ("lane", "lanecli", []), ("link", "linkcli", []),
         ("keys", "keyscli", []), ("secret", "secretcli", []),
         ("invite", "joincli", ["invite"]), ("join", "joincli", ["join"]))


def load_gb():
    loader = SourceFileLoader("gb_cli_passthrough_test", os.path.join(REPO, "bin", "gb"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class Passthrough(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="gb-passthrough-")
        self.addCleanup(shutil.rmtree, tmp, True)
        env = {}
        for prefix in ("GB", "FABRIC"):
            env[prefix + "_STATE"] = tmp
            env[prefix + "_BUS"] = os.path.join(tmp, "events.jsonl")
        env["CC_COCKPIT_STATE"] = tmp
        for patcher in (mock.patch.dict(os.environ, env),
                        mock.patch.dict(sys.modules, dict(("galaxybrain." + m, None) for _v, m, _p in VERBS))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.gb = load_gb()

    def run_gb(self, argv):
        out, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
            code = self.gb.main(argv)
        return code, out.getvalue() + errors.getvalue()

    def test_without_the_module_each_verb_exits_2_and_says_so(self):
        for verb, _module, _prefix in VERBS:
            for words in ([], ["list"], ["--json"]):
                code, text = self.run_gb([verb] + words)
                self.assertEqual((2, "gb %s: not built in this version\n" % verb), (code, text))

    def test_with_the_module_main_gets_the_words_and_its_code_is_returned(self):
        for verb, name, prefix in VERBS:
            seen = []
            stub = types.ModuleType("galaxybrain." + name)
            stub.main = lambda argv, seen=seen: seen.append(argv) or 7
            sys.modules[stub.__name__] = stub
            for words in ([], ["a", "--flag", "b"], ["--json", "a"], ["--help"], ["run", "--", "x", "-y"]):
                self.assertEqual((7, ""), self.run_gb([verb] + words))
                self.assertEqual(prefix + words, seen.pop())

    def test_an_import_error_inside_the_module_is_not_read_as_missing(self):
        def broken(name):
            raise ModuleNotFoundError("no", name="some_dependency")
        with mock.patch.object(self.gb.importlib, "import_module", broken):
            with self.assertRaises(ModuleNotFoundError):
                self.run_gb(["lane"])

    def test_every_verb_is_listed_in_help(self):
        self.assertEqual(set(v for v, _m, _p in VERBS), set(self.gb.EXT_VERBS))
        text = self.gb.build_parser().format_help()
        for verb, _module, _prefix in VERBS:
            self.assertIn(verb, text)


if __name__ == "__main__":
    unittest.main()
