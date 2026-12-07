"""One version for the release: gb, gbd and gb-mcp all report the root VERSION (OSS G4 R1).

Before 2026-11-23 `galaxybrain/__init__.py` carried its own literal, `0.1.0-phase1`, while the
root VERSION said `0.1.0`, so every `--version` and the MCP serverInfo disagreed with the tag
the release tooling checks. Now `__version__` reads VERSION (the installed package's stamped
copy first, the monorepo root second) and falls back to a literal only when neither exists.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

LAYER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(LAYER)


def root_version():
    with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as fh:
        return fh.read().strip()


def load_init(pkg_dir):
    spec = importlib.util.spec_from_file_location("gb_init_under_test", os.path.join(pkg_dir, "__init__.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class VersionSourceTest(unittest.TestCase):
    def test_three_entry_points_report_root_version(self):
        want = root_version()
        state = tempfile.mkdtemp(prefix="gb-version-")
        self.addCleanup(shutil.rmtree, state, True)
        env = dict(os.environ, GB_STATE=state, FABRIC_STATE=state,
                   GB_BUS=os.path.join(state, "events.jsonl"),
                   FABRIC_BUS=os.path.join(state, "events.jsonl"),
                   CC_COCKPIT_STATE=state)
        for prog, flag in (("gb", "--version"), ("gbd", "--version"), ("gb-mcp", "--version")):
            out = subprocess.run([sys.executable, os.path.join(LAYER, "bin", prog), flag],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                 timeout=60).stdout.decode()
            self.assertEqual(out.split()[-1] if out.split() else "", want, "%s %s said %r" % (prog, flag, out))

    def test_health_reports_the_root_version(self):
        """C2: gbd's /api/health `version`, and its `Server` header, are the root VERSION. Every
        daemon in the stack reports the release it runs (stemd's health has carried it since
        brainstem cdea4a4). The anonymous loopback probe keeps `version` too."""
        want = root_version()
        state = tempfile.mkdtemp(prefix="gb-version-health-")
        self.addCleanup(shutil.rmtree, state, True)
        keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS")
        old = {k: os.environ.get(k) for k in keys}
        os.environ.update(GB_STATE=state, FABRIC_STATE=state,
                          GB_BUS=os.path.join(state, "events.jsonl"),
                          FABRIC_BUS=os.path.join(state, "events.jsonl"))
        try:
            if LAYER not in sys.path:
                sys.path.insert(0, LAYER)
            from galaxybrain import api
            ctx = api.Context(name="probe", fingerprint="SHA256:abc", labels={}, bind="127.0.0.1")
            self.assertEqual(want, api.health_payload(ctx)["version"])
            self.assertIn("version", api.ANONYMOUS_HEALTH_KEYS)
            self.assertEqual("fabricd/" + want, api.RunnerHandler.server_version)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_stamped_copy_wins_and_fallback_is_last(self):
        tmp = tempfile.mkdtemp(prefix="gb-version-pkg-")
        self.addCleanup(shutil.rmtree, tmp, True)
        # An installed layout: <prefix>/lib/galaxybrain/galaxybrain, with an unrelated lib/VERSION
        # that must never be read.
        pkg = os.path.join(tmp, "lib", "galaxybrain", "galaxybrain")
        os.makedirs(pkg)
        shutil.copy(os.path.join(LAYER, "galaxybrain", "__init__.py"), pkg)
        with open(os.path.join(tmp, "lib", "VERSION"), "w") as fh:
            fh.write("9.9.9\n")
        self.assertEqual(load_init(pkg).__version__, load_init(pkg)._VERSION_FALLBACK)
        with open(os.path.join(pkg, "VERSION"), "w") as fh:
            fh.write("1.2.3\n")
        self.assertEqual(load_init(pkg).__version__, "1.2.3")

    def test_checkout_reads_monorepo_root(self):
        self.assertEqual(load_init(os.path.join(LAYER, "galaxybrain")).__version__, root_version())

    def test_fallback_literal_matches_version(self):
        # A stale fallback is how `-phase1` survived; R2's `release.py versions` guards it in CI too.
        self.assertEqual(load_init(os.path.join(LAYER, "galaxybrain"))._VERSION_FALLBACK, root_version())


if __name__ == "__main__":
    unittest.main()
