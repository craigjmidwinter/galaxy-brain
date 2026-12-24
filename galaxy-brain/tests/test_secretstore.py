"""Tests for galaxybrain.secretstore and secretcli, in a temp GB_STATE.

The sentinel is the value under test: it may be read back by `read`, and must appear nowhere
else: not in the receipts log, not in any CLI output, not in an error.
"""
from __future__ import annotations

import getpass
import io
import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from galaxybrain import secretcli, secretstore

SENTINEL = "SECRETSENTINEL-3c9d1e-never-printed"


class _Stdin(object):
    def __init__(self, data, tty=False):
        self.buffer = io.BytesIO(data)
        self.tty = tty

    def isatty(self):
        return self.tty


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-secret-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.dict(os.environ, {
            "GB_STATE": self.tmp, "FABRIC_STATE": self.tmp,
            "GB_BUS": os.path.join(self.tmp, "bus.jsonl"),
            "FABRIC_BUS": os.path.join(self.tmp, "bus.jsonl")})
        patcher.start()
        self.addCleanup(patcher.stop)
        if os.name == "nt":
            acl = mock.patch.object(secretstore.creds, "_windows_acl_private", lambda p: True)
            acl.start()
            self.addCleanup(acl.stop)

    def path(self, *parts):
        return os.path.join(self.tmp, "secrets", *parts)

    def mode(self, path):
        return stat.S_IMODE(os.lstat(path).st_mode)

    def cli(self, argv, data=b"", stdin=None):
        out, err = io.StringIO(), io.StringIO()
        code = secretcli.main(argv, out=out, err=err, stdin=stdin or _Stdin(data))
        self.assertNotIn(SENTINEL, out.getvalue())
        self.assertNotIn(SENTINEL, err.getvalue())
        return code, out.getvalue(), err.getvalue()


class TestStore(Base):
    def test_round_trip_and_info(self):
        info = secretstore.put("a-key", (SENTINEL + "\r\n").encode("ascii"), now=0)
        self.assertEqual(secretstore.read("a-key"), (SENTINEL + "\r\n").encode("ascii"))
        self.assertEqual(info["bytes"], len(SENTINEL) + 2)
        self.assertEqual(info["sha8"], secretstore._sha8(SENTINEL.encode("ascii")))
        self.assertEqual([r["name"] for r in secretstore.names()], ["a-key"])

    @unittest.skipIf(os.name == "nt", "POSIX mode bits")
    def test_modes_even_under_a_loose_or_tight_umask(self):
        for mask in (0, 0o277):
            old = os.umask(mask)
            try:
                shutil.rmtree(self.path(), True)
                secretstore.put("a", b"v")
                secretstore.expose("a", ["p"])
            finally:
                os.umask(old)
            self.assertEqual(self.mode(self.path()), 0o700)
            for name in ("a", "a.expose", ".receipts.log"):
                if mask == 0 or name != ".receipts.log":
                    self.assertEqual(self.mode(self.path(name)), 0o600, name)
        self.assertEqual([n for n in os.listdir(self.path()) if n.startswith(".tmp")], [])

    @unittest.skipIf(os.name == "nt", "POSIX mode bits")
    def test_loose_file_and_loose_directory_are_refused(self):
        secretstore.put("a", b"v")
        os.chmod(self.path("a"), 0o644)
        with self.assertRaises(secretstore.InsecureSecret):
            secretstore.read("a")
        self.assertIsNone(secretstore.names()[0]["sha8"])
        os.chmod(self.path("a"), 0o600)
        os.chmod(self.path(), 0o755)
        with self.assertRaises(secretstore.InsecureSecret):
            secretstore.read("a")
        with self.assertRaises(secretstore.InsecureSecret):
            secretstore.put("b", b"v")

    @unittest.skipIf(os.name == "nt", "POSIX symlinks")
    def test_a_symlink_is_refused(self):
        secretstore.put("real", b"v")
        os.symlink(self.path("real"), self.path("link"))
        with self.assertRaises(secretstore.InsecureSecret):
            secretstore.read("link")

    def test_bad_names_sizes_and_the_expose_suffix(self):
        for name in ("", "A", ".hidden", "-x", "a/b", "../a", "a\n", "x" * 65, "foo.expose"):
            with self.assertRaises(ValueError, msg=repr(name)):
                secretstore.put(name, b"v")
        for data in (b"", b"\n", b"x" * (secretstore.MAX_BYTES + 1)):
            with self.assertRaises(ValueError):
                secretstore.put("a", data)
        secretstore.put("a", b"x" * secretstore.MAX_BYTES)

    def test_replace_keeps_exposure_and_rm_drops_it(self):
        secretstore.put("a", b"one")
        secretstore.expose("a", ["p"])
        with self.assertRaises(secretstore.SecretExists):
            secretstore.put("a", b"two")
        secretstore.put("a", b"two", replace=True)
        self.assertEqual(secretstore.exposure("a"), ["p"])
        secretstore.remove("a")
        self.assertFalse(os.path.exists(self.path("a.expose")))
        with self.assertRaises(KeyError):
            secretstore.remove("a")

    def test_a_new_secret_ignores_a_leftover_expose_file(self):
        secretstore.put("a", b"one")
        secretstore.expose("a", ["*"])
        os.unlink(self.path("a"))
        secretstore.put("a", b"two")
        self.assertEqual(secretstore.exposure("a"), [])

    def test_receipts_carry_no_value(self):
        secretstore.put("a", SENTINEL.encode("ascii"), now=0)
        secretstore.remove("a")
        with open(self.path(".receipts.log"), encoding="utf-8") as handle:
            log = handle.read()
        self.assertNotIn(SENTINEL, log)
        self.assertTrue(log.startswith("1970-01-01T00:00:00Z put a %d " % len(SENTINEL)))
        self.assertIn(" rm a ", log)

    def test_env_name(self):
        self.assertEqual(secretstore.env_name("cartesia-api.key_2"), "CARTESIA_API_KEY_2")


class TestCli(Base):
    def test_every_verb_and_no_output_carries_the_value(self):
        data = (SENTINEL + "\n").encode("ascii")
        code, out, _ = self.cli(["put", "a"], data)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("stored a %d bytes sha8 " % len(data)))
        self.assertEqual(self.cli(["put", "a"], data)[0], 3)
        self.assertEqual(self.cli(["put", "a", "--replace"], data)[0], 0)
        for argv in (["expose", "a", "--project", "p", "--project", "q"], ["expose", "a", "--all"],
                     ["expose", "a", "--none"], ["list"], ["list", "--json"]):
            self.assertEqual(self.cli(argv)[0], 0, argv)
        self.cli(["expose", "a", "--project", "p"])
        _, out, _ = self.cli(["list"])
        self.assertIn("EXPOSED", out)
        self.assertTrue(out.splitlines()[1].endswith(" p"))
        self.assertEqual(self.cli(["rm", "a"])[0], 0)
        self.assertEqual(self.cli(["rm", "a"])[0], 4)
        self.assertEqual(self.cli(["expose", "a", "--all"])[0], 4)

    def test_a_value_on_argv_is_never_echoed(self):
        for argv in (["put", "a", SENTINEL], ["put", SENTINEL], ["rm", SENTINEL],
                     ["rm", SENTINEL.lower()], [SENTINEL], ["put", "a", "--" + SENTINEL],
                     ["list", SENTINEL], ["expose", "a", "--project", "!" + SENTINEL], []):
            out, err = io.StringIO(), io.StringIO()
            code = secretcli.main(argv, out=out, err=err, stdin=_Stdin(b""))
            self.assertIn(code, (2, 4), argv)
            text = (out.getvalue() + err.getvalue()).lower()
            self.assertNotIn(SENTINEL.lower(), text, argv)

    def test_bad_name_and_size_exit_2(self):
        self.assertEqual(self.cli(["put", "Bad"], b"v")[0], 2)
        self.assertEqual(self.cli(["put", "a.expose"], b"v")[0], 2)
        self.assertEqual(self.cli(["put", "a"], b"")[0], 2)
        big = (SENTINEL * 3000).encode("ascii")
        self.assertEqual(self.cli(["put", "a"], big)[0], 2)

    def test_help_goes_to_the_given_stream(self):
        code, out, _ = self.cli(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("expose", out)

    def test_a_terminal_is_read_without_echo(self):
        with mock.patch.object(getpass, "getpass", return_value=SENTINEL):
            self.assertEqual(self.cli(["put", "a"], stdin=_Stdin(b"", tty=True))[0], 0)
        self.assertEqual(secretstore.read("a"), SENTINEL.encode("ascii"))

    def test_a_terminal_that_cannot_hide_input_is_refused(self):
        def echoing(prompt):
            import warnings
            warnings.warn("echo", getpass.GetPassWarning)
            return SENTINEL
        with mock.patch.object(getpass, "getpass", echoing):
            self.assertEqual(self.cli(["put", "a"], stdin=_Stdin(b"", tty=True))[0], 2)
        self.assertEqual(secretstore.names(), [])


if __name__ == "__main__":
    unittest.main()
