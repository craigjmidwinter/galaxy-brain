"""Tests for galaxybrain.secretdrift and `gb secret drift`, on a temp tree and a temp GB_STATE.

Every file holds the sentinel, so any content that reaches an output is caught. `--home` is
always the temp tree: these tests never scan the real home.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from galaxybrain import secretcli, secretdrift, secretstore, transport

SENTINEL = "DRIFTSENTINEL-7b1f0a-never-printed"
_ROOT = os.name != "nt" and os.getuid() == 0


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="gb-drift-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.state = os.path.join(self.home, ".fabric")
        os.makedirs(self.state)
        bus = os.path.join(self.tmp, "bus.jsonl")
        patcher = mock.patch.dict(os.environ, {
            "GB_STATE": self.state, "FABRIC_STATE": self.state, "GB_BUS": bus, "FABRIC_BUS": bus})
        patcher.start()
        self.addCleanup(patcher.stop)
        if os.name == "nt":
            acl = mock.patch.object(secretstore.creds, "_windows_acl_private", lambda p: True)
            acl.start()
            self.addCleanup(acl.stop)

    def make(self, rel, text=SENTINEL):
        path = os.path.join(self.home, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(text.encode("ascii"))
        return path

    def known(self, text):
        with open(os.path.join(self.state, "secret-known"), "w") as handle:
            handle.write(text)

    def cli(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        code = secretcli.main(["drift", "--home", self.home] + list(extra), out=out, err=err)
        self.assertNotIn(SENTINEL, out.getvalue())
        self.assertNotIn(SENTINEL, err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def statuses(self):
        code, out, _ = self.cli("--json")
        return {os.path.relpath(r["path"], self.home).replace(os.sep, "/"): r["status"]
                for r in json.loads(out)}

    def found(self):
        return [os.path.relpath(r["path"], self.home).replace(os.sep, "/")
                for r in secretdrift.scan(self.home)]


class TestScan(Base):
    def test_matching_names_in_every_root(self):
        wanted = [".config/a/my-token.txt", ".config/foo.env", ".ssh/id_rsa", ".ssh/box_ed25519",
                  ".fabric/x.key", ".cockpit/credentials.json", ".claude/client_secret",
                  ".aws/deploy.sh", ".aws/cert.pem"]
        for rel in wanted:
            self.make(rel)
        self.assertEqual(self.found(), sorted(wanted))
        row = secretdrift.scan(self.home)[0]
        self.assertEqual(sorted(row), ["bytes", "path", "sha8"])
        self.assertEqual(row["sha8"], secretstore._sha8(SENTINEL.encode("ascii")))
        self.assertNotIn(SENTINEL, repr(secretdrift.scan(self.home)))

    def test_excluded_names_and_other_places_are_not_listed(self):
        for name in ("id_rsa.pub", "a.pub.pem", "known_hosts_token", "token.sha256",
                     "token.lock", "token.log", "notes.txt"):
            self.make(".ssh/" + name)
        self.make("stray.env")                  # not under a root
        self.make("Documents/stray.env")
        self.assertEqual(self.found(), [])

    def test_pruned_dirs_are_not_entered(self):
        for name in sorted(secretdrift.PRUNE_DIRS):
            self.make(".claude/{0}/a.env".format(name))
        self.assertEqual(self.found(), [])

    def test_depth(self):
        self.make(".config/a/b/in.env")
        self.make(".config/a/b/c/out.env")
        self.assertEqual(self.found(), [".config/a/b/in.env"])

    def test_a_file_over_max_bytes_is_skipped(self):
        self.make(".config/edge.env", "x" * 70000)
        self.make(".config/big.env", "x" * 70001)
        self.assertEqual(self.found(), [".config/edge.env"])

    @unittest.skipIf(os.name == "nt", "symlinks need privilege")
    def test_symlinks_are_not_followed(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "far.env"), "w") as handle:
            handle.write(SENTINEL)
        os.makedirs(os.path.join(self.home, ".config"))
        os.symlink(outside, os.path.join(self.home, ".config", "linked-dir"))
        os.symlink(os.path.join(outside, "far.env"), os.path.join(self.home, ".config", "l.env"))
        os.symlink(outside, os.path.join(self.home, ".aws"))        # a root itself
        self.assertEqual(self.found(), [])


class TestCli(Base):
    def test_a_stray_file_is_drift_and_exit_1(self):
        path = self.make(".config/foo.env")
        code, out, err = self.cli()
        self.assertEqual((code, err), (1, ""))
        lines = out.splitlines()
        sha8 = secretstore._sha8(SENTINEL.encode("ascii"))
        self.assertEqual(lines[1].split(), ["drift", str(len(SENTINEL)), sha8, path])
        self.assertEqual(lines[-1], "drift=1 ok=0")

    def test_nothing_found_is_exit_0(self):
        code, out, _ = self.cli()
        self.assertEqual((code, out.splitlines()[-1]), (0, "drift=0 ok=0"))

    def test_a_stored_secret_is_ok_store(self):
        secretstore.put("a-token", (SENTINEL + "\n").encode("ascii"))
        self.make(".config/foo.env")
        self.assertEqual(self.statuses(), {".config/foo.env": "ok-store",
                                           ".fabric/secrets/a-token": "ok-store"})
        code, out, _ = self.cli()
        self.assertEqual((code, out.splitlines()[-1]), (0, "drift=0 ok=2"))

    def test_secret_known_globs_give_ok_known(self):
        for rel in (".config/a/x.env", ".config/b.env", ".ssh/id_rsa", ".aws/credentials",
                    ".config/a/deep/y.env"):
            self.make(rel)
        self.known("# a comment\n\n~/.config/a/*  # the app\n.ssh/id_*\n{0}  # abs\n".format(
            os.path.join(self.home, ".aws", "credentials")))
        self.assertEqual(self.statuses(), {
            ".config/a/x.env": "ok-known", ".ssh/id_rsa": "ok-known",
            ".aws/credentials": "ok-known", ".config/b.env": "drift",
            ".config/a/deep/y.env": "drift",            # `*` does not cross a `/`
            ".fabric/secret-known": "ok-known"})

    def test_gb_key_material_is_known(self):
        for rel in ("token", "peer-creds/SHA256-token", "tls/key.pem", "links/a.key",
                    "secrets/b.token", "other.key"):
            self.make(".fabric/" + rel)
        self.make(".fabric/secrets/b.token", SENTINEL + "-stored")  # the only stored value
        os.chmod(os.path.join(self.state, "secrets"), 0o700)
        os.chmod(os.path.join(self.state, "secrets", "b.token"), 0o600)
        self.known("# nothing\n")
        got = self.statuses()
        self.assertEqual(got.pop(".fabric/other.key"), "drift")
        self.assertEqual(got.pop(".fabric/secrets/b.token"), "ok-store")
        self.assertEqual(len(got), 5)
        self.assertEqual(set(got.values()), {"ok-known"})

    def test_the_transport_token_files_are_known(self):
        for path in (transport.token_path(), transport.peer_tokens_path(),
                     transport.revoked_path(), transport.retired_token_path()):
            self.assertEqual(os.path.dirname(path), self.state)
        names = (transport.PEER_TOKENS_FILE, transport.REVOKED_FILE, transport.RETIRED_TOKEN_FILE)
        for name in names:
            self.make(".fabric/" + name)
        self.make(".config/peer-tokens")            # the same name elsewhere is not gb's
        got = self.statuses()
        self.assertEqual(got.pop(".config/peer-tokens"), "drift")
        self.assertEqual(got, {".fabric/" + name: "ok-known" for name in names})

    @unittest.skipIf(os.name == "nt" or _ROOT, "needs POSIX permissions that bind")
    def test_an_unreadable_file_is_a_row_and_the_scan_goes_on(self):
        os.chmod(self.make(".config/locked.env"), 0)
        self.make(".config/open.env")
        code, out, err = self.cli()
        self.assertEqual((code, err, out.splitlines()[-1]), (1, "", "drift=2 ok=0"))
        self.assertIn("- ", out.splitlines()[1])
        self.known(".config/*\n")
        self.assertEqual(self.cli()[0], 0)

    @unittest.skipIf(os.name == "nt" or _ROOT, "needs POSIX permissions that bind")
    def test_an_unreadable_directory_is_exit_2_with_the_other_rows(self):
        self.make(".config/shut/a.env")
        self.make(".config/foo.env")
        shut = os.path.join(self.home, ".config", "shut")
        os.chmod(shut, 0)
        self.addCleanup(os.chmod, shut, 0o700)
        code, out, err = self.cli()
        self.assertEqual((code, out.splitlines()[-1]), (2, "drift=1 ok=0"))
        self.assertIn("cannot examine " + shut, err)
        with self.assertRaises(secretdrift.ScanError):
            secretdrift.scan(self.home)

    def test_scan_errors_exit_2(self):
        os.mkdir(os.path.join(self.state, "secret-known"))
        code, out, err = self.cli()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("scan error", err)
        out, err = io.StringIO(), io.StringIO()
        code = secretcli.main(["drift", "--home", os.path.join(self.tmp, SENTINEL)],
                              out=out, err=err)
        self.assertEqual((code, out.getvalue()), (2, ""))
        self.assertNotIn(SENTINEL, err.getvalue())

    @unittest.skipIf(os.name == "nt", "POSIX file names")
    def test_a_newline_in_a_name_cannot_forge_a_row(self):
        self.make(".config/a\ndrift=0 ok=9.env")
        code, out, _ = self.cli()
        self.assertEqual((code, len(out.splitlines())), (1, 3))

    def test_help_names_the_remote_form(self):
        out = io.StringIO()
        self.assertEqual(secretcli.main(["drift", "--help"], out=out, err=io.StringIO()), 0)
        self.assertIn("gb post --select node=<n>", out.getvalue())


if __name__ == "__main__":
    unittest.main()
