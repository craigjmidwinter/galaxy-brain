"""galaxybrain/laneinventory.py: the drift classes."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from galaxybrain import keyledger, laneinventory, lanes, projectfile  # noqa: E402

NOW = 1_000_000
LANE = "proj/alpha"


def pf(*names):
    return projectfile.ProjectFile(project="proj",
                                   sessions=[{"kind": "lane", "name": n} for n in names])


def record(state="running", lane=LANE, observed=True, **kw):
    ev = lanes.requested_event(
        lane, node="n1", role="dev", push="none", isolation="none", template="",
        spec_sha8="0123abcd", ttl_until=NOW + 100, idle_reap_s=3600, on_merged="keep",
        worktree_owner="self", by="op", req_id="r-000000000001")
    ev["ts"] = NOW - 10_000
    out = lanes.fold([ev], now=NOW)[lane]
    out.update(state=state, up_ts=NOW - 10_000, observed=look() if observed else None)
    out.update(kw)
    return out


def look(ts=NOW - 10, session_live=True, node="n1", lane=LANE):
    return {"lane": lane, "node": node, "rules": [], "session_live": session_live,
            "last_commit_ts": 1, "stream_mtime": 2, "bytes": 3, "ts": ts}


def key(state="in-use", lane=LANE):
    return {"k-000000000001": {"key_id": "k-000000000001", "lane": lane, "node": "n1",
                               "state": state, "since": NOW - 5}}


def build(rec=None, keys=None, obs=None, projects=None, states=None):
    return laneinventory.build({"proj": pf("alpha")} if projects is None else projects,
                               states or {}, {rec["lane"]: rec} if rec else {}, keys or {}, NOW,
                               observations=obs)


def drift(*args, **kw):
    rows = build(*args, **kw)
    assert len(rows) == 1, rows
    return rows[0]["drift"]


class DriftTest(unittest.TestCase):
    def test_a_healthy_lane_has_none(self):
        rows = build(record())
        self.assertEqual([], rows[0]["drift"])
        self.assertTrue(rows[0]["declared"])
        self.assertEqual("active", rows[0]["project_state"])

    def test_running_no_session(self):
        self.assertEqual(["running-no-session"],
                         drift(dict(record(), observed=look(session_live=False))))
        early = dict(record(), up_ts=NOW - 5, observed=look(session_live=False))
        self.assertEqual([], drift(early), "a look from before lane-up says nothing")
        held = dict(record(), since=NOW - 5, observed=look(session_live=False))
        self.assertEqual(["running-no-session"], drift(held), "a later lane-held moves only since")

    def test_unobserved(self):
        old = dict(record(), observed=look(ts=NOW - lanes.STALE_S - 1))
        self.assertEqual(["unobserved"], drift(old))
        self.assertEqual(["unobserved"], drift(record(observed=False)))
        self.assertEqual([], drift(record(observed=False, since=NOW - 10)))
        self.assertEqual([], drift(record(observed=False, worktree_owner="beta")))

    def test_undeclared(self):
        self.assertEqual(["undeclared"], drift(record(), projects={"proj": pf("beta")}))
        self.assertEqual(["undeclared"], drift(record(), projects={}))

    def test_project_not_placing(self):
        rows = build(record(), states={"proj": {"state": "stasis"}})
        self.assertEqual(["project-not-placing"], rows[0]["drift"])
        self.assertEqual("stasis", rows[0]["project_state"])
        self.assertEqual(["project-not-placing"],
                         drift(record(), states={"proj": {"state": "nobody-knows"}}))

    def test_ttl_expired(self):
        self.assertEqual(["ttl-expired"], drift(record(ttl_until=NOW)))
        self.assertEqual([], drift(record(state="reaped", ttl_until=NOW)))

    def test_copy_no_lane(self):
        rows = build(obs={(LANE, "n1"): look()})
        self.assertEqual(["copy-no-lane"], rows[0]["drift"])
        self.assertEqual(("", "n1", "proj", "alpha"),
                         tuple(rows[0][k] for k in ("state", "node", "project", "name")))
        self.assertEqual(set(build(record())[0]), set(rows[0]), "one row shape")
        reaped = record(state="reaped", since=NOW - 100)
        self.assertEqual(["copy-no-lane"], drift(reaped, obs={(LANE, "n1"): look()}))
        self.assertEqual([], drift(reaped, obs={(LANE, "n1"): look(ts=NOW - 200)}))
        self.assertEqual([], build(obs={(LANE, "n1"): look(ts=NOW - lanes.STALE_S - 1)}))
        self.assertEqual([], drift(record(), obs={(LANE, "n2"): look(node="n2")}))
        both = build(reaped, obs={(LANE, "n2"): look(node="n2")})
        self.assertEqual([("n1", []), ("n2", ["copy-no-lane"])],
                         [(r["node"], r["drift"]) for r in both])

    def test_key_no_lane(self):
        self.assertEqual(["key-no-lane"], drift(keys=key()))
        self.assertEqual(["key-no-lane"], drift(record(state="reaped"), keys=key("revoke-failed")))
        self.assertEqual([], build(keys=key("revoked")))
        rows = build(obs={(LANE, "n1"): look()}, keys=key())
        self.assertEqual([["copy-no-lane", "key-no-lane"]], [r["drift"] for r in rows])

    def test_lane_no_key(self):
        rec = record(push="branch")
        self.assertEqual(["lane-no-key"], drift(rec))
        self.assertEqual(["lane-no-key"], drift(rec, keys=key("added")))
        self.assertEqual([], drift(rec, keys=key("in-use")))

    def test_key_states_match_the_ledger(self):
        self.assertEqual(keyledger.LIVE_STATES, laneinventory._LIVE_KEY_STATES)

    def test_inputs_are_not_changed(self):
        rec = record()
        before = json.dumps(rec, sort_keys=True)
        build(rec)
        self.assertEqual(before, json.dumps(rec, sort_keys=True))


class ObservationsTest(unittest.TestCase):
    def test_newest_per_copy_from_the_node_that_wrote_it(self):
        def line(ts, node="n1", origin=None):
            ev = lanes.observed_event(LANE, node=node, rules=[], session_live=True,
                                      last_commit_ts=1, stream_mtime=2, bytes=ts)
            ev["ts"] = ts
            if origin:
                ev.update(origin=origin, origin_offset=0)
            return json.dumps(ev)
        got = laneinventory.observations([line(5), line(3), line(9, node="n2", origin="n3"),
                                          line(7, node="n2", origin="n2"), "junk"])
        self.assertEqual({(LANE, "n1"): 5, (LANE, "n2"): 7},
                         {k: v["ts"] for k, v in got.items()})


class NewDriftTest(unittest.TestCase):
    def test_once_until_it_clears(self):
        rows = build(record(ttl_until=NOW))
        emit, current = laneinventory.new_drift(rows, None)
        self.assertEqual([(LANE, "ttl-expired")], emit)
        current = json.loads(json.dumps(current))
        self.assertEqual(([], current), laneinventory.new_drift(rows, current))
        emit, cleared = laneinventory.new_drift(build(record()), current)
        self.assertEqual(([], {}), (emit, cleared))
        self.assertEqual([(LANE, "ttl-expired")], laneinventory.new_drift(rows, cleared)[0])


if __name__ == "__main__":
    unittest.main()
