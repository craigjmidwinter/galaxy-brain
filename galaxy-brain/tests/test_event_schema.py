"""C4: the event schema marker (STABILITY.md, "Event schema").

Every line Galaxy Brain writes to the bus carries top-level `"schema": 1`, outside the ten base
keys, and a reader takes a line without it as schema 1 (the bus is append-only; old lines stay as
they were written). The marker is added at the WRITE POINT, `bus.append`, so no constructor and no
caller can forget it, and these tests fail when a writer omits it:

  * `bus.append` stamps every line it writes, including the oversize notice;
  * the stamp copies (the caller's dict is untouched) and keeps a number a writer set itself;
  * `events.schema_of` reads a missing or malformed key as 1;
  * NO GENERIC READER REFUSES A NUMBER ABOVE 1. `schema` is the version of that line's shape for
    its kind (brainstem's grant lines are at 2), so only a reader that knows a kind may judge its
    number. A non-grant line at 2 parses, folds and mirrors exactly as it does at 1 or without
    the key;
  * no module in the package opens a file for append and encodes JSON without stamping, other
    than the named non-bus files below. A new bus writer that skips `bus.append` fails here.

Isolation per CONTRACT §0.2: `GB_BUS` is redirected into a `mkdtemp()` for every test.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import bus, events, federation  # noqa: E402
from galaxybrain.tui import busfold  # noqa: E402

PACKAGE = os.path.join(REPO_ROOT, "galaxybrain")

#: Functions that append JSON to a file that is NOT the bus. Empty today: name one here, with the
#: reason, only when it is not a bus line.
NON_BUS_APPENDERS = {}

_APPENDS = re.compile(r"O_APPEND|open\([^)]*,\s*[\"']a[b+]?[\"']")


def unstamped_writers(root):
    """[(file, function)] for each function under `root` that opens a file for append and encodes
    JSON without calling `stamp`. Only the innermost such function is reported."""
    found = []
    for dirpath, _dirs, files in os.walk(root):
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            with open(path, encoding="utf-8") as f:
                src = f.read()
            for node in ast.walk(ast.parse(src)):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                seg = ast.get_source_segment(src, node) or ""
                inner = any(c is not node and isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and _APPENDS.search(ast.get_source_segment(src, c) or "")
                            for c in ast.walk(node))
                if _APPENDS.search(seg) and "json.dumps" in seg and not inner \
                        and "stamp(" not in seg:
                    found.append((os.path.relpath(path, root), node.name))
    return found


class SchemaMarkerTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-schema-")
        self.bus = os.path.join(self.tmp, "events.jsonl")
        self._old = {k: os.environ.get(k) for k in ("GB_BUS", "FABRIC_BUS")}
        os.environ["GB_BUS"] = self.bus
        os.environ.pop("FABRIC_BUS", None)
        self.assertTrue(bus.bus_path().startswith(self.tmp))

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def lines(self):
        with open(self.bus, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    def test_the_constants_are_the_documented_ones(self):
        self.assertEqual(("schema", 1), (events.SCHEMA_KEY, events.SCHEMA))
        self.assertNotIn(events.SCHEMA_KEY, events.BASE_KEYS, "outside the ten base keys")

    def test_append_stamps_every_line(self):
        ev = events.job_event("job-queued", "j1", {}, "queued", "conductor")
        self.assertTrue(bus.append(ev))
        self.assertEqual(1, self.lines()[-1]["schema"])
        self.assertNotIn("schema", ev, "the caller's dict is not mutated")
        self.assertEqual([], events.validate(self.lines()[-1]), "a stamped line still validates")

    def test_a_number_the_writer_set_is_kept(self):
        self.assertTrue(bus.append(dict(events.base("job/x", "job-done", job={"job_id": "x"}),
                                        schema=2)))
        self.assertEqual(2, self.lines()[-1]["schema"])

    def test_the_oversize_notice_is_stamped_too(self):
        ev = events.base("job/big", "job-done", msg="x" * (bus.MAX_RECORD_BYTES + 10))
        self.assertTrue(bus.append(ev))
        rec = self.lines()[-1]
        self.assertEqual("bus-record-oversize", rec["state"])
        self.assertEqual(1, rec["schema"])

    def test_readers_take_missing_as_one(self):
        old_line = events.base("job/x", "job-done")
        self.assertNotIn("schema", old_line)
        self.assertEqual(1, events.schema_of(old_line))
        self.assertEqual(1, events.schema_of({"schema": True}))
        self.assertEqual(1, events.schema_of({"schema": "2"}))
        self.assertEqual(1, events.schema_of("not a dict"))
        self.assertEqual(2, events.schema_of({"schema": 2}))

    def test_generic_readers_accept_a_number_above_one(self):
        def bus_text(schema):
            out = []
            for ev in (events.job_event("job-queued", "j1", {"spec": {"repo": "r"}}, "q", "conductor"),
                       events.fabric_event("runner-health", "r1", {"jobs_running": 1}, "h",
                                           "runner/r1"),
                       events.job_event("job-running", "j1", {}, "run", "runner/r1")):
                ev = dict(ev)
                if schema is not None:
                    ev["schema"] = schema
                out.append(json.dumps(ev))
            return "\n".join(out) + "\n"
        old, one, two = bus_text(None), bus_text(1), bus_text(2)
        # parse: the line is a line, whatever its number
        self.assertEqual([2, 2, 2], [events.schema_of(ev) for _r, ev in bus.iter_events(two)])
        # the TUI fold: the same records at 2 as at 1 and as with no key at all
        fold = lambda text: busfold.fold(text, {}, {}, now=10 ** 10)  # noqa: E731
        self.assertEqual(fold(old), fold(two))
        self.assertEqual(fold(one), fold(two))
        self.assertEqual("job-running", fold(two).jobs["j1"].state)
        # the federation mirror copies it verbatim, number included
        raw = two.splitlines()[0]
        mirrored = federation.mirrored_line(raw, "peer", 0)
        self.assertEqual(2, mirrored["schema"])
        # validate is the writers' gate, and it does not judge the number either
        self.assertEqual([], events.validate(json.loads(raw)))

    def test_no_writer_in_the_package_skips_the_marker(self):
        bad = [w for w in unstamped_writers(PACKAGE) if w not in NON_BUS_APPENDERS]
        self.assertEqual([], bad, "bus writers that do not stamp the schema marker")
        stale = [k for k in NON_BUS_APPENDERS if k not in unstamped_writers(PACKAGE)]
        self.assertEqual([], stale, "NON_BUS_APPENDERS names functions that no longer append")

    def test_the_scan_catches_an_unstamped_writer(self):
        probe = os.path.join(self.tmp, "probe")
        os.makedirs(probe)
        with open(os.path.join(probe, "writer.py"), "w", encoding="utf-8") as f:
            f.write("import json\n"
                    "def append(path, ev):\n"
                    "    with open(path, 'a') as f:\n"
                    "        f.write(json.dumps(ev) + '\\n')\n")
        self.assertEqual([("writer.py", "append")], unstamped_writers(probe))


class NewFamiliesCrossOnTheirListedKeysTest(unittest.TestCase):
    """C-01a: a sample event of each new family (project, lane, link, key) keeps every key
    federation.PAYLOAD_SPECS lists for its payload and drops one it does not list; a closed-code
    field (`rule`, `step`, `reason`, `class`) crosses only as a token; `clearance` never crosses."""

    UNLISTED = "zz_unlisted"

    def samples(self):
        proj = {"id": "orchard", "name": "orchard", "from": "idle", "to": "open", "by": "op",
                "req_id": "r-0123456789ab", "clearance_id": "c-1", "file_sha256": "a" * 64,
                "remote": "git@example.org:o/orchard.git", "sha": "b" * 40, "created": 1786979563,
                "path": "/w/orchard", "rules": ["disk-floor"], "freed_bytes": 10, "branch": "main",
                "dry": False, "repo_config": "default", "rule": "disk-floor"}
        lane = {"lane": "orchard/l1", "project": "orchard", "name": "l1", "node": "host-a",
                "role": "builder", "push": True, "isolation": "worktree", "template": "t1",
                "spec_sha8": "0123abcd", "ttl_until": 1786979999, "idle_reap_s": 600,
                "on_merged": "reap", "worktree_owner": "p-orchard", "by": "op",
                "req_id": "r-0123456789ab", "clearance_id": "c-1", "session": "orchard-l1",
                "path": "/w/orchard/wt/l1", "sha": "c" * 40, "hold_id": "h1", "until": 1786980000,
                "freed_bytes": 5, "evicted": False, "rules": ["idle"], "session_live": True,
                "last_commit_ts": 1786979000, "stream_mtime": 1786979500, "bytes": 99,
                "key_state": "in-use", "step": "worktree", "rule": "idle", "reason": "ttl",
                "class": "transient"}
        link = {"peer": "host-b", "mode": "per-node", "fails": 2, "since": 1786979000,
                "name": "host-b", "invite": "inv-1", "by": "op", "expires_at": 1786990000,
                "source_ip": "10.0.0.2", "reason": "timeout"}
        key = {"key_id": "k1", "repo": "o/orchard", "node": "host-a", "lane": "orchard/l1",
               "template": "t1", "spec_sha8": "0123abcd", "title": "gb-orchard-l1",
               "fingerprint": "SHA256:abc", "forge_id": 42, "write": True, "by": "op"}
        return [
            ("proj", events.project_event("project-opened", "orchard", proj, "x", "conductor")),
            ("lane", events.lane_event("lane-up", "orchard", "l1", lane, "x", "runner/host-a")),
            ("link", events.link_event("link-down", "host-b", link, "x", "conductor")),
            ("key", events.key_event("key-added", "k1", key, "x", "conductor")),
        ]

    def test_each_new_family_keeps_its_listed_keys_and_drops_an_unlisted_one(self):
        for pkey, ev in self.samples():
            listed = set(federation.PAYLOAD_SPECS[pkey])
            self.assertEqual(listed, set(ev[pkey]), "%s: the sample covers every listed key" % pkey)
            ev[pkey][self.UNLISTED] = "free text that must stay home"
            line = federation.foreign_line(ev)
            self.assertIn(pkey, line, pkey)
            self.assertNotIn(self.UNLISTED, line[pkey], pkey)
            expected = dict(ev[pkey])
            del expected[self.UNLISTED]
            self.assertEqual(expected, line[pkey], pkey)
            self.assertEqual(ev["session"], line["session"], pkey)
            self.assertEqual([], events.validate(line), pkey)

    def test_closed_code_fields_cross_only_as_tokens(self):
        prose = "Rule Said No: see the log"
        for pkey, ev in self.samples():
            codes = [k for k in ("rule", "step", "reason", "class") if k in federation.PAYLOAD_SPECS[pkey]]
            for k in codes:
                ev[pkey][k] = prose
            line = federation.foreign_line(ev)
            for k in codes:
                self.assertNotIn(k, line[pkey], (pkey, k))
        self.assertEqual({"lane": ["step", "rule", "reason", "class"], "proj": ["rule"], "link": ["reason"],
                          "key": []},
                         dict((p, [k for k in ("step", "rule", "reason", "class")
                                   if federation.PAYLOAD_SPECS[p].get(k) is not None])
                              for p in ("proj", "lane", "link", "key")))

    def test_sess_gains_req_id_and_a_closed_rule(self):
        ev = events.session_event("session-end-refused", "host-a", "pilot",
                                  {"req_id": "r-0123456789ab", "rule": "not-running"}, "x", "runner/host-a")
        self.assertEqual({"runner": "host-a", "name": "pilot", "req_id": "r-0123456789ab", "rule": "not-running"},
                         federation.foreign_line(ev)["sess"])
        ev["sess"]["rule"] = "Not Running, see log"
        self.assertNotIn("rule", federation.foreign_line(ev)["sess"])

    def test_brainstem_payloads_cross_and_clearance_never_does(self):
        self.assertEqual({"lane", "node", "idle_s", "ttl_expired"}, set(federation.PAYLOAD_SPECS["lanereap"]))
        self.assertEqual({"missing", "settings_index"}, set(federation.PAYLOAD_SPECS["hooks"]))
        self.assertEqual({"tid", "from", "to", "bytes", "sha256", "grant_id", "outcome", "reason"},
                         set(federation.PAYLOAD_SPECS["tell"]))
        self.assertEqual({"lane", "template", "template_sha8", "spec_sha8", "grant_id", "actor"},
                         set(federation.PAYLOAD_SPECS["lanegrant"]))
        self.assertNotIn("clearance", federation.PAYLOAD_SPECS)
        ev = events.base("lane", "lane-tell", msg="", source="daemon")
        ev["tell"] = {"tid": "t1", "from": "a", "to": "b", "bytes": 3, "sha256": "d" * 64, "grant_id": "g",
                      "outcome": "sent", "reason": "ok", "text": "secret words"}
        ev["clearance"] = {"id": "c-1", "token": "never"}
        line = federation.foreign_line(ev)
        self.assertNotIn("text", line["tell"])
        self.assertNotIn("clearance", line)

    def test_the_request_kinds_are_signed_and_never_mirrored(self):
        from galaxybrain import remotesig
        kinds = {"session-end-requested": "sess", "project-open-requested": "proj",
                 "project-evict-requested": "proj"}
        for state, body in kinds.items():
            self.assertIn(state, remotesig.EXEC_KINDS)
            self.assertEqual(body, remotesig.BODY_KEYS[state])
            self.assertIn(state, federation.EXEC_KINDS_NEVER_MIRRORED)
        self.assertEqual(set(remotesig.EXEC_KINDS), set(federation.EXEC_KINDS_NEVER_MIRRORED))
        self.assertEqual(set(remotesig.EXEC_KINDS), set(remotesig.BODY_KEYS))


if __name__ == "__main__":
    unittest.main()
