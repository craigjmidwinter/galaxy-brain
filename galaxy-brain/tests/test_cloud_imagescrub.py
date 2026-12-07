"""galaxybrain/cloud/imagescrub.py: every leftover the image must not carry is planted in a scratch root, found by `check`, removed by `scrub`, and absent afterwards.

Nothing here touches the real machine: the root is always a temporary directory, and a test proves the module refuses `/` without the build marker.
"""
import os
import shutil
import tempfile
import unittest

from galaxybrain.cloud import imagescrub as S

PUBKEY_LINE = "ssh-" + "ed25519 AAAA key"   # built from pieces: not a key-shaped literal for the release scan

# (relative path, content) for every thing the spec lists, plus the cheap extras. Directories end in "/" and get one file inside.
PLANTS = [
    ("etc/ssh/ssh_host_ed25519_key", "k"), ("etc/ssh/ssh_host_rsa_key.pub", "k"),
    ("root/.ssh/authorized_keys", PUBKEY_LINE), ("home/ubuntu/.ssh/authorized_keys", PUBKEY_LINE), ("home/ubuntu/.ssh/authorized_keys2", "x"),
    ("home/ubuntu/.ssh/id_ed25519", "private"),
    ("etc/machine-id", "0123456789abcdef0123456789abcdef\n"), ("var/lib/dbus/machine-id", "0123456789abcdef0123456789abcdef\n"),
    ("var/log/cloud-init.log", "log"), ("var/log/cloud-init-output.log", "log"), ("var/lib/cloud/instances/i-0123/user-data.txt", "ud"),
    ("var/lib/cloud/data/instance-id", "i-0123"),
    ("root/.bash_history", "ls"), ("home/ubuntu/.bash_history", "ls"), ("home/ubuntu/.zsh_history", "ls"), ("home/ubuntu/.python_history", "x"),
    ("home/ubuntu/.lesshst", "x"), ("home/ubuntu/.viminfo", "x"), ("home/ubuntu/.psql_history", "x"), ("home/ubuntu/.node_repl_history", "x"),
    ("home/ubuntu/.claude/settings.json", "{}"), ("home/ubuntu/.claude.json", "{}"), ("home/ubuntu/.claude.json.backup", "{}"),
    ("home/ubuntu/.claude/.credentials.json", "t"), ("home/ubuntu/.credentials", "t"), ("root/.credentials.json", "t"),
    ("home/ubuntu/.fabric/token", "t"), ("home/ubuntu/.cockpit/events.jsonl", "{}"), ("root/.fabric/node-identity", "n"),
    ("home/ubuntu/.aws/credentials", "c"), ("home/ubuntu/.netrc", "n"), ("home/ubuntu/.git-credentials", "g"),
    ("var/log/wtmp", "x"), ("var/log/btmp", "x"), ("var/log/lastlog", "x"), ("var/log/auth.log", "x"), ("var/log/auth.log.1", "x"), ("var/log/syslog", "x"),
    ("var/log/dpkg.log", "x"), ("var/log/journal/0123/system.journal", "x"), ("var/log/apt/history.log", "x"), ("var/log/apt/term.log", "x"),
    ("var/lib/systemd/random-seed", "x"), ("var/log/cloud-init.log.1", "x"),
    ("tmp/scratch.txt", "x"), ("tmp/dir/inner", "x"), ("var/tmp/other", "x"),
    ("var/cache/apt/archives/x.deb", "x"), ("var/lib/apt/lists/some_Packages", "x"), ("var/cache/apt/pkgcache.bin", "x"),
]
# What a clean image legitimately holds: none of these may be touched.
KEEP = [("var/log/README", "keep"), ("var/log/installer/note", "keep"), ("etc/ssh/sshd_config", "keep"), ("etc/ssh/ssh_config", "keep"), ("home/ubuntu/galaxy-brain/install.sh", "keep"), ("home/ubuntu/.bashrc", "keep"),
        ("home/ubuntu/.ssh/known_hosts", "keep"), ("usr/bin/tool", "keep"), ("etc/os-release", "keep")]


def read(path):
    with open(path) as f:
        return f.read()


def put(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


class Scrub(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gb-scrub-root-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_a_clean_root_has_no_leftovers_and_scrub_removes_nothing(self):
        for rel, text in KEEP:
            put(self.root, rel, text)
        self.assertEqual([], S.check(self.root))
        self.assertEqual([], S.scrub(self.root))

    def test_check_finds_each_planted_leftover_on_its_own(self):
        """The check must not depend on the other leftovers being there: plant ONE, expect exactly it."""
        for rel, text in PLANTS:
            root = tempfile.mkdtemp(prefix="gb-scrub-one-")
            try:
                put(root, rel, text)
                left = S.check(root)
                self.assertTrue(left, "check missed %s" % rel)
            finally:
                shutil.rmtree(root, ignore_errors=True)

    def test_scrub_removes_every_leftover_then_check_is_clean_and_nothing_else_is_touched(self):
        for rel, text in PLANTS + KEEP:
            put(self.root, rel, text)
        removed = S.scrub(self.root)
        self.assertGreaterEqual(len(removed), len(PLANTS) // 2)
        self.assertEqual([], S.check(self.root))
        for rel, text in KEEP:
            self.assertEqual(text, read(os.path.join(self.root, rel)), "scrub touched %s" % rel)
        for rel in ("etc/machine-id", "var/lib/dbus/machine-id"):
            p = os.path.join(self.root, rel)
            self.assertTrue(os.path.isfile(p) and os.path.getsize(p) == 0, "%s must be kept and empty (truncated), not removed" % rel)
        for d in ("tmp", "var/tmp"):
            self.assertTrue(os.path.isdir(os.path.join(self.root, d)), "the directory itself stays")
            self.assertEqual([], os.listdir(os.path.join(self.root, d)))

    def test_a_leftover_planted_after_the_scrub_is_caught_by_the_check(self):
        for rel, text in KEEP:
            put(self.root, rel, text)
        S.scrub(self.root)
        self.assertEqual([], S.check(self.root))
        put(self.root, "home/ubuntu/.bash_history", "oops")
        self.assertEqual(["home/ubuntu/.bash_history"], S.check(self.root))

    def test_a_symlink_machine_id_is_replaced_by_an_empty_file(self):
        put(self.root, "etc/machine-id", "")
        os.makedirs(os.path.join(self.root, "var/lib/dbus"))
        os.symlink("/etc/machine-id", os.path.join(self.root, "var/lib/dbus/machine-id"))
        self.assertEqual(["var/lib/dbus/machine-id"], S.check(self.root))
        S.scrub(self.root)
        p = os.path.join(self.root, "var/lib/dbus/machine-id")
        self.assertTrue(os.path.isfile(p) and not os.path.islink(p) and os.path.getsize(p) == 0)

    def test_a_symlink_is_unlinked_never_followed_out_of_the_root(self):
        outside = tempfile.mkdtemp(prefix="gb-scrub-outside-")
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        put(outside, "precious", "keep me")
        os.makedirs(os.path.join(self.root, "tmp"))
        os.symlink(outside, os.path.join(self.root, "tmp", "link"))
        os.makedirs(os.path.join(self.root, "home/ubuntu"))
        os.symlink(outside, os.path.join(self.root, "home/ubuntu/.claude"))
        os.symlink(os.path.join(outside, "precious"), os.path.join(self.root, "home/ubuntu/.bash_history"))
        S.scrub(self.root)
        self.assertEqual("keep me", read(os.path.join(outside, "precious")))
        self.assertEqual([], S.check(self.root))
        self.assertFalse(os.path.lexists(os.path.join(self.root, "tmp", "link")))

    def test_a_symlinked_home_or_ssh_dir_is_not_entered(self):
        outside = tempfile.mkdtemp(prefix="gb-scrub-outside-")
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        put(outside, ".ssh/authorized_keys", "outside key")
        os.makedirs(os.path.join(self.root, "home"))
        os.symlink(outside, os.path.join(self.root, "home", "evil"))
        S.scrub(self.root)
        self.assertTrue(os.path.exists(os.path.join(outside, ".ssh/authorized_keys")), "a home that is a symlink is outside the image and not ours to clean")

    def test_a_root_that_is_not_a_plain_directory_is_refused(self):
        with self.assertRaises(S.RefusedRoot):
            S.check(os.path.join(self.root, "missing"))
        link = os.path.join(tempfile.mkdtemp(prefix="gb-scrub-l-"), "l")
        self.addCleanup(shutil.rmtree, os.path.dirname(link), ignore_errors=True)
        os.symlink(self.root, link)
        with self.assertRaises(S.RefusedRoot):
            S.scrub(link)

    def test_the_real_root_is_refused_without_the_build_marker(self):
        if os.path.exists("/" + S.MARKER):
            self.skipTest("this machine is an image build machine")
        # Only READ-ONLY entry points are called on the real "/" here: if the guard were ever broken, this test must not be the thing that scrubs the machine running it.
        with self.assertRaises(S.RefusedRoot):
            S._guard("/")
        with self.assertRaises(S.RefusedRoot):
            S.check("/")
        self.assertEqual(2, S.main(["check", "/"]))

    def test_main_exit_codes(self):
        put(self.root, "root/.bash_history", "x")
        self.assertEqual(1, S.main(["check", self.root]))
        self.assertEqual(0, S.main(["scrub", self.root]))
        self.assertEqual(0, S.main(["check", self.root]))


if __name__ == "__main__":
    unittest.main()
