"""Per-node credentials (auto-join R1) — DESIGN-2026-10-29-fleet-auto-join §1 and §7 (M1).

What these pin, each one mutation-checked when it was written:

* authorization is the AND of `peer-tokens` and `admitted-peers`, both read per request, so
  deleting either line refuses the next request with no restart;
* a tombstoned hash is refused as `revoked`, even if a stale copy is still in `peer-tokens`;
* every field of a `peer-tokens` line is validated before it can match (M-3) — a name with a
  space or `=` never reaches the file, and a hand-injected `role=conductor` never matches;
* the shared token gets today's rights only while `legacy-token-ok` exists, never on a route
  added after M1 (M-5), and after switch-off a 401 plus `legacy-auth-refused` (M-6);
* a runner credential reads `/api/health` and `/api/bus` and nothing else;
* `gb peer-token create` and `gb revoke` print, log and emit no secret (M-1).

Everything runs inside a `mkdtemp()` state home and binds nothing.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock
from importlib.machinery import SourceFileLoader

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import api, federation, transport  # noqa: E402

FP_A = "SHA256:" + "A" * 43
FP_B = "SHA256:" + "B" * 43
SECRET_A = "a1" * 32
SECRET_B = "b2" * 32


def sha(secret):
    return "sha256:" + hashlib.sha256(secret.encode("utf-8")).hexdigest()


class _Handler(api.RunnerHandler):
    """No socket: asks `do_GET` the question a LAN peer would, and records the answer."""

    def __init__(self, peer, path, headers=None):
        self.client_address = (peer, 41234)
        self.headers = dict(headers or {})
        self.ctx = api.Context(name="node")
        self.path = path
        self.answers = []

    def _json(self, payload, status=200, headers=None):
        self.answers.append((status, payload, headers or []))

    def _query(self):
        return {}


class PeerTokenCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-peertok-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS", "CC_COCKPIT_STATE",
                "FABRIC_AGENT_CREDENTIALS", "GB_CONDUCTOR", "FABRIC_CONDUCTOR")
        saved = dict((k, os.environ.get(k)) for k in keys)

        def restore():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.addCleanup(restore)
        for key in ("GB_STATE", "FABRIC_STATE"):
            os.environ[key] = self.tmp
        for key in ("GB_BUS", "FABRIC_BUS"):
            os.environ[key] = os.path.join(self.tmp, "events.jsonl")
        for key in ("CC_COCKPIT_STATE", "GB_CONDUCTOR", "FABRIC_CONDUCTOR"):
            os.environ.pop(key, None)
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "credentials.json")
        api._EVENT_LAST.clear()
        transport._stats_pending["peers"].clear()
        transport._stats_pending["legacy"].clear()
        transport._stats_pending["legacy_loopback"].clear()

    # -- helpers --------------------------------------------------------------

    def admit(self, fp, name):
        with open(transport.admitted_path(), "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (fp, name))

    def get(self, path, secret=None, peer="192.0.2.50"):
        headers = {"Authorization": "Bearer %s" % secret} if secret else {}
        handler = _Handler(peer, path, headers)
        handler.do_GET()
        return handler.answers[0][0]

    def events(self):
        try:
            with open(os.environ["GB_BUS"], "r", encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []

    def bus_text(self):
        try:
            with open(os.environ["GB_BUS"], "r", encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def legacy_on(self):
        open(transport.legacy_switch_path(), "w").close()

    def write_shared_token(self, value="c3" * 32):
        with open(transport.token_path(), "w", encoding="utf-8") as f:
            f.write(value + "\n")
        # Windows: private the way `gb identity` writes it (restrict_windows_acl on the file and its
        # parent). Written bare, the token inherits the scratch dir's ACL, and preflight's check_token
        # rightly FAILS it as "readable outside the current user, SYSTEM, and Administrators", before the
        # legacy-switch logic these tests exercise is reached (the real Windows suite at gb 5330182e).
        if os.name == "nt":
            from galaxybrain import proc
            assert proc.restrict_windows_acl(transport.token_path()), "could not make the token private"
        return value


class AuthorizationIsTheAndOfTwoFiles(PeerTokenCase):

    def setUp(self):
        PeerTokenCase.setUp(self)
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A), role="conductor")

    def test_an_admitted_peer_with_its_credential_is_in(self):
        verdict = transport.resolve_bearer(SECRET_A)
        self.assertTrue(verdict["ok"])
        self.assertEqual(("peer", "pi-1", "conductor", FP_A),
                         (verdict["kind"], verdict["name"], verdict["role"],
                          verdict["fingerprint"]))
        self.assertEqual(200, self.get("/api/jobs", SECRET_A))

    def test_deleting_the_admitted_peers_line_refuses_the_next_request(self):
        self.assertEqual(200, self.get("/api/health", SECRET_A))
        transport.remove(FP_A)
        self.assertEqual(401, self.get("/api/health", SECRET_A))
        self.assertEqual("not-admitted", transport.resolve_bearer(SECRET_A)["reason"])

    def test_deleting_the_peer_tokens_line_refuses_the_next_request(self):
        self.assertEqual(200, self.get("/api/health", SECRET_A))
        with open(transport.peer_tokens_path(), "w", encoding="utf-8") as f:
            f.write("# emptied by hand\n")
        self.assertEqual(401, self.get("/api/health", SECRET_A))

    def test_a_wrong_secret_is_refused_and_the_hash_itself_is_not_a_bearer(self):
        self.assertEqual(401, self.get("/api/health", SECRET_B))
        self.assertEqual(401, self.get("/api/health", sha(SECRET_A)))

    def test_a_success_is_counted_for_the_sunset(self):
        self.get("/api/health", SECRET_A)
        transport.flush_auth_stats(force=True)
        row = transport.read_auth_stats()["peers"]["pi-1"]
        self.assertEqual(1, row["count"])
        self.assertEqual(FP_A, row["fingerprint"])


class TombstonesWin(PeerTokenCase):

    def test_a_revoked_hash_is_refused_even_if_still_in_peer_tokens(self):
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        with open(transport.peer_tokens_path(), encoding="utf-8") as f:
            line = f.read()
        transport.revoke_peer_tokens(FP_A)
        # Put the live line back by hand: the tombstone must still win.
        with open(transport.peer_tokens_path(), "a", encoding="utf-8") as f:
            f.write(line)
        self.assertEqual("revoked", transport.resolve_bearer(SECRET_A)["reason"])
        self.assertEqual(401, self.get("/api/health", SECRET_A))
        refused = [e for e in self.events() if e["state"] == "auth-refused"]
        self.assertEqual(1, len(refused))
        self.assertEqual("revoked", refused[0]["fab"]["reason"])
        self.assertNotIn(SECRET_A, self.bus_text())
        self.assertNotIn(sha(SECRET_A)[7:], self.bus_text())

    def test_accepting_a_new_hash_tombstones_the_old_one(self):
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        transport.accept_peer_token("pi-1", sha(SECRET_B))
        self.assertEqual("revoked", transport.resolve_bearer(SECRET_A)["reason"])
        self.assertTrue(transport.resolve_bearer(SECRET_B)["ok"])
        tombs, _ = transport.read_peer_tokens(tombstones=True)
        self.assertEqual(["replaced"], [t["reason"] for t in tombs])


class LinesAreValidatedBeforeTheyCanMatch(PeerTokenCase):

    def test_a_name_with_a_space_or_equals_never_reaches_the_file(self):
        self.admit(FP_A, "pi-1")
        for bad in ("pi-1 role=conductor", "x=y", "", "a" * 65, "-lead"):
            with self.assertRaises(ValueError, msg=bad):
                transport.accept_peer_token(bad, sha(SECRET_A))
        self.assertFalse(os.path.exists(transport.peer_tokens_path()))

    def test_a_bad_hash_or_role_never_reaches_the_file(self):
        self.admit(FP_A, "pi-1")
        for digest in ("sha256:" + "A" * 64, "sha256:abc", SECRET_A, "md5:" + "0" * 64):
            with self.assertRaises(ValueError, msg=digest):
                transport.accept_peer_token("pi-1", digest)
        with self.assertRaises(ValueError):
            transport.accept_peer_token("pi-1", sha(SECRET_A), role="admin")
        self.assertFalse(os.path.exists(transport.peer_tokens_path()))

    def test_an_unadmitted_name_is_refused(self):
        with self.assertRaises(LookupError):
            transport.accept_peer_token("ghost", sha(SECRET_A))

    def test_a_hand_injected_or_malformed_line_never_matches(self):
        self.admit(FP_A, "pi-1")
        issued = "2026-10-29T00:00:00Z"
        lines = [
            # a seventh field: the injection a space in a name would have produced
            "%s pi-1 x %s role=conductor issued=%s via=join" % (FP_A, sha(SECRET_A), issued),
            # a trailing field appended to a valid runner line, as an escalation attempt
            "%s pi-1 %s role=runner issued=%s via=join role=conductor"
            % (FP_A, sha(SECRET_A), issued),
            "%s pi-1 %s role=admin issued=%s via=join" % (FP_A, sha(SECRET_A), issued),
            "%s pi-1 %s role=runner issued=yesterday via=join" % (FP_A, sha(SECRET_A)),
            "%s pi-1 %s role=runner role=conductor via=join" % (FP_A, sha(SECRET_A)),
            "%s pi-1 %s role=runner issued=%s via=join" % (FP_A, sha(SECRET_A).upper(), issued),
        ]
        with open(transport.peer_tokens_path(), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        entries, malformed = transport.read_peer_tokens()
        self.assertEqual(([], len(lines)), (entries, malformed))
        self.assertFalse(transport.resolve_bearer(SECRET_A)["ok"])
        self.assertEqual(401, self.get("/api/health", SECRET_A))


class TheLegacySwitch(PeerTokenCase):

    def setUp(self):
        PeerTokenCase.setUp(self)
        self.shared = self.write_shared_token()

    def test_while_on_the_shared_token_gets_todays_rights_and_one_event(self):
        self.legacy_on()
        self.assertEqual(200, self.get("/api/sessions", self.shared))
        self.assertEqual(200, self.get("/api/health", self.shared))
        hits = [e for e in self.events() if e["state"] == "legacy-auth"]
        self.assertEqual(1, len(hits), "a legacy hit is an event at most once an hour")
        self.assertNotIn(self.shared, self.bus_text())

    def test_after_switch_off_it_is_a_401_and_an_ask_trigger(self):
        self.assertEqual(401, self.get("/api/health", self.shared))
        refused = [e for e in self.events() if e["state"] == "legacy-auth-refused"]
        self.assertEqual(1, len(refused))
        self.assertEqual("192.0.2.50", refused[0]["fab"]["source_ip"])
        self.assertNotIn(self.shared, self.bus_text())

    def test_a_route_added_after_m1_is_closed_to_the_legacy_token(self):
        self.legacy_on()
        route = api.Route("/api/new-thing", "health", "a post-M1 route")
        self.assertFalse(route.legacy, "a new route must default to legacy=False (M-5)")
        saved = api.ROUTES
        api.ROUTES = saved + (route,)
        self.addCleanup(setattr, api, "ROUTES", saved)
        self.assertEqual(401, self.get("/api/new-thing", self.shared))
        self.admit(FP_A, "falcon")
        transport.accept_peer_token("falcon", sha(SECRET_A), role="conductor")
        self.assertEqual(200, self.get("/api/new-thing", SECRET_A))

    def test_the_table_check_refuses_a_new_route_that_opts_into_legacy(self):
        table = api.ROUTES + (api.Route("/api/new-thing", "health", "note", legacy=True),)
        problems = api.route_table_problems(table)
        self.assertTrue(any("legacy shared token" in p for p in problems), problems)
        for route in api.ROUTES:
            self.assertTrue(route.legacy or route.path not in api.LEGACY_PATHS)
        self.assertEqual([], api.route_table_problems())


class RunnerRole(PeerTokenCase):

    def test_a_runner_credential_reads_health_and_bus_only(self):
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A), role="runner")
        self.assertEqual(200, self.get("/api/health", SECRET_A))
        # /api/bus streams bytes past `_json`, so with no socket it cannot answer 200 here;
        # what matters is that the guard let it through.
        self.assertNotIn(self.get("/api/bus", SECRET_A), (401, 403))
        for path in ("/api/sessions", "/api/jobs", "/events",
                     "/api/sessions/x/stream", "/api/jobs/20260817-120000-aaaaaa/log"):
            self.assertEqual(403, self.get(path, SECRET_A), path)


class AddressReportsAreTheCallersOwn(PeerTokenCase):

    def report(self, fp):
        from galaxybrain import addresses
        return addresses.encode_report({"v": addresses.REPORT_VERSION, "fingerprint": fp,
                                        "addresses": ["192.0.2.60"], "port": 8787})

    def handler_as(self, caller):
        handler = _Handler("192.0.2.50", "/api/bus", {})
        handler._caller = caller
        return handler

    def test_a_peer_cannot_report_another_nodes_address(self):
        peer = {"kind": "peer", "role": "runner", "name": "pi-1", "fingerprint": FP_A}
        verdict = self.handler_as(peer)._foreign_report(self.report(FP_B))
        self.assertIn("another node", verdict)
        refused = [e for e in self.events() if e.get("state") == "address-report-refused"]
        self.assertEqual(1, len(refused))
        self.assertIn(FP_B, json.dumps(refused[0]))

    def test_the_bus_route_applies_it_before_recording(self):
        handler = _Handler("192.0.2.50", "/api/bus",
                           {transport.REPORT_HEADER: self.report(FP_B)})
        handler._caller = {"kind": "peer", "role": "runner", "name": "pi-1",
                           "fingerprint": FP_A}
        headers = dict(handler._take_report())
        self.assertIn("another node", headers[transport.REPORT_RESULT_HEADER])

    def test_its_own_report_and_legacy_callers_pass_through(self):
        peer = {"kind": "peer", "role": "runner", "name": "pi-1", "fingerprint": FP_A}
        self.assertEqual("", self.handler_as(peer)._foreign_report(self.report(FP_A)))
        legacy = {"kind": "legacy", "role": "conductor", "name": ""}
        self.assertEqual("", self.handler_as(legacy)._foreign_report(self.report(FP_B)))


class OutboundCredentials(PeerTokenCase):

    def test_peer_creds_win_and_the_shared_token_is_gated(self):
        shared = self.write_shared_token()
        self.assertEqual("", transport.outbound_token({"fingerprint": FP_B}))
        self.legacy_on()
        self.assertEqual(shared, transport.outbound_token({"fingerprint": FP_B}))
        digest = transport.create_peer_cred(FP_B)
        secret = transport.read_peer_cred(FP_B)
        self.assertEqual(digest, sha(secret))
        self.assertEqual(secret, transport.outbound_token({"fingerprint": FP_B}))

    def test_the_creds_file_is_private_and_not_silently_replaced(self):
        transport.create_peer_cred(FP_B)
        path = transport.peer_creds_path(FP_B)
        self.assertNotIn(":", os.path.basename(path))
        if os.name != "nt":
            self.assertEqual(0o600, os.stat(path).st_mode & 0o777)
        with self.assertRaises(FileExistsError):
            transport.create_peer_cred(FP_B)

    def test_windows_the_creds_file_is_owner_only_before_the_secret_lands(self):
        # Through the seam (os.name flipped, restrict_windows_acl stubbed): the tmp is restricted
        # while still EMPTY, then the final path is verified by _harden.
        calls = []

        def record(path, *a, **k):
            calls.append((os.path.basename(path), os.path.getsize(path)))
            return True
        with mock.patch.object(transport.os, "name", "nt"), \
                mock.patch.object(transport.proc, "restrict_windows_acl", record):
            transport.create_peer_cred(FP_B)
        path = transport.peer_creds_path(FP_B)
        self.assertEqual(2, len(calls), calls)
        self.assertTrue(calls[0][0].startswith(".tmp-") and calls[0][1] == 0, calls)
        self.assertEqual(os.path.basename(path), calls[1][0])

    def test_windows_a_failed_restrict_writes_no_secret_and_leaves_no_tmp(self):
        # FAIL CLOSED: no creds file, no tmp left behind, and the tmp's fd is closed (Windows
        # cannot unlink an open file, so a leaked fd would leave the tmp on disk there).
        fd_dir = "/proc/self/fd"
        before = len(os.listdir(fd_dir)) if os.path.isdir(fd_dir) else None
        with mock.patch.object(transport.os, "name", "nt"), \
                mock.patch.object(transport.proc, "restrict_windows_acl", lambda *a, **k: False):
            with self.assertRaises(OSError):
                transport.create_peer_cred(FP_B)
        path = transport.peer_creds_path(FP_B)
        self.assertFalse(os.path.exists(path))
        self.assertEqual([], [n for n in os.listdir(os.path.dirname(path)) if n.startswith(".tmp-")])
        if before is not None:
            self.assertEqual(before, len(os.listdir(fd_dir)), "the tmp's fd was leaked")


class Sunset(PeerTokenCase):

    def test_an_offline_client_blocks_the_switch_off(self):
        self.admit(FP_A, "pi-1")
        self.admit(FP_B, "laptop")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        transport.accept_peer_token("laptop", sha(SECRET_B))
        self.get("/api/health", SECRET_A)
        ready, lines = transport.sunset_evidence()
        self.assertFalse(ready, "zero legacy hits from an offline laptop is not evidence")
        self.assertTrue(any("laptop: NO per-node success" in line for line in lines))
        self.get("/api/health", SECRET_B)
        self.assertTrue(transport.sunset_evidence()[0])

    def test_a_recent_legacy_hit_blocks_it(self):
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        self.get("/api/health", SECRET_A)
        shared = self.write_shared_token()
        self.legacy_on()
        self.get("/api/health", shared)
        self.assertFalse(transport.sunset_evidence()[0])
        self.assertTrue(transport.sunset_evidence(now_ts=time.time() + 90000)[0] is False,
                        "an old success must not count either")

    def test_a_loopback_health_legacy_hit_does_not_block_it(self):
        """Security review 12-05: the shared token on LOOPBACK /api/health is not a dependency (that path is
        served from loopback with no bearer), so it must not reset the 24 h window. It is counted
        on its own and named; the same token on loopback for any other route still blocks."""
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        self.get("/api/health", SECRET_A)
        shared = self.write_shared_token()
        self.legacy_on()
        self.assertEqual(200, self.get("/api/health", shared, peer="127.0.0.1"))
        ready, lines = transport.sunset_evidence()
        self.assertTrue(ready, lines)
        self.assertTrue(any(l.startswith("loopback /api/health with the legacy token from 127.0.0.1")
                            for l in lines), lines)
        stats = transport.read_auth_stats()
        self.assertNotIn("127.0.0.1", stats["legacy"])
        self.assertEqual(1, stats["legacy_loopback"]["127.0.0.1"]["count"])
        self.assertEqual([], [e for e in self.events() if e["state"] == "legacy-auth"],
                         "no legacy-auth event for a path that needs no bearer")
        self.assertEqual(200, self.get("/api/health?x=1", shared, peer="127.0.0.1"),
                         "a query string does not move it off the anonymous path")
        self.assertTrue(transport.sunset_evidence()[0])
        self.assertEqual(200, self.get("/api/sessions", shared, peer="127.0.0.1"))
        self.assertFalse(transport.sunset_evidence()[0], "any other loopback route still counts")
        self.assertIn("127.0.0.1", transport.read_auth_stats()["legacy"])

    def _shared_health(self, shared, peer, path="/api/health", ua=None):
        headers = {"Authorization": "Bearer %s" % shared}
        if ua is not None:
            headers["User-Agent"] = ua
        handler = _Handler(peer, path, headers)
        handler.do_GET()
        return handler.answers[0][0]

    def test_the_loopback_row_names_its_user_agent_and_what_it_loses(self):
        """Security review S1 on fad26cfa: non-blocking must not hide a real client. The row keeps the
        User-Agent (as data: printable ASCII, capped) and the evidence line says what that
        caller loses once legacy is off."""
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        self.get("/api/health", SECRET_A)
        shared = self.write_shared_token()
        self.legacy_on()
        self.assertEqual(200, self._shared_health(shared, "::1", ua="fab-probe/2\x1b[2J" + "x" * 200))
        transport.flush_auth_stats(force=True)      # a loopback row waits for the minute flush (N3)
        row = transport.read_auth_stats()["legacy_loopback"]["::1"]
        self.assertTrue(row["ua"].startswith("fab-probe/2[2J"), row)
        self.assertEqual(transport.UA_MAX, len(row["ua"]))
        ready, lines = transport.sunset_evidence()
        self.assertTrue(ready, lines)
        line = [l for l in lines if l.startswith("loopback /api/health")][0]
        self.assertIn('User-Agent "fab-probe/2[2J', line)
        for lost in ("agent_auth", "sync_remote", "X-Fabric-Fingerprint"):
            self.assertIn(lost, line)
        self.assertNotIn("\x1b", line)

    def test_only_the_socket_loopback_and_the_exact_path_are_exempt(self):
        """Security review T1 on fad26cfa: ::1 and ::ffff:127.0.0.1 are loopback; 127.0.0.2 is not (the
        guard's own list). Every path variant misses the exemption and COUNTS, the safe way."""
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        self.get("/api/health", SECRET_A)
        shared = self.write_shared_token()
        self.legacy_on()
        for peer in ("::1", "::ffff:127.0.0.1"):
            self.assertEqual(200, self._shared_health(shared, peer))
        transport.flush_auth_stats(force=True)      # a loopback row waits for the minute flush (N3)
        stats = transport.read_auth_stats()
        self.assertEqual({"::1", "::ffff:127.0.0.1"}, set(stats["legacy_loopback"]))
        self.assertEqual({}, stats["legacy"])
        self.assertTrue(transport.sunset_evidence()[0])
        self._shared_health(shared, "127.0.0.2")
        self.assertIn("127.0.0.2", transport.read_auth_stats()["legacy"], "127.0.0.2 is not exempt")
        self.assertFalse(transport.sunset_evidence()[0])
        for variant in ("/api/health/", "//api/health", "/api/%68ealth", "/API/health"):
            transport._stats_pending["legacy"].clear()
            with open(transport.auth_stats_path(), "w", encoding="utf-8") as f:
                f.write("{}")
            self._shared_health(shared, "127.0.0.1", path=variant)
            stats = transport.read_auth_stats()
            self.assertIn("127.0.0.1", stats["legacy"], variant)
            self.assertEqual({}, stats["legacy_loopback"], variant)


class PreflightAfterTheMigration(PeerTokenCase):

    def test_no_shared_token_passes_only_once_per_node_is_in_place(self):
        from galaxybrain import preflight
        self.assertEqual(preflight.FAIL, preflight.check_token().status)
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        self.assertEqual(preflight.PASS, preflight.check_token().status)
        self.legacy_on()
        self.assertEqual(preflight.FAIL, preflight.check_token().status,
                         "the legacy switch on with no token to honour is a fault")


class CliCase(PeerTokenCase):
    """Loads bin/gb in-process; no tests of its own."""

    def setUp(self):
        PeerTokenCase.setUp(self)
        path = os.path.join(REPO_ROOT, "bin", "gb")
        loader = SourceFileLoader("gb_peer_token_test", path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        self.cli = importlib.util.module_from_spec(spec)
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


class Cli(CliCase):

    def test_create_prints_only_the_hash_and_the_accept_command(self):
        self.admit(FP_B, "falcon")
        code, stdout, stderr = self.run_cli(["peer-token", "create", "--for", "falcon"])
        self.assertEqual(0, code, stderr)
        secret = transport.read_peer_cred(FP_B)
        self.assertEqual(64, len(secret))
        for blob in (stdout, stderr, self.bus_text()):
            self.assertNotIn(secret, blob)
        self.assertIn("gb peer-token accept", stdout)
        self.assertIn(sha(secret), stdout)
        self.assertNotIn(sha(secret), self.bus_text(), "no hash on the bus either")

    def test_accept_then_revoke_cuts_the_next_request(self):
        self.admit(FP_A, "pi-1")
        code, _, stderr = self.run_cli(["peer-token", "accept", "pi-1", sha(SECRET_A),
                                        "--role", "runner"])
        self.assertEqual(0, code, stderr)
        transport.create_peer_cred(FP_A)
        with open(os.path.join(self.tmp, "runners"), "w", encoding="utf-8") as f:
            f.write("# inventory\n%s pi-1 os=linux,host=192.0.2.50\n%s other os=linux\n"
                    % (FP_A, FP_B))
        self.assertEqual(200, self.get("/api/health", SECRET_A))
        code, stdout, stderr = self.run_cli(["revoke", "pi-1"])
        self.assertEqual(0, code, stderr)
        self.assertEqual(401, self.get("/api/health", SECRET_A))
        self.assertNotIn(FP_A, transport.read_admitted())
        self.assertEqual("", transport.read_peer_cred(FP_A))
        with open(os.path.join(self.tmp, "runners"), encoding="utf-8") as f:
            inventory = f.read()
        self.assertNotIn(FP_A, inventory)
        self.assertIn(FP_B, inventory)
        self.assertIn("# inventory", inventory)
        revoked = [e for e in self.events() if e["state"] == "peer-revoked"]
        self.assertEqual(1, len(revoked))
        self.assertEqual(FP_A, revoked[0]["fab"]["fingerprint"])
        self.assertNotIn(SECRET_A, self.bus_text() + stdout + stderr)
        self.assertNotIn(sha(SECRET_A)[7:], self.bus_text() + stdout)

    def test_remove_is_now_revoke(self):
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        code, stdout, _ = self.run_cli(["remove", FP_A])
        self.assertEqual(0, code)
        self.assertIn("gb revoke", stdout)
        self.assertEqual("revoked", transport.resolve_bearer(SECRET_A)["reason"])

    def test_legacy_off_refuses_without_evidence_and_strips_conductor_json(self):
        self.legacy_on()
        code, _, stderr = self.run_cli(["peer-token", "legacy", "off"])
        self.assertEqual(1, code)
        self.assertIn("refused", stderr)
        self.assertTrue(transport.legacy_enabled())
        transport.write_conductor({"name": "falcon", "host": "127.0.0.1",
                                   "fingerprint": FP_B, "token": "d4" * 32})
        code, stdout, stderr = self.run_cli(["peer-token", "legacy", "off", "--force"])
        self.assertEqual(0, code, stderr)
        self.assertFalse(transport.legacy_enabled())
        self.assertNotIn("token", transport.read_conductor())
        switch = [e for e in self.events() if e["state"] == "legacy-switch"]
        self.assertEqual([{"on": False, "forced": True}],
                         [{"on": e["fab"]["on"], "forced": e["fab"]["forced"]}
                          for e in switch])

class ReviewMustsOn6bf7118(CliCase):
    """a reviewer's MUST 1-4 on 6bf7118 (auto-join M1)."""

    def test_must1_a_never_migrated_admitted_node_blocks_the_sunset(self):
        self.admit(FP_A, "pi-1")
        self.admit(FP_B, "laptop")                 # admitted, offline, never migrated
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        self.get("/api/health", SECRET_A)
        ready, lines = transport.sunset_evidence()
        self.assertFalse(ready)
        self.assertTrue(any("laptop: NO per-node credential" in ln for ln in lines), lines)

    def test_must1_a_runners_inventory_node_counts_too(self):
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        self.get("/api/health", SECRET_A)
        self.assertTrue(transport.sunset_evidence()[0])
        with open(os.path.join(self.tmp, "runners"), "w", encoding="utf-8") as f:
            f.write("%s host-d os=windows\n" % FP_B)
        ready, lines = transport.sunset_evidence()
        self.assertFalse(ready)
        self.assertTrue(any("host-d: in runners but NOT ADMITTED" in ln for ln in lines), lines)

    def test_must2_the_retired_token_still_gets_legacy_auth_refused(self):
        shared = self.write_shared_token()
        self.legacy_on()
        self.assertTrue(transport.retire_token())
        os.unlink(transport.legacy_switch_path())
        os.unlink(transport.token_path())          # migration step 4
        self.assertEqual(401, self.get("/api/health", shared))
        self.assertEqual(["legacy-auth-refused"],
                         [e.get("state") for e in self.events()
                          if e.get("state") in ("legacy-auth-refused", "auth-refused")])
        self.assertNotIn(shared, self.bus_text())

    def test_must2_legacy_off_records_the_retired_hash(self):
        shared = self.write_shared_token()
        self.legacy_on()
        code, _, stderr = self.run_cli(["peer-token", "legacy", "off", "--force"])
        self.assertEqual(0, code, stderr)
        with open(transport.retired_token_path(), encoding="utf-8") as f:
            self.assertEqual(sha(shared), f.read().strip())
        if os.name != "nt":
            self.assertEqual(0o600, os.stat(transport.retired_token_path()).st_mode & 0o777)

    def test_must3_no_record_token_goes_out_after_switch_off(self):
        record = {"fingerprint": FP_B, "token": "d4" * 32}
        self.legacy_on()
        self.assertEqual("d4" * 32, transport.outbound_token(record))
        os.unlink(transport.legacy_switch_path())
        self.assertEqual("", transport.outbound_token(record))

    def test_must3_conductor_set_token_stdin_is_refused_when_legacy_is_off(self):
        with open(os.path.join(self.tmp, "trusted-networks"), "w", encoding="utf-8") as f:
            f.write("192.0.2.0/24\n")
        saved = sys.stdin
        sys.stdin = io.StringIO("e5" * 32 + "\n")
        try:
            code, _, stderr = self.run_cli(["conductor", "set", "--name", "falcon",
                                            "--host", "192.0.2.13", "--token-stdin"])
        finally:
            sys.stdin = saved
        self.assertEqual(1, code)
        self.assertIn("--token-stdin refused", stderr)
        self.assertNotIn("token", transport.read_conductor())
        self.assertNotIn("e5" * 32, stderr)

    def write_record(self, **extra):
        record = {"name": "falcon", "host": "192.0.2.13", "port": 8787,
                  "fingerprint": FP_B}
        record.update(extra)
        with open(os.path.join(self.tmp, "trusted-networks"), "w", encoding="utf-8") as f:
            f.write("192.0.2.0/24\n")
        self.legacy_on()                            # write_conductor accepts a token then
        transport.write_conductor(record)

    def test_must4_a_migrated_runner_passes_on_its_peer_creds(self):
        from galaxybrain import preflight
        self.write_record()
        os.unlink(transport.legacy_switch_path())
        transport.create_peer_cred(FP_B)
        self.assertEqual(preflight.PASS, preflight.check_conductor().status)

    def test_must4_a_record_token_after_switch_off_fails(self):
        from galaxybrain import preflight
        self.write_record(token="f6" * 32)
        os.unlink(transport.legacy_switch_path())
        transport.create_peer_cred(FP_B)
        self.assertEqual(preflight.FAIL, preflight.check_conductor().status)

    def test_must4_no_credential_fails_without_advising_the_shared_token(self):
        from galaxybrain import preflight
        self.write_record()
        os.unlink(transport.legacy_switch_path())
        check = preflight.check_conductor()
        self.assertEqual(preflight.FAIL, check.status)
        self.assertNotIn("--token-stdin", " ".join(str(x) for x in vars(check).values()))
        self.assertIn("peer-token create", " ".join(str(x) for x in vars(check).values()))


class UpgradeSwitchF6(CliCase):
    """a reviewer's F6 ruling on 4e97f82: the legacy switch turns on by itself exactly once, and
    only for a node upgrading from pre-M1 code."""

    def switch_events(self):
        return [e for e in self.events() if e.get("state") == "legacy-switch"]

    def test_a_pre_m1_node_is_switched_on_once_with_a_bus_event(self):
        self.write_shared_token()
        self.assertTrue(transport.ensure_legacy_upgrade())
        self.assertTrue(transport.legacy_enabled())
        self.assertEqual("upgrade", transport.read_legacy_marker().get("via"))
        self.assertFalse(transport.ensure_legacy_upgrade(), "one shot")
        self.assertEqual(1, len(self.switch_events()))
        self.assertIn('"via": "upgrade"', json.dumps(self.switch_events()[0]))

    def test_no_token_no_switch(self):
        self.assertFalse(transport.ensure_legacy_upgrade())
        self.assertFalse(transport.legacy_enabled())
        self.assertEqual({}, transport.read_legacy_marker())

    def test_peer_tokens_present_no_switch(self):
        self.write_shared_token()
        open(transport.peer_tokens_path(), "w").close()
        self.assertFalse(transport.ensure_legacy_upgrade())
        self.assertFalse(transport.legacy_enabled())

    def test_token_retired_present_no_switch(self):
        self.write_shared_token()
        open(transport.retired_token_path(), "w").close()
        self.assertFalse(transport.ensure_legacy_upgrade())
        self.assertFalse(transport.legacy_enabled())

    def test_marker_present_no_switch_even_after_token_retired_is_deleted(self):
        self.write_shared_token()
        self.legacy_on()
        code, _, stderr = self.run_cli(["peer-token", "legacy", "off", "--force"])
        self.assertEqual(0, code, stderr)
        os.unlink(transport.retired_token_path())
        self.assertFalse(transport.ensure_legacy_upgrade())
        self.assertFalse(transport.legacy_enabled())

    def test_a_fresh_install_is_never_switched_on(self):
        transport.ensure_token()
        self.assertEqual("fresh", transport.read_legacy_marker().get("via"))
        self.assertFalse(transport.ensure_legacy_upgrade())
        self.assertFalse(transport.legacy_enabled())

    def test_gb_runs_it_before_the_command(self):
        self.write_shared_token()
        self.run_cli(["peer-token", "list"])
        self.assertTrue(transport.legacy_enabled())

    @staticmethod
    def calls(path, func=None):
        """`{attribute name: [line numbers]}` of the CALLS in `path` (or in its function
        `func`), read from the syntax tree, so a comment or a string never satisfies it."""
        import ast
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        if func:
            tree = next(n for n in ast.walk(tree)
                        if isinstance(n, ast.FunctionDef) and n.name == func)
        found = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                found.setdefault(node.func.attr, []).append(node.lineno)
        return found

    def test_gbd_runs_it_once_at_start_before_the_runner_exists(self):
        main = self.calls(os.path.join(REPO_ROOT, "bin", "gbd"), "main")
        self.assertEqual(1, len(main.get("ensure_legacy_upgrade", [])))
        self.assertLess(main["ensure_legacy_upgrade"][0], min(main["Runner"]))
        api_calls = self.calls(os.path.join(REPO_ROOT, "galaxybrain", "api.py"))
        self.assertNotIn("ensure_legacy_upgrade", api_calls, "never per request")

    def test_the_daemon_tick_flushes_held_events(self):
        runner = self.calls(os.path.join(REPO_ROOT, "galaxybrain", "runner.py"))
        self.assertIn("flush_held_events", runner, "S-7: a stopped flood must still report")

    def test_preflight_shows_the_deadline_and_fails_past_it(self):
        from galaxybrain import preflight
        self.write_shared_token()
        if os.name != "nt":
            os.chmod(transport.token_path(), 0o600)
        transport.ensure_legacy_upgrade()
        check = preflight.check_token()
        self.assertEqual(preflight.PASS, check.status)
        self.assertIn("legacy ON (upgrade), sunset deadline", check.detail)
        os.unlink(transport.legacy_init_path())
        transport.write_legacy_marker("upgrade", now_ts=int(time.time()) - 15 * 86400)
        self.assertEqual(preflight.FAIL, preflight.check_token().status)


class LegacyOffWithoutTokenF3(CliCase):

    def test_refused_without_force_and_the_marker_is_still_written(self):
        self.admit(FP_A, "pi-1")                    # sunset evidence ready, token missing
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        self.get("/api/health", SECRET_A)
        self.legacy_on()
        code, _, stderr = self.run_cli(["peer-token", "legacy", "off"])
        self.assertEqual(1, code)
        self.assertIn("already missing", stderr)
        self.assertTrue(transport.legacy_enabled())
        self.assertEqual("hand", transport.read_legacy_marker().get("via"))

    def test_force_switches_off_with_a_warning(self):
        self.legacy_on()
        code, _, stderr = self.run_cli(["peer-token", "legacy", "off", "--force"])
        self.assertEqual(0, code, stderr)
        self.assertIn("WARNING", stderr)
        self.assertFalse(transport.legacy_enabled())


class MarkerG1G2AndPreflightC(CliCase):
    """a reviewer's G1, G2 and ruling (c) on ba77fd1."""

    def test_g1_a_crash_before_the_link_leaves_no_marker_and_no_temp(self):
        real = os.link

        def crash(*a, **k):
            raise OSError("simulated crash before the link")
        os.link = crash
        try:
            self.assertFalse(transport.write_legacy_marker("upgrade"))
        finally:
            os.link = real
        self.assertFalse(os.path.exists(transport.legacy_init_path()))
        self.assertEqual([], [n for n in os.listdir(self.tmp) if ".tmp-" in n])

    def test_g1_an_empty_marker_is_not_decided(self):
        self.write_shared_token()
        open(transport.legacy_init_path(), "w").close()       # the old crash's leftover
        self.assertEqual("corrupt", transport.legacy_marker_state()[0])
        self.assertTrue(transport.ensure_legacy_upgrade())
        self.assertTrue(transport.legacy_enabled())
        self.assertEqual("upgrade", transport.read_legacy_marker().get("via"))

    def test_g2_a_failed_switch_on_is_said_and_retried(self):
        self.write_shared_token()
        real = transport._write_private

        def refuse(path, *a, **k):
            if path == transport.legacy_switch_path():
                raise PermissionError("simulated")
            return real(path, *a, **k)
        transport._write_private = refuse
        saved, sys.stderr = sys.stderr, io.StringIO()
        try:
            self.assertFalse(transport.ensure_legacy_upgrade())
            said = sys.stderr.getvalue()
        finally:
            transport._write_private = real
            sys.stderr = saved
        self.assertIn("could not switch the legacy shared token ON", said)
        self.assertEqual(["legacy-switch-failed"],
                         [e.get("state") for e in self.events()
                          if e.get("state", "").startswith("legacy-switch")])
        self.assertFalse(os.path.exists(transport.legacy_init_path()), "dropped to retry")
        self.assertTrue(transport.ensure_legacy_upgrade(), "the next start retries")
        self.assertTrue(transport.legacy_enabled())

    def preflight_token(self):
        from galaxybrain import preflight
        if os.name != "nt":
            os.chmod(transport.token_path(), 0o600)
        return preflight, preflight.check_token()

    def test_c_a_corrupt_marker_is_a_note_not_a_silent_pass(self):
        self.write_shared_token()
        with open(transport.legacy_init_path(), "w", encoding="utf-8") as f:
            f.write('{"via": "upgrade", "ts": "yesterday"}')
        preflight, check = self.preflight_token()
        self.assertEqual(preflight.NOTE, check.status)
        self.assertIn("CORRUPT", check.detail)

    def test_c_a_future_marker_is_clamped_and_noted(self):
        self.write_shared_token()
        transport.write_legacy_marker("upgrade", now_ts=int(time.time()) + 10 * 86400)
        self.assertTrue(transport.read_legacy_marker().get("future"))
        self.assertLessEqual(transport.read_legacy_marker()["ts"], int(time.time()))
        preflight, check = self.preflight_token()
        self.assertEqual(preflight.NOTE, check.status)
        self.assertIn("clamped", check.detail)

    def test_c_the_deadline_shows_with_the_switch_off(self):
        self.write_shared_token()
        transport.write_legacy_marker("upgrade")
        self.assertFalse(transport.legacy_enabled())
        preflight, check = self.preflight_token()
        self.assertIn("legacy OFF (upgrade), sunset deadline", check.detail)

    def test_b_a_hand_switch_off_says_via_hand(self):
        self.write_shared_token()
        self.legacy_on()
        code, _, stderr = self.run_cli(["peer-token", "legacy", "off", "--force"])
        self.assertEqual(0, code, stderr)
        off = [e for e in self.events() if e.get("state") == "legacy-switch"]
        self.assertIn('"via": "hand"', json.dumps(off[-1]))


class MarkerN1toN4(CliCase):
    """a reviewer's SHOULDs N1-N4 on d70d797."""

    def switch_events(self, state="legacy-switch"):
        return [e for e in self.events() if e.get("state") == state]

    def refuse_switch(self):
        real = transport._write_private

        def refuse(path, *a, **k):
            if path == transport.legacy_switch_path():
                raise PermissionError("simulated")
            return real(path, *a, **k)
        transport._write_private = refuse
        self.addCleanup(setattr, transport, "_write_private", real)
        saved, sys.stderr = sys.stderr, io.StringIO()
        self.addCleanup(setattr, sys, "stderr", saved)

    # -- N3 -----------------------------------------------------------------------------

    def test_n3_an_interrupted_switch_on_is_resumed(self):
        self.write_shared_token()
        transport.write_legacy_marker("upgrade")           # killed before the switch
        self.assertTrue(transport.legacy_switch_interrupted())
        self.assertTrue(transport.ensure_legacy_upgrade())
        self.assertTrue(transport.legacy_enabled())
        self.assertIn('"resumed": true', json.dumps(self.switch_events()[-1]))
        self.assertFalse(transport.ensure_legacy_upgrade(), "done once resumed")

    def test_n3_preflight_notes_it_rather_than_passing(self):
        from galaxybrain import preflight
        self.write_shared_token()
        if os.name != "nt":
            os.chmod(transport.token_path(), 0o600)
        transport.write_legacy_marker("upgrade")
        check = preflight.check_token()
        self.assertEqual(preflight.NOTE, check.status)
        self.assertIn("INTERRUPTED", check.detail)

    def test_n3_a_failed_resume_keeps_the_marker_and_retries(self):
        self.write_shared_token()
        transport.write_legacy_marker("upgrade")
        real = transport._write_private
        self.refuse_switch()
        self.assertFalse(transport.ensure_legacy_upgrade())
        self.assertEqual("upgrade", transport.read_legacy_marker().get("via"))
        transport._write_private = real                   # the fault clears
        self.assertTrue(transport.ensure_legacy_upgrade(), "the next start resumes")
        self.assertTrue(transport.legacy_enabled())

    def test_n3_a_hand_switch_off_is_never_undone(self):
        self.write_shared_token()
        self.assertTrue(transport.ensure_legacy_upgrade())
        code, _, stderr = self.run_cli(["peer-token", "legacy", "off", "--force"])
        self.assertEqual(0, code, stderr)
        marker = transport.read_legacy_marker()
        self.assertEqual("hand", marker.get("via"))
        self.assertIsInstance(marker.get("upgrade_ts"), int)
        self.assertIsNotNone(transport.legacy_sunset_deadline(), "deadline kept")
        for path in (transport.retired_token_path(),):
            os.unlink(path)                                 # even with token.retired gone
        self.assertFalse(transport.legacy_switch_interrupted())
        self.assertFalse(transport.ensure_legacy_upgrade())
        self.assertFalse(transport.legacy_enabled())

    # -- N1 -----------------------------------------------------------------------------

    def test_n1_only_one_process_replaces_a_corrupt_marker(self):
        self.write_shared_token()
        open(transport.legacy_init_path(), "w").close()
        real = transport.legacy_marker_state
        transport.legacy_marker_state = lambda: ("corrupt", {})   # both read "corrupt"
        self.addCleanup(setattr, transport, "legacy_marker_state", real)
        self.assertTrue(transport.ensure_legacy_upgrade())
        self.assertFalse(transport.ensure_legacy_upgrade(), "the second finds it whole")
        transport.legacy_marker_state = real
        self.assertEqual(1, len(self.switch_events()))
        self.assertEqual("upgrade", transport.read_legacy_marker().get("via"))

    def test_n1_a_whole_marker_moved_aside_by_mistake_is_put_back(self):
        transport.write_legacy_marker("upgrade")
        self.assertFalse(transport._set_aside_corrupt_marker())
        self.assertEqual("upgrade", transport.read_legacy_marker().get("via"))
        self.assertEqual([], [n for n in os.listdir(self.tmp) if ".corrupt-" in n])

    # -- N2 -----------------------------------------------------------------------------

    def test_n2_a_persistent_failure_is_announced_once_a_day(self):
        self.write_shared_token()
        self.refuse_switch()
        for _ in range(3):
            self.assertFalse(transport.ensure_legacy_upgrade())
        self.assertEqual(1, len(self.switch_events("legacy-switch-failed")))
        self.assertEqual(3, sys.stderr.getvalue().count("could not switch"))
        with open(transport.legacy_failed_path(), "w", encoding="utf-8") as f:
            f.write("%d\n" % (int(time.time()) - transport.LEGACY_FAILED_EVERY_S - 1))
        transport.ensure_legacy_upgrade()
        self.assertEqual(2, len(self.switch_events("legacy-switch-failed")))

    # -- N4 -----------------------------------------------------------------------------

    def test_n4_stale_temp_markers_are_swept_and_fresh_ones_kept(self):
        stale = transport.legacy_init_path() + ".tmp-1-dead"
        fresh = transport.legacy_init_path() + ".tmp-2-live"
        for path in (stale, fresh):
            open(path, "w").close()
        old = time.time() - transport.LEGACY_TMP_STALE_S - 5
        os.utime(stale, (old, old))
        transport.write_legacy_marker("upgrade")
        self.assertFalse(os.path.exists(stale))
        self.assertTrue(os.path.exists(fresh))

    def test_n4_a_clamped_future_ts_is_stamped_back_and_stays_put(self):
        future = int(time.time()) + 10 * 86400
        transport.write_legacy_marker("upgrade", now_ts=future)
        first = transport.read_legacy_marker()
        with open(transport.legacy_init_path(), encoding="utf-8") as f:
            stored = json.loads(f.read())
        self.assertEqual(future, stored["clamped_from"])
        self.assertLessEqual(stored["ts"], int(time.time()))
        time.sleep(1.1)
        self.assertEqual(first["ts"], transport.read_legacy_marker()["ts"], "stable")
        self.assertTrue(transport.read_legacy_marker().get("future"))

    def test_n4_the_marker_is_fsynced_and_private(self):
        calls = []
        real = os.fsync
        os.fsync = lambda fd: calls.append(fd) or real(fd)
        try:
            self.assertTrue(transport.write_legacy_marker("upgrade"))
        finally:
            os.fsync = real
        # the temp file's data, and (POSIX) the directory so the link itself is durable
        self.assertEqual(1 if os.name == "nt" else 2, len(calls))
        if os.name != "nt":
            self.assertEqual(0o600, os.stat(transport.legacy_init_path()).st_mode & 0o777)

    def test_n4_a_bool_ts_reads_as_corrupt(self):
        with open(transport.legacy_init_path(), "w", encoding="utf-8") as f:
            f.write('{"via": "upgrade", "ts": true}')
        self.assertEqual("corrupt", transport.legacy_marker_state()[0])


_RACE_CHILD = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
from galaxybrain import transport                         # imported BEFORE the start line
transport._IN_LEGACY_WINDOW = lambda: time.sleep(0.3)     # widen the window H1 was about
go = sys.argv[2]
while not os.path.exists(go):
    time.sleep(0.001)
time.sleep(0.1 * int(sys.argv[3]))      # half arrive late, inside the first one's window
print(transport.ensure_legacy_upgrade())
"""


class LegacyLockH1(CliCase):
    """a reviewer's H1 on cd44b73: every read-check-write of the legacy switch is serialized by
    one state-dir lock, so a 20-process start gives exactly one event, fresh or resumed, and
    a resume can never undo a hand switch-off."""

    def race(self, n=20):
        import subprocess
        go = os.path.join(self.tmp, "go")
        env = dict(os.environ)
        procs = [subprocess.Popen([sys.executable, "-c", _RACE_CHILD, REPO_ROOT, go, str(i % 2)],
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                 for i in range(n)]
        time.sleep(1.5)                              # every child imported, spinning on go
        open(go, "w").close()
        outs = [p.communicate(timeout=120) for p in procs]
        for p, (o, e) in zip(procs, outs):
            self.assertEqual(0, p.returncode, e.decode("utf-8", "replace"))
        wins = sum(1 for o, _ in outs if o.decode().strip() == "True")
        switched = [e for e in self.events() if e.get("state") == "legacy-switch"]
        return wins, switched

    def test_h1_a_fresh_pre_m1_node_racing_20_starts_gives_one_event(self):
        self.write_shared_token()
        wins, switched = self.race()
        self.assertEqual(1, wins)
        self.assertEqual(1, len(switched), switched)
        self.assertTrue(transport.legacy_enabled())

    def test_h1_an_interrupted_node_racing_20_starts_resumes_once(self):
        self.write_shared_token()
        self.assertTrue(transport.write_legacy_marker("upgrade"))   # killed before the switch
        self.assertTrue(transport.legacy_switch_interrupted())
        wins, switched = self.race()
        self.assertEqual(1, wins)
        self.assertEqual(1, len(switched), switched)
        self.assertIn('"resumed": true', json.dumps(switched[0]))

    def test_h1_a_resume_racing_legacy_off_never_undoes_the_switch_off(self):
        import threading
        self.write_shared_token()
        self.assertTrue(transport.write_legacy_marker("upgrade"))
        inside, calls = threading.Event(), []

        def window():
            # Only the FIRST resume waits in the window; `gb` itself runs the upgrade before
            # its command, and that one must not stall the test.
            calls.append(1)
            if len(calls) == 1:
                inside.set()
                time.sleep(0.4)
        transport._IN_LEGACY_WINDOW = window
        try:
            resume = threading.Thread(target=transport.ensure_legacy_upgrade)
            resume.start()
            self.assertTrue(inside.wait(10))
            code, _, stderr = self.run_cli(["peer-token", "legacy", "off", "--force"])
            resume.join(10)
        finally:
            transport._IN_LEGACY_WINDOW = None
        self.assertEqual(0, code, stderr)
        self.assertFalse(transport.legacy_enabled(), "the switch-off came last and stands")
        switched = [e for e in self.events() if e.get("state") == "legacy-switch"]
        self.assertIn('"on": false', json.dumps(switched[-1]))
        self.assertFalse(transport.ensure_legacy_upgrade(), "and is never resumed after")
        self.assertFalse(transport.legacy_enabled())

    def test_h1_the_switch_off_itself_takes_the_lock(self):
        """The same race with `gb`'s own pre-command upgrade out of the way: the handler alone
        must wait for a resume in its window."""
        import threading
        self.write_shared_token()
        self.assertTrue(transport.write_legacy_marker("upgrade"))
        inside = threading.Event()

        def window():
            inside.set()
            time.sleep(0.4)
        transport._IN_LEGACY_WINDOW = window
        args = self.cli.build_parser().parse_args(["peer-token", "legacy", "off", "--force"])
        saved = (sys.stdout, sys.stderr)
        try:
            resume = threading.Thread(target=transport.ensure_legacy_upgrade)
            resume.start()
            self.assertTrue(inside.wait(10))
            transport._IN_LEGACY_WINDOW = None
            sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
            code = args.func(args)
            resume.join(10)
        finally:
            sys.stdout, sys.stderr = saved
            transport._IN_LEGACY_WINDOW = None
        self.assertEqual(0, code)
        self.assertFalse(transport.legacy_enabled(), "the switch-off waited, then stood")

    def test_h1_a_held_lock_means_nothing_is_done_and_it_is_retried(self):
        self.write_shared_token()
        real = transport.LEGACY_LOCK_TIMEOUT_S
        with transport.legacy_lock():
            transport.LEGACY_LOCK_TIMEOUT_S = 0.05
            try:
                import threading
                result = []
                t = threading.Thread(target=lambda: result.append(
                    transport.ensure_legacy_upgrade()))
                t.start()
                t.join(10)
            finally:
                transport.LEGACY_LOCK_TIMEOUT_S = real
        self.assertEqual([False], result)
        self.assertFalse(os.path.exists(transport.legacy_init_path()), "never unlocked")
        self.assertTrue(transport.ensure_legacy_upgrade(), "the next start does it")


class SweepH2AndFollowUps(CliCase):
    """a reviewer's H2 on cd44b73 and the small follow-ups."""

    def aged(self, name, age_s, body="x"):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        t = time.time() - age_s
        os.utime(path, (t, t))
        return path

    def test_h2_the_sweep_spares_every_non_temp_file_however_old(self):
        year = 365 * 86400
        spared = [self.aged(n, year) for n in (
            "token", os.path.join("peer", "key"), os.path.join("peer", "pub"), "peer-tokens",
            "token.retired", "legacy-token-ok", "legacy-switch.init", "legacy-switch.failed",
            "legacy-switch.lock", "conductor.json", "admitted-peers", "runners",
            "auth-stats.json", "events.jsonl", "tmp-not-ours", "x.tmp-1-2")]
        fresh_corrupt = self.aged("legacy-switch.init.corrupt-1-aa", 3600)
        old_corrupt = self.aged("legacy-switch.init.corrupt-2-bb", 8 * 86400)
        old_tmp = self.aged("legacy-switch.init.tmp-3-cc", 3600)
        fresh_tmp = self.aged("legacy-switch.init.tmp-4-dd", 10)
        self.assertEqual(2, transport._sweep_legacy_tmp())
        for path in spared + [fresh_corrupt, fresh_tmp]:
            self.assertTrue(os.path.exists(path), path)
        for path in (old_corrupt, old_tmp):
            self.assertFalse(os.path.exists(path), path)

    def test_a_success_clears_the_failure_stamp(self):
        self.write_shared_token()
        with open(transport.legacy_failed_path(), "w", encoding="utf-8") as f:
            f.write(str(int(time.time())))
        self.assertTrue(transport.ensure_legacy_upgrade())
        self.assertFalse(os.path.exists(transport.legacy_failed_path()))

    def test_interrupted_is_false_once_token_retired_exists(self):
        self.write_shared_token()
        self.assertTrue(transport.write_legacy_marker("upgrade"))
        self.assertTrue(transport.legacy_switch_interrupted())
        open(transport.retired_token_path(), "w").close()
        self.assertFalse(transport.legacy_switch_interrupted())


class LegacyOnAfterRetire(CliCase):
    """a reviewer's ruling (b) on ba77fd1: re-enabling after a switch-off needs --force, and the
    forced one says so on the bus (an ask trigger)."""

    def retired_and_off(self):
        self.write_shared_token()
        self.legacy_on()
        transport.retire_token()
        os.unlink(transport.legacy_switch_path())

    def test_refused_without_force(self):
        self.retired_and_off()
        code, _, stderr = self.run_cli(["peer-token", "legacy", "on"])
        self.assertEqual(1, code)
        self.assertIn("token.retired", stderr)
        self.assertFalse(transport.legacy_enabled())

    def test_forced_is_recorded_as_after_retire(self):
        self.retired_and_off()
        code, _, stderr = self.run_cli(["peer-token", "legacy", "on", "--force"])
        self.assertEqual(0, code, stderr)
        self.assertTrue(transport.legacy_enabled())
        on = [e for e in self.events() if e.get("state") == "legacy-switch"]
        self.assertIn('"after_retire": true', json.dumps(on[-1]))
        self.assertIn('"via": "hand"', json.dumps(on[-1]))

    def test_a_first_hand_on_needs_no_force(self):
        code, _, stderr = self.run_cli(["peer-token", "legacy", "on"])
        self.assertEqual(0, code, stderr)
        on = [e for e in self.events() if e.get("state") == "legacy-switch"]
        self.assertNotIn("after_retire", json.dumps(on[-1]))


class HeldEventsF1F2(PeerTokenCase):

    def test_a_flood_that_stops_still_reports_its_count(self):
        t = 1_000_000.0
        for _ in range(200):
            api.limited_event("auth-refused", "10.0.0.9|unknown", 60, {"reason": "unknown"},
                              "m", "runner", "src", now=t)
        refused = [e for e in self.events() if e.get("state") == "auth-refused"]
        self.assertEqual(1, len(refused))
        self.assertEqual(0, api.flush_held_events(now=t + 30), "window not passed yet")
        self.assertEqual(1, api.flush_held_events(now=t + 61))
        refused = [e for e in self.events() if e.get("state") == "auth-refused"]
        self.assertEqual(2, len(refused))
        self.assertIn('"suppressed": 199', json.dumps(refused[-1]))
        self.assertEqual(0, api.flush_held_events(now=t + 200), "reported once")

    def test_an_unknown_bearer_leaves_an_auth_refused_event(self):
        self.assertEqual(401, self.get("/api/health", "ff" * 32))
        refused = [e for e in self.events() if e.get("state") == "auth-refused"]
        self.assertEqual(1, len(refused))
        self.assertIn('"reason": "unknown"', json.dumps(refused[0]))
        self.assertNotIn("ff" * 32, self.bus_text())

    # -- which request was refused (method, path, User-Agent), never the bearer ----------------

    def refused_get(self, path, secret, ua=None, peer="192.0.2.50", method="GET"):
        headers = {"Authorization": "Bearer %s" % secret, "Cookie": "sid=COOKIE-MARKER",
                   "X-Other": "HEADER-MARKER"}
        if ua is not None:
            headers["User-Agent"] = ua
        handler = _Handler(peer, path, headers)
        handler.command = method
        handler.do_GET()
        return handler.answers[0][0]

    def refused(self, state="auth-refused"):
        return [e for e in self.events() if e.get("state") == state]

    def test_an_unknown_bearer_refusal_names_the_request(self):
        self.assertEqual(401, self.refused_get("/api/jobs/abc/log", "ff" * 32, ua="probe/1.0"))
        fab = self.refused()[0]["fab"]
        self.assertEqual("GET", fab["method"])
        self.assertEqual("/api/jobs/abc/log", fab["path"])
        self.assertEqual("probe/1.0", fab["ua"])
        self.assertIs(False, fab["query"])
        self.assertEqual("unknown", fab["reason"])
        self.assertEqual("192.0.2.50", fab["source_ip"])
        self.assertNotIn("path_cut", fab)
        self.assertNotIn("ua_cut", fab)
        self.assertEqual("refused an unrecognised bearer from 192.0.2.50",
                         self.refused()[0]["msg"], "the msg keeps its federation template")

    def test_a_refusal_never_carries_the_bearer_or_another_header(self):
        bearer = "BEARER-MARKER-" + "ab" * 24
        self.assertEqual(401, self.refused_get(
            "/api/health?token=%s&x=1#%s" % (bearer, bearer), bearer, ua="probe/1.0"))
        fab = self.refused()[0]["fab"]
        self.assertEqual("/api/health", fab["path"])
        self.assertIs(True, fab["query"])
        text = self.bus_text()
        for marker in (bearer, bearer[:20], bearer[-12:], "Bearer", "COOKIE-MARKER",
                       "HEADER-MARKER", "token=", sha(bearer)[:16]):
            self.assertNotIn(marker, text)

    def test_a_refusal_cleans_and_bounds_the_callers_words(self):
        esc = "\x1b[2J"
        path = "/api/a\nb\r{\"state\":\"job-done\"}" + esc + "\u00e9 x" + "p" * 400
        ua = "agent\n" + esc + "\u2603\x00\x7f" + "u" * 400
        self.assertEqual(401, self.refused_get(path, "ff" * 32, ua=ua))
        fab = self.refused()[0]["fab"]
        self.assertEqual(api.REFUSED_PATH_MAX, len(fab["path"]))
        self.assertEqual(api.REFUSED_UA_MAX, len(fab["ua"]))
        self.assertIs(True, fab["path_cut"])
        self.assertIs(True, fab["ua_cut"])
        self.assertTrue(fab["path"].startswith('/api/a?b?{"state":"job-done"}?[2J??x'), fab["path"])
        self.assertTrue(fab["ua"].startswith("agent??[2J???"), fab["ua"])
        for value in (fab["path"], fab["ua"]):
            self.assertTrue(all(" " <= c <= "~" for c in value), value)
        self.assertNotIn(" ", fab["path"])
        raw = self.bus_text()
        self.assertEqual(1, len([ln for ln in raw.splitlines() if ln.strip()]),
                         "one request, one bus line")
        self.assertNotIn("\x1b", raw)
        self.assertNotIn("\\u001b", raw)

    def test_a_refusal_with_no_user_agent_or_an_odd_method(self):
        self.assertEqual(401, self.refused_get("/api/health", "ff" * 32, method="get\nX"))
        fab = self.refused()[0]["fab"]
        self.assertEqual("?", fab["method"])
        self.assertEqual("", fab["ua"])
        self.assertEqual({"method": "?", "path": "", "query": False, "ua": ""},
                         api.refusal_request_detail(None, None, None))
        self.assertEqual("?", api.refusal_request_detail("G" * 17, "/", "")["method"])

    def test_varying_the_path_or_agent_does_not_multiply_refusals(self):
        for n in range(50):
            self.assertEqual(401, self.refused_get("/api/p%d?q=%d" % (n, n), "ff" * 32,
                                                   ua="agent-%d" % n))
        self.assertEqual(1, len(self.refused()), "still one line per source per minute")
        self.assertEqual("/api/p0", self.refused()[0]["fab"]["path"])
        self.assertEqual([("auth-refused", "192.0.2.50|unknown")], list(api._EVENT_LAST))
        slot = api._EVENT_LAST[("auth-refused", "192.0.2.50|unknown")]
        self.assertEqual(1, api.flush_held_events(now=slot["last"] + 61))
        last = self.refused()[-1]["fab"]
        self.assertEqual(49, last["suppressed"])
        self.assertEqual("/api/p49", last["path"], "the held line names the latest held request")
        self.assertEqual("agent-49", last["ua"])

    def test_a_revoked_credential_refusal_names_the_request_too(self):
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        transport.revoke_peer_tokens(FP_A)
        self.assertEqual(401, self.refused_get("/api/jobs?x=%s" % SECRET_A, SECRET_A,
                                               ua="runner-client/2"))
        fab = self.refused()[0]["fab"]
        self.assertEqual(("revoked", "GET", "/api/jobs", True, "runner-client/2"),
                         (fab["reason"], fab["method"], fab["path"], fab["query"], fab["ua"]))
        self.assertNotIn(SECRET_A, self.bus_text())

    def test_a_legacy_refusal_names_the_request_too(self):
        shared = self.write_shared_token()
        self.assertEqual(401, self.refused_get("/api/runners?t=%s" % shared, shared,
                                               ua="old-tool/0.9"))
        fab = self.refused("legacy-auth-refused")[0]["fab"]
        self.assertEqual(("GET", "/api/runners", True, "old-tool/0.9"),
                         (fab["method"], fab["path"], fab["query"], fab["ua"]))
        self.assertNotIn(shared, self.bus_text())

    # -- only the path component of the request target (review N2 on 429728f3) ---------------

    def test_an_absolute_form_target_loses_its_scheme_and_authority(self):
        pw = "PW-MARKER-9f3a"
        cases = [
            ("http://user:%s@host.example/api/health" % pw, "/api/health"),
            ("HTTPS://USER:%s@HOST.EXAMPLE:8787/api/jobs/a?t=1" % pw, "/api/jobs/a"),
            ("hTtP://user:%s@host.example" % pw, "/"),
            ("http://user:%s@host.example?x=1" % pw, "/"),
            ("http://user:%s@[2001:db8::1]:8787/api/x#frag" % pw, "/api/x"),
            ("svn+ssh://user:%s@host.example/api/x" % pw, "/api/x"),
            ("//user:%s@host.example/api/x" % pw, "/api/x"),
            ("//user:%s@host.example" % pw, "/"),
            ("/user:%s@host.example/api/x" % pw, "/?/api/x"),
            ("http:///user:%s@host.example/api/x" % pw, "/?/api/x"),
            ("HTTP:///user:%s@host.example/api/x" % pw, "/?/api/x"),
            ("http:////user:%s@host.example/api/x" % pw, "/?/api/x"),
            ("http://front.example//user:%s@host.example/api/x" % pw, "/?/api/x"),
            ("///user:%s@host.example/api/x" % pw, "/?/api/x"),
            ("////user:%s@host.example" % pw, "/?"),
            ("http:///\\\\user:%s@host.example/api/x" % pw, "/?/api/x"),
            ("http:///api/x", "/api/x"),
            ("http://front.example//api//x", "/api//x"),
            ("/\\user:%s@host.example/api/x" % pw, "/?/api/x"),
            ("user:%s@host.example:443" % pw, "<authority>"),
            ("host.example:443", "<authority>"),
            ("http:/user:%s@host.example/api/x" % pw, "?"),
            ("http:user:%s@host.example/api/x" % pw, "?"),
            ("user:%s@host.example/api/x" % pw, "?"),
            ("://user:%s@host.example/api/x" % pw, "?"),
            ("\\\\user:%s@host.example\\x" % pw, "?"),
            ("1http://user:%s@host.example/x" % pw, "?"),
            ("*", "*"),
            ("", ""),
            ("/api/sessions/name@host/attach", "/api/sessions/name@host/attach"),
        ]
        for n, (target, want) in enumerate(cases):
            with self.subTest(target=target):
                api._EVENT_LAST.clear()
                before = len(self.refused())
                self.assertEqual(401, self.refused_get(target, "ff" * 32, ua="probe/1.0",
                                                       peer="192.0.2.%d" % (60 + n)))
                events_now = self.refused()
                self.assertEqual(before + 1, len(events_now))
                self.assertEqual(want, events_now[-1]["fab"]["path"])
                self.assertEqual("?" in target, events_now[-1]["fab"]["query"])
        text = self.bus_text()
        for marker in (pw, "PW-MARKER", "user:", "USER:", "host.example", "HOST.EXAMPLE",
                       "2001:db8"):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, text.replace("name@host", ""))
        self.assertEqual("<authority>", api.REFUSED_AUTHORITY_FORM)

    def test_a_refusal_msg_never_quotes_the_path_or_the_agent(self):
        # review N3: whatever mints an ask or a notice from a refusal copies identifiers only
        shared = self.write_shared_token()
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        transport.revoke_peer_tokens(FP_A)
        for secret in ("ff" * 32, SECRET_A, shared):
            self.assertEqual(401, self.refused_get("/PATH-MARKER/x", secret, ua="UA-MARKER/1"))
        lines = self.refused() + self.refused("legacy-auth-refused")
        self.assertEqual(3, len(lines))
        for ev in lines:
            self.assertEqual("/PATH-MARKER/x", ev["fab"]["path"])
            self.assertEqual("UA-MARKER/1", ev["fab"]["ua"])
            outside = dict(ev)
            del outside["fab"]
            self.assertNotIn("PATH-MARKER", json.dumps(outside))
            self.assertNotIn("UA-MARKER", json.dumps(outside))
            self.assertTrue(ev["msg"] and federation.FOREIGN_MSG_TEMPLATES[ev["state"]])
            self.assertEqual(ev["msg"], federation.foreign_line(ev)["msg"],
                             "the msg is still its fixed federation template")

    def test_the_request_detail_does_not_cross_machines(self):
        self.assertEqual(401, self.refused_get("/api/secret-looking/path", "ff" * 32,
                                               ua="UA-STAYS-HOME"))
        line = federation.foreign_line(self.refused()[0])
        self.assertEqual("192.0.2.50", line["fab"]["source_ip"])
        for key in ("method", "path", "query", "ua", "path_cut", "ua_cut"):
            self.assertNotIn(key, line["fab"])
        self.assertNotIn("UA-STAYS-HOME", json.dumps(line))
        self.assertNotIn("secret-looking", json.dumps(line))

    def test_the_limiter_memory_is_bounded(self):
        saved = api._EVENT_LAST_MAX
        api._EVENT_LAST_MAX = 5
        try:
            for n in range(12):
                api.limited_event("auth-refused", "src-%d" % n, 60, {}, "m", "r", "s",
                                  now=1000.0 + n)
            self.assertLessEqual(len(api._EVENT_LAST), 5)
            self.assertIn(("auth-refused", "src-11"), api._EVENT_LAST, "newest kept")
        finally:
            api._EVENT_LAST_MAX = saved

    def test_a_legacy_hit_is_on_disk_at_once(self):
        transport.note_legacy_hit("10.0.0.7")
        self.assertIn("10.0.0.7", transport.read_auth_stats()["legacy"])

    def test_this_node_in_its_own_runners_does_not_block_the_sunset(self):
        self.admit(FP_A, "pi-1")
        transport.accept_peer_token("pi-1", sha(SECRET_A))
        self.get("/api/health", SECRET_A)
        os.makedirs(os.path.dirname(transport.fingerprint_path()), exist_ok=True)
        with open(transport.fingerprint_path(), "w", encoding="utf-8") as f:
            f.write(FP_B + "\n")
        with open(os.path.join(self.tmp, "runners"), "w", encoding="utf-8") as f:
            f.write("%s falcon os=linux\n" % FP_B)
        self.admit(FP_B, "falcon")
        ready, lines = transport.sunset_evidence()
        self.assertTrue(ready, lines)


if __name__ == "__main__":
    unittest.main()
