"""galaxybrain/cloud/cloudinit.render_build: the user-data of an image-build machine. Its order is the contract (deadline first, scrub and check last, report only on a passed
check), its values are validated, and it carries no secret.
"""
import re
import unittest

from galaxybrain.cloud import cloudinit

SHA = "a" * 40
NONCE = "0123456789abcdef0123456789abcdef"
URL = "https://example.test/org/galaxy-brain.git"
T0 = 1800000000


def build(**kw):
    args = dict(repo_url=URL, ref=SHA, deadline=T0 + 3600, nonce=NONCE, claude_code_version="1.2.3")
    args.update(kw)
    return cloudinit.render_build(**args)


class BuildUserData(unittest.TestCase):

    def test_the_deadline_is_armed_first_and_before_every_package_module_and_command(self):
        t = build(deadline=T0 + 5400)
        self.assertTrue(t.startswith("#cloud-config\n"))
        self.assertLess(t.index("bootcmd:"), t.index("runcmd:"))
        self.assertLess(t.index("D=%d;" % (T0 + 5400)), t.index("runcmd:"))
        self.assertLess(t.index("shutdown -h"), t.index("runcmd:"))
        self.assertNotIn("package_update", t)
        self.assertNotIn("packages:", t)

    def test_the_order_is_marker_deps_claude_code_clone_install_then_scrub_clean_scrub_check_report(self):
        t = build()
        order = ["touch /etc/gb-image-build", "apt-get install", "npm install -g --silent @anthropic-ai/claude-code@1.2.3", "git clone --quiet " + URL,
                 "git checkout --quiet " + SHA, "sh install.sh", "imagescrub.py scrub /", "cloud-init clean --logs", "imagescrub.py check /", "rm -f /etc/gb-image-build",
                 "echo GB-IMAGE-READY " + NONCE + " $SHA"]
        at = [t.index(x) for x in order]
        self.assertEqual(sorted(at), at, dict(zip(order, at)))
        self.assertGreater(t.count("imagescrub.py scrub /"), 1, "scrubbed again after cloud-init clean, which writes as it cleans")

    def test_claude_code_is_a_pinned_package_and_nothing_logs_in_or_holds_a_credential(self):
        t = build()
        self.assertNotIn("claude login", t)
        self.assertNotIn("auth", t.lower().replace("author", ""))
        self.assertNotIn("gb admit ", t.split("\n", 2)[2])
        self.assertEqual(t, cloudinit.check(t))

    def test_values_are_validated(self):
        for kw in (dict(nonce="x"), dict(nonce=NONCE + "\n"), dict(nonce=NONCE.upper()), dict(claude_code_version="latest"), dict(claude_code_version="1.2"),
                   dict(claude_code_version="1.2.3\n"), dict(claude_code_version="1.2.3; id"), dict(ref="main"), dict(deadline=0), dict(deadline=True), dict(deadline="1"), dict(repo_url="http://x.test/a/b"), 
                   dict(user="root; id")):
            with self.assertRaises(cloudinit.CloudInitError, msg=repr(kw)):
                build(**kw)

    def test_the_marker_and_markers_match_what_the_scrub_and_the_controller_use(self):
        from galaxybrain.cloud import imagescrub
        self.assertEqual("/" + imagescrub.MARKER, "/etc/gb-image-build")
        self.assertTrue(build().find(cloudinit.SCRUB_REL) > 0)
        import os
        here = os.path.dirname(imagescrub.__file__)
        self.assertTrue(os.path.isfile(os.path.join(here, "imagescrub.py")))
        self.assertTrue(cloudinit.SCRUB_REL.endswith("galaxybrain/cloud/imagescrub.py"))


class RunTheBuildScript(unittest.TestCase):
    """The build script, EXECUTED under /bin/sh with stub commands. cloud-init runs separate runcmd lines independently, so the script is one chain: a failure of any step
    must end in FAILED and never reach READY (a broken install must not get today's install sha and be preferred by `create`)."""

    STEPS = ("touch", "apt-get", "npm", "su", "sha256sum", "cloud-init", "scrub", "check")

    def script(self, user_data):
        import re
        return re.search(r'runcmd:\n  - \[ sh, -c, "(.*)" \]\n', user_data, re.S).group(1)

    def run_build(self, fail=None, short_sha=False):
        import os
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            log, console = os.path.join(d, "log"), os.path.join(d, "console")
            stubs = {
                "touch": 'echo touch >> "$LOG"; [ "$FAIL" != touch ]',
                "rm": 'echo rm >> "$LOG"',
                "apt-get": 'echo apt-get >> "$LOG"; [ "$FAIL" != apt-get ]',
                "npm": 'echo npm >> "$LOG"; [ "$FAIL" != npm ]',
                "su": 'echo su >> "$LOG"; [ "$FAIL" != su ]',
                "sha256sum": 'echo sha256sum >> "$LOG"; [ "$FAIL" = sha256sum ] && exit 1; echo %s "  install.sh"' % ("c" * (63 if short_sha else 64)),
                "cloud-init": 'echo cloud-init >> "$LOG"; [ "$FAIL" != cloud-init ]',
                "python3": 'echo "$2" >> "$LOG"; [ "$FAIL" != "$2" ]',
            }
            for name, body in stubs.items():
                path = os.path.join(d, name)
                with open(path, "w") as f:
                    f.write("#!/bin/sh\n%s\n" % body)
                os.chmod(path, 0o755)
            script = self.script(build()).replace("/dev/console", console).replace("/etc/gb-image-build", os.path.join(d, "marker"))
            subprocess.run(["/bin/sh", "-c", script], check=True, env={"PATH": d + ":/usr/bin:/bin", "LOG": log, "FAIL": fail or ""})
            ran = []
            if os.path.exists(log):
                with open(log) as f:
                    ran = f.read().split()
            with open(console) as f:
                return ran, f.read().strip()

    def test_every_step_succeeding_prints_ready_with_the_install_sha_after_the_whole_chain(self):
        ran, console = self.run_build()
        self.assertEqual("GB-IMAGE-READY %s %s" % (NONCE, "c" * 64), console)
        self.assertEqual(["touch", "apt-get", "apt-get", "npm", "su", "sha256sum", "scrub", "cloud-init", "scrub", "check", "rm"], ran)

    def test_a_failure_of_any_one_step_prints_failed_never_ready_and_stops_the_chain_there(self):
        for step in self.STEPS:
            ran, console = self.run_build(fail=step)
            self.assertEqual("GB-IMAGE-FAILED " + NONCE, console, step)
            self.assertNotIn("READY", console, step)
            if step in ("touch", "apt-get", "npm", "su"):
                self.assertNotIn("scrub", ran, "a broken install must not reach the scrub: %s" % step)
                self.assertNotIn("check", ran, step)

    def test_a_sha_that_is_not_64_characters_is_a_failure_and_nothing_is_scrubbed(self):
        ran, console = self.run_build(short_sha=True)
        self.assertEqual("GB-IMAGE-FAILED " + NONCE, console)
        self.assertNotIn("scrub", ran)

    def test_the_marker_leaves_the_image_only_when_everything_passed(self):
        ran, _ = self.run_build()
        self.assertIn("rm", ran)
        for step in ("npm", "su", "check"):
            ran, _ = self.run_build(fail=step)
            self.assertNotIn("rm", ran, step)


class Reboot(unittest.TestCase):
    """The nit: bootcmd runs on EVERY boot. The deadline is an absolute time, so a reboot re-arms for what is LEFT. Run the real command under /bin/sh with a stub `date` and
    `shutdown` and read what it would have asked the machine to do."""

    def run_at(self, user_data, now):
        import os
        import re
        import subprocess
        import tempfile
        cmd = re.search(r'bootcmd:\n  - \[ sh, -c, "(.*?)" \]\n', user_data, re.S).group(1)
        with tempfile.TemporaryDirectory() as d:
            for name, body in (("date", "#!/bin/sh\necho %d\n" % now), ("shutdown", "#!/bin/sh\necho \"$@\" >> %s/log\n" % d)):
                path = os.path.join(d, name)
                with open(path, "w") as f:
                    f.write(body)
                os.chmod(path, 0o755)
            subprocess.run(["/bin/sh", "-c", cmd], env={"PATH": d + ":/usr/bin:/bin"}, check=True)
            return open(os.path.join(d, "log")).read().strip()

    def test_a_reboot_cannot_extend_the_machine(self):
        for make in (lambda: cloudinit.render(URL, SHA, T0 + 3600), lambda: build(deadline=T0 + 3600), lambda: cloudinit.render_launch(T0 + 3600)):
            ud = make()
            self.assertEqual("-h +60 galaxy-brain: TTL reached", self.run_at(ud, T0))                   # first boot: the whole hour
            self.assertEqual("-h +30 galaxy-brain: TTL reached", self.run_at(ud, T0 + 1800))            # rebooted half way: half an hour LEFT, not another hour
            self.assertEqual("-h +2 galaxy-brain: TTL reached", self.run_at(ud, T0 + 3600 - 61))             # 61 s left rounds UP to 2 minutes
            self.assertEqual("-h now galaxy-brain: TTL reached", self.run_at(ud, T0 + 3600 - 60))       # the last minute: now
            self.assertEqual("-h now galaxy-brain: TTL reached", self.run_at(ud, T0 + 7200))            # past it: now

    def test_minutes_left_are_rounded_up_so_the_machine_is_never_killed_early(self):
        self.assertEqual("-h +2 galaxy-brain: TTL reached", self.run_at(cloudinit.render_launch(T0 + 90), T0))


class LaunchUserData(unittest.TestCase):

    def test_a_machine_from_an_image_gets_only_its_deadline(self):
        t = cloudinit.render_launch(T0 + 5400)
        self.assertTrue(t.startswith("#cloud-config\n"))
        self.assertIn("D=%d;" % (T0 + 5400), t)
        self.assertLess(t.index("bootcmd:"), t.index("shutdown -h"))
        for absent in ("runcmd", "git clone", "install.sh", "apt-get", "imagescrub"):
            self.assertNotIn(absent, t)

    def test_the_deadline_is_validated(self):
        for bad in (0, -1, True, "60", 1.5):
            with self.assertRaises(cloudinit.CloudInitError, msg=repr(bad)):
                cloudinit.render_launch(bad)


if __name__ == "__main__":
    unittest.main()
