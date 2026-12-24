#!/usr/bin/env python3
"""s2_test.py: tools/vision_demo/s2.py against synthetic buses written to a temp dir.

usage: python3 tools/vision_demo/s2_test.py            exit 0 / 1
Standard library only. Origins are invented (node-a, node-b, node-c).
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

S2 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "s2.py")
T0 = 1_800_000_000
NODES = ["--node", "alpha=node-a", "--node", "beta=node-b", "--node", "runner=node-c"]


def turn(origin, ts, recv=None, n=0):
    ev = {"ts": ts, "session": "s%d" % n, "state": "done", "msg": "", "origin": origin,
          "origin_offset": 100 + n}
    if recv is not None:
        ev["recv_ts"] = recv
    return ev


def full_bus(recv_delay=2):
    lines = []
    for o in ("node-a", "node-b", "node-c"):
        for i in range(20):
            ts = T0 + i * 60
            lines.append(turn(o, ts, None if recv_delay is None else ts + recv_delay, i))
    for i in range(10):
        rid = "rid-%d" % i
        lines.append({"ts": T0 + i, "state": "send-requested", "rid": rid, "to_host": "hub",
                      "session": "x", "origin": "node-c", "origin_offset": 5000 + i})
        lines.append({"ts": T0 + i + 1, "state": "send-request-outcome", "rid": rid,
                      "to_host": "node-c", "from_host": "hub", "mid": "m%d" % i,
                      "outcome": "sent", "verified": True})
    return lines


class S2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_s2(self, content, *extra):
        path = os.path.join(self.tmp.name, "events.jsonl")
        if isinstance(content, list):
            content = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in content)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        p = subprocess.run([sys.executable, "-I", S2, "--bus", path] + list(extra),
                           capture_output=True, text=True, timeout=60)
        out = p.stdout.strip().splitlines()
        self.assertEqual(len(out), 1, p.stdout + p.stderr)
        return p.returncode, out[0]

    def test_empty_bus_fails(self):
        rc, line = self.run_s2("", *NODES)
        self.assertEqual(rc, 1)
        self.assertEqual(line, "FAIL s2 alpha=0/20 beta=0/20 runner=0/20 roundtrip=0/10 p95=?")

    def test_no_nodes_fails_with_zeros(self):
        rc, line = self.run_s2(full_bus())
        self.assertEqual(rc, 1)
        self.assertEqual(line, "FAIL s2 roundtrip=0/10 p95=?")

    def test_full_bus_passes(self):
        rc, line = self.run_s2(full_bus(), *NODES)
        self.assertEqual(line, "PASS s2 alpha=20/20 beta=20/20 runner=20/20 roundtrip=10/10 p95=2.0s")
        self.assertEqual(rc, 0)

    def test_two_nodes_cannot_pass(self):
        rc, line = self.run_s2(full_bus(), *NODES[:4])
        self.assertEqual(rc, 1)
        self.assertTrue(line.startswith("FAIL s2 alpha=20/20 beta=20/20 roundtrip=0/10"), line)

    def test_late_events_do_not_count(self):
        bus = full_bus()
        for e in bus:
            if e.get("origin") == "node-b" and e["state"] == "done" and e["session"] == "s0":
                e["recv_ts"] = e["ts"] + 31
        rc, line = self.run_s2(bus, *NODES)
        self.assertEqual(rc, 1)
        self.assertIn("beta=19/20", line)
        rc, line = self.run_s2(bus, *NODES, "--window", "40")
        self.assertEqual(rc, 0, line)

    def test_since_drops_older_lines(self):
        rc, line = self.run_s2(full_bus(), *NODES, "--since", "2027-01-15T08:01:00Z")
        self.assertEqual(rc, 1)
        self.assertIn("alpha=19/20", line)

    def test_unmeasured_latency_fails(self):
        rc, line = self.run_s2(full_bus(recv_delay=None), *NODES)
        self.assertEqual(rc, 1)
        self.assertEqual(line, "FAIL s2 alpha=20/20 beta=20/20 runner=20/20 roundtrip=10/10 p95=?")

    def test_partly_unmeasured_latency_fails(self):
        bus = full_bus()
        bus.append(turn("node-a", T0 + 9999, None, 99))
        rc, line = self.run_s2(bus, *NODES)
        self.assertEqual(rc, 1)
        self.assertIn("p95=?", line)

    def test_roundtrip_needs_sent_outcome_from_this_bus(self):
        bus = full_bus()
        for e in bus:
            if e["state"] == "send-request-outcome" and e["rid"] == "rid-0":
                e["outcome"] = "send-refused"
            if e["state"] == "send-request-outcome" and e["rid"] == "rid-1":
                e["origin"] = "node-x"
        rc, line = self.run_s2(bus, *NODES)
        self.assertEqual(rc, 1)
        self.assertIn("roundtrip=8/10", line)

    def test_garbage_lines_skipped(self):
        good = "".join(json.dumps(e) + "\n" for e in full_bus())
        junk = "not json\n{\"half\": \n[1, 2]\n\"str\"\n\xff\n\n"
        rc, line = self.run_s2(junk + good + junk, *NODES)
        self.assertEqual(rc, 0, line)

    def test_u2028_inside_string_does_not_split(self):
        bus = full_bus()
        bus[0]["msg"] = "before after end"
        text = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in bus)
        self.assertIn(" ", text)
        rc, line = self.run_s2(text, *NODES)
        self.assertEqual(rc, 0, line)
        self.assertIn("alpha=20/20", line)

    def test_dev_null(self):
        p = subprocess.run([sys.executable, "-I", S2, "--bus", os.devnull],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 1)
        self.assertTrue(p.stdout.startswith("FAIL s2 "), p.stdout)


if __name__ == "__main__":
    unittest.main()
