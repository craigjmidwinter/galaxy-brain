"""`preflight.check_service_unit` — the only check that asks about the NEXT boot.

WHY THIS EXISTS. On 2026-08-27 this laptop's `com.midwinter.fabricd` was loaded, healthy, and
three days into an uptime, with `/api/health` answering on 192.0.2.11:8787. The plist on
disk pointed its program, `WorkingDirectory`, `GB_STATE`, `PATH` and both log paths at a macOS
temp directory that had been reaped days earlier.

Both facts were true at once because **launchd holds the loaded job in memory, independent of
the file**. `launchctl print gui/501/org.galaxybrain.fabricd` showed the correct definition
(`~/.local/bin/gbd`, working directory `~/.fabric`) while the file beside it was wrong. The
running daemon was never in danger. The next reboot — which loads from the file — would have
been, and the symptom would have been "the fabric just stopped working" with nothing visibly
broken.

`gb preflight` had thirteen checks and none of them opened the unit file. Every one of them
asks whether the daemon can work *now*; this is the first that asks whether it comes back.

The cause was gap 5b (a trial install overwriting the real unit), fixed at the source in
`2ecee19` — but an installer fix does nothing for a machine already damaged, which is the
general reason this is a preflight check and not another installer test.

Every case here builds a unit in a `tempfile.mkdtemp()` and points `SERVICE_UNITS` at it, so
nothing reads or writes the operator's real `~/Library/LaunchAgents` (CONTRACT §0 rule 2).
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

from galaxybrain import preflight, transport

DARWIN = sys.platform == "darwin"
PLATFORM = "darwin" if DARWIN else "linux"
FILENAME = "org.galaxybrain.fabricd.plist" if DARWIN else "fabricd.service"

PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0">
<dict>
    <key>Label</key><string>org.galaxybrain.fabricd</string>
    <key>ProgramArguments</key>
    <array>
        <string>%(program)s</string>
        <string>--bind</string>
        <string>%(bind)s</string>
        <string>--port</string>
        <string>8787</string>
    </array>
    <key>WorkingDirectory</key><string>%(state)s</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>GB_STATE</key><string>%(state)s</string>
    </dict>
</dict>
</plist>
"""

UNIT = """[Unit]
Description=galaxy brain runner daemon

[Service]
ExecStart=%(program)s --bind %(bind)s --port 8787
WorkingDirectory=%(state)s
Environment=GB_STATE=%(state)s

[Install]
WantedBy=default.target
"""


class ServiceUnitCheckTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.loader = os.path.join(self.tmp, "loader")
        os.makedirs(self.loader)

        self.saved_units = preflight.SERVICE_UNITS
        preflight.SERVICE_UNITS = dict(self.saved_units)
        preflight.SERVICE_UNITS[PLATFORM] = (self.loader, FILENAME)
        self.addCleanup(setattr, preflight, "SERVICE_UNITS", self.saved_units)

        self.saved_addrs = transport.local_addresses
        self.addCleanup(setattr, transport, "local_addresses", self.saved_addrs)
        transport.local_addresses = lambda: ["192.0.2.11"]

        #: A program and a state directory that really exist, so a case that means to test
        #: ONE missing path is not silently passing because of a different one.
        self.program = os.path.join(self.tmp, "bin", "gbd")
        os.makedirs(os.path.dirname(self.program))
        open(self.program, "w").close()
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state)

    def write(self, program=None, state=None, bind="192.0.2.11"):
        body = (PLIST if DARWIN else UNIT) % {
            "program": self.program if program is None else program,
            "state": self.state if state is None else state,
            "bind": bind,
        }
        with open(os.path.join(self.loader, FILENAME), "w") as fh:
            fh.write(body)

    # -- the shapes that are not faults ------------------------------------------------

    def test_no_unit_installed_is_a_note_not_a_failure(self):
        """Running `gbd` by hand is a supported way to run this, and preflight says so."""
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertEqual(preflight.NOTE, check.status)
        self.assertIn("no unit installed", check.detail)
        self.assertIn("does not survive a reboot", check.action)

    def test_a_leftover_legacy_unit_is_a_note_naming_it(self):
        """An upgrade that left the old-label unit beside (or instead of) the new one."""
        saved = preflight.LEGACY_SERVICE_UNITS
        preflight.LEGACY_SERVICE_UNITS = {PLATFORM: ("legacy-" + FILENAME,)}
        self.addCleanup(setattr, preflight, "LEGACY_SERVICE_UNITS", saved)
        open(os.path.join(self.loader, "legacy-" + FILENAME), "w").close()
        for with_new in (False, True):
            if with_new:
                self.write()
            check = preflight.check_service_unit(platform_name=PLATFORM)
            self.assertEqual(preflight.NOTE, check.status)
            self.assertIn("legacy unit", check.detail)
            self.assertIn("legacy-" + FILENAME, check.detail)

    def test_a_healthy_unit_passes(self):
        self.write()
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertEqual(preflight.PASS, check.status, check.line())

    def test_a_loopback_bind_passes_without_consulting_the_interfaces(self):
        """Loopback is the installer's default and is correct on every machine."""
        transport.local_addresses = lambda: []
        self.write(bind="127.0.0.1")
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertEqual(preflight.PASS, check.status, check.line())

    def test_a_lan_bind_passes_because_it_follows_the_interfaces(self):
        """`lan` is the installer's default since 2026-10-07: nothing is frozen, so nothing
        can go stale when a dock or a Wi-Fi join changes the address."""
        transport.local_addresses = lambda: ["203.0.113.200"]
        self.write(bind="lan")
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertEqual(preflight.PASS, check.status, check.line())
        self.assertIn("bind lan", check.detail)

    # -- the fault that was actually found ---------------------------------------------

    def test_a_program_path_that_no_longer_exists_fails(self):
        """The 2026-08-27 fault, reduced: a reaped temp directory in ProgramArguments[0]."""
        gone = os.path.join(self.tmp, "T", "gb-inst-ic_ndb5r", "p", "bin", "gbd")
        self.write(program=gone)
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn(gone, check.detail)
        self.assertIn("cannot start at all", check.action)
        self.assertIn("do not hand-edit", check.action)

    def test_a_vanished_state_directory_fails_and_says_why_it_is_worse(self):
        """A right binary with a wrong GB_STATE starts a daemon that is a stranger.

        Worth its own case because it is the half that reads as a permissions problem: the
        daemon comes up, binds, answers, and refuses everyone, because it has no token and
        no `admitted-peers`.
        """
        self.write(state=os.path.join(self.tmp, "T", "reaped", "s"))
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("GB_STATE", check.detail)
        self.assertIn("stranger", check.action)

    def test_the_program_is_reported_before_the_state_directory(self):
        """Both wrong: report the one that stops it starting, not the subtler one."""
        self.write(program=os.path.join(self.tmp, "gone", "gbd"),
                   state=os.path.join(self.tmp, "gone", "s"))
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertIn("program", check.detail)

    # -- the second, quieter fault ------------------------------------------------------

    def test_a_bind_this_machine_does_not_have_is_a_note(self):
        """Frozen at install time, so a DHCP change invalidates it silently.

        A NOTE rather than a FAIL on purpose: an operator may be mid-move or on another
        network, and this module's own rule is that crying wolf about a supported
        configuration teaches people to ignore the check.
        """
        self.write(bind="198.51.100.31")
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertEqual(preflight.NOTE, check.status)
        self.assertIn("198.51.100.31", check.detail)
        self.assertIn("frozen into the unit at install time", check.action)
        self.assertTrue(check.ok, "a NOTE must not fail the overall preflight")

    def test_a_stale_bind_is_not_reported_while_a_path_is_broken(self):
        """One finding at a time, worst first. A missing binary outranks a wrong address."""
        self.write(program=os.path.join(self.tmp, "gone", "gbd"), bind="198.51.100.31")
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertEqual(preflight.FAIL, check.status)
        self.assertNotIn("198.51.100.31", check.detail)

    def test_unknown_interfaces_do_not_manufacture_a_note(self):
        """`local_addresses` is best-effort and swallows failures; an empty result is not
        evidence that the bind is wrong."""
        transport.local_addresses = lambda: []
        self.write(bind="198.51.100.31")
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertEqual(preflight.PASS, check.status, check.line())

    # -- the guard on the guard ---------------------------------------------------------

    def test_a_unit_naming_no_program_fails_rather_than_passing_vacuously(self):
        with open(os.path.join(self.loader, FILENAME), "w") as fh:
            fh.write("[Service]\n" if not DARWIN else "<plist><dict></dict></plist>")
        check = preflight.check_service_unit(platform_name=PLATFORM)
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("names no program", check.detail)

    def test_the_check_is_registered(self):
        """A check that exists and is not in CHECKS is a check nobody runs."""
        self.assertIn(preflight.check_service_unit, preflight.CHECKS)


if __name__ == "__main__":
    unittest.main()
