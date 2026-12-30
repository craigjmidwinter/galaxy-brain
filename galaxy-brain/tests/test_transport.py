"""Tests for galaxybrain.transport.

Two rules govern this file and both come from CONTRACT §0:

1. **Nothing is written outside a `mkdtemp()`.** `FABRIC_STATE` and `FABRIC_BUS` are
   redirected in `setUp` and restored in `tearDown`, so no test can touch `~/.fabric` or
   the operator's live `~/.cockpit/events.jsonl`.
2. **No test makes a real outbound connection.** The fetch tests run an `http.server` bound
   to `127.0.0.1` on port 0; the unreachable test aims at a loopback port that was just
   released. Nothing here resolves or dials host-a, and the public address `9.9.9.9`
   appears only as a string fed to the bind guard.
"""
from __future__ import annotations

import os
import shutil
import socket
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from galaxybrain import bus, creds, proc, transport


class _StateCase(unittest.TestCase):
    """Base: every test gets its own throwaway state dir and its own bus file."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-transport-test-")
        self._saved = {k: os.environ.get(k) for k in ("FABRIC_STATE", "FABRIC_BUS",
                                                      "CC_COCKPIT_STATE", "FABRIC_CONDUCTOR")}
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ.pop("CC_COCKPIT_STATE", None)
        # A stray $FABRIC_CONDUCTOR in a developer's shell must not point a test at a real
        # record — the conductor tests below write this file (CONTRACT §16.22).
        os.environ.pop("FABRIC_CONDUCTOR", None)
        self._saved_lookup = transport.local_addresses

    def tearDown(self):
        transport.local_addresses = self._saved_lookup
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _mode(self, path):
        if os.name == "nt" and creds._windows_acl_private(path):
            # Semantic equivalent of owner-only 0600 on the native ACL platform.
            return 0o600
        return stat.S_IMODE(os.stat(path).st_mode)


# ----- the bind guard -------------------------------------------------------

class TestBindGuard(_StateCase):

    def test_unspecified_v4_is_refused(self):
        """0.0.0.0 binds every interface, including a host's public address."""
        self.assertFalse(transport.is_allowed_bind("0.0.0.0"))
        with self.assertRaises(transport.BindRefused):
            transport.resolve_bind("0.0.0.0")

    def test_unspecified_v6_is_refused(self):
        self.assertFalse(transport.is_allowed_bind("::"))
        with self.assertRaises(transport.BindRefused):
            transport.resolve_bind("::")

    def test_measured_public_address_is_refused(self):
        """9.9.9.9 is a globally routable address."""
        self.assertFalse(transport.is_allowed_bind("9.9.9.9"))
        with self.assertRaises(transport.BindRefused) as caught:
            transport.resolve_bind("9.9.9.9")
        self.assertIn("9.9.9.9", str(caught.exception))

    def test_lan_address_is_refused(self):
        """A private LAN address is not the tailnet: a laptop's LAN address moves constantly."""
        self.assertFalse(transport.is_allowed_bind("192.0.2.20"))
        with self.assertRaises(transport.BindRefused):
            transport.resolve_bind("192.0.2.20")

    def test_global_v6_is_refused(self):
        self.assertFalse(transport.is_allowed_bind("2606:4700:4700::1111"))
        with self.assertRaises(transport.BindRefused):
            transport.resolve_bind("2606:4700:4700::1111")

    def test_the_old_tailnet_cidrs_are_no_longer_special(self):
        """RE-RULED 2026-08-17 (CONTRACT §16.1): Tailscale is out. The CGNAT range and the
        Tailscale ULA that used to be hardcoded as permitted are now refused by default, like
        any other non-loopback address, because loopback-only is the v1 SSH-carrier default."""
        for addr in ("100.64.0.1", "100.101.102.103", "100.127.255.254", "100.90.0.1",
                     "fd7a:115c:a1e0::1", "fd7a:115c:a1e0:ab12:4843:cd96:1234:5678"):
            self.assertFalse(transport.is_allowed_bind(addr), addr)
            with self.assertRaises(transport.BindRefused):
                transport.resolve_bind(addr)

    def test_a_private_range_is_refused_by_default(self):
        """A private address is not global, so the absolute refusal does not catch it — it is
        refused instead by not being loopback and not being in any trusted-networks CIDR
        (the file is absent). Same answer as before the ruling, different reason."""
        for addr in ("fd00::1", "10.0.0.7", "172.16.5.9"):
            self.assertFalse(transport.is_allowed_bind(addr), addr)

    def test_other_ula_is_refused(self):
        """A different ULA is somebody else's private network — refused unless declared."""
        self.assertFalse(transport.is_allowed_bind("fd00::1"))

    def test_loopback_is_allowed(self):
        for addr in ("127.0.0.1", "127.0.0.53", "::1"):
            self.assertTrue(transport.is_allowed_bind(addr), addr)
        self.assertEqual(transport.resolve_bind("127.0.0.1"), "127.0.0.1")
        self.assertEqual(transport.resolve_bind("::1"), "::1")
        self.assertEqual(transport.resolve_bind("localhost"), "127.0.0.1")

    def test_garbage_is_false_not_an_exception(self):
        for value in ("", None, "not-an-address", "999.999.999.999", 42, "0.0.0.0/0"):
            self.assertFalse(transport.is_allowed_bind(value), repr(value))

    def test_prefix_and_zone_suffixes_are_tolerated(self):
        """`ip -o addr` prints /len and `ifconfig` prints %zone; both are the same address.

        Checked on loopback, which is what stays permitted by default under the ruling."""
        self.assertTrue(transport.is_allowed_bind("127.0.0.53/32"))
        self.assertTrue(transport.is_allowed_bind("::1%lo0"))

    def test_hostname_is_refused_rather_than_resolved(self):
        with self.assertRaises(transport.BindRefused):
            transport.resolve_bind("host-a")

    def _write_trusted(self, body):
        with open(transport.trusted_networks_path(), "w", encoding="utf-8") as f:
            f.write(body)

    def test_trusted_networks_file_is_the_escape_hatch(self):
        """CONTRACT §16 option (c): an operator declares a CIDR and an address inside it becomes
        bindable. This is the ONLY way to widen the guard past loopback, and it is live-read so
        it takes effect (and removal bites) without a restart."""
        addr = "203.0.113.50"
        self.assertFalse(transport.is_allowed_bind(addr))     # refused by default
        self._write_trusted("# our stationary LAN peer\n203.0.113.0/24  # the office\n")
        self.assertTrue(transport.is_allowed_bind(addr))      # now permitted
        self.assertEqual(transport.resolve_bind(addr), addr)
        os.unlink(transport.trusted_networks_path())
        self.assertFalse(transport.is_allowed_bind(addr))     # removal bites immediately

    def test_a_mistake_in_the_file_cannot_admit_a_public_or_unspecified_address(self):
        """The absolute refusals are enforced on the address itself, before the operator's list
        is consulted, so even `0.0.0.0/0` in the file cannot expose the daemon (CONTRACT §16)."""
        self._write_trusted("0.0.0.0/0\n::/0\n9.9.9.0/24\n")
        for addr in ("0.0.0.0", "::", "9.9.9.9", "8.8.8.8", "2606:4700:4700::1111"):
            self.assertFalse(transport.is_allowed_bind(addr), addr)
        # A private address caught by that same `0.0.0.0/0` is allowed — it is not public — but
        # loopback and declared-private is the whole point; the public refusal is what holds.
        self.assertTrue(transport.is_allowed_bind("127.0.0.1"))

    def test_a_malformed_cidr_line_is_skipped_not_fatal(self):
        self._write_trusted("not-a-cidr\n198.51.100.0/24\ngarbage/99\n")
        self.assertTrue(transport.is_allowed_bind("198.51.100.10"))
        self.assertFalse(transport.is_allowed_bind("203.0.113.10"))

    def test_read_trusted_networks_absent_is_empty(self):
        self.assertEqual([], transport.read_trusted_networks())

    def test_the_default_bind_is_loopback(self):
        """RE-RULED (CONTRACT §16.1): every `fabricd` binds loopback under the SSH carrier, so
        `resolve_bind()` with no explicit choice is `127.0.0.1` — regardless of what addresses
        this machine happens to have. No more `NoTailnet`, no discovery of a routable address."""
        transport.local_addresses = lambda: [
            "127.0.0.1", "9.9.9.9", "192.0.2.20", "100.101.102.103"]
        self.assertEqual(transport.resolve_bind(), "127.0.0.1")
        transport.local_addresses = lambda: []
        self.assertEqual(transport.resolve_bind(), "127.0.0.1")
        self.assertTrue(transport.is_allowed_bind(transport.resolve_bind()))

    def test_parses_both_real_interface_lister_formats(self):
        """`ip -o addr show` (linux) and `ifconfig -a` (darwin) — the two shapes D-20 needs.

        `local_addresses` is kept as an injectable diagnostics seam; this proves it still
        parses both interface-lister formats. Sample text rather than a live call:
        `local_addresses` also asks `getaddrinfo` about the hostname, and a test must make no
        network request at all (CONTRACT §0).
        """
        ip_o_addr = (
            "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever\n"
            "2: eth0    inet 9.9.9.9/24 brd 9.9.9.255 scope global eth0\n"
            "5: tailscale0    inet 100.101.102.103/32 scope global tailscale0\n"
            "5: tailscale0    inet6 fd7a:115c:a1e0:ab12:4843:cd96:1234:5678/128 scope global\n"
        )
        ifconfig = (
            "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n"
            "\tinet 127.0.0.1 netmask 0xff000000\n"
            "\tinet6 ::1 prefixlen 128\n"
            "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
            "\tinet6 fe80::18d1:2a3b:4c5d:6e7f%en0 prefixlen 64 secured scopeid 0xe\n"
            "\tinet 192.0.2.20 netmask 0xffffff00 broadcast 192.0.2.255\n"
            "utun3: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1280\n"
            "\tinet 100.101.102.103 --> 100.101.102.103 netmask 0xffffffff\n"
        )
        for text in (ip_o_addr, ifconfig):
            addrs = transport._parse_iface_addrs(text)
            self.assertIn("100.101.102.103", [a.split("/")[0] for a in addrs])
            self.assertIn("127.0.0.1", [a.split("/")[0] for a in addrs])


# ----- identity -------------------------------------------------------------

class TestIdentity(_StateCase):

    def test_key_is_0600_and_fingerprint_is_stable(self):
        first = transport.ensure_identity()
        self.assertEqual(self._mode(first["key_path"]), 0o600)
        self.assertTrue(first["fingerprint"].startswith("SHA256:"))
        second = transport.ensure_identity()
        self.assertEqual(first["fingerprint"], second["fingerprint"])
        with open(first["fingerprint_path"], "r", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), first["fingerprint"])

    def test_mode_is_reasserted_on_every_call(self):
        """A restore-from-backup or a careless chmod -R is how a private key loosens."""
        info = transport.ensure_identity()
        os.chmod(info["key_path"], 0o644)
        transport.ensure_identity()
        self.assertEqual(self._mode(info["key_path"]), 0o600)

    def test_private_key_material_never_leaks_into_the_public_files(self):
        info = transport.ensure_identity()
        with open(info["key_path"], "r", encoding="utf-8") as f:
            secret = f.read().strip()
        self.assertTrue(secret)
        for path in (info["pub_path"], info["fingerprint_path"]):
            with open(path, "r", encoding="utf-8") as f:
                body = f.read()
            self.assertNotIn(secret, body)
        self.assertNotIn(secret, repr(info))

    def test_fingerprint_hashes_exactly_the_bytes_given(self):
        # Known-answer: SHA256 of b"" is e3b0c442...; unpadded base64 of those raw digest
        # bytes is what ssh prints.
        self.assertEqual(transport.fingerprint(b""),
                         "SHA256:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU")
        self.assertFalse(transport.fingerprint(b"x").endswith("="))
        self.assertNotEqual(transport.fingerprint(b"a"), transport.fingerprint(b"b"))

    def test_fallback_scheme_when_ssh_keygen_is_absent(self):
        saved = shutil.which
        try:
            shutil.which = lambda name, *a, **kw: None
            info = transport.ensure_identity()
        finally:
            shutil.which = saved
        self.assertEqual(info["scheme"], "sha256-commit")
        self.assertEqual(self._mode(info["key_path"]), 0o600)
        self.assertTrue(info["fingerprint"].startswith("SHA256:"))
        # Stable across calls even though the second call takes the read path.
        self.assertEqual(info["fingerprint"], transport.ensure_identity()["fingerprint"])

    @unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen not installed")
    def test_ssh_fingerprint_matches_ssh_keygen_itself(self):
        """The point of the ssh scheme: the operator can verify the bundle with a tool they trust."""
        info = transport.ensure_identity()
        self.assertEqual(info["scheme"], "ssh-ed25519")
        out = transport._run([shutil.which("ssh-keygen"), "-lf", info["pub_path"]])
        fields = out.split()
        self.assertGreaterEqual(len(fields), 2, out)
        self.assertEqual(fields[1], info["fingerprint"])

    def test_ssh_pub_blob_rejects_junk(self):
        self.assertIsNone(transport.ssh_pub_blob(""))
        self.assertIsNone(transport.ssh_pub_blob("ssh-ed25519"))
        self.assertIsNone(transport.ssh_pub_blob("ssh-ed25519 !!!not-base64!!! c"))
        self.assertEqual(transport.ssh_pub_blob("ssh-ed25519 AAAA rest"), b"\x00\x00\x00")


# ----- the token ------------------------------------------------------------

class TestToken(_StateCase):

    def test_token_is_0600_hex_and_stable(self):
        value = transport.ensure_token()
        self.assertEqual(len(value), transport.TOKEN_BYTES * 2)
        int(value, 16)                                  # hex, or this raises
        self.assertEqual(self._mode(transport.token_path()), 0o600)
        self.assertEqual(value, transport.ensure_token())
        self.assertEqual(value, transport.read_token())

    def test_token_ok_is_exact(self):
        value = transport.ensure_token()
        self.assertTrue(transport.token_ok(value))
        self.assertTrue(transport.token_ok(value + "\n"))
        self.assertFalse(transport.token_ok(value[:-1]))
        self.assertFalse(transport.token_ok(value + "0"))
        self.assertFalse(transport.token_ok(""))
        self.assertFalse(transport.token_ok(None))

    def test_no_local_token_refuses_everyone(self):
        self.assertEqual(transport.read_token(), "")
        self.assertFalse(transport.token_ok("anything"))

    def test_bearer_header_parsing(self):
        self.assertEqual(transport.bearer_token("Bearer abc"), "abc")
        self.assertEqual(transport.bearer_token("bearer abc"), "abc")
        self.assertEqual(transport.bearer_token("  Bearer   abc  "), "abc")
        self.assertEqual(transport.bearer_token("Basic abc"), "")
        self.assertEqual(transport.bearer_token("abc"), "")
        self.assertEqual(transport.bearer_token(None), "")


# ----- admission ------------------------------------------------------------

FP_A = "SHA256:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU"
FP_B = "SHA256:ln0Kr7v0mPTOaCRRPQGCVFHbLhVfNwCiPGvDwvNvHFo"


class TestAdmission(_StateCase):

    def test_admit_then_remove_flips_is_admitted(self):
        transport.admit(FP_A, "host-a")
        self.assertTrue(transport.is_admitted(FP_A))
        self.assertEqual(transport.read_admitted()[FP_A], "host-a")
        self.assertEqual(self._mode(transport.admitted_path()), 0o600)
        transport.remove(FP_A)
        self.assertFalse(transport.is_admitted(FP_A))

    def test_removal_leaves_the_other_peers_admitted(self):
        transport.admit(FP_A, "host-a")
        transport.admit(FP_B, "laptop")
        transport.remove(FP_A)
        self.assertFalse(transport.is_admitted(FP_A))
        self.assertTrue(transport.is_admitted(FP_B))

    def test_admit_emits_peer_admitted_with_no_secret(self):
        transport.admit(FP_A, "host-a")
        text, offset = bus.read_from(0)
        lines = [bus.parse(line) for line in text.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        event = lines[0]
        self.assertEqual(event["state"], "peer-admitted")
        self.assertEqual(event["session"], "runner/host-a")
        self.assertEqual(event["fab"]["fingerprint"], FP_A)
        self.assertGreater(offset, 0)
        # The token is a secret and the bus is replayed forever in front of anyone.
        token = transport.ensure_token()
        self.assertNotIn(token, text)

    def test_readmitting_with_a_new_name_rewrites_one_line(self):
        transport.admit(FP_A, "host-a")
        transport.admit(FP_A, "host-a2")
        admitted = transport.read_admitted()
        self.assertEqual(admitted[FP_A], "host-a2")
        with open(transport.admitted_path(), "r", encoding="utf-8") as f:
            body = f.read()
        self.assertEqual(body.count(FP_A), 1)

    def test_hand_written_file_with_comments_and_blanks_parses(self):
        body = (
            "# admitted peers — the operator's own act (C-6)\n"
            "\n"
            "   \n"
            "# host-a: the public box, admitted 2026-08-17 after verifying the bundle\n"
            "%s host-a\n"
            "\t%s\tlaptop   # this Mac, the conductor\n"
            "\n"
            "#%s decommissioned-box\n"
            "garbage-with-no-name-field\n"
        ) % (FP_A, FP_B, "SHA256:zzzz")
        path = os.path.join(self.tmp, "admitted-peers")
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        admitted = transport.read_admitted()
        self.assertEqual(admitted.get(FP_A), "host-a")
        self.assertEqual(admitted.get(FP_B), "laptop")
        self.assertNotIn("SHA256:zzzz", admitted)
        self.assertEqual(admitted.get("garbage-with-no-name-field"), "")
        self.assertTrue(transport.is_admitted(FP_A))
        self.assertTrue(transport.is_admitted(FP_B))

    def test_deleting_the_line_by_hand_refuses_the_next_check(self):
        """D-19's removal rule, exercised the way the operator actually does it: an editor."""
        transport.admit(FP_A, "host-a")
        self.assertTrue(transport.is_admitted(FP_A))
        with open(transport.admitted_path(), "r", encoding="utf-8") as f:
            kept = [ln for ln in f.read().splitlines() if FP_A not in ln]
        with open(transport.admitted_path(), "w", encoding="utf-8") as f:
            f.write("\n".join(kept) + "\n")
        self.assertFalse(transport.is_admitted(FP_A))

    def test_remove_preserves_comments(self):
        transport.admit(FP_A, "host-a")
        with open(transport.admitted_path(), "a", encoding="utf-8") as f:
            f.write("# why: the public box, verified out of band\n")
        transport.remove(FP_A)
        with open(transport.admitted_path(), "r", encoding="utf-8") as f:
            body = f.read()
        self.assertIn("# why: the public box", body)
        self.assertNotIn(FP_A, body)

    def test_missing_file_admits_nobody(self):
        self.assertEqual(transport.read_admitted(), {})
        self.assertFalse(transport.is_admitted(FP_A))
        self.assertFalse(transport.is_admitted(""))
        self.assertFalse(transport.is_admitted(None))

    def test_admit_refuses_junk_arguments(self):
        for fp, name in ((("not-a-fingerprint"), "host-a"),
                         ("SHA256:short", "host-a"),
                         ("", "host-a"),
                         (FP_A, ""),
                         (FP_A, "name with spaces"),
                         (FP_A, "../escape")):
            with self.assertRaises(ValueError):
                transport.admit(fp, name)
        self.assertEqual(transport.read_admitted(), {})

    def test_remove_of_an_unknown_peer_is_a_no_op(self):
        transport.admit(FP_A, "host-a")
        transport.remove(FP_B)
        self.assertTrue(transport.is_admitted(FP_A))

    def test_read_admitted_honours_an_explicit_path(self):
        path = os.path.join(self.tmp, "elsewhere")
        with open(path, "w", encoding="utf-8") as f:
            f.write("%s other\n" % FP_B)
        self.assertEqual(transport.read_admitted(path), {FP_B: "other"})


# ----- the conductor's peer record (CONTRACT §16.22) ------------------------

#: A token planted in the record. Distinctive so a substring search for it is a real search.
CONDUCTOR_TOKEN = "conductor-token-4d5e6f-NEVER-PRINTED"


class TestConductorRecord(_StateCase):
    """§16.22: the file was named, its keys were fixed, and nobody wrote it. Now something does.

    Every test here writes inside the mkdtemp `FABRIC_STATE` and performs no network act — which
    is the point of the design as much as of the test: writing this record announces nothing,
    fetches nothing, and resolves no hostname.
    """

    def record(self, **over):
        # Under the SSH carrier (CONTRACT §16.1) the conductor's bus arrives on this machine's
        # loopback via an `-L` forward, so a loopback host is the valid v1 shape.
        rec = {"name": "laptop", "host": "127.0.0.1", "port": 8787,
               "token": CONDUCTOR_TOKEN, "fingerprint": "SHA256:" + "A" * 43}
        rec.update(over)
        return rec

    def test_absent_reads_as_empty_rather_than_raising(self):
        """A machine with no conductor serves health and runs nothing — a state, not a crash."""
        self.assertEqual({}, transport.read_conductor())
        summary = transport.conductor_summary()
        self.assertFalse(summary["present"])
        self.assertFalse(summary["has_token"])
        self.assertEqual(os.path.join(self.tmp, "conductor.json"), summary["path"])

    def test_round_trip_through_the_file(self):
        written = transport.write_conductor(self.record())
        self.assertTrue(written["present"])
        if os.name == "nt":
            self.assertTrue(creds._windows_acl_private(transport.conductor_path()))
        else:
            self.assertEqual("0600", written["mode"])
        back = transport.read_conductor()
        self.assertEqual(self.record(), back)
        self.assertEqual(0o600, self._mode(transport.conductor_path()))

    def test_the_keys_are_the_ones_16_4_fixed(self):
        transport.write_conductor(self.record())
        self.assertEqual(sorted(transport.read_conductor()),
                         sorted(transport.CONDUCTOR_KEYS))

    def test_the_record_is_usable_by_peer_url_without_translation(self):
        """The consumer test: a written record must be a peer dict `peer_url` accepts."""
        transport.write_conductor(self.record())
        self.assertEqual("http://127.0.0.1:8787",
                         transport.peer_url(transport.read_conductor()))

    def test_the_port_defaults_rather_than_being_required(self):
        transport.write_conductor(self.record(port=None))
        self.assertEqual(transport.DEFAULT_PORT, transport.read_conductor()["port"])

    def test_fabric_conductor_env_override_wins(self):
        elsewhere = os.path.join(self.tmp, "nested", "other.json")
        os.environ["FABRIC_CONDUCTOR"] = elsewhere
        transport.write_conductor(self.record())
        self.assertEqual(elsewhere, transport.conductor_path())
        self.assertTrue(os.path.exists(elsewhere))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "conductor.json")))

    def test_a_set_merges_over_what_is_already_there(self):
        """Re-addressing a runner must not require re-pasting the token from last month."""
        transport.write_conductor(self.record())
        merged = dict(transport.read_conductor())
        merged["host"] = "127.0.0.2"
        transport.write_conductor(merged)
        back = transport.read_conductor()
        self.assertEqual("127.0.0.2", back["host"])
        self.assertEqual(CONDUCTOR_TOKEN, back["token"])

    def test_a_url_overrides_host_and_port(self):
        transport.write_conductor({"name": "laptop", "url": "http://127.0.0.1:9000",
                                   "token": CONDUCTOR_TOKEN})
        self.assertEqual("http://127.0.0.1:9000",
                         transport.peer_url(transport.read_conductor()))

    # ----- refusals ---------------------------------------------------------

    def refuse(self, record):
        with self.assertRaises(transport.ConductorRefused) as ctx:
            transport.write_conductor(record)
        self.assertFalse(os.path.exists(transport.conductor_path()),
                         "a refused record must write nothing at all")
        return ctx.exception

    def test_an_unknown_key_is_refused_and_named(self):
        """A silently-dropped `hostname:` is a runner that pulls nothing and no error message."""
        exc = self.refuse(self.record(hostname="100.64.0.7"))
        self.assertIn("hostname", str(exc))
        self.assertIn("unknown key", str(exc))

    def test_a_missing_address_is_refused(self):
        rec = self.record()
        rec.pop("host")
        exc = self.refuse(rec)
        self.assertIn("host is required", str(exc))

    def test_a_public_address_is_refused_at_write_time_without_any_dns(self):
        """Writing this record is when a public address becomes a standing instruction.

        `9.9.9.9` is a public address. Pointing a runner at it would
        mean sending the bearer token — a symmetric secret, in cleartext — to the open internet.
        """
        exc = self.refuse(self.record(host="9.9.9.9"))
        self.assertIn("not loopback and not inside a declared trusted network", str(exc))
        self.assertIn(transport.TRUSTED_NETWORKS_FILE, str(exc))

    def test_a_public_url_is_refused_too(self):
        rec = self.record()
        rec.pop("host")
        exc = self.refuse(dict(rec, url="http://9.9.9.9:8787"))
        self.assertIn("not loopback and not inside a declared trusted network", str(exc))

    def test_a_hostname_is_not_resolved_here(self):
        """No DNS: that would be the network step §16.22 forbids, and `peer_url` does it later."""
        summary = transport.write_conductor(self.record(host="conductor.example.invalid"))
        self.assertTrue(summary["present"])
        self.assertEqual("conductor.example.invalid", transport.read_conductor()["host"])

    def test_a_bad_port_a_bad_name_and_a_bad_fingerprint_are_all_reported_at_once(self):
        exc = self.refuse({"name": "not a name", "host": "127.0.0.1", "port": 99999,
                           "fingerprint": "not-a-fingerprint", "token": CONDUCTOR_TOKEN})
        self.assertEqual(3, len(exc.problems), exc.problems)

    def test_a_refusal_never_echoes_the_token(self):
        """Even a malformed token is described by its KEY and never by its value."""
        exc = self.refuse(self.record(token="   "))
        self.assertIn("token must be a non-empty string", str(exc))
        self.assertNotIn(CONDUCTOR_TOKEN, str(exc))
        exc2 = self.refuse(self.record(token="two words " + CONDUCTOR_TOKEN))
        self.assertNotIn(CONDUCTOR_TOKEN, str(exc2))
        self.assertIn("whitespace", str(exc2))

    def test_a_record_that_is_not_an_object_is_refused(self):
        for junk in (None, "text", 7, ["a"]):
            with self.assertRaises(transport.ConductorRefused):
                transport.write_conductor(junk)

    def test_garbage_json_on_disk_reads_as_empty_and_is_reported_as_a_problem(self):
        with open(transport.conductor_path(), "w", encoding="utf-8") as f:
            f.write("{not json")
        os.chmod(transport.conductor_path(), 0o600)
        self.assertEqual({}, transport.read_conductor())
        summary = transport.conductor_summary()
        self.assertTrue(summary["present"])          # the FILE is there
        self.assertFalse(summary["has_token"])       # and it says nothing usable

    # ----- redaction --------------------------------------------------------

    def test_the_summary_reduces_the_token_to_a_boolean(self):
        """The only shape a CLI, a health payload or a preflight line may see."""
        transport.write_conductor(self.record())
        summary = transport.conductor_summary()
        self.assertTrue(summary["has_token"])
        blob = repr(summary)
        self.assertNotIn(CONDUCTOR_TOKEN, blob)
        self.assertNotIn(CONDUCTOR_TOKEN[:12], blob)
        self.assertNotIn("token'", blob.replace("has_token'", ""))

    def test_the_writer_returns_the_redacted_summary_not_the_record(self):
        """So nothing that calls the writer can print the token by accident."""
        written = transport.write_conductor(self.record())
        self.assertNotIn(CONDUCTOR_TOKEN, repr(written))
        self.assertTrue(written["has_token"])

    def test_runner_delegates_to_this_one_implementation(self):
        """One reader, one writer, one definition of the keys (§16.22)."""
        from galaxybrain import runner
        transport.write_conductor(self.record())
        self.assertEqual(transport.conductor_path(), runner.conductor_path())
        self.assertEqual(transport.read_conductor(), runner.read_conductor())
        self.assertEqual(transport.CONDUCTOR_FILE, runner.CONDUCTOR_FILE)


# ----- fetch-by-cursor ------------------------------------------------------

#: The test servers' identity: peer records pin it and the servers state it (the fingerprint check fails closed).
SERVER_FP = "SHA256:" + "s" * 43


class _BusHandler(BaseHTTPRequestHandler):
    """A stand-in for wave 2's `/api/bus`: bearer-checked, read-only, offset-addressed.

    Bound to 127.0.0.1 on port 0 by the test. It exists so the client's offset arithmetic,
    half-line trimming, and status mapping are tested against a real socket without any
    outbound connection.
    """

    server_version = "fabric-test/0"
    body = b""
    token = ""
    state_offset = None      # when set, sent as X-Fabric-Bus-Offset
    force_status = None      # when set, returned instead of a body

    def log_message(self, fmt, *args):
        pass                                     # silence: unittest output is the report

    def do_GET(self):
        presented = transport.bearer_token(self.headers.get("Authorization"))
        if not presented or presented != _BusHandler.token:
            self.send_response(401)
            self.end_headers()
            return
        if _BusHandler.force_status is not None:
            self.send_response(_BusHandler.force_status)
            self.end_headers()
            return
        if not self.path.startswith(transport.BUS_ROUTE):
            self.send_response(404)
            self.end_headers()
            return
        start = 0
        if "?" in self.path:
            query = self.path.split("?", 1)[1]
            for pair in query.split("&"):
                if pair.startswith("from="):
                    start = int(pair[len("from="):] or 0)
        if start > len(_BusHandler.body):
            start = 0                            # bus.read_from's reset-past-EOF behaviour
        chunk = _BusHandler.body[start:]
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Content-Length", str(len(chunk)))
        self.send_header(transport.FINGERPRINT_HEADER, SERVER_FP)
        if _BusHandler.state_offset is not None:
            self.send_header(transport.OFFSET_HEADER, str(_BusHandler.state_offset))
        self.end_headers()
        self.wfile.write(chunk)

    # A HEAD/POST would be a write-ish surface; deliberately not implemented.


class _BusServerCase(_StateCase):
    """A throwaway state dir plus one `_BusHandler` on 127.0.0.1:0. No outbound connection."""

    def setUp(self):
        super().setUp()
        self.token = transport.ensure_token()
        open(transport.legacy_switch_path(), "w").close()   # the shared-token world (R1 legacy switch)
        _BusHandler.token = self.token
        _BusHandler.body = b""
        _BusHandler.state_offset = None
        _BusHandler.force_status = None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _BusHandler)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.daemon = True
        self.thread.start()
        self.peer = {"name": "test-peer", "host": "127.0.0.1",
                     "port": self.server.server_address[1], "fingerprint": SERVER_FP}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        super().tearDown()


class TestFetchSince(_BusServerCase):

    def test_fetch_returns_bytes_and_advances_the_offset(self):
        _BusHandler.body = b'{"ts":1,"msg":"one"}\n{"ts":2,"msg":"two"}\n'
        text, offset = transport.fetch_since(self.peer, 0)
        self.assertEqual(text, _BusHandler.body.decode("utf-8"))
        self.assertEqual(offset, len(_BusHandler.body))

        # A second fetch from the returned offset sees only what was appended after it —
        # exactly bus.read_from's contract.
        _BusHandler.body += b'{"ts":3,"msg":"three"}\n'
        text2, offset2 = transport.fetch_since(self.peer, offset)
        self.assertEqual(text2, '{"ts":3,"msg":"three"}\n')
        self.assertEqual(offset2, len(_BusHandler.body))

        text3, offset3 = transport.fetch_since(self.peer, offset2)
        self.assertEqual(text3, "")
        self.assertEqual(offset3, offset2)

    def test_offsets_agree_with_bus_read_from_on_the_same_bytes(self):
        """The two readers must not disagree about position; that is the whole design."""
        _BusHandler.body = ('{"ts":1,"msg":"ünïcode"}\n{"ts":2,"msg":"two"}\n'
                            .encode("utf-8"))
        with open(bus.bus_path(), "wb") as f:
            f.write(_BusHandler.body)
        local_text, local_offset = bus.read_from(0)
        remote_text, remote_offset = transport.fetch_since(self.peer, 0)
        self.assertEqual(local_text, remote_text)
        self.assertEqual(local_offset, remote_offset)

    def test_half_written_trailing_line_is_left_behind(self):
        _BusHandler.body = b'{"ts":1,"msg":"whole"}\n{"ts":2,"msg":"trunc'
        text, offset = transport.fetch_since(self.peer, 0)
        self.assertEqual(text, '{"ts":1,"msg":"whole"}\n')
        self.assertEqual(offset, len('{"ts":1,"msg":"whole"}\n'))
        # …and the next fetch picks the rest up once the writer finishes the line.
        _BusHandler.body += b'ated"}\n'
        text2, offset2 = transport.fetch_since(self.peer, offset)
        self.assertEqual(text2, '{"ts":2,"msg":"truncated"}\n')
        self.assertEqual(offset2, len(_BusHandler.body))

    def test_a_lone_partial_line_yields_nothing_and_no_advance(self):
        _BusHandler.body = b'{"ts":1,"msg":"still being written'
        text, offset = transport.fetch_since(self.peer, 0)
        self.assertEqual(text, "")
        self.assertEqual(offset, 0)

    def test_server_stated_offset_wins_over_our_request(self):
        """If the far end replayed from 0, the cursor must not advance by the replay's length."""
        _BusHandler.body = b'{"ts":1}\n'
        _BusHandler.state_offset = 0
        text, offset = transport.fetch_since(self.peer, 5000)
        self.assertEqual(text, '{"ts":1}\n')
        self.assertEqual(offset, len(_BusHandler.body))

    def test_wrong_token_is_unauthorized(self):
        _BusHandler.token = "a-different-token"
        with self.assertRaises(transport.Unauthorized):
            transport.fetch_since(self.peer, 0)

    def test_wrong_token_in_the_peer_record_is_unauthorized(self):
        peer = dict(self.peer)
        peer["token"] = "0" * 64
        with self.assertRaises(transport.Unauthorized):
            transport.fetch_since(peer, 0)

    def test_no_token_at_all_is_unauthorized_not_an_unauthenticated_fetch(self):
        os.unlink(transport.token_path())
        with self.assertRaises(transport.Unauthorized):
            transport.fetch_since(self.peer, 0)

    def test_server_error_is_unreachable_not_unauthorized(self):
        _BusHandler.force_status = 503
        with self.assertRaises(transport.Unreachable):
            transport.fetch_since(self.peer, 0)

    def test_unknown_route_is_neither_bucket(self):
        # The handler 404s anything that is not /api/bus; force that by pointing the base url
        # at a subpath so the request path becomes /nope/api/bus?...
        peer = {"url": "http://127.0.0.1:%d/nope" % self.server.server_address[1]}
        try:
            transport.fetch_since(peer, 0)
        except transport.Unauthorized:
            self.fail("a protocol mismatch must not be reported as a credential problem")
        except transport.Unreachable:
            self.fail("a protocol mismatch must not be reported as an absence")
        except transport.TransportError:
            pass
        else:
            self.fail("expected a TransportError for an unknown route")

    def test_offset_is_coerced_not_trusted(self):
        _BusHandler.body = b'{"ts":1}\n'
        text, offset = transport.fetch_since(self.peer, -17)
        self.assertEqual(text, '{"ts":1}\n')
        self.assertEqual(offset, len(_BusHandler.body))
        text2, _ = transport.fetch_since(self.peer, "not-a-number")
        self.assertEqual(text2, '{"ts":1}\n')


class TestFetchBytesSince(_BusServerCase):
    """CONTRACT §16.9: the byte-exact, header-honest sibling of `fetch_since`.

    Two things `fetch_since` cannot express, and both of them are how a mirror loses data
    silently:

      * **whether** the far end stated `X-Fabric-Bus-Offset`, as opposed to what the offset is.
        Shrink detection has exactly one signal — a stated offset below our cursor — so a
        client that cannot tell agreement from silence cannot detect a far-end truncation.
      * the batch's **bytes**. `origin_offset` is a byte offset, and a decode with
        `errors="replace"` inflates one invalid byte into three, which shifts every later
        offset in the batch and can push the resume cursor past the origin's EOF.
    """

    def test_it_returns_the_raw_bytes_and_the_stated_offset(self):
        _BusHandler.body = b'{"ts":1,"msg":"one"}\n{"ts":2,"msg":"two"}\n'
        _BusHandler.state_offset = 0
        got = transport.fetch_bytes_since(self.peer, 0)
        self.assertIsInstance(got.data, bytes)
        self.assertEqual(_BusHandler.body, got.data)
        self.assertEqual(0, got.served_offset)
        self.assertTrue(got.stated)
        self.assertEqual(len(_BusHandler.body), got.next_offset)

    def test_a_stated_offset_is_believed_over_our_own_request(self):
        _BusHandler.body = b'{"ts":1}\n'
        _BusHandler.state_offset = 4096
        got = transport.fetch_bytes_since(self.peer, 12)
        self.assertEqual(4096, got.served_offset)
        self.assertTrue(got.stated)
        self.assertEqual(4096 + len(_BusHandler.body), got.next_offset)

    def test_no_header_is_reported_as_not_stated_and_that_is_the_whole_point(self):
        """The hole §16.9 closes, shown as the two calls side by side.

        `fetch_since` returns the same numbers whether the server confirmed our offset or said
        nothing at all; `fetch_bytes_since` distinguishes them, which is what lets federation
        fail closed instead of mirroring on inferred arithmetic.
        """
        _BusHandler.body = b'{"ts":1}\n'
        _BusHandler.state_offset = None            # a non-compliant /api/bus

        silent = transport.fetch_bytes_since(self.peer, 0)
        self.assertFalse(silent.stated)
        self.assertEqual(0, silent.served_offset)  # nothing but our own `from=`, echoed back

        _BusHandler.state_offset = 0               # a compliant one, same bytes, same numbers
        agreed = transport.fetch_bytes_since(self.peer, 0)
        self.assertTrue(agreed.stated)
        self.assertEqual(silent.served_offset, agreed.served_offset)
        self.assertEqual(silent.next_offset, agreed.next_offset)

    def test_a_header_that_cannot_be_read_is_not_a_statement(self):
        """Fail closed on garbage: a peer whose claim is unreadable has not made one."""
        _BusHandler.body = b'{"ts":1}\n'
        for value in ("not-a-number", "", "-5", "12.5"):
            _BusHandler.state_offset = value
            got = transport.fetch_bytes_since(self.peer, 7)
            self.assertFalse(got.stated, "header %r must not count as a statement" % (value,))
            self.assertEqual(7, got.served_offset)

    def test_one_invalid_utf8_byte_does_not_shift_the_offsets(self):
        """The compounding half of §16.9, measured against `fetch_since` on the same bytes.

        `\\xff` decodes to U+FFFD, which re-encodes to THREE bytes. `fetch_since` therefore
        reports a `new_offset` two bytes past the bytes that really exist — and an offset past
        the origin's EOF trips `bus.read_from`'s reset-to-0, which replays the whole bus. The
        bytes variant counts what arrived.
        """
        _BusHandler.body = b'{"ts":1,"msg":"one"}\n{"ts":2,"msg":"\xff"}\n'
        _BusHandler.state_offset = 0

        got = transport.fetch_bytes_since(self.peer, 0)
        self.assertEqual(_BusHandler.body, got.data, "byte-for-byte, undecoded")
        self.assertEqual(len(_BusHandler.body), got.next_offset)

        _text, drifted = transport.fetch_since(self.peer, 0)
        self.assertEqual(len(_BusHandler.body) + 2, drifted,
                         "the drift is real and this is why the bytes variant exists")

    def test_offsets_agree_with_bus_read_from_byte_for_byte(self):
        """One convention, two readers — including on a byte `read_from` cannot decode.

        `bus.read_from` was corrected on 2026-08-17 to trim and count in raw bytes; this is the
        assertion that the wire client did not keep the old arithmetic.
        """
        _BusHandler.body = ('{"ts":1,"msg":"ünïcode"}\n'.encode("utf-8")
                            + b'{"ts":2,"msg":"\xfe\xff"}\n')
        _BusHandler.state_offset = 0
        with open(bus.bus_path(), "wb") as f:
            f.write(_BusHandler.body)
        _local_text, local_offset = bus.read_from(0)
        got = transport.fetch_bytes_since(self.peer, 0)
        self.assertEqual(local_offset, got.next_offset)
        self.assertEqual(len(_BusHandler.body), got.next_offset)

    def test_a_half_written_trailing_line_is_trimmed_in_bytes(self):
        """The writer is mid-append, and it stopped inside a multi-byte character."""
        whole = b'{"ts":1,"msg":"whole"}\n'
        _BusHandler.body = whole + '{"ts":2,"msg":"ü'.encode("utf-8")[:-1]
        _BusHandler.state_offset = 0

        got = transport.fetch_bytes_since(self.peer, 0)
        self.assertEqual(whole, got.data)
        self.assertEqual(len(whole), got.next_offset)

        # …and the rest arrives whole once the writer finishes the line.
        _BusHandler.body = whole + '{"ts":2,"msg":"ü"}\n'.encode("utf-8")
        _BusHandler.state_offset = len(whole)
        second = transport.fetch_bytes_since(self.peer, got.next_offset)
        self.assertEqual('{"ts":2,"msg":"ü"}\n'.encode("utf-8"), second.data)
        self.assertEqual(len(_BusHandler.body), second.next_offset)

    def test_a_lone_partial_line_yields_nothing_and_no_advance(self):
        _BusHandler.body = b'{"ts":1,"msg":"still being written'
        _BusHandler.state_offset = 0
        got = transport.fetch_bytes_since(self.peer, 0)
        self.assertEqual(b"", got.data)
        self.assertEqual(0, got.next_offset)
        self.assertEqual(got.served_offset, got.next_offset)

    def test_the_error_split_is_the_same_as_fetch_since(self):
        _BusHandler.token = "a-different-token"
        with self.assertRaises(transport.Unauthorized):
            transport.fetch_bytes_since(self.peer, 0)
        _BusHandler.token = self.token
        _BusHandler.force_status = 503
        with self.assertRaises(transport.Unreachable):
            transport.fetch_bytes_since(self.peer, 0)

    def test_a_public_peer_address_is_refused_before_the_token_is_sent(self):
        with self.assertRaises(transport.BindRefused):
            transport.fetch_bytes_since({"name": "host-a", "host": "9.9.9.9"}, 0)

    def test_the_offset_argument_is_coerced_not_trusted(self):
        _BusHandler.body = b'{"ts":1}\n'
        _BusHandler.state_offset = None
        for asked in (-17, "not-a-number", None):
            got = transport.fetch_bytes_since(self.peer, asked)
            self.assertEqual(_BusHandler.body, got.data)
            self.assertEqual(0, got.served_offset)

    def test_fetch_since_was_fixed_by_addition_and_not_mutated(self):
        """§16.9 rules this a fix BY ADDITION: other code is built against the old shape.

        Asserted rather than trusted, because "I'll just widen the return value" is exactly the
        change that breaks a builder mid-flight.
        """
        import inspect
        self.assertEqual(["peer", "offset", "timeout_s"],
                         list(inspect.signature(transport.fetch_since).parameters))
        _BusHandler.body = b'{"ts":1}\n'
        _BusHandler.state_offset = 0
        result = transport.fetch_since(self.peer, 0)
        self.assertEqual(2, len(result))
        self.assertIsInstance(result[0], str)
        self.assertIsInstance(result[1], int)


class TestFetchRefusals(_StateCase):
    """The failure paths that need no server at all — and must never dial one."""

    def setUp(self):
        super().setUp()
        transport.ensure_token()
        open(transport.legacy_switch_path(), "w").close()   # the shared-token world (R1 legacy switch)

    def test_unreachable_host_raises_unreachable_and_not_unauthorized(self):
        """A closed loopback port stands in for a sleeping laptop. No remote host is dialled."""
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()                             # nothing is listening there now
        peer = {"name": "asleep", "host": "127.0.0.1", "port": port}
        try:
            transport.fetch_since(peer, 0, timeout_s=2)
        except transport.Unauthorized:
            self.fail("an absence must never be reported as a credential failure")
        except transport.Unreachable as exc:
            self.assertIn("not a job failure", str(exc))
        else:
            self.fail("expected Unreachable")

    def test_unreachable_is_not_a_subclass_of_unauthorized_either_way(self):
        """Callers distinguish these by type; make the type hierarchy prove it."""
        self.assertFalse(issubclass(transport.Unreachable, transport.Unauthorized))
        self.assertFalse(issubclass(transport.Unauthorized, transport.Unreachable))
        self.assertTrue(issubclass(transport.Unreachable, transport.TransportError))
        self.assertTrue(issubclass(transport.Unauthorized, transport.TransportError))

    def test_a_public_peer_address_is_refused_before_the_token_is_sent(self):
        """The measured public address of host-a. No socket is opened by this call."""
        peer = {"name": "host-a", "host": "9.9.9.9", "port": 8787}
        with self.assertRaises(transport.BindRefused) as caught:
            transport.fetch_since(peer, 0)
        self.assertIn("9.9.9.9", str(caught.exception))

    def test_a_lan_peer_address_is_refused(self):
        peer = {"name": "laptop", "host": "192.0.2.20"}
        with self.assertRaises(transport.BindRefused):
            transport.fetch_since(peer, 0)

    def test_peer_url_builds_and_checks(self):
        # Loopback is the permitted v1 peer address under the SSH carrier; the v6 case still
        # proves the bracket-building path with the loopback literal `::1`.
        self.assertEqual(transport.peer_url({"host": "127.0.0.1"}),
                         "http://127.0.0.1:%d" % transport.DEFAULT_PORT)
        self.assertEqual(transport.peer_url({"host": "::1", "port": 9000}),
                         "http://[::1]:9000")
        self.assertEqual(transport.peer_url({"url": "http://127.0.0.1:8787/"}),
                         "http://127.0.0.1:8787")
        for peer in ({}, {"name": "x"}, "not-a-dict",
                     {"url": "file:///etc/passwd"},
                     {"url": "http://9.9.9.9:8787"},
                     {"host": "100.101.102.103"}):       # a former tailnet address, now refused
            with self.assertRaises(transport.BindRefused):
                transport.peer_url(peer)


class NetworkFailuresMapToUnreachableTest(unittest.TestCase):
    """A closed lid is an ABSENCE, not a job failure. These are the branches that decide it.

    CONTRACT and `federation.py` both lean on this: "`Unreachable` IS NOT AN ERROR HERE. The
    laptop sleeps and roams by design." If one of these except-clauses raised the wrong class,
    a sleeping laptop would become a failed job — and the mistake would be invisible until a
    real lid closed mid-run.

    Fifteen `raise` statements in this module's HTTP client paths were never executed by any
    test, found with `tests/unreached_raises.py`. They are reachable, just unexercised: they
    need a network failure, and none of the existing tests injects one. These cover the branch
    that matters most in each of the three fetchers rather than all fifteen mechanically —
    which failure CLASS a transport error becomes is the load-bearing property, not which
    string it carries.
    """

    def setUp(self):
        self.peer = {"name": "host-a", "host": "127.0.0.1", "port": 8787,
                     "token": "t" * 32, "fingerprint": "SHA256:" + "a" * 43}
        # The record's token is sent only while the legacy switch is on (auto-join M1, MUST 3),
        # so these failure-mapping tests run in a scratch state home with the switch on.
        self._state = tempfile.mkdtemp(prefix="gb-netfail-")
        self._saved_env = dict((k, os.environ.get(k)) for k in ("GB_STATE", "FABRIC_STATE"))
        for key in ("GB_STATE", "FABRIC_STATE"):
            os.environ[key] = self._state
        open(transport.legacy_switch_path(), "w").close()

    def tearDown(self):
        transport._test_open = None
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self._state, ignore_errors=True)

    def _raise_on_open(self, exc):
        def boom(*args, **kwargs):
            raise exc
        transport._test_open = boom

    def test_a_url_error_is_unreachable_not_a_transport_error(self):
        """A refused connection, a DNS miss, a sleeping host — all the same answer."""
        self._raise_on_open(transport.urllib_error.URLError("connection refused"))
        for fetch in (transport.fetch_health,
                      lambda p: transport.fetch_since(p, 0),
                      lambda p: transport.fetch_bytes_since(p, 0)):
            with self.assertRaises(transport.Unreachable) as caught:
                fetch(self.peer)
            self.assertIn("not a job failure", str(caught.exception),
                          "the message must say so; federation's callers quote it")

    def test_a_socket_timeout_is_unreachable(self):
        self._raise_on_open(socket.timeout("timed out"))
        with self.assertRaises(transport.Unreachable):
            transport.fetch_health(self.peer)

    def test_an_os_error_is_unreachable(self):
        """A reset or a vanished interface is an absence too, not a verdict about a job."""
        self._raise_on_open(OSError("network is unreachable"))
        with self.assertRaises(transport.Unreachable):
            transport.fetch_health(self.peer)

    def test_a_401_is_unauthorized_and_NOT_unreachable(self):
        """The one case that must NOT be swallowed as an absence.

        401/403 is the far end DECIDING — a removed line in admitted-peers, or a rotated token.
        Retrying does not fix it, and a human has to see it, so it must not look like a closed
        lid.
        """
        self._raise_on_open(transport.urllib_error.HTTPError(
            "http://x", 401, "Unauthorized", {}, None))
        with self.assertRaises(transport.Unauthorized):
            transport.fetch_health(self.peer)
        self.assertFalse(issubclass(transport.Unauthorized, transport.Unreachable),
                         "Unauthorized must not be catchable as Unreachable, or a rotated "
                         "token would be retried forever as if it were a sleeping host")

    def test_a_peer_url_with_no_host_is_refused_not_treated_as_an_absence(self):
        """A malformed peer RECORD is a configuration error, so it must not look like a sleep.

        `BindRefused`, not `Unreachable`: retrying will never fix `url: "http://"`, and a
        polling loop that treats it as an absence would hide it forever behind "peer offline".
        """
        with self.assertRaises(transport.BindRefused):
            transport._resolve_peer_host("")

    def test_an_unresolvable_host_IS_an_absence(self):
        """The other side of that line, and the docstring is explicit about why.

        DNS not answering yet, or a peer that is simply off, is an absence — never a job
        failure. Same function, opposite class, one character of difference in the peer record.
        """
        with self.assertRaises(transport.Unreachable):
            transport._resolve_peer_host("no-such-host.invalid")

    def test_a_peer_that_answers_200_with_garbage_is_a_protocol_error(self):
        """Neither an absence nor a rejection: the peer is THERE and answering wrongly.

        Laundering this into `Unreachable` would make a broken peer look like a sleeping one
        and get retried forever; into `Unauthorized` would send someone to check their token.
        `TransportError` says what it is.
        """
        class _Resp(object):
            def __init__(self, body):
                self._body = body
                self.headers = {transport.FINGERPRINT_HEADER: "SHA256:" + "a" * 43}   # it says who it is

            def read(self):
                return self._body

            def close(self):
                pass

            def getcode(self):
                return 200

        for body in (b"<html>not json</html>", b"[1, 2, 3]"):
            transport._test_open = lambda *a, **k: _Resp(body)
            with self.assertRaises(transport.TransportError) as caught:
                transport.fetch_health(self.peer)
            self.assertNotIsInstance(caught.exception, transport.Unreachable)
            self.assertNotIsInstance(caught.exception, transport.Unauthorized)

    def test_a_5xx_is_unreachable_because_it_is_indistinguishable_from_an_absence(self):
        """A proxy's 502 and a sleeping laptop look identical from here, so they answer alike."""
        self._raise_on_open(transport.urllib_error.HTTPError(
            "http://x", 502, "Bad Gateway", {}, None))
        with self.assertRaises(transport.Unreachable):
            transport.fetch_health(self.peer)


class FetchJobBodyTest(unittest.TestCase):
    """`fetch_job_body` — the remote runner's side of `GET /api/job-bodies/<digest>`.

    Security review R2 / review C6: the cap is enforced on the bytes actually READ, streaming — at most
    cap+1 are ever pulled off the socket — and not only on a `Content-Length` the server chose.
    """

    DIGEST = "ab" * 32

    # The scratch state home and urlopen restore, shared without inheriting its tests.
    setUp = NetworkFailuresMapToUnreachableTest.setUp
    tearDown = NetworkFailuresMapToUnreachableTest.tearDown
    _raise_on_open = NetworkFailuresMapToUnreachableTest._raise_on_open

    class _Resp(object):
        def __init__(self, body, headers=None, status=200):
            self._body = body
            self._pos = 0
            self.requested = 0
            self.headers = dict({transport.FINGERPRINT_HEADER: "SHA256:" + "a" * 43}, **dict(headers or {}))
            self.status = status

        def read(self, n=-1):
            if n is None or n < 0:
                raise AssertionError("the body was read without a bound")
            self.requested += n
            chunk = self._body[self._pos:self._pos + n]
            self._pos += len(chunk)
            return chunk

        def close(self):
            pass

        def getcode(self):
            return self.status

    def serve(self, resp, seen=None):
        def opener(req, timeout=None):
            if seen is not None:
                seen.append(req)
            return resp
        transport._test_open = opener

    def test_a_body_is_fetched_with_the_bearer_from_the_job_bodies_route(self):
        seen = []
        self.serve(self._Resp(b'["a"]'), seen)
        self.assertEqual(b'["a"]', transport.fetch_job_body(self.peer, self.DIGEST, 1024))
        self.assertEqual(1, len(seen))
        self.assertTrue(seen[0].full_url.endswith("/api/job-bodies/" + self.DIGEST))
        self.assertEqual("GET", seen[0].get_method())
        self.assertTrue(seen[0].get_header("Authorization").startswith("Bearer "))

    def test_a_body_over_the_cap_is_refused_after_reading_at_most_cap_plus_one(self):
        cap = 1000
        resp = self._Resp(b"x" * (cap * 10))
        self.serve(resp)
        with self.assertRaises(transport.BodyOverCap):
            transport.fetch_job_body(self.peer, self.DIGEST, cap)
        self.assertLessEqual(resp._pos, cap + 1, "never read the whole oversized body")

    def test_a_lying_content_length_does_not_bypass_the_cap(self):
        cap = 1000
        resp = self._Resp(b"x" * (cap + 50), headers={"Content-Length": "10"})
        self.serve(resp)
        with self.assertRaises(transport.BodyOverCap):
            transport.fetch_job_body(self.peer, self.DIGEST, cap)

    def test_a_declared_length_over_the_cap_is_refused_before_reading(self):
        resp = self._Resp(b"x" * 10, headers={"Content-Length": str(10 ** 9)})
        self.serve(resp)
        with self.assertRaises(transport.BodyOverCap):
            transport.fetch_job_body(self.peer, self.DIGEST, 1000)
        self.assertEqual(0, resp._pos)

    def test_a_404_is_body_missing(self):
        self._raise_on_open(transport.urllib_error.HTTPError(
            "http://x", 404, "Not Found", {}, None))
        with self.assertRaises(transport.BodyMissing):
            transport.fetch_job_body(self.peer, self.DIGEST, 1000)

    def test_a_401_is_still_unauthorized_and_an_outage_still_unreachable(self):
        self._raise_on_open(transport.urllib_error.HTTPError(
            "http://x", 401, "Unauthorized", {}, None))
        with self.assertRaises(transport.Unauthorized):
            transport.fetch_job_body(self.peer, self.DIGEST, 1000)
        self._raise_on_open(transport.urllib_error.URLError("refused"))
        with self.assertRaises(transport.Unreachable):
            transport.fetch_job_body(self.peer, self.DIGEST, 1000)

    def test_a_digest_that_is_not_64_hex_never_reaches_the_network(self):
        self._raise_on_open(AssertionError("a bad digest reached urlopen"))
        for bad in ("../../etc/passwd", "AB" * 32, "ab" * 31, ""):
            with self.assertRaises(ValueError, msg=bad):
                transport.fetch_job_body(self.peer, bad, 1000)


class BearerNeverFollowsARedirectTest(unittest.TestCase):
    """Security review R1 on gb shard: urllib follows a 3xx with every header, Authorization included, and the
    target never passes peer_url. Every bearer call goes through _open_no_redirect, which follows none."""

    def serve(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def test_a_302_is_refused_and_the_bearer_goes_nowhere_else(self):
        seen = []

        class Target(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        target = self.serve(Target)

        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:%d/steal" % target.server_address[1])
                self.end_headers()

            def log_message(self, *a):
                pass
        first = self.serve(Redirect)
        self.assertIsNone(transport._test_open, "a test hook left behind by another test")
        req = transport.urllib_request.Request("http://127.0.0.1:%d/api/bus" % first.server_address[1])
        req.add_header("Authorization", "Bearer not-a-real-token")
        with mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"}):
            with self.assertRaises(transport.urllib_error.HTTPError) as caught:
                transport._open_no_redirect(req, 5)
        caught.exception.close()
        self.assertEqual(302, caught.exception.code)
        self.assertEqual([], seen, "the redirect target was called")
        # and a 3xx is a protocol mismatch, never an absence or a refusal
        err = transport._http_error(transport.urllib_error.HTTPError("http://x/", 302, "Found", {}, None), "http://x/")
        self.assertNotIsInstance(err, (transport.Unreachable, transport.Unauthorized))
        self.assertIsInstance(err, transport.TransportError)

    def test_every_bearer_call_uses_it(self):
        with open(transport.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(0, src.count("urlopen("), "transport never calls urlopen: every bearer call opens without redirects")
        self.assertEqual(6, src.count("resp = _open_no_redirect(req, timeout_s)"))   # + fetch_remote_text

    # EVERY SITE IN THE MONOREPO THAT TOUCHES urllib'S OPENER API, by (file, outermost function or <module>), and
    # what it is allowed to be (the security review F1 on d398a007 and notes 1, 2 and 7 on 66a4e01f). A reference is any use of
    # the name: a call, an attribute, an import or its alias, a functools.partial, or the name as a string, so an
    # alias (`urlopen as fetch`) or a hand-built OpenerDirector is a NEW SITE and fails until it is listed here.
    #   bearer-http   sends a bearer over plain http: every build_opener in it gets a handler whose
    #                 redirect_request returns None AND ProxyHandler({}) (an env proxy would see the token in
    #                 clear), and it references no urlopen.
    #   bearer-https  sends a bearer over https to a fixed host (GitHub): a no-redirect handler, no urlopen. An env
    #                 proxy only ever sees a CONNECT tunnel there, so the operator's proxy stays usable.
    #   handler       defines a no-redirect handler class and nothing else.
    #   no-bearer     sends no credential header: the scope, and the file's module level, never name
    #                 Authorization in any letter case, and it builds no opener.
    #   selftest      a stemd selftest part: loopback to its own server in a temp state home, named one by one.
    OPENER_SITES = {
        ("brainstem/bin/_stem.py", "post_json"): "no-bearer",                 # the webhook notifier: no header
        ("brainstem/bin/_stem_answersig.py", "_opener"): "bearer-https",      # the well-known fetch, TLS verified
        ("brainstem/bin/_stem_boardfeed.py", "<module>"): "bearer-http",      # _NoRedirect + the module _OPENER
        ("brainstem/bin/stem-answer-sign", "<module>"): "handler",
        ("brainstem/bin/stem-answer-sign", "main"): "bearer-http",
        ("brainstem/bin/stem-notify", "send_sms"): "no-bearer",               # voip.ms: https, credentials in the query
        ("brainstem/bin/stem-notify", "voipms_call"): "no-bearer",
        ("brainstem/bin/stem-notify", "voipms_send"): "no-bearer",
        ("brainstem/bin/stem-notify", "_selftest"): "selftest",               # names the seam's parameter
        ("brainstem/bin/stemd", "_selftest_home"): "selftest",
        ("brainstem/bin/stemd", "_selftest_part_http"): "selftest",
        ("brainstem/bin/stemd", "_selftest_part_rest"): "selftest",
        ("brainstem/bin/stemd", "_selftest_loopback_only"): "selftest",   # its own subprocess daemon, scratch state
        ("brainstem/examples/client/answer_ask.py", "<module>"): "handler",
        ("brainstem/examples/client/answer_ask.py", "main"): "bearer-http",
        ("brainstem/examples/client/live_feed.py", "<module>"): "handler",
        ("brainstem/examples/client/live_feed.py", "follow"): "bearer-http",
        ("brainstem/examples/client/sessions_and_asks.py", "<module>"): "handler",
        ("brainstem/examples/client/sessions_and_asks.py", "get"): "bearer-http",
        ("brainstem/tools/monorepo/fleetcount.py", "fleet"): "no-bearer",
        ("brainstem/tools/surface_free_test.py", "get_json"): "selftest",     # loopback to its own stemd, scratch state
        ("galaxy-brain/galaxybrain/actions_runners.py", "_https_fetch"): "no-bearer",
        ("galaxy-brain/galaxybrain/actions_runners.py", "urllib_transport"): "bearer-https",   # the GitHub token
        ("galaxy-brain/galaxybrain/transport.py", "<module>"): "handler",
        ("galaxy-brain/galaxybrain/transport.py", "_open_no_redirect"): "bearer-http",
        ("galaxy-brain/tools/gbd_win_job.py", "<module>"): "handler",
        ("galaxy-brain/tools/gbd_win_job.py", "call"): "bearer-http",
        ("tools/console_win_check.py", "get"): "no-bearer",
        ("tools/eye_capture_contract.py", "fetch"): "no-bearer",      # fixture capture: loopback to its own scratch stemd
        ("tools/eye_capture_contract.py", "sse"): "no-bearer",
        ("tools/eye_capture_legacy7431.py", "<module>"): "no-bearer",
        ("tools/eye_capture_legacy7431.py", "get"): "no-bearer",
        ("tools/keystrokes.py", "build_remote"): "no-bearer",
        ("tools/keystrokes.py", "federation_row"): "no-bearer",
        ("tools/monorepo/fleetcount.py", "fleet"): "no-bearer",
        ("tools/psmux_send_probe.py", "http"): "no-bearer",
    }

    def test_every_opener_site_in_the_monorepo_is_listed_and_keeps_its_rule(self):
        """Replaces the by-name tripwire: the whole monorepo is walked (minus tests, vendored and build dirs), every
        reference to urlopen / build_opener / OpenerDirector / install_opener / HTTPRedirectHandler must belong to
        a site in OPENER_SITES, every listed site must still exist, and each keeps its kind's rule above.

        WHAT IT DOES NOT SEE (the reviewer B2 on d320e301): it covers urllib only. A sender on http.client or a raw
        socket is outside it (stemd's federation fetch is one; they carry their own redirect rules), and the
        header rule is per scope: a Request built with Authorization in one function and opened by a listed
        no-bearer site in another passes. It forces every NEW urllib opener use to be listed and reviewed; it
        is not a proof that no bearer leaves through urllib."""
        import ast
        gb = os.path.dirname(os.path.dirname(os.path.abspath(transport.__file__)))
        mono = os.path.dirname(gb)
        if not os.path.isdir(os.path.join(mono, "brainstem")):
            self.skipTest("not the monorepo checkout")
        names = {"urlopen", "build_opener", "OpenerDirector", "install_opener", "HTTPRedirectHandler",
                 "urlretrieve", "URLopener", "FancyURLopener"}           # the last three: the security review's N3 on 812c99de
        skip_dirs = {".git", "node_modules", "__pycache__", "tests", "test", ".venv", "venv", "dist", "build"}
        files = []
        for base, dirs, fnames in os.walk(mono):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            for name in fnames:
                path = os.path.join(base, name)
                if os.path.islink(path) or not os.path.isfile(path):
                    continue
                if not name.endswith(".py"):
                    if "." in name:
                        continue
                    with open(path, "rb") as f:
                        first = f.readline()
                    if not (first.startswith(b"#!") and b"python" in first):
                        continue
                files.append(path)

        def is_auth(node):
            """A credential header name, in any letter case: Authorization and Cookie (the security review N2 on 812c99de),
            Proxy-Authorization and X-Api-Key (the reviewer, via the security review)."""
            return isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and node.value.strip().lower() in ("authorization", "cookie", "proxy-authorization", "x-api-key")

        def safe_handlers(tree):
            """Names of classes in the file that subclass HTTPRedirectHandler and whose redirect_request does
            nothing but return None: a class merely CALLED NoRedirect is not one."""
            out = set()
            for c in ast.walk(tree):
                if not isinstance(c, ast.ClassDef):
                    continue
                if not any((getattr(b, "attr", None) or getattr(b, "id", None)) == "HTTPRedirectHandler" for b in c.bases):
                    continue
                for m in c.body:
                    if isinstance(m, ast.FunctionDef) and m.name == "redirect_request":
                        body = [x for x in m.body if not (isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant))]
                        if len(body) == 1 and isinstance(body[0], ast.Return) and \
                                (body[0].value is None or (isinstance(body[0].value, ast.Constant) and body[0].value.value is None)):
                            out.add(c.name)
            return out

        def arg_name(a):
            a = a.func if isinstance(a, ast.Call) else a
            return getattr(a, "id", None) or getattr(a, "attr", None)

        def no_proxy(a):
            return isinstance(a, ast.Call) and arg_name(a) == "ProxyHandler" and len(a.args) == 1 \
                and isinstance(a.args[0], ast.Dict) and not a.args[0].keys and not a.keywords

        seen, problems = set(), []
        for path in files:
            with open(path, "rb") as f:
                raw = f.read()
            if not any(n.encode() in raw for n in names):
                continue
            # a file that mentions the API but is not UTF-8 fails rather than being skipped (N4)
            text = raw.decode("utf-8")
            if not any(n in text for n in names):
                continue
            rel = os.path.relpath(path, mono).replace(os.sep, "/")
            tree = ast.parse(text, path)
            handlers = safe_handlers(tree)
            # one definition per safe handler name: a later class of the same name would shadow it (N2)
            defs = [c.name for c in ast.walk(tree) if isinstance(c, ast.ClassDef)]
            for h in sorted(handlers):
                if defs.count(h) > 1:
                    problems.append("%s: %s is defined %d times; a later one can shadow the safe one"
                                    % (rel, h, defs.count(h)))
            # a BEARER FILE names a credential header anywhere: every opener site in it is held to that (B2)
            bearer_file = any(is_auth(n) for n in ast.walk(tree))
            safe_bases = {id(b) for c in ast.walk(tree) if isinstance(c, ast.ClassDef) and c.name in handlers
                          for b in c.bases}
            module_auth = any(is_auth(n) for st in tree.body if not isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                              for n in ast.walk(st))
            scopes = {}                                   # outermost scope -> its nodes
            for st in tree.body:
                key = st.name if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) else "<module>"
                scopes.setdefault(key, []).extend(ast.walk(st))
            for scope, nodes in scopes.items():
                refs = set()
                for n in nodes:
                    hit = (n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute)
                           else n.name if isinstance(n, ast.alias) else
                           n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None)
                    if hit in names:
                        refs.add(hit)
                if not refs:
                    continue
                site = (rel, scope)
                kind = self.OPENER_SITES.get(site)
                if kind is None:
                    problems.append("%s %s(): an unlisted opener site (%s)" % (rel, scope, ", ".join(sorted(refs))))
                    continue
                seen.add(site)
                openers = [n for n in nodes if isinstance(n, ast.Call) and arg_name(n) == "build_opener"]
                if kind != "selftest":
                    if any(isinstance(n, ast.Attribute) and n.attr == "add_handler" for n in nodes):
                        problems.append("%s %s(): add_handler can put a redirect handler back" % (rel, scope))
                    stray = [n for n in nodes if isinstance(n, (ast.Name, ast.Attribute))
                             and (getattr(n, "id", None) or getattr(n, "attr", None)) == "HTTPRedirectHandler"
                             and id(n) not in safe_bases]
                    if stray:
                        problems.append("%s:%d: HTTPRedirectHandler outside a safe handler's bases"
                                        % (rel, stray[0].lineno))
                if kind.startswith("bearer-"):
                    if "urlopen" in refs or "install_opener" in refs or "OpenerDirector" in refs:
                        problems.append("%s %s(): a bearer site may only use build_opener" % (rel, scope))
                    if not openers:
                        problems.append("%s %s(): a bearer site builds no opener" % (rel, scope))
                    for call in openers:
                        allowed = [a for a in call.args if arg_name(a) in handlers or no_proxy(a)
                                   or (isinstance(a, ast.Call) and arg_name(a) == "HTTPSHandler")]
                        if len(allowed) != len(call.args) or call.keywords:
                            problems.append("%s:%d: a bearer opener takes only the safe handler, ProxyHandler({}) "
                                            "and HTTPSHandler" % (rel, call.lineno))
                        if not any(arg_name(a) in handlers for a in call.args):
                            problems.append("%s:%d: build_opener without a handler whose redirect_request returns None"
                                            % (rel, call.lineno))
                        if kind == "bearer-http" and not any(no_proxy(a) for a in call.args):
                            problems.append("%s:%d: a bearer over http without ProxyHandler({})" % (rel, call.lineno))
                elif kind == "handler":
                    if refs - {"HTTPRedirectHandler"}:
                        problems.append("%s %s(): a handler site uses %s" % (rel, scope, sorted(refs)))
                elif kind == "no-bearer":
                    if openers:
                        problems.append("%s %s(): builds an opener; list it as a bearer site" % (rel, scope))
                    if module_auth or any(is_auth(n) for n in nodes):
                        problems.append("%s %s(): names a credential header but is listed as no-bearer" % (rel, scope))
                    # in a bearer file a no-bearer site must not be ABLE to carry a header: no Request at all, so
                    # what it opens is a bare URL (B2; actions_runners._https_fetch follows GitHub's release redirect)
                    if bearer_file and any((getattr(n, "id", None) or getattr(n, "attr", None)) == "Request"
                                           for n in nodes if isinstance(n, (ast.Name, ast.Attribute))):
                        problems.append("%s %s(): a no-bearer site in a file that builds a credential header "
                                        "builds a Request" % (rel, scope))
        stale = sorted(set(self.OPENER_SITES) - seen)
        self.assertEqual([], sorted(set(problems)))
        self.assertEqual([], stale, "listed sites that no longer touch the opener API: remove them")

    def test_the_bearer_opener_holds_only_the_no_redirect_handler_and_no_proxy(self):
        """At run time, not by reading the source: the opener transport sends every bearer through redirects with
        nothing but _NoRedirect and reaches no proxy, even with http_proxy set."""
        built = []
        real = transport.urllib_request.build_opener

        def spy(*handlers):
            opener = real(*handlers)
            built.append(opener)
            return opener
        with mock.patch.object(transport.urllib_request, "build_opener", spy), \
                mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}):
            req = transport.urllib_request.Request("http://127.0.0.1:9/x")
            with self.assertRaises(OSError):
                transport._open_no_redirect(req, 2)
        self.assertEqual(1, len(built))
        redirects = [h for h in built[0].handlers if isinstance(h, transport.urllib_request.HTTPRedirectHandler)]
        self.assertEqual([transport._NoRedirect], [type(h) for h in redirects])
        # ProxyHandler({}) registers no method, so the opener drops it; the default one would carry http_proxy
        proxies = [h.proxies for h in built[0].handlers if isinstance(h, transport.urllib_request.ProxyHandler)]
        self.assertEqual([], proxies, "no handler that would send the request to an env proxy")

    def test_a_wrapped_urlopen_does_not_turn_redirects_back_on(self):
        # the reviewer n3: the old seam returned urlopen itself whenever it was not the stdlib function
        followed = []

        def wrapper(*a, **k):
            followed.append(a)
            raise AssertionError("urlopen was consulted")
        with mock.patch.object(transport.urllib_request, "urlopen", wrapper), \
                mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"}):
            req = transport.urllib_request.Request("http://127.0.0.1:9/x")
            with self.assertRaises(OSError):            # the real opener, refused at the closed port
                transport._open_no_redirect(req, 2)
        self.assertEqual([], followed)

    def test_a_job_id_with_a_trailing_newline_is_refused_before_any_request(self):
        # the security review N3: `$` matches before a final newline; fullmatch does not
        with mock.patch.object(transport, "_test_open", side_effect=AssertionError("network")):
            with self.assertRaises(transport.TransportError):
                transport.fetch_job_log({"host": "127.0.0.1"}, "20261206-123456-abcdef\n")


class HttpErrorCloseIsBestEffortTest(unittest.TestCase):
    """`_http_error` must map the status even when closing the response raises.

    THIS IS THE ENVIRONMENT-INDEPENDENT HALF of a bug that only CI could see. On Python 3.8 an
    `HTTPError` carrying no file object raises `KeyError: 'file'` from `tempfile.__getattr__`
    when closed; on 3.12 and 3.14 it closes silently. The suite was green on every developer
    machine and red on the interpreter this project declares as its floor.

    Reproducing it by interpreter version would put the ruler back in the environment — the
    test would pass on 3.14 for the wrong reason and only ever really run on one CI leg. So the
    failure is injected instead: a stand-in whose `close()` raises. That runs the same
    assertion on every interpreter, and it fails on all of them if the `except` narrows again.
    """

    class _ExplodingClose(Exception):
        """Shaped like an HTTPError: has a code, and a close() that raises."""

        def __init__(self, code, to_raise):
            Exception.__init__(self, "HTTP Error %s" % code)
            self.code = code
            self._to_raise = to_raise

        def close(self):
            raise self._to_raise

    def test_the_status_is_mapped_even_when_close_raises(self):
        for raised in (KeyError("file"), AttributeError("fp"), OSError("already closed")):
            for code, expected in ((401, transport.Unauthorized),
                                   (403, transport.Unauthorized),
                                   (503, transport.Unreachable),
                                   (429, transport.Unreachable)):
                exc = self._ExplodingClose(code, raised)
                mapped = transport._http_error(exc, "http://127.0.0.1:8787/api/health")
                self.assertIsInstance(
                    mapped, expected,
                    "%s from close() changed how HTTP %d is classified" % (
                        type(raised).__name__, code))

    def test_an_unmapped_status_is_still_a_bare_TransportError_when_close_raises(self):
        """A 404 must not be laundered into unreachable just because closing failed."""
        exc = self._ExplodingClose(404, KeyError("file"))
        mapped = transport._http_error(exc, "http://127.0.0.1:8787/api/bus")
        self.assertIsInstance(mapped, transport.TransportError)
        self.assertNotIsInstance(mapped, transport.Unreachable)
        self.assertNotIsInstance(mapped, transport.Unauthorized)



class LoopbackTrustHardeningTest(_StateCase):
    """Security review R2 on c1763b5: `loopback-trusted` counts only as a regular file (judged by lstat,
    not through a symlink), owned by this uid, and not group- or world-writable. Anything else
    is ignored with a reason, and the read never raises."""

    def make(self, mode=0o600):
        path = transport.loopback_trust_path()
        open(path, "w").close()
        os.chmod(path, mode)
        # Windows: make it private the way gb's own state is (restrict_windows_acl protects the file
        # and its parent, as `gb identity` does for ~/.fabric). A bare temp dir inherits whatever the
        # machine's TEMP grants, and a file other accounts may write is rightly refused there.
        if os.name == "nt":
            assert proc.restrict_windows_acl(path), "could not make the opt-in private on Windows"
        return path

    def symlink(self, target, link):
        # Windows refuses os.symlink without the create-symlink privilege (WinError 1314): the
        # refusal under test cannot be set up there, so the test is skipped, by name, not failed.
        try:
            os.symlink(target, link)
        except OSError as exc:
            if os.name == "nt":
                self.skipTest("no symlink privilege on this Windows account: %s" % exc)
            raise

    def test_absent_is_the_default(self):
        self.assertEqual((False, "absent"), transport.loopback_trust_status())
        self.assertFalse(transport.loopback_trusted())

    def test_a_private_regular_file_owned_by_this_uid_is_honoured(self):
        for mode in (0o600, 0o644, 0o400):
            path = self.make(mode)
            status = transport.loopback_trust_status()
            if status != (True, ""):           # one line, so the Windows job's why= carries the evidence
                self.fail("refused %r at %s; %s" % (status, oct(mode), transport.winacl.describe(path)
                                                    if os.name == "nt" else ""))
            self.assertTrue(transport.loopback_trusted())

    def test_a_live_symlink_to_a_good_file_is_refused(self):
        target = os.path.join(self.tmp, "target")
        open(target, "w").close()
        os.chmod(target, 0o600)
        self.symlink(target, transport.loopback_trust_path())
        self.assertEqual((False, "symlink"), transport.loopback_trust_status())
        self.assertFalse(transport.loopback_trusted())

    def test_a_dangling_symlink_is_refused(self):
        self.symlink(os.path.join(self.tmp, "nowhere"), transport.loopback_trust_path())
        self.assertEqual((False, "symlink"), transport.loopback_trust_status())

    def test_a_directory_is_refused(self):
        os.mkdir(transport.loopback_trust_path())
        self.assertEqual((False, "not-a-regular-file"), transport.loopback_trust_status())

    @unittest.skipIf(os.name == "nt", "POSIX mode bits; the Windows twin is WindowsLoopbackTrustTest")
    def test_group_or_world_writable_is_refused(self):
        for mode in (0o620, 0o602, 0o666, 0o664):
            self.make(mode)
            self.assertEqual((False, "group-or-world-writable"),
                             transport.loopback_trust_status(), oct(mode))
            self.assertFalse(transport.loopback_trusted())

    @unittest.skipIf(os.name == "nt", "POSIX uid; the Windows twin is WindowsLoopbackTrustTest")
    def test_another_owner_is_refused(self):
        self.make(0o600)
        real = os.lstat

        class _Other(object):
            def __init__(self, st):
                self.st_mode, self.st_uid = st.st_mode, st.st_uid + 1

        with mock.patch.object(transport.os, "lstat", lambda p: _Other(real(p))):
            self.assertEqual((False, "wrong-owner"), transport.loopback_trust_status())
            self.assertFalse(transport.loopback_trusted())

    def test_an_unreadable_state_never_raises(self):
        with mock.patch.object(transport.os, "lstat", side_effect=PermissionError("no")):
            self.assertEqual((False, "unreadable"), transport.loopback_trust_status())
            self.assertFalse(transport.loopback_trusted())


ME, OTHER = "S-1-5-21-1-2-3-1001", "S-1-5-21-1-2-3-1002"


class WindowsLoopbackTrustTest(_StateCase):
    """The Windows twin of the owner and write tests: on Windows `loopback_trust_status` reads
    the file's ACL (`winacl`), because lstat reports 0o666 and no uid there (the real Windows
    suite run at gb 9493f1b refused every opt-in). The rule runs on every OS through a reader
    seam; the live read runs on Windows only."""

    def status(self, triple):
        path = transport.loopback_trust_path()
        open(path, "w").close()
        with mock.patch.object(transport.os, "name", "nt"), \
                mock.patch.object(transport.winacl, "read", lambda p: triple):
            return transport.loopback_trust_status()

    def test_owned_by_me_and_written_only_by_me_and_the_machine_is_honoured(self):
        aces = [(0, 0, ME, 0x1F01FF), (0, 0, "S-1-5-18", 0x1F01FF), (0, 0, "S-1-5-32-544", 0x1F01FF),
                (0, 0, "S-1-5-32-545", 0x1200A9)]              # Users may READ
        self.assertEqual((True, ""), self.status((ME, ME, aces)))
        self.assertEqual((True, ""), self.status((ME, "S-1-5-32-544", aces)))   # elevated creator

    def test_another_owner_is_refused(self):
        self.assertEqual((False, "wrong-owner"), self.status((ME, OTHER, [(0, 0, ME, 0x1F01FF)])))

    def test_anyone_else_with_a_write_right_is_refused(self):
        for sid, mask in (("S-1-1-0", 0x2), ("S-1-5-32-545", 0x40000000), ("S-1-5-11", 0x10000000),
                          (OTHER, 0x4), (OTHER, 0x40000)):
            self.assertEqual((False, "group-or-world-writable"),
                             self.status((ME, ME, [(0, 0, ME, 0x1F01FF), (0, 0, sid, mask)])), (sid, mask))

    def test_a_null_dacl_is_writable_by_everyone(self):
        self.assertEqual((False, "group-or-world-writable"), self.status((ME, ME, None)))

    def test_deny_and_inherit_only_entries_do_not_count(self):
        aces = [(0, 0, ME, 0x1F01FF), (1, 0, "S-1-1-0", 0x2), (0, 0x8, "S-1-5-32-545", 0x40000000)]
        self.assertEqual((True, ""), self.status((ME, ME, aces)))

    def test_an_object_allow_entry_fails_closed(self):
        # ACCESS_ALLOWED_OBJECT (0x5) and its callback form (0xB): a mask this rule does not parse
        for t in (0x5, 0xB):
            self.assertEqual((False, "unreadable"),
                             self.status((ME, ME, [(0, 0, ME, 0x1F01FF), (t, 0, "", 0)])), hex(t))
            # inherit-only: it does not apply to the file itself
            self.assertEqual((True, ""),
                             self.status((ME, ME, [(0, 0, ME, 0x1F01FF), (t, 0x8, "", 0)])), hex(t))

    def test_describe_masks_accounts_and_names_the_rule(self):
        aces = [(0, 0, ME, 0x1F01FF), (0, 0, OTHER, 0x2), (0, 0, "S-1-5-18", 0x1F01FF)]
        text = transport.winacl.describe("x", reader=lambda p: (ME, ME, aces))
        self.assertNotIn(ME, text)
        self.assertNotIn(OTHER, text)
        self.assertIn("<me>", text)
        self.assertIn("<account>", text)
        self.assertIn("S-1-5-18", text)
        self.assertIn("group-or-world-writable", text)

        def boom(p):
            raise OSError(5, "denied")
        self.assertIn("read failed: OSError", transport.winacl.describe("x", reader=boom))

    def test_an_unreadable_acl_refuses(self):
        def boom(p):
            raise OSError(5, "denied")
        path = transport.loopback_trust_path()
        open(path, "w").close()
        with mock.patch.object(transport.os, "name", "nt"), \
                mock.patch.object(transport.winacl, "read", boom):
            self.assertEqual((False, "unreadable"), transport.loopback_trust_status())

    def test_symlink_and_directory_are_still_judged_first(self):
        os.mkdir(transport.loopback_trust_path())
        with mock.patch.object(transport.os, "name", "nt"), \
                mock.patch.object(transport.winacl, "read", lambda p: (ME, ME, [])):
            self.assertEqual((False, "not-a-regular-file"), transport.loopback_trust_status())

    @unittest.skipUnless(os.name == "nt", "the live ACL read is Windows only")
    def test_a_file_this_user_just_made_is_honoured_live(self):
        path = transport.loopback_trust_path()
        open(path, "w").close()
        self.assertTrue(proc.restrict_windows_acl(path), "restrict_windows_acl failed")
        status = transport.loopback_trust_status()
        if status != (True, ""):               # one line, so the job's why= carries the evidence
            self.fail("refused %r; %s" % (status, transport.winacl.describe(path)))


if __name__ == "__main__":
    unittest.main()
