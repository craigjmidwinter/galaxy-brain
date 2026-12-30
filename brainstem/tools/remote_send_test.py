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
  * the door's own refusal (a dialog, no such session) comes back as send-request-refused with a fixed reason CODE, never the
    door's words (they can carry pane text; condition 7), and an outcome carries the queue's verdict and no message text;
  * condition 1: the text is cleaned (no ESC, CR/LF become a space, no other control byte) and refused when it then starts with
    `!`, `/` or `#`;
  * condition 5: the allow file names the sessions per host; an unlisted session is refused; the Conductor, any pane with a
    role, the personal list and the operator's never-list are refused even when listed; an unreadable list refuses everything;
  * the accept: send-request-accepted carries the queued message id, the door got the text and an actor naming the origin and the
    claimed sender, and a claimed `from_host` in the body is never trusted.
usage: remote_send_test.py            exit 0 / 1
"""
import json
import os
import re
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


def ok_guard(session):
    return ""


def ok_verifier(ev):
    return ""


TEXTS = {}


def offline(ev):
    """The request as the sender now writes it: the text moved off the line (into TEXTS, as the runner's kept record), its
    sha256 on it. A case with no `last_msg` key has no text anywhere."""
    ev = dict(ev)
    if "last_msg" in ev:
        TEXTS[ev.get("rid")] = ev["last_msg"] if isinstance(ev["last_msg"], str) else None
        ev["text_sha256"] = R.text_sha256(ev["last_msg"]) if isinstance(ev["last_msg"], str) else ""
        ev["last_msg"] = ""
    return ev


def run(events, allow=("box-a",), door=None, seen=None, guard=ok_guard, sessions=("alpha",), verifier=ok_verifier, off="",
        texts=None):
    door = door or Door()
    out = []
    seen = seen or R.Seen(os.path.join(tempfile.mkdtemp(dir=tmp), "seen"))
    n = R.step([json.dumps(offline(e)) for e in events], HOST, {h: set(sessions) for h in allow}, seen, door, out.append, now=NOW,
               guard=guard, verifier=verifier, texts=texts or TEXTS.get, off=off)
    return n, door, out, seen


# ---- quiet cases first: nothing may be typed ----------------------------------------------------------------------
n, door, out, _ = run([req(to_host="box-c")])
check("a request for another host is not ours: no answer, no door", not door.calls and not out and n == {"accepted": 0, "refused": 0})
n, door, out, _ = run([{"ts": NOW, "state": "sent", "session": "alpha"}])
check("a line that is not a request is ignored", not door.calls and not out)

for name, ev, allow, why in (
        ("no origin (written on this machine)", req(origin=None), ("box-a",), "not-carried"),
        ("origin not in the allow file", req(origin="box-q"), ("box-a",), "host-not-allowed"),
        ("no allow file at all", req(), (), "host-not-allowed"),
        ("a claimed from_host does not stand in for the origin", req(origin="box-q", from_host="box-a"), ("box-a",), "host-not-allowed"),
        ("a session the allow file does not list for that host", req(session="beta"), ("box-a",), "session-not-allowed"),
        ("expired", req(ts=NOW - R.EXPIRES_S - 1), ("box-a",), "expired"),
        ("undated", req(ts=None), ("box-a",), "expired"),
        ("dated in the future", req(ts=NOW + 3600), ("box-a",), "future-dated"),
        ("malformed id", req(rid="XYZ"), ("box-a",), "malformed-request"),
        ("malformed session", req(session="a b; rm"), ("box-a",), "malformed-session"),
        ("no text", req(last_msg="   "), ("box-a",), "no-text"),
        ("only control characters", req(last_msg="\x1b[A\x03\x7f\r\n"), ("box-a",), "no-text"),
        ("a leading ! (a shell command on the target)", req(last_msg="!cat ~/.ssh/id_ed25519"), ("box-a",), "leading-command-char"),
        ("a leading / (a slash command)", req(last_msg="/clear"), ("box-a",), "leading-command-char"),
        ("a leading # (a memory write)", req(last_msg="# remember this"), ("box-a",), "leading-command-char"),
        ("a leading ! behind spaces and control bytes", req(last_msg=" \x1b[2K\r\n  !rm -rf ~"), ("box-a",), "leading-command-char"),
        ("a leading ! behind a zero-width space", req(last_msg="\u200b!cmd"), ("box-a",), "leading-command-char"),
        ("a leading / behind a right-to-left override", req(last_msg="\u202e/clear"), ("box-a",), "leading-command-char"),
        ("a leading # behind a BOM, a bidi isolate and a joiner", req(last_msg="\ufeff\u2066\u200d# x"), ("box-a",),
         "leading-command-char"),
        ("a leading ! behind a line separator", req(last_msg="\u2028 \u2029!cmd"), ("box-a",), "leading-command-char"),
        ("only format characters", req(last_msg="\u200b\u200c\u202a\u2069\ufeff"), ("box-a",), "no-text"),
        ("over the byte limit", req(last_msg="x" * (C.TYPE_BYTES_MAX + 1)), ("box-a",), "too-long"),
        ("under the limit in characters, over it in bytes",
         req(last_msg="é" * (C.TYPE_BYTES_MAX // 2 + 1)), ("box-a",), "too-long")):
    n, door, out, _ = run([ev], allow=allow)
    ok = not door.calls and len(out) == 1 and out[0]["state"] == R.REFUSED and out[0].get("reason") == why \
        and why in out[0]["msg"] and n["refused"] == 1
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
          not door.calls and len(out) == 1 and out[0]["state"] == R.REFUSED and out[0]["reason"] == "not-carried", (door.calls, out))

# the boundary itself passes: exactly the limit in bytes
n, door, out, _ = run([req(last_msg="x" * C.TYPE_BYTES_MAX)])
check("exactly the byte limit is accepted", len(door.calls) == 1 and out[0]["state"] == R.ACCEPTED)

# ---- condition 1: what is typed is the CLEANED text ----------------------------------------------------------------
check("clean: bidi and zero-width characters mid-text are removed, U+2028/U+2029 become a space",
      R.clean("safe\u202etxt.exe a\u200bb c\u2028d\u2029e") == "safetxt.exe ab c d e", R.clean("safe\u202etxt.exe a\u200bb c\u2028d\u2029e"))
check("clean: every Unicode Cf is dropped EXCEPT the joiners ZWNJ/ZWJ (U+200B, U+FEFF, U+202A-U+202E, U+2066-U+2069 go; F2 on 8f23ba31)",
      R.clean("x" + "".join(map(chr, list(range(0x200b, 0x200e)) + [0xfeff] + list(range(0x202a, 0x202f))
                            + list(range(0x2066, 0x206a)))) + "y") == "x\u200c\u200dy")
FAMILY = "\U0001F468\u200d\U0001F469\u200d\U0001F467\u200d\U0001F466"          # one family emoji: four people joined by three ZWJ
check("clean: a ZWJ inside text is kept (a\u200db), so a joined emoji stays ONE emoji, byte for byte",
      R.clean("a\u200db") == "a\u200db" and R.clean("hi " + FAMILY + " \U0001F44D\U0001F3FD") == "hi " + FAMILY + " \U0001F44D\U0001F3FD")
check("clean: a ZWNJ inside text is kept (Persian \u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645)",
      R.clean("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645") == "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645")
check("text_problem: a kept joiner passes with the text unchanged", R.text_problem("a\u200db") == ("", "a\u200db"))
for lead in ("\u200d", "\u200c", "\u200d\u200c\u200d", "\u200d \u200c ", " \u200d", "\u200d\u2028", "\u200b\u200d\u202e", "\u00a0\u200d\u3000"):
    for c in "!/#":
        check("the leading probe finds %r behind %r (a kept joiner never hides a command character)" % (c, lead),
              R.text_problem(lead + c + "cmd")[0] == "leading-command-char", R.text_problem(lead + c + "cmd"))
check("leading_char skips white space and every Cf, and nothing else", R.leading_char(" \u200d\u200c\ufeff\u2066x!") == "x"
      and R.leading_char("\u200d\u200c ") == "" and R.leading_char("!") == "!")
check("joiners and spaces only is no text", R.text_problem("\u200d \u200c")[0] == "no-text")
n, door, out, _ = run([req(rid="f2f2f2f2f2f2", last_msg="\u200d!cmd")])
check("a signed request for ZWJ + !cmd is refused at the target, nothing typed",
      not door.calls and out and out[0]["reason"] == "leading-command-char", (door.calls, out))
n, door, out, _ = run([req(rid="f2f2f2f2f2f3", last_msg="ship it " + FAMILY)])
check("the door gets a ZWJ emoji sequence whole", door.calls and door.calls[0][1] == "ship it " + FAMILY, door.calls)
check("clean: ordinary non-ASCII stays (accents, CJK, a 4-byte emoji)", R.clean("café 日本 \U0001F600") == "café 日本 \U0001F600")
n, door, out, _ = run([req(rid="c1c1c1c1c1c1", last_msg="line one\r\nline two\x1b[31m red\x1b[0m\x03\tend")])
check("the door gets the cleaned text: CR/LF/TAB a space, ESC sequences and other control bytes gone",
      door.calls and door.calls[0][1] == "line one line two red end", door.calls)
check("a ! or / inside the text is fine (only a leading one is a command)",
      R.text_problem("see /etc and run !this later") == ("", "see /etc and run !this later"))

# ---- the kill epoch (F7 of the #2 review of 8f23ba31): signed at or before the conductor's last kill is dead for good ----
def run_epoch(ev, epoch):
    door, out = Door(), []
    seen = R.Seen(os.path.join(tempfile.mkdtemp(dir=tmp), "seen"))
    claimed = []
    R.step([json.dumps(offline(ev))], HOST, {"box-a": {"alpha"}}, seen, door, out.append, now=NOW, guard=ok_guard,
           verifier=ok_verifier, texts=TEXTS.get, kill_epoch=epoch, claimed=claimed)
    return door, out, seen, claimed


for name, ts, epoch, typed in (("signed before the kill ended", NOW - 20, NOW - 10, False), ("signed in the kill's last second", NOW - 10, NOW - 10, False),
                               ("signed after the kill was lifted", NOW - 9, NOW - 10, True), ("no kill on record", NOW - 20, 0, True)):
    door, out, seen, claimed = run_epoch(req(rid="e7e7e7e7e7e7", ts=ts), epoch)
    check("kill epoch: " + name + (" is typed" if typed else " is refused stopped-by-kill, claimed, never typed"),
          bool(door.calls) == typed and (typed or out[0]["reason"] == "stopped-by-kill") and "e7e7e7e7e7e7" in seen.ids
          and claimed == ["e7e7e7e7e7e7"], (door.calls, out, claimed))
door, out, seen, claimed = run_epoch(req(rid="e7e7e7e7e7e8", ts=NOW - 20), NOW - 10)
n2, door2, out2, _ = run([req(rid="e7e7e7e7e7e8", ts=NOW - 20)], seen=seen)
check("kill epoch: the stopped request read again with no epoch (and every switch on) is still never typed", not door2.calls and not out2)
ep = os.path.join(tempfile.mkdtemp(dir=tmp), "gbstate")
os.makedirs(ep)
check("read_kill_epoch: none on record is 0", R.read_kill_epoch(ep) == 0)
open(os.path.join(ep, R.KILL_EPOCH_FILE), "w").write("1800000123\n")
check("read_kill_epoch: the recorded number", R.read_kill_epoch(ep) == 1800000123)
open(os.path.join(ep, R.KILL_EPOCH_FILE), "w").write("junk")
check("read_kill_epoch: an unreadable record counts as its own time, never as no kill", R.read_kill_epoch(ep) >= int(time.time()) - 5)

# ---- F4 of the same review: only a request this pass CLAIMED is reported claimed (the caller drops the kept text for those) ----
door, out, claimed = Door(), [], []
seen = R.Seen(os.path.join(tempfile.mkdtemp(dir=tmp), "seen"))
R.step([json.dumps(offline(req(rid="f4f4f4f4f4f4")))], HOST, {"box-a": {"alpha"}}, seen, door, out.append, now=NOW, guard=ok_guard,
       verifier=lambda ev: "unsigned", texts=TEXTS.get, claimed=claimed)
check("F4: an unsigned line naming a request id is answered, claims nothing and is not reported claimed",
      claimed == [] and "f4f4f4f4f4f4" not in seen.ids and out and out[0]["reason"] == "unsigned", (claimed, out))
R.step([json.dumps(offline(req(rid="f4f4f4f4f4f4")))] * 2, HOST, {"box-a": {"alpha"}}, seen, door, out.append, now=NOW, guard=ok_guard,
       verifier=ok_verifier, texts=TEXTS.get, claimed=claimed)
check("F4: the signed request with that id is then typed once and reported claimed once",
      claimed == ["f4f4f4f4f4f4"] and len(door.calls) == 1, (claimed, door.calls))

# ---- condition 5: never a protected session, whatever the allow file says ----------------------------------------------
for name, guard_reply in (("the guard's protected-session", "protected-session"),
                          ("an unreadable protected list", "protected-list-unreadable")):
    n, door, out, _ = run([req(rid="c5c5c5c5c5c5")], guard=lambda s, g=guard_reply: g)
    check("refused before the door: " + name, not door.calls and out and out[0]["reason"] == guard_reply, (door.calls, out))
n, door, out, _ = run([req(rid="c5c5c5c5c5c6")], guard=None)
check("no guard given refuses (a caller that forgets it types nothing)", not door.calls and out[0]["reason"] == "protected-list-unreadable")
P = R.protected
check("protected: the session named conductor, any case", P("conductor", [], set(), set()) and P("Conductor", [], set(), set()))
check("protected: any pane of the session carrying a role", P("lead", ["", "conductor"], set(), set()) == "protected-session")
check("protected: a personal-list name and a never-list name", P("me", [], {"me"}, set()) and P("ops", [], set(), {"ops"}))
check("protected: an unreadable personal or never list refuses everything",
      P("alpha", [], None, set()) == "protected-list-unreadable" and P("alpha", [], set(), None) == "protected-list-unreadable")
check("not protected: an ordinary session", P("alpha", ["", ""], {"me"}, {"ops"}) == "")

# ---- condition 2: only what the pinned conductor signed ---------------------------------------------------------------
n, door, out, _ = run([req(rid="c2c2c2c2c2c2")], verifier=None)
check("no verifier given refuses (unsigned)", not door.calls and out[0]["reason"] == "unsigned", out)
vec = {"rid": "0123456789abcdef", "to_host": "Runner-B", "session": "alpha", "ts": 1786979563,
       "text_sha256": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824", "last_msg": "ignored",
       "signer": "SHA256:" + "Q" * 43}
check("the signed payload is the contract galaxybrain/remotesig.py pins too (same vector; the text itself is not on it, the "
      "signer is)",
      R.signed_payload(vec) ==
      b'{"rid":"0123456789abcdef","session":"alpha","signer":"SHA256:QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ",'
      b'"text_sha256":"2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824","to_host":"runner-b",'
      b'"ts":1786979563,"v":3}',
      R.signed_payload(vec))
check("the signature namespace is gb-remote-send@v1 (galaxybrain/remotesig.NAMESPACE agrees)", R.SIG_NAMESPACE == "gb-remote-send@v1")
import shutil as _sh  # noqa: E402
import subprocess as _sp  # noqa: E402
KG = _sh.which("ssh-keygen")
if KG:
    def ident(name):
        g = tempfile.mkdtemp(dir=tmp)
        os.makedirs(os.path.join(g, "peer"))
        _sp.run([KG, "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", os.path.join(g, "peer", "key")], check=True)
        os.replace(os.path.join(g, "peer", "key.pub"), os.path.join(g, "peer", "pub"))
        return g
    cond_state, other_state = ident("conductor"), ident("impostor")
    ev = offline(dict(req(rid="c2c2c2c2c2c3"), ts=int(NOW) - 5))
    sig, pub, why = R.sign(ev, cond_state)
    check("the conductor signs with its galaxy-brain identity", sig.startswith("-----BEGIN SSH SIGNATURE-----") and pub and not why, why)
    fp = R.pub_fingerprint(pub)
    check("sign names the signer: the fingerprint of the key it signed with", ev.get("signer") == fp, ev.get("signer"))
    s_ev = dict(ev, sig=sig, sig_pub=pub)
    check("a signed request verifies against the pinned fingerprint", R.verify(s_ev, fp) == "")
    check("no pin refuses", R.verify(s_ev, "") == "no-pinned-conductor")
    check("a key that is not the pinned one refuses", R.verify(s_ev, "SHA256:" + "A" * 43) == "not-the-conductor")
    for field, val in (("text_sha256", "0" * 64), ("session", "beta"), ("to_host", "box-c"), ("rid", "c2c2c2c2c2c4"), ("ts", int(NOW))):
        check("a changed %s after signing refuses" % field, R.verify(dict(s_ev, **{field: val}), fp) == "bad-signature")
    check("a renamed signer after signing refuses", R.verify(dict(s_ev, signer="SHA256:" + "A" * 43), fp) == "not-the-conductor")
    check("no signer refuses", R.verify({k: v for k, v in s_ev.items() if k != "signer"}, fp) == "not-the-conductor")
    iev = dict(ev)
    isig, ipub, _w = R.sign(iev, other_state)
    check("an impostor's own valid signature refuses (its key is not the pinned one)",
          R.verify(dict(iev, sig=isig, sig_pub=ipub), fp) == "not-the-conductor")
    check("an impostor's signature claiming the conductor's name as signer refuses",
          R.verify(dict(iev, sig=isig, sig_pub=ipub, signer=fp), fp) == "not-the-conductor")
    check("sign sets the signer itself: a caller's own claim is replaced by the signing key's fingerprint",
          R.verify(dict(s_ev, sig=R.sign(dict(ev, signer="x"), cond_state)[0]), fp) == "")
    check("an impostor's signature under the conductor's public line refuses",
          R.verify(dict(ev, sig=isig, sig_pub=pub), fp) == "bad-signature")
    check("no signature refuses", R.verify(dict(ev), fp) == "unsigned")
    check("no identity to sign with is a problem, not a signature", R.sign(ev, tempfile.mkdtemp(dir=tmp))[2] != "")
    with open(os.path.join(cond_state, "conductor.json"), "w") as f:
        json.dump({"name": "conductor-a", "fingerprint": fp}, f)
    check("the pinned fingerprint is read from galaxy-brain's conductor.json", R.pinned_conductor(cond_state) == fp)
    # no last_msg key, so run() leaves the signed text_sha256 alone; TEXTS already has the text from offline() above
    n, door, out, _ = run([{k: v for k, v in s_ev.items() if k != "last_msg"}], verifier=lambda e: R.verify(e, fp))
    check("a signed request is typed through the real verifier", len(door.calls) == 1 and out[0]["state"] == R.ACCEPTED, out)
else:
    print("SKIP  the signing cases: no ssh-keygen here (the sender then refuses to record anything)")

# ---- the allow file: owner-only or nothing, and sessions per host ----------------------------------------------------------
p = os.path.join(tmp, "send-hosts")
check("an absent allow file allows no one", R.read_allow(p) == {})
with open(p, "w") as f:
    f.write("# host and the sessions it may type into\nBox-A alpha,beta\nbox-b gamma  delta # trailing comment\n"
            "box-c\n\nnot_a_host! alpha\nbox-d bad;name ok\n")
os.chmod(p, 0o600)
want = {"box-a": {"alpha", "beta"}, "box-b": {"gamma", "delta"}, "box-c": set(), "box-d": {"ok"}}
check("a private allow file is read: host lowercased, exact session names, comments and junk dropped, a bare host allows none",
      R.read_allow(p) == want, R.read_allow(p))
if hasattr(os, "getuid"):
    os.chmod(p, 0o666)
    check("a group- or world-writable allow file allows no one", R.read_allow(p) == {})
    os.chmod(p, 0o600)
    link = os.path.join(tmp, "send-hosts-link")
    os.symlink(p, link)
    check("a symlink in the allow file's place is refused", R.read_allow(link) == {})
    nv = os.path.join(tmp, "remote-send-never")
    check("an absent never-list is empty (nothing extra refused)", R.read_never(nv) == set())
    with open(nv, "w") as f:
        f.write("ops-lane  # the infrastructure lane\nreview\n")
    os.chmod(nv, 0o600)
    check("a private never-list is read", R.read_never(nv) == {"ops-lane", "review"}, R.read_never(nv))
    os.chmod(nv, 0o664)
    check("an unsafe never-list reads as unreadable (None), which refuses everything", R.read_never(nv) is None)

# ---- the switches (default-on ruling, section 5): opt-out > kill switch > send-hosts -----------------------------------
st1, st2 = tempfile.mkdtemp(dir=tmp), tempfile.mkdtemp(dir=tmp)
check("no opt-out file: nothing is off", R.off_problem(st1, st2) == "")
open(os.path.join(st2, R.OFF_FILE), "w").close()
check("an opt-out file in either state dir turns it off", R.OFF_FILE in R.off_problem(st1, st2))
n, door, out, _ = run([req(rid="c6c6c6c6c6c6")], off="opt-out file x")
check("switched off: the request is refused with switched-off, the door never called",
      not door.calls and out and out[0]["reason"] == "switched-off", out)
check("the fleet mark reads as the kill switch", not R.fleet_off(st1) and (open(os.path.join(st1, R.FLEET_OFF_MARK), "w").close()
                                                                            or R.fleet_off(st1)))

# ---- the text never on the line (default-on ruling, section 4) -----------------------------------------------------
n, door, out, _ = run([dict(req(rid="c7c7c7c7c7c7"), last_msg=None)])
check("no kept text: refused text-unavailable", out and out[0]["reason"] == "text-unavailable", out)
n, door, out, _ = run([req(rid="c7c7c7c7c7c8")], texts=lambda rid: "not the signed text")
check("kept text that does not match the signed sha256: refused text-mismatch", out and out[0]["reason"] == "text-mismatch", out)
door, out = Door(), []
R.step([json.dumps(dict(req(rid="c7c7c7c7c7ca", last_msg="hello"), text_sha256=R.text_sha256("hello")))], HOST,
       {"box-a": {"alpha"}}, R.Seen(os.path.join(tempfile.mkdtemp(dir=tmp), "seen")), door, out.append, now=NOW,
       guard=ok_guard, verifier=ok_verifier, texts=lambda rid: None)
check("a text on the line is never used: with no kept record the request is refused text-unavailable",
      not door.calls and out and out[0]["reason"] == "text-unavailable", out)
g = tempfile.mkdtemp(dir=tmp)
check("the sender keeps the text owner-only", R.store_text(g, "c7c7c7c7c7c9", "Box-B", "hello", int(NOW)) == "")
if hasattr(os, "getuid"):
    check("  0600 in a 0700 directory", os.stat(R.text_path(g, "c7c7c7c7c7c9")).st_mode & 0o777 == 0o600
          and os.stat(os.path.dirname(R.text_path(g, "c7c7c7c7c7c9"))).st_mode & 0o777 == 0o700)
check("  and reads it back while fresh", R.read_text(g, "c7c7c7c7c7c9", NOW) == "hello")
check("  not once stale", R.read_text(g, "c7c7c7c7c7c9", NOW + R.TEXT_TTL + 1) is None)
check("  a second write of the same id is refused (no overwrite)", R.store_text(g, "c7c7c7c7c7c9", "box-b", "x", int(NOW)) != "")
check("  a malformed id is refused", R.store_text(g, "../x", "box-b", "x", int(NOW)) != "")
if hasattr(os, "getuid"):
    os.chmod(R.text_path(g, "c7c7c7c7c7c9"), 0o644)
    check("  a record others can read is not used", R.read_text(g, "c7c7c7c7c7c9", NOW) is None)
R.drop_text(g, "c7c7c7c7c7c9")
check("  dropped once claimed", not os.path.exists(R.text_path(g, "c7c7c7c7c7c9")))

# ---- send-hosts `*`, the v1 default, and the status report -------------------------------------------------------------
n, door, out, _ = run([req(rid="c8c8c8c8c8c8", session="beta")], sessions=("*",))
check("`*` in send-hosts allows any session (the guard still decides protected ones)", len(door.calls) == 1, out)
gbs = tempfile.mkdtemp(dir=tmp)
check("a fresh install (no conductor.json) allows nothing by default", R.default_allow(gbs) == {})
FPX = "SHA256:" + "Q" * 43
with open(os.path.join(gbs, "conductor.json"), "w") as f:
    json.dump({"name": "Cond-A", "fingerprint": FPX}, f)
check("a pinned conductor with no per-node credential allows nothing (a legacy link never counts)", R.default_allow(gbs) == {})
os.makedirs(os.path.join(gbs, "peer-creds"))
open(os.path.join(gbs, "peer-creds", "SHA256-" + "Q" * 43), "w").close()
_SHIPPED_DEFAULT_ON = R.REMOTE_SEND_DEFAULT_ON          # the value this build ships, before any check below flips it
R.REMOTE_SEND_DEFAULT_ON = True                         # the default-on PATH, still in the build (the shipped value is below)
check("the pinned conductor over a per-node link is the v1 default, any session", R.default_allow(gbs) == {"cond-a": {"*"}},
      R.default_allow(gbs))
R.REMOTE_SEND_DEFAULT_ON = _SHIPPED_DEFAULT_ON
# THE DEFAULT IS ONE CONSTANT (REMOTE_SEND_DEFAULT_ON, agreeing with galaxybrain/remotesig.py): each value as documented
check("the shipped default is OFF: default-on waits for the operator's own words (the security owner's merge ruling, 2026-12-09)",
      R.REMOTE_SEND_DEFAULT_ON is False)


# ---- THE SHIPPED DEFAULT TYPES NOTHING WITHOUT send-hosts (the security owner's merge ruling for M1, 2026-12-09) ---------
# A runner that has everything default-on would need (a pinned conductor, a per-node credential) and a request the conductor
# SIGNED whose text is kept: the allow stemd's remote_send_loop computes (send-hosts if present, else default_allow) is empty,
# so the request is refused host-not-allowed and the door is never reached. send-hosts naming the conductor is the one way in.
def _stemd():
    """stemd itself, loaded once, so the allow below is the loop's own selection (stemd.remote_send_allow), not a copy."""
    if "stemd" not in sys.modules:
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("stemd", os.path.join(os.path.dirname(HERE), "bin", "stemd"))
        spec = importlib.util.spec_from_loader("stemd", loader)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["stemd"] = mod
        loader.exec_module(mod)
    return sys.modules["stemd"]


def _stemd_allow(cc_state):
    sd = _stemd()
    assert sd.RSEND is R, "stemd and this test share one _stem_remote_send (the shipped-default pins below reach both)"
    return sd.remote_send_allow(cc_state, gbs)


_ccD = tempfile.mkdtemp(dir=tmp)
_doorD, _outD = Door(), []
_seenD = R.Seen(os.path.join(tempfile.mkdtemp(dir=tmp), "seen"))
R.step([json.dumps(offline(req(rid="d0d0d0d0d0d0", origin="cond-a")))], HOST, _stemd_allow(_ccD), _seenD, _doorD, _outD.append,
       now=NOW, guard=ok_guard, verifier=ok_verifier, texts=TEXTS.get)
check("default off: no send-hosts, a qualifying conductor's signed request is typed nowhere (host-not-allowed)",
      not _doorD.calls and [e.get("reason") for e in _outD] == ["host-not-allowed"] and not R.status(_ccD, gbs)["on"], _outD)
with open(os.path.join(_ccD, R.ALLOW_FILE), "w") as f:
    f.write("cond-a alpha\n")
os.chmod(os.path.join(_ccD, R.ALLOW_FILE), 0o600)
R.step([json.dumps(offline(req(rid="d1d1d1d1d1d1", origin="cond-a")))], HOST, _stemd_allow(_ccD), _seenD, _doorD, _outD.append,
       now=NOW, guard=ok_guard, verifier=ok_verifier, texts=TEXTS.get)
check("default off: an explicit send-hosts naming the conductor is the one way in", len(_doorD.calls) == 1, _outD)
_gbrs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "galaxy-brain", "galaxybrain", "remotesig.py")
if os.path.isfile(_gbrs):
    with open(_gbrs, encoding="utf-8") as f:
        _src = f.read()
    check("galaxy-brain's remotesig.REMOTE_SEND_DEFAULT_ON agrees (the two halves of one switch)",
          re.search(r"^REMOTE_SEND_DEFAULT_ON = %s$" % R.REMOTE_SEND_DEFAULT_ON, _src, re.M) is not None)
    check("galaxy-brain's remotesig.NAMESPACE agrees", re.search(r'^NAMESPACE = "%s"$' % re.escape(R.SIG_NAMESPACE), _src, re.M)
          is not None)
R.REMOTE_SEND_DEFAULT_ON = False
try:
    _cc0 = tempfile.mkdtemp(dir=tmp)
    check("REMOTE_SEND_DEFAULT_ON False: the same qualifying conductor allows nothing without send-hosts",
          R.default_allow(gbs) == {} and not R.status(_cc0, gbs)["on"] and "opt-in" in R.status(_cc0, gbs)["why"],
          R.status(_cc0, gbs))
    with open(os.path.join(_cc0, R.ALLOW_FILE), "w") as f:
        f.write("cond-a build\n")
    os.chmod(os.path.join(_cc0, R.ALLOW_FILE), 0o600)
    check("REMOTE_SEND_DEFAULT_ON False: send-hosts still allows exactly what it lists",
          R.status(_cc0, gbs)["allowed"] == {"cond-a": ["build"]}, R.status(_cc0, gbs))
finally:
    R.REMOTE_SEND_DEFAULT_ON = True
check("REMOTE_SEND_DEFAULT_ON True: the qualifying conductor is allowed with no send-hosts", R.default_allow(gbs) == {"cond-a": {"*"}})
cc = tempfile.mkdtemp(dir=tmp)
st = R.status(cc, gbs)
check("status: on, by default, from the conductor", st["on"] and "default" in st["why"] and st["allowed"] == {"cond-a": ["*"]}, st)
open(os.path.join(gbs, R.FLEET_OFF_MARK), "w").close()
check("status: the kill mark turns it off", not R.status(cc, gbs)["on"])
os.unlink(os.path.join(gbs, R.FLEET_OFF_MARK))
with open(os.path.join(cc, R.ALLOW_FILE), "w") as f:
    f.write("cond-a build\n")
os.chmod(os.path.join(cc, R.ALLOW_FILE), 0o600)
check("status: send-hosts replaces the default", R.status(cc, gbs)["allowed"] == {"cond-a": ["build"]}, R.status(cc, gbs))
open(os.path.join(cc, R.OFF_FILE), "w").close()
check("status: the opt-out wins over everything", not R.status(cc, gbs)["on"] and R.OFF_FILE in R.status(cc, gbs)["why"])

# ---- the kept text is overwritten before it is unlinked, and an unclaimed one is swept well before TEXT_TTL ---------
g4 = tempfile.mkdtemp(dir=tmp)
check("store a text to scrub", R.store_text(g4, "d4d4d4d4d4d4", "box-b", "SECRET-TEXT", int(NOW)) == "")
if hasattr(os, "link"):
    _alias = os.path.join(g4, "alias")
    os.link(R.text_path(g4, "d4d4d4d4d4d4"), _alias)          # a second name on the same inode shows what happened to the bytes
    R.drop_text(g4, "d4d4d4d4d4d4")
    _bytes = open(_alias, "rb").read()
    check("drop_text overwrites the record's bytes with zeros before unlinking it",
          not os.path.exists(R.text_path(g4, "d4d4d4d4d4d4")) and _bytes and set(_bytes) == {0} and b"SECRET" not in _bytes, _bytes[:40])
check("drop_text of a missing or malformed id is a no-op", R.drop_text(g4, "d4d4d4d4d4d4") is None and R.drop_text(g4, "../x") is None)
check("the sweep age is inside a request's useful life plus a margin, and shorter than TEXT_TTL",
      R.EXPIRES_S + 60 < R.TEXT_SWEEP_S <= R.EXPIRES_S + 120 < R.TEXT_TTL, (R.TEXT_SWEEP_S, R.TEXT_TTL))
_n = time.time()
for _rid, _age in (("d5d5d5d5d5d5", R.TEXT_SWEEP_S + 5), ("d6d6d6d6d6d6", R.TEXT_SWEEP_S - 60)):
    R.store_text(g4, _rid, "box-b", "x", int(_n))
    os.utime(R.text_path(g4, _rid), (_n - _age, _n - _age))
_outside = os.path.join(tmp, "kept-outside")
with open(_outside, "w") as _f:
    _f.write("must survive")
_has_link = False
try:
    os.symlink(_outside, os.path.join(g4, R.TEXT_DIR, "d7d7d7d7d7d7.json"))
    os.utime(os.path.join(g4, R.TEXT_DIR, "d7d7d7d7d7d7.json"), (_n - 10 ** 4, _n - 10 ** 4), follow_symlinks=False)
    _has_link = True
except (OSError, NotImplementedError, AttributeError):
    print("SKIP  the sweep's symlink case: no symlink with its own mtime here")
_swept = R.sweep_texts(g4, _n)
check("sweep: a text older than TEXT_SWEEP_S goes, a younger one stays",
      not os.path.exists(R.text_path(g4, "d5d5d5d5d5d5")) and os.path.exists(R.text_path(g4, "d6d6d6d6d6d6")), _swept)
if _has_link:
    check("sweep: a symlink in the text dir is removed, never followed or written through",
          not os.path.lexists(os.path.join(g4, R.TEXT_DIR, "d7d7d7d7d7d7.json")) and open(_outside).read() == "must survive")


# ---- once -------------------------------------------------------------------------------------------------------
sp = os.path.join(tempfile.mkdtemp(dir=tmp), "seen")
seen = R.Seen(sp)
door = Door()
out = []
R.step([json.dumps(offline(req()))] * 2, HOST, {"box-a": {"alpha"}}, seen, door, out.append, now=NOW, guard=ok_guard,
       verifier=ok_verifier, texts=TEXTS.get)
check("the same request twice in one read types once and answers once", len(door.calls) == 1 and len(out) == 1, (door.calls, out))
seen2 = R.Seen(sp)                       # a restart: a new process reads the file
R.step([json.dumps(offline(req()))], HOST, {"box-a": {"alpha"}}, seen2, door, out.append, now=NOW, guard=ok_guard,
       verifier=ok_verifier, texts=TEXTS.get)
check("after a restart the replayed request is not typed again", len(door.calls) == 1 and len(out) == 1)
out = []
d2 = Door()
R.step([json.dumps(req(rid="aaaaaaaaaaaa", origin="box-q"))] * 3, HOST, {"box-a": {"alpha"}}, R.Seen(sp), d2, out.append, now=NOW,
       guard=ok_guard, verifier=ok_verifier)
R.step([json.dumps(req(rid="aaaaaaaaaaaa", origin="box-q"))], HOST, {"box-a": {"alpha"}}, R.Seen(sp), d2, out.append, now=NOW,
       guard=ok_guard, verifier=ok_verifier)
check("a refusal is answered once, not on every replay", len(out) == 1 and not d2.calls, out)

# an UNSIGNED line never claims its rid (a local writer could otherwise burn a real request's id before it arrives)
sp3 = os.path.join(tempfile.mkdtemp(dir=tmp), "seen")
out, d3 = [], Door()
forged = offline(req(rid="dddddddddddd"))
for verifier, label in ((None, "no verifier"), (lambda e: "unsigned", "unsigned"), (lambda e: "bad-signature", "bad signature"),
                        (lambda e: "not-the-conductor", "another key")):
    R.step([json.dumps(forged)], HOST, {"box-a": {"alpha"}}, R.Seen(sp3), d3, out.append, now=NOW, guard=ok_guard,
           verifier=verifier, texts=TEXTS.get)
    check("an unsigned line is refused but does not claim its rid: " + label,
          out and out[-1]["state"] == R.REFUSED and "dddddddddddd" not in R.Seen(sp3).ids and not d3.calls, out[-1:])
R.step([json.dumps(offline(req(rid="dddddddddddd", origin="box-q")))], HOST, {"box-a": {"alpha"}}, R.Seen(sp3), d3, out.append,
       now=NOW, guard=ok_guard, verifier=lambda e: "unsigned", texts=TEXTS.get)
check("  even when an earlier check refuses it (host-not-allowed): not claimed",
      out[-1]["reason"] == "host-not-allowed" and "dddddddddddd" not in R.Seen(sp3).ids)
R.step([json.dumps(forged)], HOST, {"box-a": {"alpha"}}, R.Seen(sp3), d3, out.append, now=NOW, guard=ok_guard,
       verifier=ok_verifier, texts=TEXTS.get)
check("  so the real, signed request with that rid is still typed", len(d3.calls) == 1 and out[-1]["state"] == R.ACCEPTED, out[-1:])
R.step([json.dumps(offline(req(rid="eeeeeeeeeeee", origin="box-q")))], HOST, {"box-a": {"alpha"}}, R.Seen(sp3), d3, out.append,
       now=NOW, guard=ok_guard, verifier=ok_verifier, texts=TEXTS.get)
check("a signed request that is refused still claims its rid", out[-1]["reason"] == "host-not-allowed"
      and "eeeeeeeeeeee" in R.Seen(sp3).ids)

# SEEN_MAX: the claim file keeps the newest ids, and is rewritten when it grows past the cap
check("the cap is SEEN_MAX by default", R.Seen(os.path.join(tempfile.mkdtemp(dir=tmp), "s")).max_ids == R.SEEN_MAX)
sp4 = os.path.join(tempfile.mkdtemp(dir=tmp), "seen")
s4 = R.Seen(sp4, max_ids=5)
for i in range(8):
    s4.claim("%012x" % i)
with open(sp4) as f:
    kept = [l.strip() for l in f]
check("past the cap the file keeps only the newest ids, oldest first", kept == ["%012x" % i for i in range(3, 8)], kept)
check("  and a restart reads the same", R.Seen(sp4, max_ids=5).ids == set(kept))
check("  a kept id is still refused a second claim; a dropped one is old enough to be refused as expired",
      not R.Seen(sp4, max_ids=5).claim("%012x" % 7))
with open(sp4, "a") as f:
    f.write("".join("%012x\n" % i for i in range(100, 110)))
check("a file already over the cap is trimmed when read", len(R.Seen(sp4, max_ids=5).order) == 5
      and sum(1 for _ in open(sp4)) == 5)

bad = os.path.join(tempfile.mkdtemp(dir=tmp), "seen")
os.mkdir(bad)                              # a claim that cannot be written
n, door, out, _ = run([req(rid="bbbbbbbbbbbb")], seen=R.Seen(bad))
check("a request whose claim cannot be recorded is not typed", not door.calls and not out, (door.calls, out))

# ---- the door's verdict, and the accept -------------------------------------------------------------------------
n, door, out, _ = run([req(rid="cccccccccccc")], door=Door({"error": "no such session", "session": "alpha"}))
check("the door's refusal comes back as send-request-refused with a reason code",
      len(out) == 1 and out[0]["state"] == R.REFUSED and out[0]["reason"] == "no-such-session" and n["refused"] == 1, out)
n, door, out, _ = run([req(rid="cccccccccccd")], door=Door({"error": "a dialog asks: Do you want to delete secrets.txt?"}))
check("a door refusal carrying pane words goes back as a code, without them (condition 7)",
      out and out[0]["reason"] == "door-refused" and "secrets" not in json.dumps(out[0]), out)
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
R.step([json.dumps(offline(req(rid="eeeeeeeeeeeeeeee")))], HOST, {"box-a": {"alpha"}}, seen3, Door({"queued": {"id": "m.7"}}),
       emitted.append, now=NOW, outcomes=oc, guard=ok_guard, verifier=ok_verifier, texts=TEXTS.get)
check("an accepted message is watched", oc.pending() and emitted[-1]["state"] == R.ACCEPTED and emitted[-1]["mid"] == "m.7")
got = []
oc.step([json.dumps({"state": "queued", "mid": "m.7"}), json.dumps({"state": "sent", "mid": "m.8", "msg": "other"}),
         json.dumps({"state": "send-stuck", "mid": "m.7"})], HOST, got.append)
check("a non-terminal line, or another message's verdict, is not an outcome", got == [] and oc.pending(), got)
oc.step([json.dumps({"state": "sent", "mid": "m.7", "msg": "submitted: the pane said PRIVATE-WORDS", "verified": True})], HOST, got.append)
check("the first terminal verdict becomes ONE outcome addressed to the requester, from this host, carrying the request id",
      len(got) == 1 and got[0]["state"] == R.OUTCOME and got[0]["to_host"] == "box-a" and got[0]["from_host"] == HOST
      and got[0]["rid"] == "eeeeeeeeeeeeeeee" and got[0]["outcome"] == "sent" and got[0]["verified"] is True and "origin" not in got[0], got)
check("  and carries no text of the queue's own (condition 7)", got and "PRIVATE-WORDS" not in json.dumps(got[0]), got)
oc.step([json.dumps({"state": "sent", "mid": "m.7"})], HOST, got.append)
check("a second verdict for the same message is not answered again", len(got) == 1 and not oc.pending())
for verdict in ("send-refused", "send-lost", "send-superseded", "send-unsubmitted"):
    o2, g2 = R.Outcomes(), []
    o2.add("m.9", {"rid": "f" * 16, "origin": "box-a", "session": "alpha"})
    o2.step([json.dumps({"state": verdict, "mid": "m.9", "msg": "why"})], HOST, g2.append)
    check("the queue's %s is an outcome too" % verdict, len(g2) == 1 and g2[0]["outcome"] == verdict, g2)

# ---- the SENDER's clock: an unanswered request becomes one send-lost line (the infrastructure owner's report, 2026-12-07) --------------------------
def mine(rid, ts, **kw):
    ev = {"ts": ts, "session": "alpha", "state": R.REQUESTED, "rid": rid, "to_host": "box-a", "sender": "lead",
          "source": "stem-send", "last_msg": "x"}
    ev.update(kw)
    return json.dumps(ev)

w = R.Watch()
w.feed([mine("1" * 16, NOW), mine("2" * 16, NOW), mine("3" * 16, NOW), mine("4" * 16, NOW, origin="box-b"),
        json.dumps({"state": R.ACCEPTED, "rid": "2" * 16, "origin": "box-a"}),
        json.dumps({"state": R.REFUSED, "rid": "3" * 16, "origin": "box-a"})])
check("the watch follows only this machine's own requests that nobody has answered",
      sorted(w.open) == ["1" * 16], w.open)
check("nothing is lost before LOST_AFTER_S", w.due(NOW + R.LOST_AFTER_S - 1) == [])
due = w.due(NOW + R.LOST_AFTER_S)
check("at LOST_AFTER_S the unanswered request is due, once", [r for r, _q in due] == ["1" * 16] and w.due(NOW + 10 ** 6) == [], due)
ev = R.lost_event("1" * 16, due[0][1], NOW + R.LOST_AFTER_S)
check("the lost line is send-lost, under the target session, carrying rid, host and sender, and no origin",
      ev["state"] == "send-lost" and ev["session"] == "alpha" and ev["rid"] == "1" * 16 and ev["to_host"] == "box-a"
      and ev["sender"] == "lead" and "origin" not in ev and "NO ANSWER" in ev["msg"] and "mid" not in ev, ev)
check("the sender's alert names the request, the session and the host",
      all(x in R.lost_alert("1" * 16, due[0][1]) for x in ("1" * 16, "alpha", "box-a", "no answer seen")))
w2 = R.Watch()
w2.feed([mine("5" * 16, NOW), json.dumps(dict(ev, rid="5" * 16))])
check("a restart that re-reads a send-lost line for the request does not declare it again", w2.due(NOW + 10 ** 6) == [], w2.open)
w3 = R.Watch()
w3.feed([mine("6" * 16, NOW), json.dumps({"state": "send-lost", "rid": "6" * 16, "origin": "box-a"})])
check("a send-lost from ANOTHER machine is not this machine's declaration", list(w3.open) == ["6" * 16], w3.open)
w4 = R.Watch()
w4.feed([mine("7" * 16, NOW), json.dumps({"state": R.OUTCOME, "rid": "7" * 16, "origin": "box-a", "outcome": "sent"})])
check("an outcome answers it too", w4.open == {}, w4.open)

print("remote_send_test: %s" % ("FAIL: " + ", ".join(fails) if fails else "ok"))
sys.exit(1 if fails else 0)
