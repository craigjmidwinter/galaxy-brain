"""Runner address reporting: the dock swap, the shared dock lease, and failover.

The incident these pin down (2026-10-07): host-b ran `gbd --bind 192.0.2.14`; alice
plugged it into a USB-C dock whose NIC took the lease 203.0.113.200 — the lease the Mac had
held on the same dock before — and the conductor lost it. The runner could still reach the
conductor, because its traffic to the conductor is outbound. So:

  * the runner reports its addresses on that outbound pull, keyed on its fingerprint;
  * the conductor records them, puts `runner-address-changed` (old -> new) on the bus, and
    fails over to them;
  * a second machine that later holds the same dock address takes the address with it and is
    never mistaken for the first — by the book, and by the fingerprint the runner answers with.

Every test runs against a throwaway state dir and bus (CONTRACT §0.2). The servers are real
sockets on loopback; the 10.0.* addresses are only ever data, never bound, except where a
test says otherwise.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest

from galaxybrain import (addresses, api, bus, federation, redirect_state, restore_env,
                         runner as runner_mod, transport)

FP_HOSTB = "SHA256:EXAMPLEaxampleEXAMPLEexampleEXAMPLEexample0"
FP_LAPTOP = "SHA256:EXAMPLEbxampleEXAMPLEexampleEXAMPLEexample0"
FP_STRANGER = "SHA256:EXAMPLEcxampleEXAMPLEexampleEXAMPLEexample0"

OLD = "192.0.2.14"     # host-b on Wi-Fi
DOCK = "203.0.113.200"    # the dock's lease: the Mac's yesterday, host-b's today


#: The conductor the address tests serve as: peer records pin it and the server states it.
CONDUCTOR_FP = "SHA256:" + "c" * 43


class StateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-addresses-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        saved = redirect_state(self.tmp)
        self.addCleanup(restore_env, saved)
        with open(os.path.join(self.tmp, "trusted-networks"), "w") as f:
            f.write("192.0.2.0/24\n198.51.100.0/24\n203.0.113.0/24\n")
        with open(os.path.join(self.tmp, "runners"), "w") as f:
            f.write("%s host-b os=windows,host=%s,port=8787\n" % (FP_HOSTB, OLD))
            f.write("%s laptop os=darwin,host=%s,port=8787\n" % (FP_LAPTOP, DOCK))
        token = os.path.join(self.tmp, "token")
        with open(token, "w") as f:
            f.write("ab" * 32 + "\n")
        os.chmod(token, 0o600)
        open(os.path.join(self.tmp, "legacy-token-ok"), "w").close()   # shared-token world (R1)
        self.servers = []
        self._threads_before = set(threading.enumerate())
        self.addCleanup(self._stop_servers)

    def _stop_servers(self):
        # Stop every server AND wait for the handler threads it started (daemon threads, which
        # `server_close` does not join), as test_api's servers do: a handler still running after
        # this test's state dir is gone and its environment restored must not overlap the next
        # test (the w1 gate's native crash ran this class's test, then test_api.AuthGuard).
        for httpd, ctx in self.servers:
            ctx.stop.set()
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        for t in set(threading.enumerate()) - self._threads_before:
            if t is not threading.current_thread():
                t.join(5)

    def bus_events(self, state=None):
        out = []
        try:
            with open(bus.bus_path(), "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        ev = json.loads(line)
                        if state is None or ev.get("state") == state:
                            out.append(ev)
        except OSError:
            pass
        return out

    def serve(self, name="conductor", fingerprint=None):
        # a server states who it is by default (the fingerprint check fails closed); "" means a server that says nothing
        fingerprint = CONDUCTOR_FP if fingerprint is None else fingerprint
        ctx = api.Context(name=name, fingerprint=fingerprint, bind="127.0.0.1", port=0,
                          source="runner/%s" % name)
        httpd, _thread = api.serve(ctx, bind="127.0.0.1", port=0)
        self.servers.append((httpd, ctx))
        return httpd.server_address[1]

    def report(self, fp, addrs, name=""):
        return addresses.make_report(fp, name, addrs, 8787)


class WhichAddressesCount(StateCase):
    def test_only_private_trusted_non_loopback_addresses_are_usable(self):
        self.assertTrue(addresses.usable(DOCK))
        for bad in ("127.0.0.1", "0.0.0.0", "8.8.8.8", "169.254.10.1", "10.0.0.5",
                    "fe80::1%en0", "not-an-ip", ""):
            self.assertFalse(addresses.usable(bad), bad)

    def test_lan_addresses_filters_and_dedupes_the_listing(self):
        found = addresses.lan_addresses(
            local=lambda: ["127.0.0.1", DOCK, "10.0.0.5", DOCK + "/24", "8.8.8.8", OLD])
        self.assertEqual([DOCK, OLD], found)

    def test_a_broken_lister_is_an_empty_list_not_a_crash(self):
        def boom():
            raise OSError("no ip binary")
        self.assertEqual([], addresses.lan_addresses(local=boom))

    def test_report_round_trips_and_garbage_is_refused(self):
        text = addresses.encode_report(self.report(FP_HOSTB, [DOCK]))
        self.assertEqual([DOCK], addresses.decode_report(text)["addresses"])
        for junk in ("", "{", "[]", json.dumps({"v": 99}), json.dumps({"v": 1}),
                     json.dumps({"v": 1, "fingerprint": "x", "addresses": "1.2.3.4"}),
                     "x" * (addresses.MAX_REPORT_BYTES + 1)):
            with self.assertRaises(ValueError):
                addresses.decode_report(junk)


class TheDockSwap(StateCase):
    """host-b moves from Wi-Fi to the dock. The conductor follows, by fingerprint."""

    def test_first_report_from_a_new_address_is_one_change_from_the_label(self):
        result = addresses.record_report(self.report(FP_HOSTB, [DOCK]), seen_from=DOCK)
        self.assertTrue(result["recorded"])
        change = result["changes"][0]
        self.assertEqual((FP_HOSTB, [OLD], [DOCK]),
                         (change["fingerprint"], change["old"], change["new"]))
        self.assertEqual([DOCK], addresses.address_list(FP_HOSTB, [OLD])[:1])

    def test_a_report_that_matches_the_label_is_recorded_silently(self):
        result = addresses.record_report(self.report(FP_HOSTB, [OLD]))
        self.assertEqual(("unchanged", []), (result["reason"], result["changes"]))

    def test_reordering_is_not_news_but_a_new_set_is(self):
        addresses.record_report(self.report(FP_HOSTB, [OLD, DOCK]))
        self.assertEqual([], addresses.record_report(
            self.report(FP_HOSTB, [DOCK, OLD]))["changes"])
        self.assertEqual(1, len(addresses.record_report(
            self.report(FP_HOSTB, [DOCK]))["changes"]))

    def test_unknown_fingerprints_and_unusable_addresses_are_not_recorded(self):
        self.assertFalse(addresses.record_report(
            self.report(FP_STRANGER, [DOCK]))["recorded"])
        self.assertFalse(addresses.record_report(
            self.report(FP_HOSTB, ["8.8.8.8", "127.0.0.1"]), seen_from="127.0.0.1")
            ["recorded"])
        self.assertEqual({}, addresses.read_book())

    def test_the_address_that_answered_leads_until_the_runner_moves_away_from_it(self):
        addresses.record_report(self.report(FP_HOSTB, [OLD, DOCK]))
        addresses.record_answered(FP_HOSTB, DOCK)
        self.assertEqual(DOCK, addresses.address_list(FP_HOSTB, [OLD])[0])
        addresses.record_report(self.report(FP_HOSTB, [OLD]))   # undocked
        self.assertEqual(OLD, addresses.address_list(FP_HOSTB, [OLD])[0])
        self.assertEqual("", addresses.read_book()[FP_HOSTB].get("answered"))

    def test_the_whole_swap_over_http_puts_one_event_on_the_bus(self):
        """Runner on Wi-Fi, then docked: its pull carries the report, the conductor follows."""
        port = self.serve()
        listing = {"addrs": [OLD]}
        runner = runner_mod.Runner(
            name="host-b", identity={"fingerprint": FP_HOSTB},
            conductor={"name": "conductor", "host": "127.0.0.1", "port": port, "fingerprint": CONDUCTOR_FP},
            local_addresses=lambda: list(listing["addrs"]))
        runner.refresh_addresses(force=True)
        runner.fetch(0)
        self.assertEqual([], self.bus_events("runner-address-changed"),
                         "the Wi-Fi address matches the label: nothing moved")
        runner.fetch(0)
        self.assertIsNone(runner.due_report(), "an accepted report is not resent every poll")

        listing["addrs"] = [DOCK]                                       # plugged into the dock
        self.assertTrue(runner.refresh_addresses(force=True))
        self.assertIsNotNone(runner.due_report())
        runner.fetch(0)
        moved = self.bus_events("runner-address-changed")
        self.assertEqual(1, len(moved))
        self.assertEqual("runner/host-b", moved[0]["session"])
        self.assertEqual(([OLD], [DOCK]), (moved[0]["fab"]["old"], moved[0]["fab"]["new"]))
        self.assertEqual(FP_HOSTB, moved[0]["fab"]["fingerprint"])
        self.assertEqual([DOCK], addresses.read_book()[FP_HOSTB]["addresses"])

    def test_the_report_is_resent_once_per_heartbeat(self):
        runner = runner_mod.Runner(
            name="host-b", identity={"fingerprint": FP_HOSTB},
            conductor={"name": "conductor", "host": "127.0.0.1", "port": 1},
            local_addresses=lambda: [DOCK])
        runner.refresh_addresses(force=True)
        report = runner.due_report()
        runner.report_sent(report, "unchanged")
        self.assertIsNone(runner.due_report())
        runner._reported_at -= runner_mod.HEALTH_EVERY_S + 1
        self.assertIsNotNone(runner.due_report())

    def test_the_conductor_itself_reports_to_nobody(self):
        runner = runner_mod.Runner(name="falcon", identity={"fingerprint": FP_LAPTOP},
                                   conductor={}, local_addresses=lambda: [DOCK])
        runner.refresh_addresses(force=True)
        self.assertIsNone(runner.due_report())

    def test_a_bad_report_never_costs_the_runner_its_bus_read(self):
        port = self.serve()
        peer = {"name": "conductor", "host": "127.0.0.1", "port": port, "fingerprint": CONDUCTOR_FP,
                "_report": "{not json"}
        text, _offset = transport.fetch_since(peer, 0)
        self.assertEqual("", text)
        self.assertTrue(peer["_report_result"].startswith("ignored"))

    def test_heartbeat_and_online_carry_the_addresses(self):
        runner = runner_mod.Runner(name="host-b", identity={"fingerprint": FP_HOSTB},
                                   conductor={}, local_addresses=lambda: [DOCK])
        runner.refresh_addresses(force=True)
        runner.announce()
        runner.health_event()
        for state in ("runner-online", "runner-health"):
            self.assertEqual([DOCK], self.bus_events(state)[-1]["fab"]["addresses"], state)


class OneDockTwoMachines(StateCase):
    """The Mac held 203.0.113.200 on the dock; now host-b does. Never confuse them."""

    def test_a_newer_report_evicts_the_address_from_the_other_fingerprint(self):
        addresses.record_report(self.report(FP_LAPTOP, [DOCK]))
        result = addresses.record_report(self.report(FP_HOSTB, [DOCK]))
        by_fp = dict((c["fingerprint"], c) for c in result["changes"])
        self.assertEqual([], by_fp[FP_LAPTOP]["new"])
        self.assertIn("host-b", by_fp[FP_LAPTOP]["cause"])
        self.assertEqual([DOCK], by_fp[FP_HOSTB]["new"])
        book = addresses.read_book()
        self.assertEqual([], book[FP_LAPTOP]["addresses"])
        self.assertEqual([DOCK], book[FP_HOSTB]["addresses"])

    def test_a_stale_label_another_machine_now_reports_is_not_tried(self):
        """The laptop's `host=` still says the dock address; host-b has it now."""
        addresses.record_report(self.report(FP_HOSTB, [DOCK]))
        addresses.record_report(self.report(FP_LAPTOP, ["192.0.2.11"]))
        self.assertEqual(["192.0.2.11"], addresses.address_list(FP_LAPTOP, [DOCK]))

    def test_with_nothing_else_left_the_label_is_still_tried(self):
        """...and the fingerprint check on the answer is what keeps that honest."""
        addresses.record_report(self.report(FP_HOSTB, [DOCK]))
        self.assertEqual([DOCK], addresses.address_list(FP_LAPTOP, [DOCK]))

    def test_the_wrong_machine_answering_is_an_absence_not_its_bus(self):
        port = self.serve(name="host-b", fingerprint=FP_HOSTB)
        laptop = {"name": "laptop", "host": "127.0.0.1", "port": port,
                  "fingerprint": FP_LAPTOP}
        with self.assertRaises(transport.WrongPeer):
            transport.fetch_bytes_since(laptop, 0)
        with self.assertRaises(transport.Unreachable):       # every caller already survives it
            transport.fetch_health(laptop)
        right = dict(laptop, fingerprint=FP_HOSTB)
        self.assertTrue(transport.fetch_bytes_since(right, 0).stated)

    def test_a_peer_that_does_not_say_who_it_is_is_refused(self):
        """It used to be believed (a peer older than the header). FIX-SCOPE-gb-federation-auth item 4: the check fails closed,
        because anything answering at a peer's address can also say nothing."""
        port = self.serve(name="old", fingerprint="")
        peer = {"name": "old", "host": "127.0.0.1", "port": port, "fingerprint": FP_LAPTOP}
        with self.assertRaises(transport.WrongPeer):
            transport.fetch_bytes_since(peer, 0)


class Failover(StateCase):
    def _dead_port(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def test_candidates_are_peer_records_best_first_and_url_peers_are_left_alone(self):
        addresses.record_report(self.report(FP_HOSTB, [DOCK]))
        peer = {"name": "host-b", "fingerprint": FP_HOSTB, "host": OLD, "port": 8787}
        self.assertEqual([DOCK, OLD], [c["host"] for c in addresses.candidates(peer)])
        pinned = dict(peer, url="http://%s:8787" % OLD)
        self.assertEqual([pinned], addresses.candidates(pinned))

    def test_a_dead_address_falls_through_to_the_live_one_and_is_remembered(self):
        live = self.serve(name="host-b", fingerprint=FP_HOSTB)
        calls = []

        def call(peer, offset):
            calls.append(peer["host"])
            if peer["host"] == "dead":
                raise transport.Unreachable("dead")
            return ("ok", peer["host"])

        book = {FP_HOSTB: {"addresses": ["dead", "127.0.0.1"], "answered": ""}}
        addresses._write_book(book)
        peer = {"name": "host-b", "fingerprint": FP_HOSTB, "port": live}
        orig = addresses._port_open
        addresses._port_open = lambda p, timeout_s=0: True
        try:
            result = addresses.fetch_with_failover(peer, call, 0, remember=True)
        finally:
            addresses._port_open = orig
        self.assertEqual(("ok", "127.0.0.1"), result)
        self.assertEqual(["dead", "127.0.0.1"], calls)
        self.assertEqual("127.0.0.1", addresses.read_book()[FP_HOSTB]["answered"])

    def test_a_closed_port_costs_a_probe_not_a_fetch(self):
        dead = self._dead_port()
        peer = {"name": "x", "host": "127.0.0.1", "port": dead}
        self.assertFalse(addresses._port_open(peer, timeout_s=0.5))

    def test_the_wrong_machine_is_skipped_and_forgotten(self):
        def call(peer):
            if peer["host"] == "imposter":
                raise transport.WrongPeer("laptop answered")
            return peer["host"]
        addresses._write_book({FP_HOSTB: {"addresses": ["imposter", "real"]}})
        peer = {"name": "host-b", "fingerprint": FP_HOSTB, "port": 1}
        orig = addresses._port_open
        addresses._port_open = lambda p, timeout_s=0: True
        try:
            self.assertEqual("real", addresses.fetch_with_failover(peer, call, remember=True))
        finally:
            addresses._port_open = orig
        self.assertEqual(["real"], addresses.read_book()[FP_HOSTB]["addresses"])

    def test_one_candidate_is_exactly_the_old_call(self):
        peer = {"name": "x", "host": OLD, "port": 8787}
        self.assertEqual(peer, addresses.fetch_with_failover(peer, lambda p: p))

    def test_the_mirror_finds_a_runner_whose_line_has_no_address_from_its_report(self):
        with open(os.path.join(self.tmp, "runners"), "a") as f:
            f.write("%s stranger os=linux\n" % FP_STRANGER)
        addresses.record_report(self.report(FP_STRANGER, ["198.51.100.5"]))
        peers, problems = federation.inventory_peers(token="t")
        by_name = dict((p["name"], p) for p in peers)
        self.assertEqual("198.51.100.5", by_name["stranger"]["host"])
        self.assertFalse([p for p in problems if "stranger" in p])


@unittest.skipUnless(sys.platform.startswith("linux"),
                     "binds 127.0.0.2/127.0.0.3, which only Linux answers without an alias")
class LanBindFollowsTheInterfaces(StateCase):
    """`--bind lan`: one socket per address, re-bound as they change, never 0.0.0.0."""

    def test_rebind_closes_the_gone_and_opens_the_new(self):
        runner = runner_mod.Runner(name="host-b", bind="lan", port=0,
                                   identity={"fingerprint": FP_HOSTB}, conductor={},
                                   local_addresses=lambda: [])
        self.addCleanup(runner.shutdown, "test over")
        runner.addresses = ["127.0.0.2"]
        runner.rebind()
        self.assertEqual({"127.0.0.1", "127.0.0.2"}, set(runner._servers))
        socket.create_connection(("127.0.0.2", runner.port), timeout=2).close()

        runner.addresses = ["127.0.0.3"]                                 # the dock
        runner.rebind()
        self.assertEqual({"127.0.0.1", "127.0.0.3"}, set(runner._servers))
        socket.create_connection(("127.0.0.3", runner.port), timeout=2).close()
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.2", runner.port), timeout=2).close()

    def test_lan_mode_never_binds_the_unspecified_address(self):
        runner = runner_mod.Runner(name="host-b", bind="lan", port=0,
                                   identity={"fingerprint": FP_HOSTB}, conductor={},
                                   local_addresses=lambda: [])
        self.addCleanup(runner.shutdown, "test over")
        runner.addresses = ["0.0.0.0", "8.8.8.8"]
        runner.rebind()
        self.assertEqual({"127.0.0.1"}, set(runner._servers))
        self.assertEqual("127.0.0.1", runner.bind)


class GbdAcceptsLan(StateCase):
    def test_gbd_takes_lan_as_a_keyword_and_the_guard_still_refuses_it_as_an_address(self):
        import subprocess
        gbd = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "bin", "gbd")
        proc = subprocess.run([sys.executable, gbd, "--once", "--bind", "lan", "--no-mirror"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=dict(os.environ), timeout=60)
        self.assertEqual(0, proc.returncode, proc.stderr.decode("utf-8", "replace"))
        self.assertEqual("127.0.0.1", json.loads(proc.stdout.decode("utf-8"))["bind"])
        with self.assertRaises(transport.BindRefused):
            transport.resolve_bind("lan")       # the keyword lives in gbd, not in the guard


if __name__ == "__main__":
    unittest.main()
