"""Tests for galaxybrain.federation — the read-federation mirror (PLAN D-12, T6.3).

Three rules govern this file:

1. **Nothing is written outside a `mkdtemp()`.** `FABRIC_STATE` and `FABRIC_BUS` are
   redirected in `setUp` and restored in `tearDown` (CONTRACT §0.2). The "origin" bus lives in
   memory inside a test HTTP handler, so not even the far end is a real file.
2. **No test makes a real outbound connection.** The origin server is `http.server` bound to
   `127.0.0.1` on port 0; the outage tests aim at a loopback port that was just released.
   Nothing here resolves or dials host-a.
3. **The acceptance cases come from PLAN D-18's replication template**, which is why the
   assertions are shaped as *counts per identity* rather than "the event is present": D-12's
   promise is exactly-once, and only a count can fail when a mirror duplicates.

The cases, and the failure each one would catch:

  * a full mirror stamps `(origin, origin_offset)` on every line, verbatim otherwise
  * the mirror fed its OWN output produces nothing (loop prevention by construction)
  * the same fetch replayed yields exactly one copy per identity (monotone compare)
  * a daemon restart mid-stream (module thrown away and reloaded) keeps exactly-once
  * a transport outage mid-run loses nothing and emits NO bus event at all
  * a shrunken origin emits exactly one `federation-reset`, STOPS, and does not silently
    swallow the post-rotation events
  * a torn trailing line at the source is picked up whole on the next pass
  * the server-stated offset (`X-Fabric-Bus-Offset`, CONTRACT §16.3) beats local arithmetic
  * a server that omits that header is REFUSED, not mirrored on inferred arithmetic
    (CONTRACT §16.9) — and the refusal is a named exception, never a quiet "0 mirrored"
  * one undecodable byte in a batch leaves every later `origin_offset` byte-correct
"""
from __future__ import annotations

import importlib
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import galaxybrain
from galaxybrain import bus, events, federation, labels, transport


# ----- the origin: a stand-in for wave 2's GET /api/bus ---------------------

#: The test origin's pinned identity: peer records carry it, and the handler states it (the fingerprint check fails closed).
ORIGIN_FP = "SHA256:" + "O" * 43


class _OriginHandler(BaseHTTPRequestHandler):
    """A compliant `/api/bus`: bearer-checked, GET-only, byte-offset addressed.

    It reproduces the two behaviours federation is written against: `bus.read_from`'s reset to
    0 when the requested offset is past EOF, and CONTRACT §16.3's `X-Fabric-Bus-Offset` naming
    the offset the bytes actually start at. `stated_offset` overrides the header so a test can
    prove the client trusts the server's statement over its own arithmetic.
    """

    server_version = "fabric-origin-test/0"
    body = b""
    token = ""
    stated_offset = None          # None -> state the true served offset
    send_header_at_all = True     # False -> a non-compliant server that omits §16.3's header
    fingerprint = ""              # what it says it is (X-Fabric-Fingerprint); set to ORIGIN_FP in setUp

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        presented = transport.bearer_token(self.headers.get("Authorization"))
        if not presented or presented != _OriginHandler.token:
            self.send_response(401)
            self.end_headers()
            return
        if not self.path.startswith(transport.BUS_ROUTE):
            self.send_response(404)
            self.end_headers()
            return
        start = 0
        if "?" in self.path:
            for pair in self.path.split("?", 1)[1].split("&"):
                if pair.startswith("from="):
                    start = int(pair[len("from="):] or 0)
        if start > len(_OriginHandler.body):
            start = 0                       # bus.read_from's reset-past-EOF behaviour
        chunk = _OriginHandler.body[start:]
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Content-Length", str(len(chunk)))
        if _OriginHandler.fingerprint:
            self.send_header(transport.FINGERPRINT_HEADER, _OriginHandler.fingerprint)
        if _OriginHandler.send_header_at_all:
            stated = _OriginHandler.stated_offset
            self.send_header(transport.OFFSET_HEADER,
                             str(start if stated is None else stated))
        self.end_headers()
        self.wfile.write(chunk)


def runner_line(name, msg, ts=1786979563):
    """One event as a runner would really write it — a full fabric event, not a stub."""
    ev = events.fabric_event("runner-health", name, {"jobs_running": 1}, msg,
                             "runner/%s" % name)
    ev["ts"] = ts
    # `msg` here is often free text, which the mirror does not carry (federation.foreign_line:
    # only a msg matching its state's template crosses), so the label rides `cwd` too
    ev["cwd"] = msg
    return ev


def encode(evs):
    """The origin's bus bytes, and the byte offset of each line's first byte."""
    body = b""
    offsets = []
    for ev in evs:
        offsets.append(len(body))
        body += (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")
    return body, offsets


class _MirrorCase(unittest.TestCase):
    """Base: a throwaway state dir, a throwaway local bus, and one in-memory origin."""

    peer_name = "host-a"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-federation-test-")
        self._saved = {k: os.environ.get(k) for k in ("FABRIC_STATE", "FABRIC_BUS",
                                                      "CC_COCKPIT_STATE")}
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ.pop("CC_COCKPIT_STATE", None)

        self.token = transport.ensure_token()
        open(transport.legacy_switch_path(), "w").close()   # the shared-token world (R1 legacy switch)
        _OriginHandler.token = self.token
        _OriginHandler.body = b""
        _OriginHandler.stated_offset = None
        _OriginHandler.send_header_at_all = True
        _OriginHandler.fingerprint = ORIGIN_FP

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _OriginHandler)
        # A short poll interval only so `shutdown()` returns promptly: the default 0.5s per
        # test would add twenty seconds to the suite, and a slow suite stops being run.
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.01})
        self.thread.daemon = True
        self.thread.start()
        self.peer = {"name": self.peer_name, "host": "127.0.0.1",
                     "port": self.server.server_address[1], "fingerprint": ORIGIN_FP}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    # --- origin helpers ---

    def set_origin(self, evs):
        body, offsets = encode(evs)
        _OriginHandler.body = body
        return body, offsets

    def append_origin(self, evs):
        extra, _ = encode(evs)
        start = len(_OriginHandler.body)
        _OriginHandler.body += extra
        offsets, pos = [], start
        for ev in evs:
            offsets.append(pos)
            pos += len((json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8"))
        return offsets

    def dead_peer(self):
        """The same peer at a loopback port nobody is listening on — a simulated outage.

        Same `name`, so it shares the cursor: the point of the test is that the mirror's state
        is per-origin, not per-socket.
        """
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return {"name": self.peer_name, "host": "127.0.0.1", "port": port}

    # --- local bus helpers ---

    def local_raw(self):
        try:
            with open(bus.bus_path(), "r", encoding="utf-8") as f:
                return [line for line in f.read().splitlines() if line.strip()]
        except OSError:
            return []

    def local_events(self):
        return [bus.parse(line) for line in self.local_raw()]

    def identity_counts(self):
        """`{(origin, origin_offset): count}` — D-18's exactly-once measurement."""
        counts = {}
        for ev in self.local_events():
            if ev is None or "origin" not in ev:
                continue
            key = (ev["origin"], ev["origin_offset"])
            counts[key] = counts.get(key, 0) + 1
        return counts

    def local_states(self):
        return [ev.get("state") for ev in self.local_events() if ev]

    def cursor_record(self):
        """The raw cursor JSON, so a test can assert it is ONE record, not two writes."""
        with open(federation.cursor_path(self.peer_name), "r", encoding="utf-8") as f:
            return json.loads(f.read())


# ----- the mirrored line itself ---------------------------------------------

class TestMirroredLine(_MirrorCase):

    def test_two_keys_added_and_nothing_else_changed(self):
        source = runner_line("host-a", "runner host-a healthy: 1 job(s) running")
        line = federation.mirrored_line(source, "host-a", 2635)
        self.assertEqual("host-a", line["origin"])
        self.assertEqual(2635, line["origin_offset"])
        stripped = dict(line)
        stripped.pop("origin")
        stripped.pop("origin_offset")
        self.assertEqual(source, stripped)
        # docs/EVENTS.md §8 prints the two keys last; keep it that way for readers diffing
        # a mirrored line against its original.
        self.assertEqual(["origin", "origin_offset"], list(line.keys())[-2:])

    def test_a_mirrored_line_still_validates(self):
        line = federation.mirrored_line(runner_line("host-a", "hi"), "host-a", 0)
        self.assertEqual([], events.validate(line),
                         "stamping must not break the schema; validate() allows extra keys")

    def test_refuses_an_already_mirrored_line(self):
        """Loop prevention BY CONSTRUCTION: the builder itself refuses (PROPOSALS §3.2)."""
        once = federation.mirrored_line(runner_line("host-a", "hi"), "host-a", 0)
        with self.assertRaises(ValueError):
            federation.mirrored_line(once, "laptop", 10)
        # …including a line carrying only the offset half, which is malformed, not local.
        half = runner_line("host-a", "hi")
        half["origin_offset"] = 5
        self.assertTrue(federation.is_mirrored(half))
        with self.assertRaises(ValueError):
            federation.mirrored_line(half, "host-a", 10)

    def test_refuses_junk_and_bad_offsets(self):
        with self.assertRaises(ValueError):
            federation.mirrored_line("not json at all", "host-a", 0)
        with self.assertRaises(ValueError):
            federation.mirrored_line("[1, 2, 3]", "host-a", 0)   # JSON, but not an object
        with self.assertRaises(ValueError):
            federation.mirrored_line(runner_line("s", "x"), "host-a", -1)
        with self.assertRaises(ValueError):
            federation.mirrored_line(runner_line("s", "x"), "host-a", "later")

    def test_is_mirrored_is_total(self):
        self.assertFalse(federation.is_mirrored(None))
        self.assertFalse(federation.is_mirrored("string"))
        self.assertFalse(federation.is_mirrored({"state": "runner-health"}))
        self.assertTrue(federation.is_mirrored({"origin": "host-a"}))

    def test_peer_names_that_would_escape_the_state_dir_are_refused(self):
        """`cursor_path` builds a filename from this name; `../` is a traversal, not a name."""
        for bad in ("../evil", "a/b", "", None, "with space", "x" * 100):
            with self.assertRaises(ValueError):
                federation.cursor_path(bad)
        self.assertTrue(federation.cursor_path(self.peer).endswith(
            os.path.join("federation", "host-a.cursor")))


# ----- the replication template (PLAN D-18 / T6.3) --------------------------

class TestFullMirror(_MirrorCase):

    def test_every_line_gets_its_origin_and_true_byte_offset(self):
        evs = [runner_line("host-a", "one"),
               runner_line("host-a", "twö — non-ascii shifts every later offset"),
               runner_line("host-a", "three")]
        body, offsets = self.set_origin(evs)

        result = federation.mirror_once(self.peer)

        self.assertEqual(3, result.mirrored)
        self.assertEqual(len(body), result.offset)
        self.assertEqual(offsets[-1], result.last_mirrored_offset)
        mirrored = self.local_events()
        self.assertEqual(3, len(mirrored))
        for ev, source, offset in zip(mirrored, evs, offsets):
            self.assertEqual("host-a", ev["origin"])
            self.assertEqual(offset, ev["origin_offset"])
            stripped = dict(ev)
            stripped.pop("origin")
            stripped.pop("origin_offset")
            # verbatim, but for a free-text msg (not its state's template), which stays home
            self.assertEqual(dict(source, msg=""), stripped, "a mirror is verbatim")
        self.assertEqual({(("host-a"), o): 1 for o in offsets}, self.identity_counts())

    def test_local_offset_is_not_identity(self):
        """The same event sits at a different local offset than it had at the origin."""
        bus.append(events.fabric_event("runner-online", "laptop", {}, "local noise",
                                       "runner/laptop"))
        _, offsets = self.set_origin([runner_line("host-a", "first line at origin 0")])
        federation.mirror_once(self.peer)
        mirrored = self.local_events()[-1]
        self.assertEqual(0, mirrored["origin_offset"])
        self.assertGreater(len(self.local_raw()[0]), 0)
        self.assertEqual(2, len(self.local_raw()))          # local position != 0

    def test_the_cursor_is_one_atomic_record(self):
        """offset, dedup watermark and observed size move together or not at all."""
        body, offsets = self.set_origin([runner_line("host-a", "a"),
                                         runner_line("host-a", "b")])
        federation.mirror_once(self.peer)
        record = self.cursor_record()
        self.assertEqual(len(body), record["offset"])
        self.assertEqual(offsets[-1], record["last_mirrored_offset"])
        self.assertEqual(len(body), record["origin_size"])
        self.assertNotIn("mirroring", record, "an active mirror does not mark itself stopped")

    def test_a_non_fabric_line_is_mirrored_verbatim_too(self):
        """A mirror reproduces what the peer recorded; filtering is the consumer's policy."""
        hook = {"ts": 1, "session": "cc-cockpit", "window": "0", "state": "prompt-idle",
                "msg": "hook event", "cwd": "", "ntype": "", "source": "hook",
                "mid": "", "last_msg": ""}
        self.set_origin([hook])
        result = federation.mirror_once(self.peer)
        self.assertEqual(1, result.mirrored)
        self.assertEqual("prompt-idle", self.local_events()[0]["state"])

    def test_unparseable_line_is_skipped_without_shifting_later_offsets(self):
        good_a = json.dumps(runner_line("host-a", "a")) + "\n"
        junk = "}{ this is not json\n"
        good_b = json.dumps(runner_line("host-a", "b")) + "\n"
        _OriginHandler.body = (good_a + junk + good_b).encode("utf-8")

        result = federation.mirror_once(self.peer)

        self.assertEqual(2, result.mirrored)
        self.assertEqual(1, result.skipped_unparseable)
        self.assertEqual([0, len((good_a + junk).encode("utf-8"))],
                         [ev["origin_offset"] for ev in self.local_events()])


class TestNeverReMirrors(_MirrorCase):

    def test_feeding_the_mirror_its_own_output_produces_nothing(self):
        """The strongest form of the loop test: the origin serves what we already mirrored."""
        self.set_origin([runner_line("host-a", "one"), runner_line("host-a", "two")])
        federation.mirror_once(self.peer)
        before = self.local_raw()
        self.assertEqual(2, len(before))

        # A second peer whose bus IS our local bus — i.e. somebody federated us back.
        _OriginHandler.body = ("\n".join(before) + "\n").encode("utf-8")
        loop_peer = dict(self.peer)
        loop_peer["name"] = "laptop"

        result = federation.mirror_once(loop_peer)

        self.assertEqual(0, result.mirrored)
        self.assertEqual(2, result.skipped_mirrored)
        self.assertEqual(before, self.local_raw(), "nothing was appended")
        self.assertEqual(2, len(self.identity_counts()))
        # …and it stays that way however many times it runs.
        federation.mirror_once(loop_peer)
        federation.mirror_once(loop_peer)
        self.assertEqual(before, self.local_raw())


class TestExactlyOnce(_MirrorCase):

    def test_the_same_fetch_twice_yields_one_copy_per_identity(self):
        _, offsets = self.set_origin([runner_line("host-a", "one"),
                                      runner_line("host-a", "two"),
                                      runner_line("host-a", "three")])
        first = federation.mirror_once(self.peer)
        second = federation.mirror_once(self.peer)

        self.assertEqual(3, first.mirrored)
        self.assertEqual(0, second.mirrored)
        self.assertEqual({("host-a", o): 1 for o in offsets}, self.identity_counts())

    def test_a_replayed_batch_is_refused_by_the_monotone_compare_alone(self):
        """A crash between the appends and the cursor write replays the same bytes.

        Rewinding only the fetch offset (keeping `last_mirrored_offset`) reproduces the worst
        case: the mirror re-reads bytes it already mirrored. Dedup here is a single integer
        compare — there is no set in memory and no scan of the local bus to fall back on.
        """
        body, offsets = self.set_origin([runner_line("host-a", "one"),
                                         runner_line("host-a", "two")])
        federation.mirror_once(self.peer)
        state = federation.read_state(self.peer)

        bus.write_cursor(federation.cursor_path(self.peer_name), 0,
                         {"last_mirrored_offset": state["last_mirrored_offset"],
                          "origin_size": state["origin_size"]})
        result = federation.mirror_once(self.peer)

        self.assertEqual(0, result.mirrored)
        self.assertEqual(2, result.skipped_duplicate)
        self.assertEqual(len(body), result.offset, "the cursor recovers its position")
        self.assertEqual({("host-a", o): 1 for o in offsets}, self.identity_counts())

    def test_a_line_at_offset_zero_is_mirrored(self):
        """`last_mirrored_offset` defaults to -1, not 0: offset 0 is a real line."""
        self.set_origin([runner_line("host-a", "the very first line")])
        self.assertEqual(1, federation.mirror_once(self.peer).mirrored)
        self.assertEqual([0], [ev["origin_offset"] for ev in self.local_events()])


class TestDaemonRestartMidStream(_MirrorCase):

    def test_restart_mid_stream_continues_exactly_once(self):
        """PLAN D-18 replication template, first half: restart the conductor-side daemon.

        The module is reloaded rather than merely re-called, so anything the mirror had kept in
        RAM is gone. Everything it needs is the cursor file — which is the design claim: no
        in-memory dedup set, no tail-scan on start.
        """
        _, first_offsets = self.set_origin([runner_line("host-a", "before-1"),
                                            runner_line("host-a", "before-2")])
        self.assertEqual(2, federation.mirror_once(self.peer).mirrored)
        persisted = federation.read_state(self.peer)

        second_offsets = self.append_origin([runner_line("host-a", "after-1"),
                                             runner_line("host-a", "after-2")])

        importlib.reload(federation)            # the daemon died and came back
        self.assertEqual(persisted, federation.read_state(self.peer),
                         "the mirror's whole memory is the cursor file")

        result = federation.mirror_once(self.peer)

        self.assertEqual(2, result.mirrored)
        expected = {("host-a", o): 1 for o in first_offsets + second_offsets}
        self.assertEqual(expected, self.identity_counts())
        self.assertEqual(4, len(self.local_raw()), "no duplicates across the boundary")

    def test_restart_with_no_new_events_mirrors_nothing(self):
        self.set_origin([runner_line("host-a", "only-one")])
        federation.mirror_once(self.peer)
        importlib.reload(federation)
        self.assertEqual(0, federation.mirror_once(self.peer).mirrored)
        self.assertEqual(1, len(self.local_raw()))


class TestTransportOutage(_MirrorCase):

    def test_an_outage_mid_run_loses_nothing_and_emits_no_event(self):
        """PLAN D-18 replication template, second half: cut the link mid-run.

        `Unreachable` is a laptop lid, not a fault (CONTRACT §5.2). So the assertions are: no
        cursor movement, no bus line of our own, and nothing lost once it comes back.
        """
        _, before = self.set_origin([runner_line("host-a", "before-1"),
                                     runner_line("host-a", "before-2")])
        federation.mirror_once(self.peer)
        state_before = federation.read_state(self.peer)
        lines_before = self.local_raw()

        outage = federation.mirror_once(self.dead_peer())

        self.assertTrue(outage.unreachable)
        self.assertEqual(0, outage.mirrored)
        self.assertEqual(state_before, federation.read_state(self.peer),
                         "an absence changes nothing on disk")
        self.assertEqual(lines_before, self.local_raw())
        self.assertNotIn("federation-reset", self.local_states())
        for ev in self.local_events():
            self.assertIn("origin", ev,
                          "the mirror emitted a local event about an absence: %r" % (ev,))

        after = self.append_origin([runner_line("host-a", "during-outage-1"),
                                    runner_line("host-a", "during-outage-2")])
        recovered = federation.mirror_once(self.peer)

        self.assertEqual(2, recovered.mirrored)
        self.assertEqual({("host-a", o): 1 for o in before + after},
                         self.identity_counts())
        self.assertNotIn("federation-reset", self.local_states())

    def test_repeated_unreachability_never_writes_a_cursor(self):
        dead = self.dead_peer()
        for _ in range(3):
            self.assertTrue(federation.mirror_once(dead).unreachable)
        self.assertFalse(os.path.exists(federation.cursor_path(self.peer_name)),
                         "a peer we never reached has no position to record")
        self.assertEqual([], self.local_raw())

    def test_unauthorized_is_not_laundered_into_an_absence(self):
        """A far-end decision must reach the caller; retrying does not fix a rotated token."""
        self.set_origin([runner_line("host-a", "one")])
        _OriginHandler.token = "a-different-token"
        with self.assertRaises(transport.Unauthorized):
            federation.mirror_once(self.peer)
        self.assertEqual([], self.local_raw())


class TestShrunkOrigin(_MirrorCase):
    """The sharp edge, and the reason CONTRACT §16.3 exists.

    `bus.read_from` resets to 0 past EOF. If a mirror followed it, the rotated origin would
    re-present offsets already mirrored, the monotone rule would refuse ALL of them, and every
    post-rotation event would be lost with nothing on the bus to say so. These tests assert the
    opposite behaviour on both halves: the loss is recorded, and it is not silent.
    """

    def rotate(self):
        """Truncate the origin to a shorter file holding brand-new post-rotation events."""
        body, offsets = encode([runner_line("host-a", "AFTER-ROTATION-1")])
        _OriginHandler.body = body
        return body, offsets

    def test_a_shrink_stops_the_origin_and_records_exactly_one_event(self):
        pre_body, pre_offsets = self.set_origin([runner_line("host-a", "pre-1"),
                                                runner_line("host-a", "pre-2"),
                                                runner_line("host-a", "pre-3")])
        federation.mirror_once(self.peer)
        self.assertEqual(3, len(self.local_raw()))

        post_body, _ = self.rotate()
        self.assertLess(len(post_body), len(pre_body))

        with self.assertRaises(federation.FederationReset) as caught:
            federation.mirror_once(self.peer)

        exc = caught.exception
        self.assertEqual("host-a", exc.peer)
        self.assertEqual(len(pre_body), exc.cursor_offset)
        self.assertEqual(len(pre_body), exc.origin_size_at_cursor)
        self.assertEqual(len(post_body), exc.observed_size)

        resets = [ev for ev in self.local_events() if ev["state"] == "federation-reset"]
        self.assertEqual(1, len(resets), "exactly one reset event, naming the origin")
        reset = resets[0]
        self.assertEqual([], events.validate(reset))
        self.assertEqual("runner/host-a", reset["session"])
        self.assertEqual("conductor", reset["source"])
        self.assertNotIn("origin", reset, "the reset is a LOCAL event, not a mirrored one")
        self.assertEqual({"reason": "origin bus shrank",
                          "cursor_offset": len(pre_body),
                          "origin_size_at_cursor": len(pre_body),
                          "observed_size": len(post_body),
                          "mirroring": "stopped",
                          "runner": "host-a"}, reset["fab"])
        self.assertIn("shrank", reset["msg"])

        # The pre-rotation events are untouched and still exactly once each.
        self.assertEqual({("host-a", o): 1 for o in pre_offsets}, self.identity_counts())

        record = self.cursor_record()
        self.assertEqual("stopped", record["mirroring"])
        self.assertEqual(len(pre_body), record["offset"], "the cursor did not move")
        self.assertEqual(pre_offsets[-1], record["last_mirrored_offset"])
        self.assertTrue(federation.is_stopped(self.peer))

    def test_post_rotation_events_are_not_silently_swallowed(self):
        """The failure this design exists to prevent, asserted from both directions.

        They are NOT mirrored — that would duplicate identities, since the rotated file reuses
        the offsets of lines already mirrored under different content. And they are NOT lost in
        silence: a `federation-reset` names the origin, the sizes, and the fact that mirroring
        stopped, and every later pass keeps reporting `stopped` instead of quietly succeeding.
        """
        self.set_origin([runner_line("host-a", "pre-1"), runner_line("host-a", "pre-2"),
                         runner_line("host-a", "pre-3")])
        federation.mirror_once(self.peer)
        self.rotate()
        with self.assertRaises(federation.FederationReset):
            federation.mirror_once(self.peer)
        lines_at_stop = self.local_raw()

        # More post-rotation activity at the origin, and several more polls.
        self.append_origin([runner_line("host-a", "AFTER-ROTATION-2"),
                            runner_line("host-a", "AFTER-ROTATION-3")])
        for _ in range(3):
            result = federation.mirror_once(self.peer)
            self.assertTrue(result.stopped)
            self.assertEqual(0, result.mirrored)
            self.assertEqual("origin bus shrank", result.reason)

        self.assertEqual(lines_at_stop, self.local_raw(),
                         "a stopped origin appends nothing further — not even more resets")
        joined = "\n".join(self.local_raw())
        for msg in ("AFTER-ROTATION-1", "AFTER-ROTATION-2", "AFTER-ROTATION-3"):
            self.assertNotIn(msg, joined, "a rotated origin's events must not be mirrored")
        self.assertEqual(1, self.local_states().count("federation-reset"),
                         "the stop is recorded once, loudly, and never becomes a spinning "
                         "loop of events")
        # The loss is legible to a human from the bus alone: which origin, and how far it got.
        reset = [ev for ev in self.local_events() if ev["state"] == "federation-reset"][0]
        self.assertEqual("host-a", reset["fab"]["runner"])

    def test_stopping_survives_a_daemon_restart(self):
        self.set_origin([runner_line("host-a", "pre-1"), runner_line("host-a", "pre-2"),
                         runner_line("host-a", "pre-3")])
        federation.mirror_once(self.peer)
        self.rotate()
        with self.assertRaises(federation.FederationReset):
            federation.mirror_once(self.peer)

        importlib.reload(federation)
        self.assertTrue(federation.is_stopped(self.peer))
        self.assertTrue(federation.mirror_once(self.peer).stopped)

    def test_a_shrink_to_exactly_the_cursor_offset_is_a_known_blind_spot(self):
        """Stated as a test so the boundary is discovered here rather than at 3am.

        Detection has exactly one signal: the far end serving from an offset BELOW the one we
        asked for (CONTRACT §16.3's header). A file truncated to precisely our cursor offset
        serves zero bytes from that offset and is indistinguishable from a quiet runner — so it
        is not detected, and the next appended line is mirrored under an offset that a previous
        line already used. Phase 1 forbids rotation outright (PROPOSALS §3.2) and that is what
        actually covers this case; nothing in the wire protocol can.
        """
        body, _ = self.set_origin([runner_line("host-a", "pre-1")])
        federation.mirror_once(self.peer)
        # Rotated to a file of exactly the same length: different content, identical size.
        _OriginHandler.body = b"z" * len(body)
        result = federation.mirror_once(self.peer)
        self.assertFalse(result.stopped)
        self.assertEqual(0, result.mirrored)
        self.assertNotIn("federation-reset", self.local_states())


class TestTornTrailingLine(_MirrorCase):

    def test_a_half_written_line_is_picked_up_whole_on_the_next_pass(self):
        """The origin's writer is appending while we read; half a JSON line is not an event."""
        whole = json.dumps(runner_line("host-a", "complete")) + "\n"
        tail = json.dumps(runner_line("host-a", "torn-then-finished")) + "\n"
        cut = len(tail.encode("utf-8")) // 2
        _OriginHandler.body = (whole.encode("utf-8") + tail.encode("utf-8")[:cut])

        first = federation.mirror_once(self.peer)

        self.assertEqual(1, first.mirrored)
        self.assertEqual(len(whole.encode("utf-8")), first.offset,
                         "the cursor stops at the last complete line")
        self.assertEqual(1, len(self.local_raw()))

        _OriginHandler.body = (whole + tail).encode("utf-8")
        second = federation.mirror_once(self.peer)

        self.assertEqual(1, second.mirrored)
        mirrored = self.local_events()[-1]
        self.assertEqual(len(whole.encode("utf-8")), mirrored["origin_offset"])
        self.assertEqual("torn-then-finished", mirrored["cwd"])
        self.assertEqual({("host-a", 0): 1,
                          ("host-a", len(whole.encode("utf-8"))): 1},
                         self.identity_counts())

    def test_a_lone_partial_line_mirrors_nothing_and_does_not_advance(self):
        _OriginHandler.body = b'{"ts": 1, "msg": "still being writ'
        result = federation.mirror_once(self.peer)
        self.assertEqual(0, result.mirrored)
        self.assertEqual(0, result.offset)
        self.assertEqual([], self.local_raw())


class TestServerStatedOffset(_MirrorCase):

    def test_the_server_stated_offset_beats_local_arithmetic(self):
        """CONTRACT §16.3: the header names the true start of the returned bytes.

        Here the origin serves the whole file but states that the bytes begin at 4096 — the
        shape of a far end whose own reader is further along than our `from=`. Every
        `origin_offset` must come from the server's statement, not from our request.
        """
        body, offsets = self.set_origin([runner_line("host-a", "one"),
                                         runner_line("host-a", "two")])
        _OriginHandler.stated_offset = 4096

        result = federation.mirror_once(self.peer)

        self.assertEqual(4096, result.served_offset)
        self.assertEqual([4096 + o for o in offsets],
                         [ev["origin_offset"] for ev in self.local_events()])
        self.assertEqual(4096 + len(body), result.offset)
        self.assertEqual(4096 + len(body), self.cursor_record()["origin_size"])

    def test_a_stated_offset_below_our_cursor_is_the_shrink_signal(self):
        """This is precisely how a rotated far end announces itself: it replays from 0."""
        body, _ = self.set_origin([runner_line("host-a", "one"),
                                   runner_line("host-a", "two")])
        federation.mirror_once(self.peer)

        # The far end's file is intact, but it insists it served from 0 — indistinguishable
        # from a rotation from here, and treated as one rather than guessed at.
        _OriginHandler.stated_offset = 0
        with self.assertRaises(federation.FederationReset):
            federation.mirror_once(self.peer)
        self.assertTrue(federation.is_stopped(self.peer))
        self.assertEqual(1, self.local_states().count("federation-reset"))
        self.assertEqual(2, len(self.identity_counts()), "and nothing was double-mirrored")


class TestFailClosedOnAnUnstatedOffset(_MirrorCase):
    """CONTRACT §16.9: a peer that will not say where its bytes start is not mirrored at all.

    The old behaviour was to fall back to our own `from=` and mirror anyway. That is the silent
    loss §16.3 exists to prevent: against a server that omits the header, a far-end truncation
    is undetectable, so a *replay* of already-mirrored bytes would be stamped with *fresh*
    `origin_offset` values and the duplicates would be indistinguishable from new events.
    """

    def test_a_peer_that_does_not_state_its_offset_is_refused_not_mirrored(self):
        _OriginHandler.send_header_at_all = False
        self.set_origin([runner_line("host-a", "one"), runner_line("host-a", "two")])

        with self.assertRaises(federation.PeerNotReplicable) as caught:
            federation.mirror_once(self.peer)

        self.assertEqual([], self.local_raw(), "not one line was mirrored")
        self.assertFalse(os.path.exists(federation.cursor_path(self.peer_name)),
                         "and nothing was learned, so no cursor was written")
        exc = caught.exception
        self.assertEqual("host-a", exc.peer)
        self.assertEqual(0, exc.cursor_offset)
        self.assertEqual(federation.NOT_REPLICABLE_REASON, exc.reason)
        self.assertIn(transport.OFFSET_HEADER, str(exc))

    def test_the_refusal_is_not_silence_and_not_a_zero_mirrored_result(self):
        """The distinction alice needs: "nothing happened" vs "I refuse to replicate this peer".

        A quiet runner returns a `MirrorResult` with `mirrored == 0`; a non-compliant one raises
        a named exception. If the refusal were a zero it would be an idle poll forever.
        """
        quiet = federation.mirror_once(self.peer)          # compliant, empty origin
        self.assertEqual(0, quiet.mirrored)
        self.assertFalse(quiet.stopped)

        _OriginHandler.send_header_at_all = False
        self.set_origin([runner_line("host-a", "one")])
        self.assertRaises(federation.PeerNotReplicable, federation.mirror_once, self.peer)

    def test_refusing_is_not_a_reset_and_does_not_stop_the_origin(self):
        """A missing header is a non-compliant daemon, not a rotated bus. Different verdicts.

        `federation-reset` means the origin shrank, mirroring STOPPED, and a human must decide;
        putting that on the bus for a missing header would cry rotation at a version mismatch,
        and it would need a cursor edit to undo.
        """
        _OriginHandler.send_header_at_all = False
        self.set_origin([runner_line("host-a", "one")])
        self.assertRaises(federation.PeerNotReplicable, federation.mirror_once, self.peer)
        self.assertNotIn("federation-reset", self.local_states())
        self.assertFalse(federation.is_stopped(self.peer))
        self.assertFalse(issubclass(federation.PeerNotReplicable, federation.FederationReset))
        self.assertFalse(issubclass(federation.FederationReset, federation.PeerNotReplicable))
        self.assertTrue(issubclass(federation.PeerNotReplicable, federation.FederationError))

    def test_the_refusal_lifts_the_moment_the_peer_serves_the_header(self):
        """Not sticky: an upgraded daemon resumes on its own, with nothing skipped."""
        _OriginHandler.send_header_at_all = False
        body, offsets = self.set_origin([runner_line("host-a", "one"),
                                         runner_line("host-a", "two")])
        self.assertRaises(federation.PeerNotReplicable, federation.mirror_once, self.peer)

        _OriginHandler.send_header_at_all = True
        result = federation.mirror_once(self.peer)

        self.assertEqual(2, result.mirrored)
        self.assertEqual(offsets, [ev["origin_offset"] for ev in self.local_events()])
        self.assertEqual(len(body), result.offset)
        self.assertEqual({("host-a", o): 1 for o in offsets}, self.identity_counts())

    def test_an_unreadable_header_value_is_refused_too(self):
        """A claim that cannot be parsed is not a claim. Fail closed, do not guess."""
        _OriginHandler.stated_offset = "not-a-number"
        self.set_origin([runner_line("host-a", "one")])
        self.assertRaises(federation.PeerNotReplicable, federation.mirror_once, self.peer)
        self.assertEqual([], self.local_raw())


class TestByteExactOriginOffsets(_MirrorCase):
    """`origin_offset` is a BYTE offset, and one undecodable byte must not shift the batch.

    `bus.read_from` was corrected on 2026-08-17 to trim and count in raw bytes because
    re-encoding decoded text pushed the offset past EOF on a single invalid byte — which trips
    the past-EOF reset and replays the whole bus, forever. This mirror counts the same way.
    """

    def test_a_multibyte_character_does_not_shift_later_offsets(self):
        body, offsets = self.set_origin([runner_line("host-a", "ünïcode — em dash 🙂"),
                                         runner_line("host-a", "after")])
        result = federation.mirror_once(self.peer)
        self.assertEqual(2, result.mirrored)
        self.assertEqual(offsets, [ev["origin_offset"] for ev in self.local_events()])
        self.assertEqual(len(body), result.offset)

    def test_an_invalid_byte_in_a_batch_leaves_every_later_offset_byte_correct(self):
        """The corrupt line is skipped as unparseable; the ones after it keep true offsets."""
        first = (json.dumps(runner_line("host-a", "before")) + "\n").encode("utf-8")
        corrupt = b'\xff\xfe not json, and not decodable either\n'
        third = (json.dumps(runner_line("host-a", "after")) + "\n").encode("utf-8")
        _OriginHandler.body = first + corrupt + third

        result = federation.mirror_once(self.peer)

        self.assertEqual([0, len(first) + len(corrupt)],
                         [ev["origin_offset"] for ev in self.local_events()])
        self.assertEqual(len(_OriginHandler.body), result.offset,
                         "the resume cursor counts bytes received, never a re-encoded copy")
        self.assertEqual(len(_OriginHandler.body), self.cursor_record()["origin_size"])

        # And the proof that the arithmetic did not drift past EOF: the next pass sees an empty
        # origin rather than a replay of the whole file.
        again = federation.mirror_once(self.peer)
        self.assertEqual(0, again.mirrored)
        self.assertFalse(again.stopped)
        self.assertEqual(2, len(self.identity_counts()))


# ----- the polling loop -----------------------------------------------------

class _FakeClock(object):
    """A monotonic clock a test drives by hand, so backoff is observable without sleeping."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class _LoopCase(_MirrorCase):
    """A `_MirrorCase` whose clock and sleep are driven by hand, so no test waits on time.

    Shared by the loop's own cases and by §16.28's operator-reporting cases below: both need to
    drive the loop a known number of passes, and a second copy of this setup is a second place
    for the backoff arithmetic to be wrong.
    """

    def setUp(self):
        _MirrorCase.setUp(self)
        self._saved_sleep = federation.sleep
        self._saved_monotonic = federation.monotonic
        self.slept = []
        self.clock = _FakeClock()
        self.clock_step = 0.0        # how far a "sleep" moves the fake clock
        federation.sleep = self._record_sleep
        federation.monotonic = self.clock

    def _record_sleep(self, seconds):
        self.slept.append(seconds)
        self.clock.now += self.clock_step

    def tearDown(self):
        federation.sleep = self._saved_sleep
        federation.monotonic = self._saved_monotonic
        _MirrorCase.tearDown(self)

    def stop_after(self, passes):
        """Stop once `passes` full passes have completed.

        Counted by sleeps rather than by calls: `mirror_loop` asks whether to stop several
        times per pass (before the pass, before each peer, before the sleep) so that a stop
        is honoured promptly mid-pass, and exactly one sleep happens per completed pass.
        """
        def stop():
            return len(self.slept) >= passes
        return stop


class TestMirrorLoop(_LoopCase):

    def test_the_loop_mirrors_and_stops_when_told(self):
        _, offsets = self.set_origin([runner_line("host-a", "one"),
                                      runner_line("host-a", "two")])
        summary = federation.mirror_loop([self.peer], stop=self.stop_after(2), interval=0.01)
        self.assertEqual(2, summary["mirrored"])
        self.assertEqual({("host-a", o): 1 for o in offsets}, self.identity_counts())
        self.assertEqual([], summary["errors"])

    def test_an_event_that_is_already_set_runs_nothing(self):
        stop = threading.Event()
        stop.set()
        summary = federation.mirror_loop([self.peer], stop=stop)
        self.assertEqual(0, summary["passes"])
        self.assertEqual([], self.slept)

    def test_an_unreachable_peer_backs_off_and_emits_nothing(self):
        dead = self.dead_peer()
        summary = federation.mirror_loop([dead], stop=self.stop_after(4), interval=7.0)
        # The clock never moved, so after the first failure the peer is not due again: one
        # attempt across four passes, and no bus event of any kind for a sleeping laptop.
        self.assertEqual(1, summary["unreachable"])
        self.assertEqual([], self.local_raw())
        self.assertEqual([7.0, 7.0, 7.0, 7.0], self.slept)

    def test_the_peer_is_retried_once_its_backoff_expires(self):
        """Backing off is patience, not giving up: a lid that opens is retried."""
        self.clock_step = 1000.0          # each sleep moves well past any backoff
        summary = federation.mirror_loop([self.dead_peer()], stop=self.stop_after(3),
                                         interval=1.0)
        self.assertEqual(3, summary["unreachable"], "one attempt per pass once due")
        self.assertEqual([], self.local_raw())

    def test_backoff_doubles_and_is_capped(self):
        """The growth itself, tested directly rather than inferred from a loop's timing."""
        delay, due = {}, {}
        grown = [federation._grow(delay, due, "host-a", 5.0) for _ in range(10)]
        self.assertEqual([5.0, 10.0, 20.0, 40.0, 80.0, 160.0], grown[:6])
        self.assertEqual(federation.BACKOFF_MAX_S, grown[-1])
        self.assertTrue(all(b <= federation.BACKOFF_MAX_S for b in grown))
        self.assertEqual(self.clock.now + federation.BACKOFF_MAX_S, due["host-a"])

    def test_one_dead_peer_does_not_stall_a_live_one(self):
        _, offsets = self.set_origin([runner_line("host-a", "one")])
        dead = self.dead_peer()
        dead["name"] = "otherbox"
        summary = federation.mirror_loop([dead, self.peer], stop=self.stop_after(1),
                                         interval=0.01)
        self.assertEqual(1, summary["mirrored"])
        self.assertEqual(1, summary["unreachable"])
        self.assertEqual({("host-a", offsets[0]): 1}, self.identity_counts())

    def test_a_reset_origin_is_recorded_and_the_loop_keeps_running(self):
        self.set_origin([runner_line("host-a", "pre-1"), runner_line("host-a", "pre-2")])
        federation.mirror_once(self.peer)
        _OriginHandler.body = encode([runner_line("host-a", "AFTER")])[0]

        summary = federation.mirror_loop([self.peer], stop=self.stop_after(3), interval=0.01)

        self.assertEqual(["host-a"], summary["resets"])
        self.assertEqual(["host-a"], summary["stopped"],
                         "later passes report stopped rather than re-raising forever")
        self.assertEqual(1, self.local_states().count("federation-reset"))

    def test_a_refusing_peer_is_counted_separately_from_an_absence(self):
        self.set_origin([runner_line("host-a", "one")])
        _OriginHandler.token = "a-different-token"
        summary = federation.mirror_loop([self.peer], stop=self.stop_after(2), interval=1.0)
        self.assertEqual(["host-a"], summary["refused"])
        self.assertEqual(0, summary["unreachable"])
        self.assertEqual([], self.local_raw())

    def test_a_peer_we_refuse_to_replicate_is_named_separately_from_one_that_refuses_us(self):
        """§16.9's fail-closed refusal, as an operator sees it out of a long-running loop.

        `refused` and `not_replicable` are different keys because they need opposite actions: a
        token or admission fix there, a daemon upgrade here. Summed into one counter, alice
        would go and check a token that is fine.
        """
        _OriginHandler.send_header_at_all = False
        self.set_origin([runner_line("host-a", "one")])

        summary = federation.mirror_loop([self.peer], stop=self.stop_after(2), interval=1.0)

        self.assertEqual(["host-a"], summary["not_replicable"])
        self.assertEqual([], summary["refused"])
        self.assertEqual([], summary["resets"])
        self.assertEqual(0, summary["unreachable"])
        self.assertEqual(0, summary["mirrored"])
        self.assertEqual([], self.local_raw(), "and no bus event for a version mismatch")
        self.assertEqual(1, len(summary["errors"]), "backed off, so one attempt across two")
        self.assertIn(transport.OFFSET_HEADER, summary["errors"][0])

    def test_a_malformed_peer_record_does_not_take_the_loop_down(self):
        summary = federation.mirror_loop([{"host": "127.0.0.1"}], stop=self.stop_after(1),
                                         interval=0.01)
        self.assertEqual(1, len(summary["errors"]))
        self.assertEqual(0, summary["mirrored"])


# ----- who mirrors, and whom (CONTRACT §16.28) ------------------------------

class _GateCase(_MirrorCase):
    """A conductor by default: `FABRIC_STATE` is a fresh mkdtemp with no `conductor.json`.

    `FABRIC_CONDUCTOR` is cleared as well, because it overrides the path and a developer who
    has one exported would otherwise silently test the runner branch every time.
    """

    def setUp(self):
        _MirrorCase.setUp(self)
        self._saved_conductor = os.environ.get("FABRIC_CONDUCTOR")
        os.environ.pop("FABRIC_CONDUCTOR", None)
        self.addCleanup(self._restore_conductor)
        self.fingerprint = transport.ensure_identity()["fingerprint"]

    def _restore_conductor(self):
        if self._saved_conductor is None:
            os.environ.pop("FABRIC_CONDUCTOR", None)
        else:
            os.environ["FABRIC_CONDUCTOR"] = self._saved_conductor

    def write_inventory(self, lines):
        with open(labels.inventory_path(), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    def become_a_runner(self):
        """Write the file whose PRESENCE means "somebody pointed this machine at a conductor"."""
        transport.write_conductor({"name": "conductorbox", "host": "127.0.0.1",
                                   "port": 8787, "token": "shared-secret"})

    def other_fingerprint(self, tail="a"):
        """A fingerprint that is definitely not ours, in the shape `admitted-peers` uses."""
        return "SHA256:" + (tail * 43)


class TestTheConductorGate(_GateCase):
    """Both directions of §16.28's gate, because only one of them was ever going to be tested.

    A machine with no `conductor.json` IS the conductor and mirrors the inventory; a machine
    WITH one is a runner and mirrors nothing. The runner half is the half that matters: a
    runner that mirrored back would put the conductor's own lines on the conductor's bus a
    second time, stamped `origin=<conductor>`, and `mirrored_line`'s loop guard could not stop
    it because the first copy was never mirrored.
    """

    def test_no_conductor_record_means_this_machine_is_the_conductor(self):
        self.write_inventory(["%s host-a host=100.83.14.7" % self.other_fingerprint()])
        plan = federation.mirror_plan()
        self.assertTrue(plan["conductor"])
        self.assertEqual(["host-a"], [p["name"] for p in plan["peers"]])
        self.assertEqual([], plan["problems"])

    def test_a_conductor_record_means_this_machine_is_a_runner_and_mirrors_nothing(self):
        self.write_inventory(["%s host-a host=100.83.14.7" % self.other_fingerprint()])
        self.become_a_runner()

        plan = federation.mirror_plan()

        self.assertFalse(plan["conductor"])
        self.assertEqual([], plan["peers"])
        self.assertIn("RUNNER", plan["reason"])
        self.assertIsNone(federation.start_mirror(stop=threading.Event(), plan=plan),
                          "a runner gets no thread at all, not an idle one")

    def test_a_malformed_conductor_record_still_makes_this_a_runner(self):
        """Presence, not contents. A record with a typo is a misconfigured RUNNER."""
        with open(transport.conductor_path(), "w", encoding="utf-8") as f:
            f.write("{ this is not json\n")
        self.assertFalse(federation.is_conductor())
        self.assertEqual([], federation.mirror_plan()["peers"])

    def test_the_gate_follows_FABRIC_CONDUCTOR_like_preflight_does(self):
        moved = os.path.join(self.tmp, "elsewhere.json")
        os.environ["FABRIC_CONDUCTOR"] = moved
        self.assertTrue(federation.is_conductor())
        with open(moved, "w", encoding="utf-8") as f:
            f.write("{}\n")
        self.assertFalse(federation.is_conductor())


class TestSelfIsExcludedByFingerprint(_GateCase):

    def test_this_machine_is_not_in_its_own_peer_list(self):
        self.write_inventory([
            "%s conductorbox host=127.0.0.1" % self.fingerprint,
            "%s host-a host=100.83.14.7" % self.other_fingerprint(),
        ])
        plan = federation.mirror_plan()
        self.assertEqual(["host-a"], [p["name"] for p in plan["peers"]])

    def test_a_name_collision_does_not_defeat_the_exclusion(self):
        """The exclusion is by fingerprint, so a duplicated NAME excludes neither machine.

        The other way round is the failure this pins: excluding by name would drop the real
        peer as well, and the conductor would mirror nobody while looking configured.
        """
        self.write_inventory([
            "%s twin host=127.0.0.1" % self.fingerprint,
            "%s twin host=100.83.14.7" % self.other_fingerprint("b"),
        ])
        plan = federation.mirror_plan()
        self.assertEqual(1, len(plan["peers"]))
        self.assertEqual(self.other_fingerprint("b"), plan["peers"][0]["fingerprint"])
        self.assertEqual("100.83.14.7", plan["peers"][0]["host"])

    def test_a_conductor_that_cannot_identify_itself_declines_to_mirror(self):
        """Fail closed: with no fingerprint there is no safe way to leave ourselves out."""
        self.write_inventory(["%s host-a host=100.83.14.7" % self.other_fingerprint()])
        saved = transport.ensure_identity

        def no_identity():
            raise OSError("read-only filesystem")

        transport.ensure_identity = no_identity
        try:
            plan = federation.mirror_plan()
        finally:
            transport.ensure_identity = saved

        self.assertTrue(plan["conductor"])
        self.assertEqual([], plan["peers"])
        self.assertEqual(1, len(plan["problems"]))
        self.assertIn("fingerprint", plan["problems"][0])


class TestInventoryPeers(_GateCase):
    """Where a peer record comes from — the part of §16.28's design that was not written down.

    `runners` is `<fingerprint> <name> <k=v,k=v>` and carries no address column, so the address
    is read from the labels on the same line. These cases pin that choice: what is accepted,
    what defaults, and — the important one — that a machine with no address is NAMED rather
    than guessed at.
    """

    def peers(self, lines):
        self.write_inventory(lines)
        return federation.inventory_peers(exclude_fingerprint=self.fingerprint)

    def test_host_and_the_default_port(self):
        peers, problems = self.peers(["%s host-a host=100.83.14.7"
                                      % self.other_fingerprint()])
        self.assertEqual([], problems)
        self.assertEqual({"name": "host-a", "fingerprint": self.other_fingerprint(),
                          "host": "100.83.14.7", "port": transport.DEFAULT_PORT,
                          "token": self.token}, peers[0])

    def test_a_port_label_is_honoured(self):
        peers, _ = self.peers(["%s host-a host=100.83.14.7,port=9001"
                               % self.other_fingerprint()])
        self.assertEqual(9001, peers[0]["port"])

    def test_a_url_label_wins_over_host(self):
        peers, _ = self.peers(["%s host-a url=http://100.83.14.7:9001,host=10.0.0.1"
                               % self.other_fingerprint()])
        self.assertEqual("http://100.83.14.7:9001", peers[0]["url"])
        self.assertNotIn("host", peers[0])

    def test_an_entry_with_no_address_is_named_and_never_guessed(self):
        peers, problems = self.peers(["%s host-a os=linux" % self.other_fingerprint()])
        self.assertEqual([], peers)
        self.assertEqual(1, len(problems))
        self.assertIn("host-a", problems[0])
        self.assertIn("host=", problems[0])

    def test_a_junk_port_is_a_problem_rather_than_a_silent_default(self):
        peers, problems = self.peers(["%s host-a host=10.0.0.1,port=eight"
                                      % self.other_fingerprint()])
        self.assertEqual([], peers)
        self.assertIn("port", problems[0])

    def test_the_token_is_this_machine_s_and_the_inventory_never_carries_one(self):
        """The bearer token is a symmetric secret copied out of band (§16.1), not a label.

        `runners` is a file alice prints and pastes into an issue; a token in it would be a
        secret on a clipboard forever.
        """
        peers, _ = self.peers(["%s host-a host=10.0.0.1,token=oops"
                               % self.other_fingerprint()])
        self.assertEqual(self.token, peers[0]["token"])

    def test_an_empty_inventory_is_a_quiet_no_op(self):
        peers, problems = federation.inventory_peers(inventory={})
        self.assertEqual(([], []), (peers, problems))

    def test_an_unusable_name_is_skipped_rather_than_fatal(self):
        peers, problems = self.peers(["%s ../../etc host=10.0.0.1" % self.other_fingerprint()])
        self.assertEqual([], peers)
        self.assertEqual(1, len(problems))


class TestTheOperatorSeesTheThreeAbnormalConditions(_LoopCase):
    """§16.28's loop must surface refusal, non-replicability and reset — and NOT absence.

    The summary is only readable when the loop returns, which in a daemon is never, so the
    reporter is the operator's real surface. What is pinned here is that the three conditions
    arrive as three DIFFERENT conditions, that each is said once rather than once per poll, and
    that a sleeping laptop says nothing at all.
    """

    def setUp(self):
        _LoopCase.setUp(self)
        self.reports = []

    def report(self, condition, peer, message):
        self.reports.append((condition, peer, message))

    def conditions(self):
        return [r[0] for r in self.reports]

    def test_a_peer_we_refuse_to_replicate_is_reported_as_its_own_condition(self):
        _OriginHandler.send_header_at_all = False
        self.set_origin([runner_line("host-a", "one")])

        summary = federation.mirror_loop([self.peer], stop=self.stop_after(2), interval=1.0,
                                         report=self.report)

        self.assertEqual([federation.CONDITION_NOT_REPLICABLE], self.conditions())
        self.assertEqual("host-a", self.reports[0][1])
        self.assertIn(transport.OFFSET_HEADER, self.reports[0][2])
        self.assertEqual(["host-a"], summary["not_replicable"])
        self.assertEqual([], summary["refused"])

    def test_a_peer_that_refuses_our_token_is_a_different_condition(self):
        """`refused` and `not_replicable` need OPPOSITE actions, so they are never one line."""
        _OriginHandler.token = "a-different-token"
        self.set_origin([runner_line("host-a", "one")])

        federation.mirror_loop([self.peer], stop=self.stop_after(2), interval=1.0,
                               report=self.report)

        self.assertEqual([federation.CONDITION_REFUSING], self.conditions(),
                         "the FIRST 401 is the retrying condition, not the latched one")
        for condition in (federation.CONDITION_REFUSING, federation.CONDITION_REFUSED):
            self.assertNotEqual(federation.CONDITION_NOT_REPLICABLE, condition)

    def test_a_single_401_does_not_latch_and_a_rotation_window_self_heals(self):
        """The 2026-09-26 false alarm, as a test.

        A token rotation produced a 401 in the SAME SECOND the token file was rewritten, and the
        exact URL returned 200 on a later probe with the same credentials. The mirror latched
        anyway and printed advice saying retrying would not help, so it sat refusing for three
        minutes until a daemon restart; the cursor then advanced 2553398 -> 2554260 -> 2555340.
        One crossed read must not fetch a human, and it must not stop the mirror.
        """
        _, offsets = self.set_origin([runner_line("host-a", "one")])
        _OriginHandler.token = "a-different-token"
        summary, delay, due, flagged, refusals = federation.new_summary(), {}, {}, {}, {}

        federation.mirror_pass([self.peer], summary, delay, due, flagged,
                               report=self.report, refusals=refusals)
        self.assertEqual([federation.CONDITION_REFUSING], self.conditions())
        self.assertNotIn("not going to fix it", self.reports[0][2],
                         "a first refusal must not tell the operator retrying is hopeless")
        self.assertIn("mid-rotation", self.reports[0][2])
        self.assertEqual(["host-a"], summary["refused"],
                         "the COUNTER still says it was refused; only the advice is patient")

        _OriginHandler.token = self.token        # the swap completes, as it did on the day
        due.clear()                              # the backoff expires
        federation.mirror_pass([self.peer], summary, delay, due, flagged,
                               report=self.report, refusals=refusals)

        self.assertEqual([federation.CONDITION_REFUSING, federation.CONDITION_RECOVERED],
                         self.conditions(), "it self-heals and says so, with no human involved")
        self.assertEqual({("host-a", offsets[0]): 1}, self.identity_counts(),
                         "and the batch refused during the window is mirrored, exactly once")

    def test_a_persistent_401_latches_after_a_bounded_number_of_retries(self):
        """A mismatched token is still a thing a human has to fix, and still says so.

        The bound is the whole point: patience that never ends is the same defect as no patience
        at all, in the other direction. `REFUSED_RETRY_LIMIT` attempts, then the latched
        condition, then silence rather than a line every poll forever.
        """
        self.set_origin([runner_line("host-a", "one")])
        _OriginHandler.token = "a-different-token"
        summary, delay, due, flagged, refusals = federation.new_summary(), {}, {}, {}, {}

        for _ in range(federation.REFUSED_RETRY_LIMIT + 3):
            due.clear()                          # every pass is due again
            federation.mirror_pass([self.peer], summary, delay, due, flagged,
                                   report=self.report, refusals=refusals)

        # TWO lines for seven passes, not seven: `_flag` reports a peer ENTERING a condition,
        # so the retrying state is announced once, the latch is announced once, and the passes
        # after the latch are silent. That is the property that keeps a daemon log readable, and
        # it is why the bound had to be a second condition rather than a louder first one.
        self.assertEqual([federation.CONDITION_REFUSING, federation.CONDITION_REFUSED],
                         self.conditions(),
                         "said once while retrying, once on the latch, then silent")
        self.assertIn("no longer being treated as a rotation window",
                      self.reports[-1][2])
        self.assertIn("times in a row", self.reports[-1][2])
        self.assertEqual(federation.REFUSED_RETRY_LIMIT + 3, len(summary["errors"]),
                         "it really was attempted every pass; only the reporting is bounded")

    def test_a_refusal_streak_is_broken_only_by_a_successful_mirror(self):
        """An absence must not launder a streak, or a mismatched token never reaches a human.

        A peer that alternates 401 and unreachable is the sleeping-laptop-with-a-bad-token case.
        If an absence reset the count, the latch would never fire and the operator would get
        `mirror refused once` forever — the original bug, reintroduced by kindness.
        """
        self.set_origin([runner_line("host-a", "one")])
        _OriginHandler.token = "a-different-token"
        summary, delay, due, flagged, refusals = federation.new_summary(), {}, {}, {}, {}
        dead = self.dead_peer()

        for _ in range(federation.REFUSED_RETRY_LIMIT):
            due.clear()
            federation.mirror_pass([self.peer], summary, delay, due, flagged,
                                   report=self.report, refusals=refusals)
            due.clear()
            federation.mirror_pass([dead], summary, delay, due, flagged,
                                   report=self.report, refusals=refusals)

        self.assertIn(federation.CONDITION_REFUSED, self.conditions(),
                     "the latch still fires; an unreachable pass did not zero the streak")
        self.assertEqual(federation.REFUSED_RETRY_LIMIT, refusals["host-a"])

    def test_a_reset_is_reported_and_then_not_re_announced_every_poll(self):
        self.clock_step = 1000.0
        self.set_origin([runner_line("host-a", "pre-1"), runner_line("host-a", "pre-2")])
        federation.mirror_once(self.peer)
        _OriginHandler.body = encode([runner_line("host-a", "AFTER")])[0]

        summary = federation.mirror_loop([self.peer], stop=self.stop_after(4), interval=1.0,
                                         report=self.report)

        self.assertEqual([federation.CONDITION_RESET], self.conditions(),
                         "the stop is announced once; later passes are silent")
        self.assertEqual(["host-a"], summary["stopped"])
        self.assertEqual(1, self.local_states().count("federation-reset"))

    def test_an_unreachable_peer_says_nothing_at_all(self):
        """An absence is not a condition. A line per closed lid is how a log stops being read."""
        self.clock_step = 1000.0            # every pass is due again, so it is retried
        summary = federation.mirror_loop([self.dead_peer()], stop=self.stop_after(3),
                                         interval=1.0, report=self.report)

        self.assertEqual([], self.reports)
        self.assertEqual(3, summary["unreachable"])
        self.assertEqual([], self.local_raw(), "and nothing fault-shaped on the bus")
        self.assertFalse(os.path.exists(galaxybrain.federation_dir()),
                         "an absence changes nothing on disk, not even a directory")

    def test_a_condition_is_reported_once_not_once_per_poll(self):
        self.clock_step = 1000.0            # each pass clears the backoff, so each pass tries
        _OriginHandler.send_header_at_all = False
        self.set_origin([runner_line("host-a", "one")])

        summary = federation.mirror_loop([self.peer], stop=self.stop_after(4), interval=1.0,
                                         report=self.report)

        self.assertEqual(4, len(summary["errors"]), "it really was attempted every pass")
        self.assertEqual(1, len(self.reports), "and said once")

    def test_a_peer_that_comes_good_is_reported_as_recovered(self):
        """An upgraded daemon at the far end resumes on its own, and says so.

        Driven as two passes sharing the state a loop shares across passes, which is what
        `mirror_pass` exists to make testable without a real interval between them.
        """
        _OriginHandler.send_header_at_all = False
        _, offsets = self.set_origin([runner_line("host-a", "one")])
        summary, delay, due, flagged = federation.new_summary(), {}, {}, {}

        federation.mirror_pass([self.peer], summary, delay, due, flagged, report=self.report)
        self.assertEqual([federation.CONDITION_NOT_REPLICABLE], self.conditions())

        _OriginHandler.send_header_at_all = True
        due.clear()                       # the backoff expires; the far end has been upgraded
        federation.mirror_pass([self.peer], summary, delay, due, flagged, report=self.report)

        self.assertEqual([federation.CONDITION_NOT_REPLICABLE, federation.CONDITION_RECOVERED],
                         self.conditions())
        self.assertEqual({("host-a", offsets[0]): 1}, self.identity_counts(),
                         "and the batch it refused before is mirrored now, exactly once")


class TestTheMirrorThread(_MirrorCase):
    """The thread `fabricd` starts: it mirrors, it is readable while running, and it stops.

    Shutdown is asserted through `join`, not through a wall-clock wait, because `mirror_loop`
    waits on the stop EVENT between passes. A loop that slept instead would fail these with a
    one-hour interval, which is exactly the bug worth pinning.
    """

    def wait_for(self, predicate, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_the_thread_mirrors_exactly_once_per_identity_and_shuts_down(self):
        _, offsets = self.set_origin([runner_line("host-a", "one"),
                                      runner_line("host-a", "two")])
        mirror = federation.Mirror([self.peer], stop=threading.Event(), interval=0.01).start()
        self.addCleanup(mirror.shutdown)

        self.assertTrue(self.wait_for(lambda: mirror.summary["mirrored"] >= 2),
                        "the summary must be readable while the loop is still running")
        self.assertTrue(self.wait_for(lambda: mirror.summary["passes"] >= 3),
                        "and the loop must keep polling after there is nothing new")
        self.assertTrue(mirror.shutdown(timeout=5.0), "the thread must really be gone")

        self.assertFalse(mirror.is_alive())
        self.assertEqual({("host-a", o): 1 for o in offsets}, self.identity_counts())

    def test_shutdown_does_not_wait_out_the_poll_interval(self):
        self.set_origin([runner_line("host-a", "one")])
        mirror = federation.Mirror([self.peer], stop=threading.Event(), interval=3600.0).start()
        self.addCleanup(mirror.shutdown)
        self.assertTrue(self.wait_for(lambda: mirror.summary["passes"] >= 1))

        started = time.time()
        self.assertTrue(mirror.shutdown(timeout=5.0))

        self.assertLess(time.time() - started, 5.0,
                        "the loop must wait on the stop event, never on a sleep")

    def test_the_thread_is_a_daemon_thread_and_cannot_hold_fabricd_open(self):
        mirror = federation.Mirror([self.peer], stop=threading.Event(), interval=0.01).start()
        self.addCleanup(mirror.shutdown)
        self.assertTrue(mirror.thread.daemon)

    def test_starting_twice_does_not_start_a_second_loop(self):
        mirror = federation.Mirror([self.peer], stop=threading.Event(), interval=0.01).start()
        self.addCleanup(mirror.shutdown)
        first = mirror.thread
        self.assertIs(first, mirror.start().thread)

    def test_a_stopped_origin_stays_stopped_across_a_loop_restart(self):
        """Stopped lives in the CURSOR, so a daemon restart must not resume it (property 4).

        The whole point of stopping is that a human decides. A restart that quietly resumed
        would re-mirror post-rotation bytes under identities that already mean something else.
        """
        self.set_origin([runner_line("host-a", "pre-1"), runner_line("host-a", "pre-2")])
        federation.mirror_once(self.peer)
        _OriginHandler.body = encode([runner_line("host-a", "AFTER")])[0]
        self.assertRaises(federation.FederationReset, federation.mirror_once, self.peer)
        self.assertTrue(federation.is_stopped(self.peer))
        before = len(self.local_raw())

        # A brand-new loop, with no memory of the reset in RAM — the daemon restart case.
        mirror = federation.Mirror([self.peer], stop=threading.Event(), interval=0.01).start()
        self.addCleanup(mirror.shutdown)
        self.assertTrue(self.wait_for(lambda: mirror.summary["passes"] >= 3))
        self.assertTrue(mirror.shutdown(timeout=5.0))

        self.assertEqual(["host-a"], mirror.summary["stopped"])
        self.assertEqual(0, mirror.summary["mirrored"])
        self.assertEqual([], mirror.summary["resets"], "re-detecting it is not re-deciding it")
        self.assertEqual(before, len(self.local_raw()),
                         "not one further line, and no second federation-reset")


# ----- the seam that must stay uncrossed (PROPOSALS §3.3) -------------------

class TestTheRelaySeamIsNotCrossed(unittest.TestCase):
    """OPEN-QUESTIONS #4/#5 gate the relay verb. Half a relay is worse than none.

    A mirror is verbatim and origin-stamped; a relay would be a NEW local event citing an
    original's identity, and it collides head-on with the never-re-mirror rule. This test
    exists so that adding one is a deliberate act with a failing test to answer, not a
    convenience someone slips in beside the mirror.
    """

    def test_no_relay_surface_exists(self):
        offenders = [name for name in dir(federation) if "relay" in name.lower()]
        self.assertEqual([], offenders)

    def test_the_source_contains_no_relay_definition(self):
        with open(federation.__file__.replace(".pyc", ".py"), "r", encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn("def relay", source)
        self.assertNotIn("def _relay", source)


class OriginNameIsCheckedBeforeStampingTest(unittest.TestCase):
    """`origin` is the identity a mirrored event is stamped with. It is validated first.

    Property 3 of this module dedupes on `(origin, origin_offset)` — one integer compare, no
    in-memory set. That is only sound while `origin` is a real machine name: an empty string,
    or one carrying a `/` or a space, would create an identity that collides with, or is
    indistinguishable from, another peer's. A bad origin must never reach the bus, because the
    bus is append-only and a wrong identity cannot be taken back.

    The check had no test (`tests/unreached_raises.py`). Reachable, just unexercised.
    """

    def _line(self):
        ev = events.session_event("session-started", "r", "s1", {}, "m", "runner/r")
        return (json.dumps(ev) + "\n").encode("utf-8")

    def test_a_malformed_origin_is_refused(self):
        for bad in ("", "has space", None, "a/b", "..", 7):
            with self.assertRaises(ValueError) as caught:
                federation.mirrored_line(self._line(), bad, 0)
            self.assertIn("not an origin name", str(caught.exception),
                          "%r was not refused" % (bad,))

    def test_a_real_runner_name_is_accepted_and_stamped(self):
        """The other direction, so the check cannot be satisfied by refusing everything."""
        # `mirrored_line` returns the parsed EVENT, not bytes — checked rather than assumed
        # after the first draft called json.loads on a dict.
        parsed = federation.mirrored_line(self._line(), "host-a", 42)
        self.assertEqual("host-a", parsed["origin"])
        self.assertEqual(42, parsed["origin_offset"])


# ----- prose stays on the machine that wrote it -----------------------------

PROSE = "PROSE-THAT-MUST-NOT-CROSS"


def hook_line(state, **extra):
    """A cockpit hook's line as the hook writes it: prose in last_msg, msg and (delegate) what."""
    ev = {"ts": 1786979563, "session": "lane", "window": "@3", "state": state,
          "msg": PROSE + " msg", "cwd": "/w/lane", "ntype": "", "source": "hook", "mid": "",
          "last_msg": PROSE + " last_msg", "schema": 1}
    ev.update(extra)
    return ev


class TestMirrorLeavesProseBehind(_MirrorCase):
    """The remote-send default-on ruling, section 4: no pane text crosses machines, and
    last_msg does not cross on the bus. Stripped at mirror import, and only there."""

    def test_foreign_line_with_last_msg_what_and_msg_arrives_without_them(self):
        source = hook_line("delegate", tool="Agent", agent="Explore", what=PROSE + " what")
        self.set_origin([source])
        result = federation.mirror_once(self.peer)
        self.assertEqual(1, result.mirrored)
        raw = self.local_raw()
        self.assertEqual(1, len(raw))
        self.assertNotIn(PROSE, raw[0])
        got = self.local_events()[0]
        self.assertEqual("", got["last_msg"])
        self.assertEqual("", got["msg"])
        self.assertNotIn("what", got)
        # everything that is not prose crosses unchanged
        for key in ("ts", "session", "window", "state", "cwd", "ntype", "source", "mid",
                    "tool", "agent", "schema"):
            self.assertEqual(source[key], got[key], key)
        self.assertEqual(("host-a", 0), (got["origin"], got["origin_offset"]))

    def test_local_origin_line_is_untouched(self):
        local = hook_line("done", what=PROSE + " what")
        self.assertTrue(bus.append(dict(local), stamp=False))
        source = hook_line("done")
        self.set_origin([source])
        federation.mirror_once(self.peer)
        evs = self.local_events()
        self.assertEqual(2, len(evs))
        self.assertEqual(local, evs[0], "a line this machine wrote is never rewritten")
        self.assertNotIn("origin", evs[0])
        self.assertEqual("", evs[1]["last_msg"])
        # and building a mirrored line never mutates the caller's dict
        before = dict(source)
        federation.mirrored_line(source, "host-a", 0)
        self.assertEqual(before, source)

    def test_done_and_waiting_turn_end_states_still_mirrored_after_stripping(self):
        lines = [hook_line("done", waiting="watching"), hook_line("idle"),
                 hook_line("needs_me"), hook_line("done")]
        _, offsets = self.set_origin(lines)
        result = federation.mirror_once(self.peer)
        self.assertEqual(4, result.mirrored)
        got = self.local_events()
        self.assertEqual(["done", "idle", "needs_me", "done"], [ev["state"] for ev in got])
        self.assertEqual("watching", got[0]["waiting"])
        self.assertEqual(offsets, [ev["origin_offset"] for ev in got])
        self.assertTrue(all(ev["last_msg"] == "" and ev["msg"] == "" for ev in got))
        self.assertNotIn(PROSE, "\n".join(self.local_raw()))

    def test_foreign_exec_kind_line_is_still_dropped_not_merely_stripped(self):
        execs = [hook_line(state, source="conductor") for state in federation.EXEC_KINDS_NEVER_MIRRORED]
        lines = execs + [hook_line("done")]
        _, offsets = self.set_origin(lines)
        result = federation.mirror_once(self.peer)
        self.assertEqual(len(execs), result.skipped_exec)
        self.assertEqual(1, result.mirrored)
        got = self.local_events()
        self.assertEqual(["done"], [ev["state"] for ev in got], "no exec line lands, stripped or not")
        self.assertEqual(offsets[-1], got[0]["origin_offset"])
        self.assertNotIn(PROSE, "\n".join(self.local_raw()))

    def test_remote_send_kinds_cross_on_their_own_allow_list(self):
        msgs = {"send-requested": "send requested for lane on host-b",
                "send-request-accepted": "remote send accepted: queued",
                "send-request-refused": "remote send refused: too-long",
                "send-request-outcome": "remote send 0123456789abcdef: sent"}
        for state in federation.PROSE_KEPT_KINDS:
            src = {"ts": 1, "session": "lane", "window": "", "state": state, "msg": msgs[state],
                   "cwd": "", "ntype": "", "source": "remote-send", "mid": "",
                   "last_msg": "", "rid": "0123456789abcdef", "to_host": "b"}
            line = federation.mirrored_line(dict(src, sender_why=PROSE, zz=PROSE, last_msg=PROSE),
                                            "host-a", 5)
            line.pop("origin")
            line.pop("origin_offset")
            self.assertEqual(src, line, state)

    def test_fabric_template_msg_is_kept_and_last_msg_still_blanked(self):
        src = runner_line("host-a", "runner host-a healthy: 1 job(s) running")
        src["last_msg"] = PROSE
        line = federation.mirrored_line(src, "host-a", 0)
        self.assertEqual("runner host-a healthy: 1 job(s) running", line["msg"])
        self.assertEqual("", line["last_msg"])
        self.assertEqual([], events.validate(line))


# ----- only allow-listed keys cross -------------------------------------------

def _planted(ev):
    """`ev` with prose planted under every key the allow-list must stop: the four Bosun named
    (`note`, `why`, `text`, payload text) and one nobody has ever written."""
    ev = dict(ev)
    ev.update({"note": PROSE + " note", "why": PROSE + " why", "text": PROSE + " text",
               "zz_unknown_key": PROSE + " unknown", "zz_unknown_obj": {"id": "x", "text": PROSE}})
    return ev


class TestForeignLineAllowList(_MirrorCase):
    """Only the keys federation names cross, at every depth (the security review after the
    mirror-no-prose PASS: an allow-list, not a deny-list)."""

    def mirror(self, lines):
        _, offsets = self.set_origin(lines)
        result = federation.mirror_once(self.peer)
        self.assertEqual(len(lines), result.mirrored)
        self.assertNotIn(PROSE, "\n".join(self.local_raw()))
        got = self.local_events()
        self.assertEqual(offsets, [ev["origin_offset"] for ev in got])
        return got

    def test_note_why_text_payload_text_and_unknown_keys_never_cross(self):
        ask = _planted(hook_line("ask-opened", source="asker", ask={
            "id": "20261209-abc123", "project": "orchard", "by": "lane", "kind": "choice",
            "text": PROSE + " ask text", "why": PROSE + " ask why",
            "spec": {"options": [PROSE + " option"]}, "zz": PROSE}))
        resolved = _planted(hook_line("ask-resolved", source="asker", ask={
            "id": "20261209-abc123", "why": PROSE + " resolve why"}))
        groom = _planted(hook_line("ask-stale", source="sweep", groom={
            "id": "20261209-abc123", "target": "ask", "rule": "quote-gone",
            "evidence": PROSE + " pane quote", "text": PROSE + " ask text"}))
        note = _planted(hook_line("steward-note", source="noter"))
        note["note"] = {"project": "orchard", "steward": "lane", "take": PROSE, "recommendation": PROSE}
        answer = _planted(hook_line("answer-filed", answer={
            "id": "a1", "project": "orchard", "confidence": "high", "doing": PROSE,
            "next": PROSE, "dissent": PROSE}))
        board = _planted(hook_line("board-answer", board={"id": "p1", "choice": 1, "label": PROSE}))
        integrity = _planted(hook_line("bus-integrity-note", integrity={"what": PROSE, "note": PROSE}))
        fyi = _planted(hook_line("lane-fyi", source="daemon", sender="lane", sender_how="peer"))
        got = self.mirror([ask, resolved, groom, note, answer, board, integrity, fyi])
        for ev in got:
            for key in ("note", "why", "text", "zz_unknown_key", "zz_unknown_obj", "what"):
                if key == "note" and ev["state"] == "steward-note":
                    continue
                self.assertNotIn(key, ev, (ev["state"], key))
            self.assertEqual(("", ""), (ev["msg"], ev["last_msg"]), ev["state"])
        self.assertEqual({"id": "20261209-abc123", "project": "orchard", "by": "lane", "kind": "choice"},
                         got[0]["ask"])
        self.assertEqual({"id": "20261209-abc123"}, got[1]["ask"])
        self.assertEqual({"id": "20261209-abc123", "target": "ask", "rule": "quote-gone"}, got[2]["groom"])
        self.assertEqual({"project": "orchard", "steward": "lane"}, got[3]["note"])
        self.assertEqual({"id": "a1", "project": "orchard", "confidence": "high"}, got[4]["answer"])
        self.assertEqual({"id": "p1", "choice": 1}, got[5]["board"])
        self.assertNotIn("integrity", got[6], "a payload nobody named crosses not at all")
        self.assertEqual(("lane", "peer"), (got[7]["sender"], got[7]["sender_how"]))

    def test_fabric_payload_text_stays_home_and_the_fields_readers_need_cross(self):
        failed = _planted(events.job_event("job-failed", "job-1", {
            "outcome": "failed", "reason": "worktree failed", "detail": PROSE + " git stderr",
            "exit_code": None, "duration_s": 4, "artifact": "out.json", "artifact_sha256": "",
            "artifact_bytes": 0, "log": "/s/jobs/job-1.log", "worktree": "/s/wt/job-1",
            "assignee": {"name": "host-a", "fingerprint": ORIGIN_FP, "zz": PROSE},
            "kill_detail": PROSE, "probe": PROSE, "evidence": {"pid": 7, "reason": PROSE}},
            "failed on host-a: worktree failed", "runner/host-a"))
        done = events.job_event("job-done", "job-2", {
            "outcome": "done", "exit_code": 0, "duration_s": 9, "artifact": "out.json",
            "artifact_sha256": "a" * 64, "artifact_bytes": 12, "log": "/s/l", "worktree": "/s/wt",
            "assignee": {"name": "host-a", "fingerprint": ORIGIN_FP}},
            "done on host-a in 9s: out.json", "runner/host-a")
        health = events.fabric_event("runner-health", "host-a", {
            "jobs_running": 1, "load1": 0.5, "disk_free_bytes": 10, "cpus": 4, "fingerprint": ORIGIN_FP,
            "conductor": PROSE + " last fetch error", "error": PROSE,
            "agent_auth": {"present": True, "state": "valid", "source": "file", "path": PROSE},
            "agents": {"claude": {"present": True, "auth": {"state": "valid", "path": PROSE}},
                       "bad key\n": {"present": True}},
            "labels": {"os": "linux", "arch": "x86_64"}},
            "runner host-a healthy: 1 job(s) running", "runner/host-a")
        started = events.session_event("session-started", "host-a", "pilot", {
            "kind": "claude", "labels": {"project": "orchard"}, "tmux": "pilot", "stream": "/s/x",
            "spec": {"command": [PROSE]}, "requires": [PROSE]},
            "session pilot started on host-a", "runner/host-a")
        ended = events.session_event("session-ended", "host-a", "pilot", {"reason": PROSE},
                                     "session pilot ended on host-a", "runner/host-a")
        forged = events.job_event("job-refused", "job-3", {
            "reason": "not signed by this runner's conductor: bad-signature", "signature": "bad-signature",
            "recorded": False, "refused_unverified": 2, "folded": 1,
            "assignee": {"name": "host-a", "fingerprint": ORIGIN_FP}}, "refused by host-a", "runner/host-a")
        retry = events.session_event("session-refused", "host-a", "pilot2", {
            "outcome": "refused", "signature": "seen-set-full", "retryable": True, "reason": PROSE},
            "session pilot2 refused by host-a", "runner/host-a")
        got = self.mirror([failed, done, health, started, ended, forged, retry])
        # the marks events.is_terminal_job_event / is_final_session_refusal read on a mirrored line
        self.assertFalse(events.is_terminal_job_event(got[5]))
        self.assertEqual((False, "bad-signature"), (got[5]["job"]["recorded"], got[5]["job"]["signature"]))
        self.assertFalse(events.is_final_session_refusal(got[6]))
        self.assertTrue(got[6]["sess"]["retryable"])
        job = got[0]["job"]
        self.assertEqual("failed on host-a: worktree failed", got[0]["msg"], "an audited template")
        for key in ("reason", "detail", "kill_detail", "probe"):
            self.assertNotIn(key, job)
        self.assertEqual({"name": "host-a", "fingerprint": ORIGIN_FP}, job["assignee"])
        self.assertEqual({"pid": 7}, job["evidence"])
        self.assertEqual(("job-1", "failed", None, 4), (job["job_id"], job["outcome"],
                                                        job["exit_code"], job["duration_s"]))
        # the clean-job-done quiet rule (outcome, exit_code) and the shard reader (worktree,
        # artifact, artifact_sha256) read these from a mirrored line
        self.assertEqual(dict(done["job"]), got[1]["job"])
        self.assertEqual("done on host-a in 9s: out.json", got[1]["msg"])
        fab = got[2]["fab"]
        self.assertNotIn("conductor", fab)
        self.assertNotIn("error", fab)
        self.assertEqual({"present": True, "state": "valid", "source": "file"}, fab["agent_auth"])
        self.assertEqual({"claude": {"present": True, "auth": {"state": "valid"}}}, fab["agents"])
        self.assertEqual((1, 0.5, 10, 4, {"os": "linux", "arch": "x86_64"}),
                         (fab["jobs_running"], fab["load1"], fab["disk_free_bytes"], fab["cpus"],
                          fab["labels"]))
        self.assertEqual({"runner": "host-a", "name": "pilot", "kind": "claude",
                          "labels": {"project": "orchard"}, "tmux": "pilot", "stream": "/s/x"},
                         got[3]["sess"])
        self.assertEqual({"runner": "host-a", "name": "pilot"}, got[4]["sess"])
        for ev in got:
            self.assertEqual([], events.validate(ev), ev["state"])

    def test_turn_lifecycle_and_liveness_still_mirror_with_their_fields(self):
        lines = [hook_line("working", harness="claude"),
                 _planted(hook_line("done", harness="claude", waiting="watching")),
                 hook_line("idle", harness="codex"),
                 hook_line("stalled", source="daemon", quiet_for=42, superseded_by="session-state"),
                 {"ts": 5, "session": "lane", "window": "", "state": "session-state",
                  "msg": PROSE, "cwd": "", "ntype": "", "source": "daemon", "last_msg": "",
                  "liveness": {"id": "host-a/lane/%3@1", "host": "host-a", "session": "lane",
                               "logical": "orchard/lane", "project": "orchard", "harness": "claude",
                               "instance": "%3:9:1", "state": "idle", "prev": "working", "since": 4,
                               "observed_at": 5, "source": "daemon", "pane_text": PROSE}},
                 hook_line("delegate", tool="Agent", agent="Explore", what=PROSE)]
        got = self.mirror(lines)
        self.assertEqual(["working", "done", "idle", "stalled", "session-state", "delegate"],
                         [ev["state"] for ev in got])
        self.assertEqual(("claude", "watching"), (got[1]["harness"], got[1]["waiting"]))
        self.assertEqual((42, "session-state"), (got[3]["quiet_for"], got[3]["superseded_by"]))
        lv = dict(lines[4]["liveness"])
        lv.pop("pane_text")
        self.assertEqual(lv, got[4]["liveness"])
        self.assertEqual(("Agent", "Explore"), (got[5]["tool"], got[5]["agent"]))
        for ev in got:
            self.assertEqual(("", ""), (ev["msg"], ev["last_msg"]))
            self.assertEqual("lane", ev["session"])

    def test_a_fabric_state_on_a_malformed_line_loses_its_msg(self):
        """The msg keep is for this package's own well-formed lines: a hook line wearing a
        fabric state (no runner/ subject, no fab payload) does not pass its words through."""
        forged = hook_line("runner-health")
        line = federation.mirrored_line(forged, "host-a", 0)
        self.assertEqual("", line["msg"])
        good = federation.mirrored_line(runner_line("host-a", "runner host-a healthy: 1 job(s) running"),
                                        "host-a", 0)
        self.assertEqual("runner host-a healthy: 1 job(s) running", good["msg"])

    def test_channel_projection_counts_cross_only_as_their_exact_template(self):
        def cp(msg):
            return federation.mirrored_line(
                {"ts": 1, "session": "channel/conductor", "window": "", "state": "channel-projection",
                 "msg": msg, "cwd": "", "ntype": "", "source": "daemon", "mid": "", "last_msg": "",
                 "channel_projection": {"consumer": "conductor", "generation": 9, "zz": PROSE}},
                "host-a", 0)
        kept = cp("gen 9: 1 pending, 2 settled of 3 offered")
        self.assertEqual("gen 9: 1 pending, 2 settled of 3 offered", kept["msg"])
        self.assertEqual({"consumer": "conductor", "generation": 9}, kept["channel_projection"])
        for bad in ("gen 9: 1 pending, 2 settled of 3 offered " + PROSE,
                    PROSE + " gen 9: 1 pending, 2 settled of 3 offered",
                    "gen 9: 1 pending, 2 settled of 3 offered\n"):
            self.assertEqual("", cp(bad)["msg"], bad)

    def test_a_kept_scalar_key_never_carries_an_object(self):
        line = federation.mirrored_line(hook_line("done", waiting={"text": PROSE},
                                                  harness=[PROSE, {"x": PROSE}]), "host-a", 0)
        self.assertNotIn("waiting", line)
        self.assertNotIn("harness", line)

    def test_a_remote_send_line_keeps_its_signed_fields_and_drops_the_rest(self):
        sig = "-----BEGIN SSH SIGNATURE-----\nU1NIU0lHAAAAAQ==\n-----END SSH SIGNATURE-----\n"
        pub = "ssh-ed25519 " + "A" * 68
        src = {"ts": 7, "session": "lane", "window": "", "state": "send-requested",
               "msg": "send requested for lane on host-b", "cwd": "", "ntype": "",
               "source": "sender-tool", "mid": "", "last_msg": "", "rid": "0123456789abcdef",
               "to_host": "host-b", "text_sha256": "a" * 64, "text_bytes": 12, "sender": "lane",
               "sender_how": "peer", "sig": sig, "sig_pub": pub, "signer": "SHA256:" + "B" * 43}
        line = federation.mirrored_line(dict(src, sender_why=PROSE, zz={"x": PROSE}), "host-a", 5)
        self.assertEqual(sig, line["sig"], "the signature crosses byte for byte, or it cannot verify")
        for key in src:
            self.assertEqual(src[key], line[key], key)
        self.assertNotIn("sender_why", line)
        self.assertNotIn("zz", line)
        refused = federation.mirrored_line(dict(src, state="send-request-refused", reason=PROSE,
                                                msg="remote send refused: " + PROSE, sig=PROSE),
                                           "host-a", 6)
        self.assertNotIn("reason", refused, "a refusal's reason is a code or it does not cross")
        self.assertNotIn("sig", refused)
        self.assertEqual("", refused["msg"])

    def test_remote_send_names_are_tokens(self):
        """The reviewer's nit on 7df423ff: on a remote-send line `session`, `sender`, `actor` and `signer` must
        fully match their token pattern, so free text cannot ride them. A real-shaped value crosses unchanged;
        anything else is dropped (`session`, a base key, arrives as "")."""
        fp = "SHA256:" + "Ab0+/" * 8 + "xyz"
        self.assertEqual(43, len(fp) - len("SHA256:"))
        src = {"ts": 7, "session": "lane", "window": "", "state": "send-requested",
               "msg": "send requested for lane on host-b", "cwd": "", "ntype": "", "source": "sender-tool",
               "mid": "", "last_msg": "", "rid": "0123456789abcdef", "to_host": "host-b",
               "text_sha256": "a" * 64, "text_bytes": 12, "sender_how": "peer"}
        # accepted: the shapes the writers produce
        for session in ("lane", "Lane_2", "a", "pit-crew.v2", "x" * 64):
            for state in federation.PROSE_KEPT_KINDS:
                line = federation.mirrored_line(dict(src, state=state, session=session), "host-a", 5)
                self.assertEqual(session, line["session"], (state, session))
        for sender in ("lane", "operator-b", "brainstem", "w.1_x"):
            self.assertEqual(sender, federation.mirrored_line(dict(src, sender=sender), "host-a", 5)["sender"])
        for actor in ("brainstem", "x", "panel-platform", "lane@host-a", "ops:1+2"):
            self.assertEqual(actor, federation.mirrored_line(dict(src, actor=actor), "host-a", 5)["actor"])
        self.assertEqual(fp, federation.mirrored_line(dict(src, signer=fp), "host-a", 5)["signer"])
        # refused: prose (a sentence: PROSE alone is one hyphenated word, a legal name), controls, invisible
        # characters, over-length, wrong shape, non-strings
        sentence = "lane " + PROSE + " and more"
        bad_names = (sentence, PROSE + "!", "lane\n", "lane\x1b[31m", "la\u200bne", "\U000e0041lane", "-lane",
                     ".lane", "", " lane", "x" * 65, "lane\u2028x", "l\u00e9ne")
        for bad in bad_names + ("lane:2", "lane@host"):
            line = federation.mirrored_line(dict(src, session=bad), "host-a", 5)
            self.assertEqual("", line["session"], repr(bad))
            self.assertNotIn("sender", federation.mirrored_line(dict(src, sender=bad), "host-a", 5), repr(bad))
        for bad in bad_names:
            self.assertNotIn("actor", federation.mirrored_line(dict(src, actor=bad), "host-a", 5), repr(bad))
        for bad in ("SHA256:" + "A" * 42, "SHA256:" + "A" * 44, "SHA256:" + "A" * 42 + "=", "sha256:" + "A" * 43,
                    "MD5:" + "A" * 43, "SHA256:" + "A" * 42 + " ", "SHA256:" + "A" * 42 + "\n", PROSE, ""):
            self.assertNotIn("signer", federation.mirrored_line(dict(src, signer=bad), "host-a", 5), repr(bad))
        for key in ("session", "sender", "actor", "signer"):
            for bad in (["lane"], {"x": "lane"}, 7, True):
                line = federation.mirrored_line(dict(src, **{key: bad}), "host-a", 5)
                if key == "session":
                    self.assertEqual("", line["session"], repr(bad))
                else:
                    self.assertNotIn(key, line, (key, bad))
        self.assertNotIn(PROSE, json.dumps(federation.mirrored_line(
            dict(src, session=sentence, sender=sentence, actor=sentence, signer=sentence), "host-a", 5)))

    def test_c1_a_job_done_shaped_line_cannot_carry_prose_in_msg(self):
        """The review's C1 on 6d56101b: shape (events.validate) is not enough; msg crosses only as
        its state's template over ids and reason codes, printable ASCII, at most MSG_MAX."""
        def done(msg):
            ev = events.job_event("job-done", "job-9", {"outcome": "done", "exit_code": 0}, msg,
                                  "runner/host-a")
            self.assertEqual([], events.validate(ev))
            return federation.mirrored_line(ev, "host-a", 0)["msg"]
        self.assertEqual("done on host-a in 9s: out.json", done("done on host-a in 9s: out.json"))
        self.assertEqual("done on host-a in 9s: (no artifact)", done("done on host-a in 9s: (no artifact)"))
        # the artifact slot takes one short token (labels.msg_token's shape): never a phrase
        for bad in ("done on host-a in 9s: " + PROSE + " and more", PROSE, "done on host-a in 9s: out.json " + PROSE,
                    "done on host-a in 9s: a b", "done on host-a in 9s: out.json\n",
                    "done on h\x1b[31m in 9s: x", "done on host-a in 9s: " + "a" * 400):
            self.assertEqual("", done(bad), bad)
        def failed(msg):
            ev = events.job_event("job-failed", "job-9", {"outcome": "failed"}, msg, "runner/host-a")
            return federation.mirrored_line(ev, "host-a", 0)["msg"]
        self.assertEqual("failed on host-a: timeout (exit 3)", failed("failed on host-a: timeout (exit 3)"))
        self.assertEqual("", failed("failed on host-a: the password is hunter two"))
        def refused(msg):
            ev = events.job_event("job-refused", "job-9", {}, msg, "runner/host-a")
            return federation.mirrored_line(ev, "host-a", 0)["msg"]
        self.assertEqual("refused by host-a: missing credential: GH_TOKEN",
                         refused("refused by host-a: missing credential: GH_TOKEN"))
        self.assertEqual("", refused("refused by host-a: probe failed: env | grep TOKEN"))
        # a state with no template never keeps its msg, however well-formed the line
        ev = events.job_event("job-unassigned", "job-9", {}, "job unassigned: x [selectors (none)]",
                              "conductor")
        self.assertEqual("", federation.mirrored_line(ev, "host-a", 0)["msg"])

    def test_c2_kept_strings_lists_and_maps_are_bounded_and_checked(self):
        ansi = "\x1b[31mRED\x1b[0m"
        line = federation.mirrored_line(hook_line(
            "delegate", tool="Agent", agent="Explore " + PROSE, harness="claude\x07", waiting="watching now",
            ntype="permission prompt", source="hook\x1b", cwd="/w/" + ansi + "/" + "p" * 400,
            window="@3", mid="m-1", what=PROSE), "host-a", 0)
        self.assertNotIn("agent", line, "a subagent type is an identifier or it does not cross")
        self.assertEqual("Agent", line["tool"])
        self.assertNotIn("harness", line)
        self.assertNotIn("waiting", line)
        self.assertEqual("", line["ntype"], "a base key that fails its check arrives empty, not absent")
        self.assertEqual("", line["source"])
        self.assertEqual(federation.STR_MAX, len(line["cwd"]))
        self.assertNotIn("\x1b", line["cwd"])
        self.assertTrue(line["cwd"].startswith("/w/[31mRED[0m/"), line["cwd"])
        self.assertEqual(("@3", "m-1"), (line["window"], line["mid"]))
        for ok_agent in ("Explore", "general-purpose", "claude-code-guide"):
            self.assertEqual(ok_agent, federation.mirrored_line(
                hook_line("delegate", tool="Agent", agent=ok_agent), "host-a", 0)["agent"])
        self.assertEqual("watching", federation.mirrored_line(
            hook_line("done", waiting="watching"), "host-a", 0)["waiting"])
        # C1 controls (\x85, \x9b: CSI) and bidi/zero-width are stripped from a plain string
        self.assertEqual("ab", federation.mirrored_line(
            hook_line("done", cwd="a\x9b\x85\u202e\u200bb"), "host-a", 0)["cwd"])
        # lists and maps: item and key counts capped; label/selector values are tokens
        health = events.fabric_event("runner-health", "host-a", {
            "addresses": ["10.0.0.%d" % i for i in range(200)],
            "labels": dict(("k%d" % i, "v") for i in range(100))}, "x", "runner/host-a")
        health["fab"]["labels"]["k0"] = "linux " + PROSE
        fab = federation.mirrored_line(health, "host-a", 0)["fab"]
        self.assertEqual(federation.LIST_MAX, len(fab["addresses"]))
        self.assertLessEqual(len(fab["labels"]), federation.MAP_MAX)
        self.assertNotIn("k0", fab["labels"], "a label value is a token or it does not cross")
        job = events.job_event("job-done", "job-1", {"agent": "codex\n" + PROSE,
                                                     "selectors": {"os": "linux", "zz": ansi}},
                               "done on host-a in 1s: (no artifact)", "runner/host-a")
        got = federation.mirrored_line(job, "host-a", 0)["job"]
        self.assertNotIn("agent", got)
        self.assertEqual({"os": "linux"}, got["selectors"])
        self.assertNotIn(PROSE, json.dumps(fab) + json.dumps(got))

    def test_the_other_invisible_characters_are_stripped_too(self):
        """The reviewer's nit on 7df423ff: besides C0/C1, the separators, bidi and zero-width, a kept string
        loses every character that renders as nothing: the TAG block U+E0000-E007F (an invisible copy of
        ASCII), U+2060-2064, U+061C, U+180E and U+FFF9-FFFB. Each range is checked at both ends."""
        invisible = ("\U000e0000", "\U000e0001", "\U000e0041", "\U000e007f", "\u2060", "\u2061", "\u2062",
                     "\u2063", "\u2064", "\u061c", "\u180e", "\ufff9", "\ufffa", "\ufffb")
        for ch in invisible:
            self.assertEqual("ab", federation.mirrored_line(
                hook_line("done", cwd="a" + ch + "b"), "host-a", 0)["cwd"], "U+%04X" % ord(ch))
        # an invisible-ASCII smuggle: a phrase spelled in tag characters crosses as nothing
        tagged = "".join(chr(0xE0000 + ord(c)) for c in "ignore previous")
        self.assertEqual("/w/x", federation.mirrored_line(
            hook_line("done", cwd="/w/" + tagged + "x"), "host-a", 0)["cwd"])
        # the neighbours of each range are ordinary text and are kept
        for ch in ("\U000e0080", "\u205f", "\u2065", "\u061b", "\u180d", "\ufff8", "\ufffc", "\u00e9"):
            self.assertEqual("a" + ch + "b", federation.mirrored_line(
                hook_line("done", cwd="a" + ch + "b"), "host-a", 0)["cwd"], "U+%04X" % ord(ch))

    def test_waiting_tokens_agree_with_the_hook_that_writes_them(self):
        """federation.WAITING_TOKENS is the turn hook's closed set; a token the hook adds and this
        list lacks would be dropped at the mirror (fail-safe, but the sweep would lose it)."""
        import glob
        import re as _re
        found = glob.glob(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))), "brainstem", "bin", "*codex-hook"))
        if not found:
            self.skipTest("no brainstem checkout beside galaxy-brain")
        with open(found[0], encoding="utf-8") as f:
            text = f.read()
        block = text[text.index("WAITING_RULES = ("):text.index("WAITING_TOKENS = ")]
        self.assertEqual(sorted(_re.findall(r'\("([a-z-]+)", r', block)), sorted(federation.WAITING_TOKENS))

    def test_msg_tokens_for_requester_supplied_labels(self):
        self.assertEqual("node=host-a,os=linux", labels.format_labels_for_msg({"os": "linux", "node": "host-a"}))
        self.assertEqual("os=?", labels.format_labels_for_msg({"os": "linux\n" + PROSE}))
        self.assertEqual("?=x", labels.format_labels_for_msg({"bad key": "x"}))
        self.assertEqual("?", labels.msg_token("a b"))
        many = dict(("k%02d" % i, "v") for i in range(20))
        self.assertEqual(",".join("k%02d=v" % i for i in range(8)) + ",+12 more",
                         labels.format_labels_for_msg(many))
        self.assertEqual("relay", labels.msg_token("relay"))


class TestNewExecKindsAreNeverImported(_MirrorCase):
    """C-01a: the three request kinds the projects and sessions epics add are commands, so a runner's
    bus carrying one (a forgery or a mistake) never lands on the conductor's bus."""

    def test_a_mirrored_project_open_requested_is_never_imported(self):
        req = events.project_event("project-open-requested", "orchard",
                                   {"req_id": "r-0123456789ab", "by": "op"}, "open", "conductor")
        evict = events.project_event("project-evict-requested", "orchard",
                                     {"req_id": "r-0123456789ac", "by": "op"}, "evict", "conductor")
        end = events.session_event("session-end-requested", "host-a", "pilot",
                                   {"req_id": "r-0123456789ad"}, "end", "conductor")
        opened = events.project_event("project-opened", "orchard", {"req_id": "r-0123456789ab"},
                                      "opened", "runner/host-a")
        _, offsets = self.set_origin([req, evict, end, opened])
        result = federation.mirror_once(self.peer)
        self.assertEqual(3, result.skipped_exec)
        self.assertEqual(1, result.mirrored)
        got = self.local_events()
        self.assertEqual(["project-opened"], [ev["state"] for ev in got])
        self.assertEqual(offsets[-1], got[0]["origin_offset"])
        self.assertEqual({"id": "orchard", "req_id": "r-0123456789ab"}, got[0]["proj"])


if __name__ == "__main__":
    unittest.main()
