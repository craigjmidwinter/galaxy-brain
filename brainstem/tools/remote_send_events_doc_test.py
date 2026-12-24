#!/usr/bin/env python3
"""schema/events.md's "Remote send" table against what the code actually writes (H1): the same set of states, every documented payload key on the
event the code writes, and every key the code writes either documented or part of the bus envelope / attribution keys the file documents elsewhere.

The four events are produced by the real code: `send-requested` by stemd's `remote_send` op (stemd is loaded as a module and its bus writer
captured), `send-request-accepted` and `send-request-refused` by `_stem_remote_send.step`, `send-request-outcome` by `Outcomes.step`. Keys the
carrier stamps on the way (`origin`, `origin_offset`) are documented but never written by this code, and are listed as such here.
usage: remote_send_events_doc_test.py            exit 0 / 1
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BRAINSTEM = os.path.dirname(HERE)
os.environ["CC_COCKPIT_STATE"] = tempfile.mkdtemp(prefix="remote-send-doc-test-")
os.environ["GB_STATE"] = os.environ["CC_COCKPIT_STATE"]              # galaxy-brain's state: the identity and the kept text
import shutil  # noqa: E402
import subprocess  # noqa: E402
_kg = shutil.which("ssh-keygen")                                    # the sender signs with galaxy-brain's identity (condition 2)
if not _kg:
    print("remote_send_events_doc_test: SKIP (no ssh-keygen: the sender records nothing without a signature)")
    sys.exit(0)
os.makedirs(os.path.join(os.environ["GB_STATE"], "peer"))
subprocess.run([_kg, "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", os.path.join(os.environ["GB_STATE"], "peer", "key")], check=True)
os.replace(os.path.join(os.environ["GB_STATE"], "peer", "key.pub"), os.path.join(os.environ["GB_STATE"], "peer", "pub"))
sys.path.insert(0, os.path.join(BRAINSTEM, "bin"))
import _stem as C  # noqa: E402
import _stem_remote_send as R  # noqa: E402

ENVELOPE = {"ts", "session", "window", "state", "source", "msg", "cwd", "ntype", "last_msg", "schema"}   # every bus line
ATTRIBUTION = {"sender", "sender_how", "sender_why", "actor"}                                          # documented under `actor`
CARRIER = {"origin", "origin_offset"}                                                                  # stamped by the carrier, never by this code
fails = []


def check(name, ok, detail=""):
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


def documented():
    """{state: set(payload keys)} from the table under '## Remote send'."""
    text = open(os.path.join(BRAINSTEM, "schema", "events.md"), encoding="utf-8").read()
    start = text.index("## Remote send")
    end = text.index("\n## ", start + 5)
    out = {}
    for line in text[start:end].splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and cells[0].startswith("`send-"):
            out[cells[0].strip("`")] = set(re.findall(r"`([a-z][a-z0-9_]*)`", cells[1]))   # digits too: `text_sha256`
    return out


def written():
    """{state: event} as the code writes them."""
    loader = importlib.machinery.SourceFileLoader("stemd", os.path.join(BRAINSTEM, "bin", "stemd"))
    spec = importlib.util.spec_from_loader("stemd", loader)
    stemd = importlib.util.module_from_spec(spec)
    sys.modules["stemd"] = stemd
    loader.exec_module(stemd)
    evs, real = [], C.append_event
    C.append_event = lambda ev: evs.append(ev) or True
    real_attr = stemd.attribute
    stemd.attribute = lambda peer, wins=None: ("operator-b", "peer", "")          # an attributed sender: `sender` is written
    try:
        stemd.handle("remote_send", {"host": "box-c", "session": "alpha", "text": "hi", "actor": "claimed"}, None, None, peer={"pid": 9})
    finally:
        stemd.attribute = real_attr
        C.append_event = real
    out = {evs[-1]["state"]: evs[-1]}
    now = 1_800_000_000.0
    req = {"ts": now - 5, "state": R.REQUESTED, "rid": "0123456789ab", "to_host": "box-b", "session": "alpha", "last_msg": "",
           "text_sha256": R.text_sha256("hi"), "origin": "box-a", "sender": "operator-b"}
    seen = R.Seen(os.path.join(tempfile.mkdtemp(), "seen"))
    answers, oc = [], R.Outcomes()
    allow = {"box-a": {"alpha"}}
    R.step([json.dumps(req)], "box-b", allow, seen, lambda s, t, a: {"queued": {"id": "m.1"}}, answers.append, now=now, outcomes=oc,
           guard=lambda s: "", verifier=lambda e: "", texts=lambda r: "hi")
    R.step([json.dumps(dict(req, rid="0123456789ac", origin="box-q"))], "box-b", allow, seen, lambda s, t, a: {}, answers.append, now=now,
           guard=lambda s: "", verifier=lambda e: "", texts=lambda r: "hi")
    for ev in answers:
        out[ev["state"]] = ev
    done = []
    oc.step([json.dumps({"state": "sent", "mid": "m.1", "msg": "submitted", "verified": True})], "box-b", done.append)
    out[done[0]["state"]] = done[0]
    # the sender's clock: an unanswered request of this machine's own becomes one send-lost line
    w = R.Watch()
    w.feed([json.dumps({"ts": now, "state": R.REQUESTED, "rid": "0123456789ad", "to_host": "box-b", "session": "alpha",
                        "sender": "operator-b"})])
    rid, q = w.due(now + R.LOST_AFTER_S)[0]
    lost = R.lost_event(rid, q, now + R.LOST_AFTER_S)
    out[lost["state"]] = lost
    return out


doc, wrote = documented(), written()
check("the documented states are exactly the states the code writes", set(doc) == set(wrote) == set(R.STATES) | {R.LOST},
      (sorted(doc), sorted(wrote), R.STATES))
for state in sorted(set(doc) & set(wrote)):
    keys, ev = doc[state], wrote[state]
    missing = keys - set(ev) - CARRIER
    check("%s: every documented payload key is on the event the code writes" % state, not missing, "documented but not written: %s" % sorted(missing))
    extra = set(ev) - keys - ENVELOPE - ATTRIBUTION - CARRIER
    check("%s: every key the code writes is documented (or is the bus envelope or attribution)" % state, not extra,
          "written but not documented: %s" % sorted(extra))
    check("%s: no key the carrier stamps is written by this code" % state, not (set(ev) & CARRIER), sorted(set(ev) & CARRIER))
check("the carrier-stamped keys are documented where they apply", "origin" in doc["send-requested"])

print("remote_send_events_doc_test: %s" % ("FAIL: " + ", ".join(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
