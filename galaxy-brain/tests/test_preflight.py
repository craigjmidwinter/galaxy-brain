"""Tests for galaxybrain.preflight — the deliverable that makes the install honest (§13).

Two things are tested here that ordinary unit tests would not bother with, and both are the
reason this module exists:

1. **The bind check passes on loopback and there is no tailscale check.** RE-RULED 2026-08-17
   (CONTRACT §16.1): Tailscale is out of the stack, the SSH reverse tunnel is the v1 carrier,
   and every `fabricd` binds loopback — which is always available. So `bind` is a PASS on every
   machine, the `tailscale` check is gone (a machine needing no tailnet must not FAIL), and the
   SSH carrier is reported as a NOTE ("not yet configured"), never a FAIL.
2. **No line ever contains a credential.** A sentinel is planted in every file a check touches
   — `runner.env`, the bearer token, the agent credentials file — and every rendered line plus
   the whole JSON result is swept for it. Asserting "we were careful" is not a test; planting a
   value and searching for it is.

`FABRIC_STATE` is a `mkdtemp` in every test and `FABRIC_AGENT_CREDENTIALS` points inside it, so
no check can read a developer's real credentials file, and nothing here writes outside the
tmpdir (CONTRACT §0.2). `FABRIC_BUS` is redirected too even though preflight never appends —
one accidental append must not be able to reach alice's live cockpit.
"""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time
import re
import unittest
from unittest import mock
from importlib.machinery import SourceFileLoader

from galaxybrain import bus, creds, labels, preflight, proc, transport

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: A value that must never appear in any output. Distinctive so a partial match is still a hit.
SENTINEL = "sentinel-credential-8f3a2b7c-do-not-print"

#: The measured dead refresh token (PROPOSALS §2.1), epoch milliseconds.
EXPIRED_REFRESH_MS = 1786264770702
EXPIRED_DAY = "2026-08-09"

FP = "SHA256:AAAAHOSTXAAAAAAAAHOSTXAAAAAAAAHOSTXAAAAA"


class PreflightTestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-preflight-")
        self.keys = ("FABRIC_STATE", "FABRIC_BUS", "FABRIC_AGENT_CREDENTIALS",
                     "CLAUDE_CONFIG_DIR", "CC_COCKPIT_STATE", "FABRIC_CONDUCTOR")
        self._saved = {k: os.environ.get(k) for k in self.keys}
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "credentials.json")
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("CC_COCKPIT_STATE", None)
        os.environ.pop("FABRIC_CONDUCTOR", None)
        self.assertTrue(bus.bus_path().startswith(self.tmp))
        self.assertTrue(transport.conductor_path().startswith(self.tmp))
        self.assertTrue(creds.agent_credentials_path().startswith(self.tmp))
        self._patched = []
        if os.name == "nt":
            self.patch(preflight, "_windows_firewall_rule", lambda: {
                "ports": ["7431", "8787"], "remote": ["192.168.0.0/16"],
                "program": sys.executable, "protocol": "TCP"})

    def tearDown(self):
        for module, name, original in reversed(self._patched):
            setattr(module, name, original)
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ----- helpers ----------------------------------------------------------

    def patch(self, module, name, value):
        """Replace an attribute for the duration of one test. Restored in tearDown."""
        self._patched.append((module, name, getattr(module, name)))
        setattr(module, name, value)

    def write_credentials(self, refresh_ms):
        with open(creds.agent_credentials_path(), "w", encoding="utf-8") as handle:
            json.dump({"claudeAiOauth": {
                "accessToken": SENTINEL, "refreshToken": SENTINEL,
                "expiresAt": refresh_ms, "refreshTokenExpiresAt": refresh_ms,
                "subscriptionType": "max"}}, handle)

    def write_private(self, path, text, mode=0o600):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(path, mode)
        if os.name == "nt" and mode == 0o600:
            self.assertTrue(proc.restrict_windows_acl(path))
        return path

    def named(self, result, name):
        for entry in result["checks"]:
            if entry["name"] == name:
                return entry
        self.fail("no %r check in %s" % (name, [c["name"] for c in result["checks"]]))


# ----- structure -------------------------------------------------------------


class TestStructure(PreflightTestCase):

    def test_run_returns_a_structured_result(self):
        result = preflight.run()
        self.assertIn("ok", result)
        self.assertIn("checks", result)
        self.assertEqual(len(preflight.CHECKS), len(result["checks"]))
        for entry in result["checks"]:
            self.assertEqual(sorted(("name", "status", "ok", "detail", "action")),
                             sorted(entry.keys()))
            self.assertIn(entry["status"], (preflight.PASS, preflight.FAIL, preflight.NOTE))
        self.assertEqual(self.tmp, result["state_home"])

    def test_result_is_json_serialisable(self):
        json.loads(json.dumps(preflight.run()))

    def test_every_rendered_finding_is_one_line(self):
        """These lines get grepped and pasted; a wrapped line is two grep hits for one fact."""
        for line in preflight.render(preflight.run()):
            self.assertNotIn("\n", line)
            self.assertNotIn("\r", line)

    def test_render_names_every_check_and_every_finding(self):
        result = preflight.run()
        text = preflight.render_text(result)
        for entry in result["checks"]:
            self.assertIn(entry["name"], text)
        for name in result["failures"]:
            self.assertIn(name, text)

    def test_a_failure_line_carries_its_action(self):
        result = preflight.run()
        for entry in result["checks"]:
            if entry["status"] == preflight.FAIL:
                self.assertTrue(entry["action"],
                                "%s fails without naming a human action" % entry["name"])
                self.assertIn("->", preflight.Check(entry["name"], entry["status"],
                                                    entry["detail"], entry["action"]).line())

    def test_ok_is_false_exactly_when_something_failed(self):
        result = preflight.run()
        self.assertEqual(result["ok"], not result["failures"])

    def test_a_note_does_not_make_the_result_fail(self):
        note = preflight.Check("thing", preflight.NOTE, "absent", "supported shape")
        self.assertTrue(note.ok)
        result = preflight.run(checks=[lambda: note])
        self.assertTrue(result["ok"])
        self.assertEqual(["thing: absent"], result["notes"])

    def test_fresh_install_turns_the_three_not_yet_set_up_findings_into_notes_with_a_next_step(self):
        """The installer's own run: a newcomer reads a FAIL printed by the install as a failed install."""
        F, N = preflight.FAIL, preflight.NOTE
        checks = [lambda: preflight.Check("token", F, "missing: /s/token", "run gb identity"),
                  lambda: preflight.Check("claude", F, "not on PATH and not in x", "install it"),
                  lambda: preflight.Check("agent-auth", F, "no credentials file at /c and no Keychain item (x)", "log in")]
        strict = preflight.run(checks=checks)
        self.assertFalse(strict["ok"])                              # a plain run stays strict
        self.assertEqual(["token", "claude", "agent-auth"], strict["failures"])
        fresh = preflight.run(checks=checks, fresh=True)
        self.assertTrue(fresh["ok"])
        self.assertEqual([], fresh["failures"])
        self.assertEqual([N, N, N], [c["status"] for c in fresh["checks"]])
        self.assertEqual(3, len(fresh["next"]))
        text = "\n".join(preflight.render(fresh))
        self.assertNotIn("FAIL", text)
        self.assertIn("gb identity", text)
        self.assertIn("not failures; the install is complete", text)
        self.assertIn("then run `gb preflight` again", text)

    def test_fresh_install_keeps_real_faults_as_failures(self):
        """Only the not-yet-set-up findings soften: a wrong mode, an off-PATH claude, a crash stay FAIL."""
        F = preflight.FAIL
        checks = [lambda: preflight.Check("token", F, "/s/token has mode 0644, must be 0600", "chmod"),
                  lambda: preflight.Check("claude", F, "found at /h/bin/claude but NOT on this environment's PATH", "add it"),
                  lambda: preflight.Check("bind", F, "refused", "fix"),
                  lambda: (_ for _ in ()).throw(RuntimeError("boom"))]
        fresh = preflight.run(checks=checks, fresh=True)
        self.assertFalse(fresh["ok"])
        self.assertEqual(4, len(fresh["failures"]))
        self.assertEqual([], fresh["next"])

    def test_a_plain_render_has_no_next_section(self):
        text = "\n".join(preflight.render(preflight.run(checks=[lambda: preflight.Check("x", preflight.PASS, "ok")])))
        self.assertNotIn("next, in this order", text)

    def test_a_crashing_check_becomes_a_finding_not_a_traceback(self):
        def boom():
            raise RuntimeError("disk on fire")

        result = preflight.run(checks=[boom])
        self.assertFalse(result["ok"])
        self.assertIn("disk on fire", result["checks"][0]["detail"])
        self.assertEqual("boom", result["checks"][0]["name"])

    def test_a_check_that_returns_the_wrong_type_is_reported(self):
        result = preflight.run(checks=[lambda: "fine, probably"])
        self.assertFalse(result["ok"])
        self.assertIn("not a Check", result["checks"][0]["detail"])

    def test_preflight_writes_nothing(self):
        """A diagnosis that creates what it checks passes the second time for the wrong reason."""
        before = sorted(os.listdir(self.tmp))
        preflight.run()
        self.assertEqual(before, sorted(os.listdir(self.tmp)))
        self.assertFalse(os.path.exists(transport.token_path()))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "peer")))


# ----- the bind check and the SSH carrier (CONTRACT §16.1) -------------------


class TestBindAndSshCarrier(PreflightTestCase):

    def test_bind_passes_on_loopback_by_default(self):
        """RE-RULED (CONTRACT §16.1): loopback bind is always available under the SSH carrier,
        so `bind` is a PASS on every machine — no tailnet is required and none is checked."""
        result = preflight.run()
        bind = self.named(result, "bind")
        self.assertEqual(preflight.PASS, bind["status"], bind)
        self.assertIn("127.0.0.1", bind["detail"])
        self.assertNotIn("bind", result["failures"])

    def test_there_is_no_tailscale_check_any_more(self):
        """Tailscale is out of the stack entirely; a machine needing no tailnet must not FAIL."""
        names = [c["name"] for c in preflight.run()["checks"]]
        self.assertNotIn("tailscale", names)

    def test_transport_loopback_only_is_a_note_not_a_failure(self):
        """LAN-primary (CONTRACT §16.1): a machine with no declared trusted-networks is
        loopback-only, which is a NOTE — never a FAIL, and never a tailscale FAIL."""
        result = preflight.run()
        entry = self.named(result, "transport")
        self.assertEqual(preflight.NOTE, entry["status"])
        self.assertTrue(entry["ok"])
        self.assertIn("loopback-only", entry["detail"])
        self.assertNotIn("transport", result["failures"])

    def test_transport_is_a_pass_when_a_lan_cidr_is_declared(self):
        """Declaring a CIDR in trusted-networks makes the machine a LAN peer: a PASS naming it."""
        with open(transport.trusted_networks_path(), "w", encoding="utf-8") as handle:
            handle.write("192.168.0.0/16\n")
        entry = self.named(preflight.run(), "transport")
        self.assertEqual(preflight.PASS, entry["status"])
        self.assertIn("192.168.0.0/16", entry["detail"])

    def test_nothing_in_the_result_mentions_tailscale_or_tailnet(self):
        """The de-vendor must be complete: no rendered line or JSON field says tailscale."""
        blob = json.dumps(preflight.run()).lower()
        self.assertNotIn("tailscale", blob)
        self.assertNotIn("tailnet", blob)

    def test_a_lan_address_is_refused_by_default_as_a_bind(self):
        """A private LAN address is refused by default now — via not-being-loopback-or-configured,
        not via not-being-tailnet. Same answer, different reason (CONTRACT §16.1)."""
        self.assertFalse(transport.is_allowed_bind("192.0.2.11"))
        with self.assertRaises(transport.BindRefused):
            transport.resolve_bind("192.0.2.11")

    def test_this_machine_reports_its_real_state(self):
        """Run against this machine, no patching: bind must PASS on loopback everywhere."""
        result = preflight.run()
        bind = self.named(result, "bind")
        self.assertEqual(preflight.PASS, bind["status"], bind)


# ----- no credential ever reaches a line ------------------------------------


class TestNoSecretsLeak(PreflightTestCase):

    def plant_everything(self):
        """A sentinel in every file any check touches."""
        self.write_credentials(EXPIRED_REFRESH_MS)
        self.write_private(creds.runner_env_path(), "PLANTED=%s\n" % SENTINEL)
        self.write_private(transport.token_path(), SENTINEL + "\n")
        self.write_private(labels.inventory_path(), "%s host-a os=linux\n" % FP, mode=0o644)
        self.write_private(transport.admitted_path(), "%s host-a\n" % FP, mode=0o600)
        # `conductor.json` is the one file a check actually READS that holds a secret (§16.22:
        # its shape is what is checked, and a shape cannot be stat'ed). So the sentinel goes
        # in as the token, and the sweep below is what makes the redaction claim a fact.
        transport.write_conductor({"name": "conductor", "host": "127.0.0.1",
                                   "token": SENTINEL, "fingerprint": FP})

    def test_no_rendered_line_contains_a_planted_credential(self):
        self.plant_everything()
        result = preflight.run()
        haystacks = list(preflight.render(result))
        haystacks.append(json.dumps(result))
        encoded = base64.b64encode(SENTINEL.encode("utf-8")).decode("ascii")
        for text in haystacks:
            self.assertNotIn(SENTINEL, text)
            self.assertNotIn(encoded, text)
            self.assertNotIn(SENTINEL[:16], text)

    def test_the_sweep_would_catch_a_leak(self):
        """The negative control: without it, the sweep above could pass by scanning nothing."""
        leaky = preflight.Check("leaky", preflight.FAIL, "token is %s" % SENTINEL, "fix it")
        lines = preflight.render(preflight.run(checks=[lambda: leaky]))
        self.assertTrue(any(SENTINEL in line for line in lines))

    def test_the_token_check_reports_the_path_not_the_value(self):
        self.write_private(transport.token_path(), SENTINEL + "\n")
        entry = self.named(preflight.run(), "token")
        self.assertEqual(preflight.PASS, entry["status"])
        self.assertIn(transport.token_path(), entry["detail"])
        self.assertIn("value not read", entry["detail"])

    def test_the_runner_env_check_reports_the_mode_not_the_contents(self):
        self.write_private(creds.runner_env_path(), "PLANTED=%s\n" % SENTINEL)
        entry = self.named(preflight.run(), "runner.env")
        self.assertEqual(preflight.PASS, entry["status"])
        self.assertIn("contents not read", entry["detail"])
        self.assertNotIn("PLANTED", entry["detail"])


# ----- individual checks ----------------------------------------------------


class TestChecks(PreflightTestCase):

    def test_python_passes_on_this_interpreter(self):
        check = preflight.check_python()
        self.assertEqual(preflight.PASS, check.status)
        self.assertIn(sys.executable, check.detail)

    def test_token_missing_names_the_command_that_creates_it(self):
        check = preflight.check_token()
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("gb identity", check.action)

    def test_token_with_a_loose_mode_fails_with_the_chmod(self):
        self.write_private(transport.token_path(), "abc\n", mode=0o644)
        if os.name == "nt":
            self.patch(creds, "_windows_acl_private", lambda path: False)
        check = preflight.check_token()
        self.assertEqual(preflight.FAIL, check.status)
        if os.name == "nt":
            self.assertIn("Windows ACL", check.detail)
            self.assertIn("gb identity", check.action)
        else:
            self.assertIn("mode 0644", check.detail)
            self.assertIn("chmod 600", check.action)

    def test_runner_env_absent_is_a_note_not_a_failure(self):
        check = preflight.check_runner_env()
        self.assertEqual(preflight.NOTE, check.status)
        self.assertTrue(check.ok)
        self.assertIn("normal until a job needs", check.action)

    def test_runner_env_with_a_loose_mode_fails(self):
        self.write_private(creds.runner_env_path(), "A=b\n", mode=0o666)
        if os.name == "nt":
            self.patch(creds, "_windows_acl_private", lambda path: False)
        check = preflight.check_runner_env()
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("NTFS ACL" if os.name == "nt" else "chmod 600", check.action)

    def declare_lan(self):
        self.write_private(transport.trusted_networks_path(), "192.168.0.0/16\n", mode=0o644)

    def test_missing_inventory_on_one_machine_is_a_note(self):
        check = preflight.check_inventory()
        self.assertEqual(preflight.NOTE, check.status)
        self.assertIn("one machine", check.detail)

    def test_missing_inventory_names_the_line_format(self):
        self.declare_lan()
        check = preflight.check_inventory()
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("<fingerprint> <name>", check.action)
        self.assertIn(labels.inventory_path(), check.detail)

    def test_inventory_present_lists_the_fleet(self):
        self.write_private(labels.inventory_path(),
                           "%s host-a os=linux\n" % FP, mode=0o644)
        check = preflight.check_inventory()
        self.assertEqual(preflight.PASS, check.status)
        self.assertIn("host-a", check.detail)

    def test_inventory_with_no_usable_lines_fails(self):
        self.write_private(labels.inventory_path(), "# just a comment\nSHA256:lonely\n",
                           mode=0o644)
        check = preflight.check_inventory()
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("no usable lines", check.detail)

    def test_missing_admitted_peers_on_one_machine_is_a_note(self):
        check = preflight.check_admitted_peers()
        self.assertEqual(preflight.NOTE, check.status)
        self.assertIn("no other machine", check.detail)

    def test_missing_admitted_peers_says_a_person_decides(self):
        self.declare_lan()
        check = preflight.check_admitted_peers()
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("gb admit", check.action)
        self.assertIn("never automatic", check.action)


class TestLoopbackTrustCheck(PreflightTestCase):
    """Review R3 on c1763b5: `gb preflight` surfaces the `loopback-trusted` opt-in. Off is a
    PASS; on is a NOTE (a warning) on a loopback-bound node and a FAIL with `--bind lan` or a
    LAN address; present but refused is a NOTE naming why."""

    def trust(self, mode=0o600):
        path = transport.loopback_trust_path()
        open(path, "w").close()
        os.chmod(path, mode)
        # Windows: make it private the way gb's own state is (restrict_windows_acl protects the file
        # and its parent, as `gb identity` does for ~/.fabric). A bare temp dir inherits whatever the
        # machine's TEMP grants, and a file other accounts may write is rightly refused there.
        if os.name == "nt":
            assert proc.restrict_windows_acl(path), "could not make the opt-in private on Windows"
        return path

    def test_off_is_a_pass(self):
        check = preflight.check_loopback_trust(bind="")
        self.assertEqual(preflight.PASS, check.status)
        self.assertIn("loopback-trust", [f.__name__.replace("check_", "").replace("_", "-")
                                         for f in preflight.CHECKS])

    def test_on_with_a_loopback_bind_is_a_warning_not_a_failure(self):
        self.trust()
        for bind in ("", "127.0.0.1", "::1", None):
            check = preflight.check_loopback_trust(bind=bind)
            self.assertEqual(preflight.NOTE, check.status, bind)
            self.assertTrue(check.ok)
            self.assertIn("ON", check.detail)

    def test_on_with_a_lan_bind_fails(self):
        self.trust()
        for bind in ("lan", "LAN", "192.0.2.20"):
            check = preflight.check_loopback_trust(bind=bind)
            self.assertEqual(preflight.FAIL, check.status, bind)
            self.assertIn("delete", check.action)

    @unittest.skipIf(os.name == "nt", "chmod cannot make a file group-writable on Windows; the twin "
                     "below refuses through the ACL reader")
    def test_present_but_refused_is_a_note_naming_why(self):
        self.trust(0o666)
        check = preflight.check_loopback_trust(bind="lan")
        self.assertEqual(preflight.NOTE, check.status)
        self.assertIn("group-or-world-writable", check.detail)

    def test_present_but_refused_by_the_windows_acl_is_a_note_naming_why(self):
        # Windows: the owner and write test come from the ACL (galaxybrain/winacl.py). A file
        # Everyone may write is refused, and preflight names why, on every OS through the seam.
        self.trust()
        me = "S-1-5-21-1-2-3-1001"
        acl = (me, me, [(0, 0, me, 0x1F01FF), (0, 0, "S-1-1-0", 0x2)])
        with mock.patch.object(transport.os, "name", "nt"), \
                mock.patch.object(transport.winacl, "read", lambda p: acl):
            check = preflight.check_loopback_trust(bind="lan")
        self.assertEqual(preflight.NOTE, check.status)
        self.assertIn("group-or-world-writable", check.detail)


class TestStrangerReadable(PreflightTestCase):
    """OSS rubric A5: a stranger can act on every line. No fleet-internal names,
    people, or design-doc citations in anything preflight prints."""

    JARGON = re.compile(r"§|alice|PROPOSALS|CONTRACT|host-a|host-b|\b[CD]-\d+\b|"
                        r"\bthe fabric\b")

    def test_no_fleet_jargon_in_any_line(self):
        result = preflight.run()
        lines = result["checks"] if isinstance(result, dict) else result
        self.assertTrue(lines)
        for c in lines:
            for field in ("detail", "action"):
                text = str(c.get(field) or "")
                self.assertIsNone(self.JARGON.search(text), (c.get("name"), field, text))

    def test_no_fleet_jargon_in_gb_help(self):
        """`gb --help` and every subcommand's help: the same rule (review, lap 3)."""
        import argparse
        import importlib.util
        import sys
        from importlib.machinery import SourceFileLoader
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "gb")
        loader = SourceFileLoader("gb_cli_help_jargon_test", path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        saved = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = saved
        parser = module.build_parser()
        seen, todo = 0, [("gb", parser)]
        while todo:
            name, p = todo.pop()
            text = p.format_help()
            seen += 1
            self.assertIsNone(self.JARGON.search(text), (name, self.JARGON.search(text)))
            for action in p._actions:
                if isinstance(action, argparse._SubParsersAction):
                    todo.extend(("%s %s" % (name, n), sp) for n, sp in action.choices.items())
        self.assertGreater(seen, 10, "the walk reached the subcommands")

    def test_admitted_peers_present_reports_a_count_only(self):
        self.write_private(transport.admitted_path(), "%s host-a\n" % FP)
        check = preflight.check_admitted_peers()
        self.assertEqual(preflight.PASS, check.status)
        self.assertIn("1 admitted", check.detail)
        self.assertNotIn("host-a", check.detail,
                         "a count is enough; preflight does not reprint alice's files")

    def test_tmux_absent_is_the_jobs_only_shape_not_a_failure(self):
        self.patch(preflight.sessions_mod, "backend_name", lambda: "tmux")
        self.patch(preflight, "_which", lambda name: "" if name == "tmux" else "/usr/bin/x")
        # `tmux_path` HAS TO BE PATCHED TOO, and it was not: `check_tmux` consults it BEFORE
        # `_which`, and it ends in `shutil.which("tmux")` — the real machine. So this test
        # asserted "tmux is absent" while reading whatever tmux the host happened to have, and
        # reported PASS instead of NOTE on any runner with one installed. It is the shape this
        # file's own discipline forbids: a test that reads the machine is a measurement of the
        # machine. Caught by Linux CI on 2026-09-25 when the psmux work — which is what put
        # `tmux_path` ahead of `_which` here — was landed.
        self.patch(preflight.sessions_mod, "tmux_path", lambda: "")
        check = preflight.check_tmux()
        self.assertEqual(preflight.NOTE, check.status)
        self.assertTrue(check.ok)
        self.assertIn("jobs-only", check.detail)

    def test_windows_firewall_absent_on_a_lan_bind_is_a_failure_that_names_elevation(self):
        self.write_private(transport.trusted_networks_path(),
                           "127.0.0.1/32\n192.168.0.0/16\n", mode=0o644)
        check = preflight.check_windows_firewall(
            platform_name="nt", inspector=lambda: {})
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("absent", check.detail)
        self.assertIn("-Bind lan -Elevated", check.action)
        self.assertIn("elevated PowerShell", check.action)

    def test_windows_firewall_absent_on_loopback_is_a_note(self):
        for text in (None, "", "# supervisor, loopback bind\n127.0.0.1/32\n"):
            if text is not None:
                self.write_private(transport.trusted_networks_path(), text, mode=0o644)
            check = preflight.check_windows_firewall(platform_name="nt", inspector=lambda: {})
            self.assertEqual(preflight.NOTE, check.status, repr(text))
            self.assertIn("loopback only", check.detail)

    def test_windows_firewall_absent_and_bind_unreadable_is_a_failure(self):
        os.mkdir(transport.trusted_networks_path())        # exists, cannot be read
        check = preflight.check_windows_firewall(platform_name="nt", inspector=lambda: {})
        self.assertEqual(preflight.FAIL, check.status)

    def test_windows_firewall_requires_ports_network_and_current_python(self):
        self.write_private(transport.trusted_networks_path(), "192.168.0.0/16\n", mode=0o644)
        good = lambda: {"ports": ["7431", "8787"], "remote": ["192.168.0.0/16"],
                        "program": sys.executable, "protocol": "TCP"}
        self.assertEqual(preflight.PASS, preflight.check_windows_firewall(
            platform_name="nt", inspector=good).status)
        broad = lambda: {"ports": ["7431", "8787"], "remote": ["Any"],
                         "program": sys.executable, "protocol": "TCP"}
        check = preflight.check_windows_firewall(platform_name="nt", inspector=broad)
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("does not match", check.detail)

    def test_windows_firewall_matches_the_netmask_form_windows_stores(self):
        """Row 5: Windows normalises the rule's 192.168.0.0/16 to 192.168.0.0/255.255.0.0. The
        same network in either form is a PASS; a different network, `Any` or a keyword is not."""
        self.write_private(transport.trusted_networks_path(), "192.168.0.0/16\n", mode=0o644)

        def rule(*remote):
            return lambda: {"ports": ["7431", "8787"], "remote": list(remote),
                            "program": sys.executable, "protocol": "TCP"}
        for form in ("192.168.0.0/255.255.0.0", "192.168.0.0/16"):
            self.assertEqual(preflight.PASS, preflight.check_windows_firewall(
                platform_name="nt", inspector=rule(form)).status, form)
        # one matching scope among others is still a match, as with the text comparison
        self.assertEqual(preflight.PASS, preflight.check_windows_firewall(
            platform_name="nt", inspector=rule("10.0.0.0/255.0.0.0", "192.168.0.0/255.255.0.0")).status)
        for bad in (("10.0.0.0/255.0.0.0",), ("192.168.0.0/255.255.255.0",), ("LocalSubnet",),
                    ("192.168.0.1-192.168.255.254",), ("Any", "192.168.0.0/255.255.0.0"),
                    ("not an address",)):
            check = preflight.check_windows_firewall(platform_name="nt", inspector=rule(*bad))
            self.assertEqual(preflight.FAIL, check.status, bad)
            self.assertIn("does not match", check.detail)

    def test_networks_are_parsed_in_either_form(self):
        self.assertEqual(preflight._as_networks(["192.168.0.0/16"]),
                         preflight._as_networks(["192.168.0.0/255.255.0.0"]))
        self.assertEqual(set(), preflight._as_networks(["Any", "LocalSubnet", "a-b", ""]))
        self.assertEqual(1, len(preflight._as_networks(["10.1.2.3"])), "a bare address is its /32")

    def test_bus_split_one_bus_two_buses_and_a_link(self):
        """Rows 10/15: a second events.jsonl beside this machine's bus is a NOTE naming both
        and saying whether the other is still growing; a link to the same file is one bus."""
        import tempfile as _tf
        with _tf.TemporaryDirectory() as home:
            cockpit = os.path.join(home, ".cockpit", "events.jsonl")
            fabric = os.path.join(home, ".fabric", "events.jsonl")
            os.makedirs(os.path.dirname(cockpit))
            os.makedirs(os.path.dirname(fabric))
            with open(cockpit, "wb") as f:
                f.write(b"{}\n")
            now = 2_000_000_000
            os.utime(cockpit, (now, now))
            check = preflight.check_bus_split(now=now, home=home, bus_file=cockpit)
            self.assertEqual((preflight.PASS, "bus-split"), (check.status, check.name), check.detail)
            # a stale second bus: history, named, not a failure
            with open(fabric, "wb") as f:
                f.write(b"{}\n" * 5)
            os.utime(fabric, (now - 40 * 86400, now - 40 * 86400))
            check = preflight.check_bus_split(now=now, home=home, bus_file=cockpit)
            self.assertEqual(preflight.NOTE, check.status)
            self.assertIn(fabric, check.detail)
            self.assertIn("15 bytes", check.detail)
            self.assertIn("stale", check.detail)
            # the day it was last written, not "none" (st_mtime is a float; _day takes ints)
            self.assertIn("last written %s" % time.strftime("%Y-%m-%d", time.gmtime(now - 40 * 86400)),
                          check.detail)
            self.assertIn("history", check.action)
            self.assertTrue(check.ok, "a split is a NOTE: the daemon runs")
            # the same file growing NOW: two writers disagree
            os.utime(fabric, (now - 60, now - 60))
            check = preflight.check_bus_split(now=now, home=home, bus_file=cockpit)
            self.assertEqual(preflight.NOTE, check.status)
            self.assertIn("GROWING", check.detail)
            self.assertIn("CC_COCKPIT_STATE", check.action)
            # the bus being the ~/.fabric one: the cockpit file is the "other"
            check = preflight.check_bus_split(now=now, home=home, bus_file=fabric)
            self.assertIn(cockpit, check.detail.split(": ", 1)[1])
            # METADATA ONLY: nothing is opened
            def no_open(*a, **k):
                raise AssertionError("check_bus_split opened %r" % (a[:1],))
            with mock.patch("builtins.open", no_open), mock.patch("io.open", no_open):
                preflight.check_bus_split(now=now, home=home, bus_file=cockpit)
            # a link to the same file is ONE bus (fabric's ~/.cockpit -> ~/.fabric)
            if hasattr(os, "symlink"):
                os.remove(fabric)
                try:
                    os.symlink(cockpit, fabric)
                except OSError:
                    pass                    # Windows without the privilege: nothing to prove
                else:
                    check = preflight.check_bus_split(now=now, home=home, bus_file=cockpit)
                    self.assertEqual(preflight.PASS, check.status, check.detail)

    def test_bus_split_is_in_the_default_checks(self):
        self.assertIn(preflight.check_bus_split, preflight.CHECKS)

    def test_git_missing_explains_why_it_is_required(self):
        self.patch(preflight, "_which", lambda name: "")
        check = preflight.check_git()
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("worktree", check.action)

    def test_claude_off_the_daemons_path_is_distinguished_from_absent(self):
        """A launchd/systemd unit does not inherit a login shell's PATH — a real host-a trap."""
        self.patch(preflight, "_which", lambda name: "")
        candidate = os.path.join(self.tmp, "claude")
        self.write_private(candidate, "#!/bin/sh\n", mode=0o755)
        self.patch(preflight, "CLAUDE_CANDIDATES", (candidate,))
        check = preflight.check_claude()
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("NOT on this environment's PATH", check.detail)
        self.assertIn("PATH the daemon runs with", check.action)


class TestAgentAuthCheck(PreflightTestCase):
    """The highest-value line in the file: the measured failure, reported in one line."""

    def test_expired_refresh_token_fails_naming_the_date(self):
        self.write_credentials(EXPIRED_REFRESH_MS)
        check = preflight.check_agent_auth()
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn(EXPIRED_DAY, check.detail)
        self.assertIn("run `claude` interactively", check.action)

    def test_healthy_auth_passes_and_shows_the_dates_only(self):
        self.write_credentials((int(time.time()) + 86400 * 30) * 1000)
        check = preflight.check_agent_auth()
        self.assertEqual(preflight.PASS, check.status)
        self.assertIn("refresh 20", check.detail)
        self.assertNotIn(SENTINEL, check.detail)

    def test_auth_expiring_inside_the_horizon_fails(self):
        self.write_credentials((int(time.time()) + 60) * 1000)
        check = preflight.check_agent_auth(horizon_s=3600)
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("inside this job's timeout_s=3600", check.detail)

    def test_missing_credentials_and_no_keychain_fails_with_the_login_action(self):
        self.patch(creds, "keychain_credentials_present", lambda: False)
        check = preflight.check_agent_auth()
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("no credentials file", check.detail)
        self.assertIn("never copies an agent's login", check.action)

    def test_keychain_only_auth_is_a_note_naming_the_permitted_placement(self):
        """darwin keeps the record in the Keychain, so the file reader sees nothing.

        A note rather than a failure — telling alice to log in again while he is logged in is
        how a check gets ignored (CONTRACT §16.13) — and the action states plainly what happens
        instead: placement is PERMITTED and the reason is recorded. It must not read as "the
        expiry was checked and is fine" either, so the state is named in the line.
        """
        self.patch(creds, "keychain_credentials_present", lambda: True)
        check = preflight.check_agent_auth()
        self.assertEqual(preflight.NOTE, check.status)
        self.assertTrue(check.ok)
        self.assertIn("Keychain", check.detail)
        self.assertIn(creds.STATE_UNVERIFIABLE, check.detail)
        self.assertIn("PERMITTED", check.action)
        self.assertIn("§16.13", check.action)

    def test_the_keychain_probe_is_off_when_a_path_was_named_explicitly(self):
        """An override must not be quietly answered from a different credential store.

        This is also the guard that stops any test in this repository from probing alice's real
        Keychain: `FABRIC_AGENT_CREDENTIALS` is set for every test in this file.
        """
        self.assertTrue(os.environ.get("FABRIC_AGENT_CREDENTIALS"))
        self.assertTrue(creds.credentials_path_was_named())
        self.assertFalse(creds.keychain_credentials_present())

    def test_preflight_and_placement_agree(self):
        """A preflight that passes where placement refuses is worse than no preflight."""
        from galaxybrain import dispatch
        self.write_credentials(EXPIRED_REFRESH_MS)
        check = preflight.check_agent_auth(horizon_s=600)
        ok, _reason = dispatch.local_agent_auth_check(600, {"name": "here"})
        self.assertEqual(check.status == preflight.PASS, ok)

    def test_preflight_and_placement_agree_on_the_unverifiable_case_too(self):
        """The case §16.13 exists for: preflight says NOTE, placement says yes.

        These two lines used to contradict each other on alice's own Mac — preflight reported
        the Keychain honestly while `local_agent_auth_check` refused, because they derived the
        verdict separately. One pure rule (§16.14) is what makes them agree by construction.
        """
        from galaxybrain import dispatch
        self.patch(creds, "keychain_credentials_present", lambda: True)
        check = preflight.check_agent_auth(horizon_s=600)
        ok, reason = dispatch.local_agent_auth_check(600, {"name": "here"})
        self.assertEqual(preflight.NOTE, check.status)
        self.assertTrue(check.ok)
        self.assertTrue(ok, reason)
        self.assertIn("UNVERIFIABLE", reason)


# ----- the conductor's peer record (CONTRACT §16.22) -------------------------


class TestConductorCheck(PreflightTestCase):
    """§16.22 gave the record an owner; this is the line that says whether it was used."""

    RECORD = {"name": "laptop", "host": "127.0.0.1", "token": "planted-conductor-token",
              "fingerprint": FP}

    def setUp(self):
        # These records carry a token, which is the legacy-era record: honoured only while the
        # migration switch is on (auto-join M1, a reviewer's MUST 3/4). The switch-off behaviour is
        # pinned in test_peer_tokens.ReviewMustsOn6bf7118.
        PreflightTestCase.setUp(self)
        open(transport.legacy_switch_path(), "w").close()

    def test_absent_is_a_note_that_names_both_readings(self):
        """Correct on the conductor; "runs nothing" on a runner. Both, in one line.

        A FAIL here would put a permanent red line on the box alice runs preflight on most —
        the conductor does not pull itself — and that is exactly how a check becomes noise.
        """
        entry = self.named(preflight.run(), "conductor")
        self.assertEqual(preflight.NOTE, entry["status"])
        self.assertTrue(entry["ok"])
        self.assertIn(transport.conductor_path(), entry["detail"])
        self.assertIn("gb conductor set", entry["action"])
        self.assertIn("run nothing", entry["action"])

    def test_a_valid_record_passes_and_reports_the_token_as_present_only(self):
        transport.write_conductor(self.RECORD)
        entry = self.named(preflight.run(), "conductor")
        self.assertEqual(preflight.PASS, entry["status"])
        self.assertIn("laptop", entry["detail"])
        self.assertIn("127.0.0.1:8787", entry["detail"])
        self.assertIn("value not read", entry["detail"])
        self.assertNotIn(self.RECORD["token"], entry["detail"])

    def test_a_loose_mode_fails_with_the_chmod(self):
        transport.write_conductor(self.RECORD)
        os.chmod(transport.conductor_path(), 0o644)
        if os.name == "nt":
            self.patch(creds, "_windows_acl_private", lambda path: False)
        entry = self.named(preflight.run(), "conductor")
        self.assertEqual(preflight.FAIL, entry["status"])
        if os.name == "nt":
            self.assertIn("Windows ACL", entry["detail"])
            self.assertIn("NTFS ACL", entry["action"])
        else:
            self.assertIn("0644", entry["detail"])
            self.assertIn("chmod 600", entry["action"])

    def test_a_record_with_no_token_fails_naming_the_consequence(self):
        transport.write_conductor({"name": "laptop", "host": "127.0.0.1"})
        entry = self.named(preflight.run(), "conductor")
        self.assertEqual(preflight.FAIL, entry["status"])
        self.assertIn("per-node credential ABSENT", entry["detail"])
        # MUST 4 on 6bf7118: the fix is a per-node credential, never re-adding the shared token.
        self.assertIn("peer-token create", entry["action"])
        self.assertNotIn("--token-stdin", entry["action"])

    def test_a_hand_edited_record_with_a_typo_fails_rather_than_passing_quietly(self):
        """The failure mode this check exists for: a key nothing reads, and no error anywhere."""
        self.write_private(transport.conductor_path(),
                           json.dumps({"name": "laptop", "hostname": "127.0.0.1",
                                       "token": "x"}))
        entry = self.named(preflight.run(), "conductor")
        self.assertEqual(preflight.FAIL, entry["status"])
        self.assertIn("hostname", entry["detail"])
        self.assertIn("gb conductor set", entry["action"])

    def test_the_check_never_renders_the_token(self):
        transport.write_conductor({"name": "laptop", "host": "127.0.0.1", "token": SENTINEL})
        result = preflight.run()
        for line in preflight.render(result):
            self.assertNotIn(SENTINEL, line)
            self.assertNotIn(SENTINEL[:16], line)
        self.assertNotIn(SENTINEL, json.dumps(result))


class TestRemoteSendIsTunnelOnly(PreflightTestCase):
    """Remote send is supported only over a tunnel (the conductor link at a loopback address, the local end of an ssh forward)
    until the responder at the conductor's address is authenticated. A runner that would take requests in over a plain LAN
    HTTP link must not read PASS: the check FAILS and names the link."""

    def runner_on(self, **link):
        from galaxybrain import remotesig
        record = {"name": "cond-a", "fingerprint": FP}
        record.update(link)
        # Written as the file, not through `gb conductor set`: a LAN address needs a declared trusted network there, and
        # this check reads whatever record is on disk.
        self.write_private(transport.conductor_path(), json.dumps(record))
        if not transport.read_peer_cred(FP):
            transport.create_peer_cred(FP)
        open(os.path.join(self.tmp, remotesig.INTAKE_FILE), "w").close()    # the per-pair opt-in (the shipped default is off)

    def test_on_over_a_loopback_tunnel_passes_and_says_tunnelled(self):
        self.runner_on(host="127.0.0.1", port=18787)
        entry = preflight.check_remote_send()
        self.assertEqual(preflight.PASS, entry.status, entry.detail)
        self.assertIn("tunnelled to 127.0.0.1:18787", entry.detail)

    def test_on_over_lan_http_fails_and_names_the_link(self):
        self.runner_on(host="192.168.1.20", port=8787)
        entry = preflight.check_remote_send()
        self.assertEqual(preflight.FAIL, entry.status, entry.detail)
        self.assertIn("not tunnelled", entry.detail)
        self.assertIn("192.168.1.20:8787", entry.detail)
        self.assertIn("ssh tunnel", entry.action)

    def test_a_lan_url_fails_too_http_or_https(self):
        for url in ("http://10.0.0.7:8787", "https://10.0.0.7:8787", "http://conductor.lan:8787"):
            self.runner_on(url=url)
            entry = preflight.check_remote_send()
            self.assertEqual(preflight.FAIL, entry.status, url)
            self.assertIn(url, entry.detail)
        self.runner_on(url="http://127.0.0.1:18787")
        entry = preflight.check_remote_send()
        self.assertEqual(preflight.PASS, entry.status, "an http url to the loopback end of a tunnel passes")
        self.assertIn("tunnelled to http://127.0.0.1:18787", entry.detail)
        self.runner_on(url="http://[::1]:8787")
        self.assertEqual(preflight.PASS, preflight.check_remote_send().status, "IPv6 loopback is a tunnel end too")

    def test_off_over_lan_http_is_still_only_a_note(self):
        from galaxybrain import remotesig
        self.runner_on(host="192.168.1.20")
        os.unlink(os.path.join(self.tmp, remotesig.INTAKE_FILE))
        entry = preflight.check_remote_send()
        self.assertEqual(preflight.NOTE, entry.status, "off on a LAN link is a legitimate choice, never a failure")


# ----- the CLI surface ------------------------------------------------------


class TestCliPreflight(PreflightTestCase):

    def setUp(self):
        PreflightTestCase.setUp(self)
        path = os.path.join(REPO_ROOT, "bin", "gb")
        loader = SourceFileLoader("fabric_cli_preflight_test", path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        self.cli = importlib.util.module_from_spec(spec)
        # No `.pyc` in bin/__pycache__: a test writes inside its mkdtemp and nowhere else.
        saved = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            loader.exec_module(self.cli)
        finally:
            sys.dont_write_bytecode = saved

    def run_cli(self, argv):
        saved = (sys.stdout, sys.stderr)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        try:
            code = self.cli.main(argv)
            return code, sys.stdout.getvalue(), sys.stderr.getvalue()
        finally:
            sys.stdout, sys.stderr = saved

    def test_preflight_json_parses_and_matches_the_exit_code(self):
        code, stdout, _ = self.run_cli(["preflight", "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0 if payload["ok"] else 1, code)
        self.assertEqual(len(preflight.CHECKS), len(payload["checks"]))

    def test_preflight_human_output_prints_one_line_per_check(self):
        code, stdout, _ = self.run_cli(["preflight"])
        self.assertIn(code, (0, 1))
        for name in ("python", "git", "transport", "bind", "claude", "agent-auth",
                     "admitted-peers", "runners", "conductor", "token",
                     "sessions" if os.name == "nt" else "tmux"):
            self.assertIn(name, stdout)

    def test_preflight_on_a_bare_state_dir_names_every_missing_piece(self):
        """The install's last act: it names what is missing instead of a human guessing."""
        code, stdout, _ = self.run_cli(["preflight"])
        self.assertEqual(1, code)
        self.assertIn("finding(s) to fix", stdout)
        for expected in ("admitted-peers", "runners", "token"):
            self.assertIn(expected, stdout)


class TestCliConductor(TestCliPreflight):
    """`gb conductor` — the owner §16.22 said the record did not have.

    Inherits the CLI loader above. Nothing here reaches a network: the whole command is a
    validated write of one local file.
    """

    def setUp(self):
        # `--token-stdin` is legacy-era and refused with the switch off (MUST 3 on 6bf7118).
        TestCliPreflight.setUp(self)
        open(transport.legacy_switch_path(), "w").close()

    TOKEN = "cli-planted-token-7c1d9e"

    def test_show_on_a_bare_machine_names_the_command_that_fixes_it(self):
        code, stdout, _ = self.run_cli(["conductor"])
        self.assertEqual(1, code)
        self.assertIn("no conductor record", stdout)
        self.assertIn("gb conductor set", stdout)

    def test_set_then_show_round_trips_without_printing_the_token(self):
        saved = sys.stdin
        sys.stdin = io.StringIO(self.TOKEN + "\n")
        try:
            code, stdout, stderr = self.run_cli(
                ["conductor", "set", "--name", "laptop", "--host", "127.0.0.1",
                 "--fingerprint", FP, "--token-stdin"])
        finally:
            sys.stdin = saved
        self.assertEqual(0, code, stderr)
        self.assertIn("wrote", stdout)
        self.assertNotIn(self.TOKEN, stdout)
        self.assertIn("value not printed", stdout)

        self.assertEqual({"name": "laptop", "host": "127.0.0.1", "port": 8787,
                          "token": self.TOKEN, "fingerprint": FP},
                         transport.read_conductor())
        if os.name == "nt":
            self.assertTrue(creds._windows_acl_private(transport.conductor_path()))
        else:
            self.assertEqual(0o600, os.stat(transport.conductor_path()).st_mode & 0o777)

        code, stdout, _ = self.run_cli(["conductor", "show"])
        self.assertEqual(0, code)
        self.assertNotIn(self.TOKEN, stdout)
        self.assertIn("127.0.0.1:8787", stdout)
        self.assertIn(FP, stdout)              # a fingerprint is not a secret

    def test_the_token_is_never_taken_from_argv(self):
        """`--token <value>` would put a secret in `ps` output and in shell history.

        Asserted as an argparse *usage error*, which is exactly what "there is no such flag"
        looks like from the outside — and there is deliberately no flag one edit away from it.
        """
        with self.assertRaises(SystemExit) as ctx:
            self.run_cli(["conductor", "set", "--name", "laptop", "--host", "127.0.0.1",
                          "--token", self.TOKEN])
        self.assertEqual(2, ctx.exception.code)
        self.assertFalse(os.path.exists(transport.conductor_path()))

    def test_an_empty_stdin_writes_nothing_rather_than_an_empty_token(self):
        saved = sys.stdin
        sys.stdin = io.StringIO("")
        try:
            code, _out, stderr = self.run_cli(
                ["conductor", "set", "--name", "laptop", "--host", "127.0.0.1",
                 "--token-stdin"])
        finally:
            sys.stdin = saved
        self.assertEqual(1, code)
        self.assertIn("stdin was empty", stderr)
        self.assertFalse(os.path.exists(transport.conductor_path()))

    def test_a_public_address_is_refused_by_the_cli_too(self):
        code, _out, stderr = self.run_cli(["conductor", "set", "--name", "host-a",
                                           "--host", "9.9.9.9"])
        self.assertEqual(1, code)
        self.assertIn("refused, nothing written", stderr)
        self.assertIn("not loopback and not inside a declared trusted network", stderr)
        self.assertFalse(os.path.exists(transport.conductor_path()))

    def test_set_json_output_is_the_redacted_summary(self):
        saved = sys.stdin
        sys.stdin = io.StringIO(self.TOKEN + "\n")
        try:
            code, stdout, _ = self.run_cli(
                ["conductor", "set", "--name", "laptop", "--host", "127.0.0.1",
                 "--token-stdin", "--json"])
        finally:
            sys.stdin = saved
        self.assertEqual(0, code)
        payload = json.loads(stdout)
        self.assertTrue(payload["has_token"])
        self.assertNotIn("token", [k for k in payload if k != "has_token"])
        self.assertNotIn(self.TOKEN, stdout)

    def test_a_second_set_merges_and_keeps_the_token(self):
        saved = sys.stdin
        sys.stdin = io.StringIO(self.TOKEN + "\n")
        try:
            self.run_cli(["conductor", "set", "--name", "laptop", "--host", "127.0.0.1",
                          "--token-stdin"])
        finally:
            sys.stdin = saved
        code, stdout, stderr = self.run_cli(["conductor", "set", "--host", "127.0.0.2"])
        self.assertEqual(0, code, stderr)
        self.assertNotIn(self.TOKEN, stdout)
        record = transport.read_conductor()
        self.assertEqual("127.0.0.2", record["host"])
        self.assertEqual(self.TOKEN, record["token"])

    def test_preflight_sees_what_the_cli_wrote(self):
        """The two halves of §16.22: a writer, and a check that reports what it wrote."""
        saved = sys.stdin
        sys.stdin = io.StringIO(self.TOKEN + "\n")
        try:
            self.run_cli(["conductor", "set", "--name", "laptop", "--host", "127.0.0.1",
                          "--token-stdin"])
        finally:
            sys.stdin = saved
        entry = self.named(preflight.run(), "conductor")
        self.assertEqual(preflight.PASS, entry["status"])
        self.assertNotIn(self.TOKEN, json.dumps(entry))


class TestBusCapacityCheck(unittest.TestCase):
    """`check_bus_capacity` renders the policy, and a hard line is a FAIL that names an act.

    FAIL is the right severity and it is worth saying why, because a large bus does not stop
    the daemon. Everything else preflight FAILs on — admit a peer, write the inventory, create
    a token — is the same shape: a standing human act that no machine in this project is
    allowed to perform for you. A bus at the hard line is one of those.
    """

    def _at(self, nbytes):
        real = preflight.bus.capacity_status

        def fake(size=None):
            return real(nbytes)

        preflight.bus.capacity_status = fake
        try:
            return preflight.check_bus_capacity()
        finally:
            preflight.bus.capacity_status = real

    def test_a_small_bus_passes(self):
        check = self._at(1024)
        self.assertEqual(preflight.PASS, check.status)

    def test_the_warn_line_is_a_note_not_a_failure(self):
        check = self._at(preflight.bus.BUS_WARN_BYTES)
        self.assertEqual(preflight.NOTE, check.status)
        self.assertTrue(check.action, "a NOTE with no action is just a number")

    def test_the_hard_line_fails_and_names_the_human_act(self):
        check = self._at(preflight.bus.BUS_HARD_BYTES)
        self.assertEqual(preflight.FAIL, check.status)
        self.assertIn("archive", (check.action or "").lower())

    def test_it_is_wired_into_the_real_check_list(self):
        self.assertIn(preflight.check_bus_capacity, preflight.CHECKS)


if __name__ == "__main__":
    unittest.main()
