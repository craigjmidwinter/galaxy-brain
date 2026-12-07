#!/usr/bin/env python3
"""_stem_remote_send: the target side of a send into a session on another host (H1, remote half), every refusal and the replay rules.

The door is a recorder, so "nothing was typed" is read off its log. Cases, quiet ones first:
  * not addressed to this host: no answer at all and the door is never called;
  * no origin (a line written on this machine), origin not in the allow file, no allow file, an unsafe allow file (group-writable):
    refused with the reason, door never called;
  * expired, undated, dated in the future, malformed id / session / no text, over the byte limit (and the multi-byte boundary:
    a text that is under the limit in characters and over it in bytes): refused, door never called;
  * the same request twice, and after a "restart" (a new Seen on the same file): the door is called ONCE, and a refusal is not
    repeated either;
  * a claim that cannot be written (the seen file is a directory): not typed;
  * the door's own refusal (a dialog, no such session) comes back as send-request-refused with the door's reason;
  * the accept: send-request-accepted carries the queued message id, the door got the text and an actor naming the origin and the
    claimed sender, and a claimed `from_host` in the body is never trusted.
usage: remote_send_test.py            exit 0 / 1
"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "bin"))
tmp = tempfile.mkdtemp(prefix="remote-send-test-")
os.environ["CC_COCKPIT_STATE"] = tmp
import _stem as C  # noqa: E402
import _stem_remote_send as R  # noqa: E402

HOST = "box-b"
NOW = 1_800_000_000.0
RID = "0123456789ab"
fails = []


def check(name, ok, detail=""):
    if not ok:
        fails.append(name)
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  " + str(detail)) if detail and not ok else ""))


def req(**kw):
    ev = {"ts": NOW - 5, "state": R.REQUESTED, "rid": RID, "to_host": HOST, "session": "alpha", "last_msg": "hello",
          "origin": "box-a", "sender": "operator-b", "from_host": "box-z"}
    ev.update(kw)
    return {k: v for k, v in ev.items() if v is not None}


class Door:
    def __init__(self, reply=None):
        self.calls, self.reply = [], reply or {"queued": {"id": "m.1"}}

    def __call__(self, session, text, actor):
        self.calls.append((session, text, actor))
        return self.reply


def run(events, allow=("box-a",), door=None, seen=None):
    door = door or Door()
    out = []
    seen = seen or R.Seen(os.path.join(tempfile.mkdtemp(dir=tmp), "seen"))
    n = R.step([json.dumps(e) for e in events], HOST, set(allow), seen, door, out.append, now=NOW)
    return n, door, out, seen


# ---- quiet cases first: nothing may be typed ----------------------------------------------------------------------
n, door, out, _ = run([req(to_host="box-c")])
check("a request for another host is not ours: no answer, no door", not door.calls and not out and n == {"accepted": 0, "refused": 0})
n, door, out, _ = run([{"ts": NOW, "state": "sent", "session": "alpha"}])
check("a line that is not a request is ignored", not door.calls and not out)

for name, ev, allow, why in (
        ("no origin (written on this machine)", req(origin=None), ("box-a",), "no origin"),
        ("origin not in the allow file", req(origin="box-q"), ("box-a",), "not in this machine"),
        ("no allow file at all", req(), (), "not in this machine"),
        ("a claimed from_host does not stand in for the origin", req(origin="box-q", from_host="box-a"), ("box-a",), "not in this machine"),
        ("expired", req(ts=NOW - R.EXPIRES_S - 1), ("box-a",), "expired"),
        ("undated", req(ts=None), ("box-a",), "expired"),
        ("dated in the future", req(ts=NOW + 3600), ("box-a",), "future"),
        ("malformed id", req(rid="XYZ"), ("box-a",), "malformed request id"),
        ("malformed session", req(session="a b; rm"), ("box-a",), "malformed session"),
        ("no text", req(last_msg="   "), ("box-a",), "no text"),
        ("over the byte limit", req(last_msg="x" * (C.TYPE_BYTES_MAX + 1)), ("box-a",), "too long"),
        ("under the limit in characters, over it in bytes",
         req(last_msg="é" * (C.TYPE_BYTES_MAX // 2 + 1)), ("box-a",), "too long")):
    n, door, out, _ = run([ev], allow=allow)
    ok = not door.calls and len(out) == 1 and out[0]["state"] == R.REFUSED and why in out[0]["msg"] and n["refused"] == 1
    check("refused, door not called: " + name, ok, (door.calls, out))
    if len(out) == 1 and ev.get("rid") == RID:
        check("  the refusal names the request id, is from the target host and addressed to the requester",
              out[0]["rid"] == RID and out[0]["from_host"] == HOST and out[0]["to_host"] == (ev.get("origin") or "").lower())

# A request from THIS host to itself: written here, so it has no origin, and that is refused whatever it claims or the allow file
# holds: even a host listed in send-hosts as itself, and even with a body that claims to come from an allowed host.
for name, ev, allow in (
        ("to this host, no origin", req(origin=None), ("box-a",)),
        ("to this host, no origin, and this host is on the allow file", req(origin=None), ("box-a", HOST)),
        ("to this host, no origin, claiming an allowed from_host", req(origin=None, from_host="box-a", sender="box-a"), ("box-a",)),
        ("to this host, origin empty", req(origin=""), ("box-a", HOST))):
    n, door, out, _ = run([ev], allow=allow)
    check("a send-requested line from this host to itself is refused, nothing typed: " + name,
          not door.calls and len(out) == 1 and out[0]["state"] == R.REFUSED and "no origin" in out[0]["msg"], (door.calls, out))

# the boundary itself passes: exactly the limit in bytes
n, door, out, _ = run([req(last_msg="x" * C.TYPE_BYTES_MAX)])
check("exactly the byte limit is accepted", len(door.calls) == 1 and out[0]["state"] == R.ACCEPTED)

# ---- the allow file: owner-only or nothing -----------------------------------------------------------------------
p = os.path.join(tmp, "send-hosts")
check("an absent allow file allows no one", R.read_allow(p) == set())
with open(p, "w") as f:
    f.write("# hosts that may type into this machine\nBox-A\nbox-b  # trailing comment\n\nnot a host!\n")
os.chmod(p, 0o600)
check("a private allow file is read (lowercased, comments and junk dropped)", R.read_allow(p) == {"box-a", "box-b"}, R.read_allow(p))
if hasattr(os, "getuid"):
    os.chmod(p, 0o666)
    check("a group- or world-writable allow file allows no one", R.read_allow(p) == set())
    os.chmod(p, 0o600)
    link = os.path.join(tmp, "send-hosts-link")
    os.symlink(p, link)
    check("a symlink in the allow file's place is refused", R.read_allow(link) == set())

# ---- once -------------------------------------------------------------------------------------------------------
sp = os.path.join(tempfile.mkdtemp(dir=tmp), "seen")
seen = R.Seen(sp)
door = Door()
out = []
R.step([json.dumps(req())] * 2, HOST, {"box-a"}, seen, door, out.append, now=NOW)
check("the same request twice in one read types once and answers once", len(door.calls) == 1 and len(out) == 1, (door.calls, out))
seen2 = R.Seen(sp)                       # a restart: a new process reads the file
R.step([json.dumps(req())], HOST, {"box-a"}, seen2, door, out.append, now=NOW)
check("after a restart the replayed request is not typed again", len(door.calls) == 1 and len(out) == 1)
out = []
d2 = Door()
R.step([json.dumps(req(rid="aaaaaaaaaaaa", origin="box-q"))] * 3, HOST, {"box-a"}, R.Seen(sp), d2, out.append, now=NOW)
R.step([json.dumps(req(rid="aaaaaaaaaaaa", origin="box-q"))], HOST, {"box-a"}, R.Seen(sp), d2, out.append, now=NOW)
check("a refusal is answered once, not on every replay", len(out) == 1 and not d2.calls, out)

bad = os.path.join(tempfile.mkdtemp(dir=tmp), "seen")
os.mkdir(bad)                              # a claim that cannot be written
n, door, out, _ = run([req(rid="bbbbbbbbbbbb")], seen=R.Seen(bad))
check("a request whose claim cannot be recorded is not typed", not door.calls and not out, (door.calls, out))

# ---- the door's verdict, and the accept -------------------------------------------------------------------------
n, door, out, _ = run([req(rid="cccccccccccc")], door=Door({"error": "no such session", "session": "alpha"}))
check("the door's refusal comes back as send-request-refused with its reason",
      len(out) == 1 and out[0]["state"] == R.REFUSED and "no such session" in out[0]["msg"] and n["refused"] == 1, out)
n, door, out, _ = run([req(rid="dddddddddddd", last_msg="  hello there  ")])
check("the accept carries the queued id and the door got trimmed text",
      out[0]["state"] == R.ACCEPTED and out[0]["mid"] == "m.1" and door.calls[0][:2] == ("alpha", "hello there"), (out, door.calls))
check("  the actor names the origin and the claimed sender, never the claimed from_host",
      door.calls[0][2] == "remote:box-a:operator-b" and "box-z" not in door.calls[0][2], door.calls)
check("  the answer carries no origin of its own (the mirror stamps it on the way back; a self-stamp would make the relay skip it) and is "
      "ADDRESSED to the requester (to_host) from this host (from_host)",
      "origin" not in out[0] and out[0]["to_host"] == "box-a" and out[0]["from_host"] == HOST, out)
check("  the answer is a bus event of this source", out[0]["source"] == R.SOURCE and out[0]["rid"] == "dddddddddddd")

# ---- the last leg: the queue's verdict on an accepted message goes back as ONE outcome addressed to the requester ----------------
oc = R.Outcomes()
seen3 = R.Seen(os.path.join(tempfile.mkdtemp(dir=tmp), "seen"))
emitted = []
R.step([json.dumps(req(rid="eeeeeeeeeeeeeeee"))], HOST, {"box-a"}, seen3, Door({"queued": {"id": "m.7"}}), emitted.append, now=NOW, outcomes=oc)
check("an accepted message is watched", oc.pending() and emitted[-1]["state"] == R.ACCEPTED and emitted[-1]["mid"] == "m.7")
got = []
oc.step([json.dumps({"state": "queued", "mid": "m.7"}), json.dumps({"state": "sent", "mid": "m.8", "msg": "other"}),
         json.dumps({"state": "send-stuck", "mid": "m.7"})], HOST, got.append)
check("a non-terminal line, or another message's verdict, is not an outcome", got == [] and oc.pending(), got)
oc.step([json.dumps({"state": "sent", "mid": "m.7", "msg": "submitted, turn started", "verified": True})], HOST, got.append)
check("the first terminal verdict becomes ONE outcome addressed to the requester, from this host, carrying the request id",
      len(got) == 1 and got[0]["state"] == R.OUTCOME and got[0]["to_host"] == "box-a" and got[0]["from_host"] == HOST
      and got[0]["rid"] == "eeeeeeeeeeeeeeee" and got[0]["outcome"] == "sent" and got[0]["verified"] is True and "origin" not in got[0], got)
oc.step([json.dumps({"state": "sent", "mid": "m.7"})], HOST, got.append)
check("a second verdict for the same message is not answered again", len(got) == 1 and not oc.pending())
for verdict in ("send-refused", "send-lost", "send-superseded", "send-unsubmitted"):
    o2, g2 = R.Outcomes(), []
    o2.add("m.9", {"rid": "f" * 16, "origin": "box-a", "session": "alpha"})
    o2.step([json.dumps({"state": verdict, "mid": "m.9", "msg": "why"})], HOST, g2.append)
    check("the queue's %s is an outcome too" % verdict, len(g2) == 1 and g2[0]["outcome"] == verdict, g2)

print("remote_send_test: %s" % ("FAIL: " + ", ".join(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
