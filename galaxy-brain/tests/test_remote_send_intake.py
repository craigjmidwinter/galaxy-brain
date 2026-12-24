"""H1, Option 1: a runner takes in the remote-send lines addressed to it, and where `origin` comes from (for review).

Two halves, because the trust claim has two halves:

  1. THE MIRROR (conductor side) is where `origin` is born. It comes from the connection: the peer name the conductor itself holds
     for the machine it fetched from, never from the line's body. A body that carries its own `origin` is skipped, not copied, so a
     runner cannot forge who a line came from; and a line already stamped is never stamped again, so a middle hop cannot rename it.
  2. THE INTAKE (runner side) takes in only the four remote-send kinds, only when `to_host` is this machine, verbatim; stamps a
     conductor's OWN line with the conductor's name from this runner's own conductor.json; REFUSES every line that arrives already
     stamped (the H1 review's condition 3: a stamp is a claim any writer of the conductor's bus can make); on a default-on build
     needs no opt-in file (the default-on ruling of 2026-12-08; this build ships it OFF, so `remote-send-intake` is needed, see
     TheShippedDefaultIsOff) and is off while this machine's `remote-send-off` or the conductor's kill mark is there; and
     fetches a request's TEXT from the conductor (it is never on the bus), keeping it only when it matches the signed sha256.
  3. THE FLEET KILL SWITCH (condition 6): the conductor's mirror carries none of the four kinds while `remote-send-off` is in
     the conductor's state dir.
"""
import json
import os
import shutil
import subprocess
import base64
import tempfile
import time
import unittest

from galaxybrain import bus, federation, remotesig, runner as runner_mod, transport

try:
    from . import test_federation as tf
except ImportError:                                     # run with `-s tests`
    import test_federation as tf

ME = "runner-b"
CONDUCTOR = "conductor-a"


KEYGEN = shutil.which("ssh-keygen")
_KEYS = {}


def _key(name="conductor"):
    """A throwaway Ed25519 key (path, public line, fingerprint), made once per name for the whole module."""
    if name not in _KEYS:
        d = tempfile.mkdtemp(prefix="gb-intake-key-")
        path = os.path.join(d, "key")
        subprocess.run([KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", path], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pub = " ".join(open(path + ".pub").read().split()[:2])
        _KEYS[name] = (path, pub, remotesig.pub_fingerprint(pub))
    return _KEYS[name]


def signed(ev, name="conductor", signer=None):
    """`ev` signed as the conductor's stemd signs a request (brainstem _stem_remote_send.sign): `signer` is the signing key's
    fingerprint unless given, and is signed with the rest."""
    path, pub, fp = _key(name)
    ev = dict(ev, signer=fp if signer is None else signer)
    r = subprocess.run([KEYGEN, "-Y", "sign", "-q", "-f", path, "-n", remotesig.NAMESPACE], input=remotesig.signed_payload(ev),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    return dict(ev, sig=r.stdout.decode("ascii").strip(), sig_pub=pub)


TEXTS = {}                                          # rid -> the text the fake conductor serves
TS = int(time.time())                               # a request's time: fresh (the intake stops one older than EXPIRES_S)


def fresh_ts():
    """Set TS to now. TS must be fresh WHEN A TEST RUNS, not when the module was imported: a full `unittest discover`
    imports every module first and reaches this one minutes later, past EXPIRES_S, and every request reads as expired."""
    global TS
    TS = int(time.time())


def setUpModule():
    fresh_ts()
NONCE = "ab" * 16


def proof(nonce=NONCE, epoch=0, name="conductor", state="on", edit=None):
    """The conductor's signed answer to `nonce` (remotesig.sign_statement's header value), made with a test key. `edit`
    changes the statement AFTER signing."""
    path, pub, fp = _key(name)
    doc = {"v": 1, "state": state, "nonce": nonce, "ts": TS, "epoch": epoch, "signer": fp}
    r = subprocess.run([KEYGEN, "-Y", "sign", "-q", "-f", path, "-n", remotesig.STATE_NAMESPACE],
                       input=remotesig.statement_payload(doc), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    doc.update(sig=r.stdout.decode("ascii").strip(), sig_pub=pub)
    doc.update(edit or {})
    return base64.urlsafe_b64encode(json.dumps(doc).encode("ascii")).decode("ascii")


def answer(state="on", stated=True, nonce=NONCE, **kw):
    """The peer record after one pull: what the answer claimed, the nonce the pull sent, and the proof that came back."""
    return dict({"_remote_send": state, "_fingerprint_stated": stated, "_remote_send_nonce": nonce}, **kw)


def line(state="send-requested", text="hello", **kw):
    ev = {"ts": TS, "session": "alpha", "window": "", "state": state, "source": "sender",
          "rid": "0123456789abcdef", "to_host": ME, "last_msg": "", "msg": "m"}
    if state == "send-requested":
        ev["text_sha256"] = remotesig.text_sha256(text)
        TEXTS[kw.get("rid") or ev["rid"]] = text
    ev.update(kw)
    if "msg" not in kw:                             # the writers' own templates (a free-text msg does not cross)
        ev["msg"] = {"send-requested": "send requested for %s on %s" % (ev["session"], ev["to_host"]),
                     "send-request-accepted": "remote send accepted: queued",
                     "send-request-refused": "remote send refused: too-long",
                     "send-request-outcome": "remote send %s: sent" % ev["rid"]}.get(state, "m")
    return {k: v for k, v in ev.items() if v is not None}


class MirrorStampsFromTheConnection(tf._MirrorCase):
    """The conductor's mirror: `origin` is the peer name it holds, whatever the line says about itself."""

    def setUp(self):
        super().setUp()
        self.peer["fingerprint"] = tf.ORIGIN_FP                # and a per-node link to the peer (condition 4)
        transport.create_peer_cred(self.peer["fingerprint"])
        tf._OriginHandler.token = transport.read_peer_cred(self.peer["fingerprint"])   # the origin now expects the per-node secret

    def test_origin_is_the_peer_name_not_the_body(self):
        body = line(sender="someone-else", from_host="box-z", requester="box-q")
        self.set_origin([body])
        federation.mirror_once(self.peer)
        copies = [e for e in self.local_events() if e and e.get("rid") == body["rid"]]
        self.assertEqual(1, len(copies))
        self.assertEqual(self.peer_name, copies[0]["origin"], "the stamp is the connection's peer name")
        for k in ("sender", "from_host"):
            self.assertEqual(body[k], copies[0][k], "the body's own claims are kept as claims, and are not the origin")
        self.assertNotIn("requester", copies[0], "a key off the remote-send allow-list does not cross")

    def test_a_body_that_carries_its_own_origin_is_skipped_not_copied(self):
        forged = line(origin="evil-host", origin_offset=5)
        half = line(rid="fedcba9876543210", origin=self.peer_name)           # an origin with no offset: still not local
        clean = line(rid="aaaaaaaaaaaaaaaa")
        self.set_origin([forged, half, clean])
        result = federation.mirror_once(self.peer)
        self.assertEqual(2, result.skipped_mirrored)
        rids = [e.get("rid") for e in self.local_events() if e]
        self.assertEqual(["aaaaaaaaaaaaaaaa"], [r for r in rids if r], "only the clean line was copied")
        for e in self.local_events():
            self.assertNotEqual("evil-host", (e or {}).get("origin"), "a forged origin never reaches the local bus")

    def test_a_stamped_line_is_never_stamped_again(self):
        once = federation.mirrored_line(line(), self.peer_name, 10)
        with self.assertRaises(ValueError):
            federation.mirrored_line(once, "middle-hop", 99)                  # the builder refuses to restamp
        self.set_origin([once])
        result = federation.mirror_once(self.peer)                           # and the mirror skips it
        self.assertEqual(1, result.skipped_mirrored)
        self.assertEqual([], [e for e in self.local_events() if e and e.get("origin") == self.peer_name
                              and e.get("rid") == once["rid"]])


#: The value this build ships, read at import before any test pins it.
SHIPPED_DEFAULT_ON = remotesig.REMOTE_SEND_DEFAULT_ON


class IntakeBase(unittest.TestCase):

    def setUp(self):
        fresh_ts()
        # These classes exercise the intake's behaviour on the default-on PATH, which the build still carries. The shipped
        # value (off: the security owner's merge ruling, 2026-12-09) is TheShippedDefaultIsOff's and TheDefaultIsOneConstant's.
        remotesig.REMOTE_SEND_DEFAULT_ON = True
        self.addCleanup(setattr, remotesig, "REMOTE_SEND_DEFAULT_ON", SHIPPED_DEFAULT_ON)
        self.tmp = tempfile.mkdtemp(prefix="gb-intake-test-")
        self._saved = {k: os.environ.get(k) for k in ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS", "CC_COCKPIT_STATE")}
        os.environ["GB_STATE"] = os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ.pop("CC_COCKPIT_STATE", None)
        self.addCleanup(self._restore)

    def _restore(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def runner(self, conductor=None, name=ME, per_node=True):
        if conductor is None:
            conductor = {"name": CONDUCTOR, "fingerprint": _key()[2]}
            if per_node and not transport.read_peer_cred(conductor["fingerprint"]):
                transport.create_peer_cred(conductor["fingerprint"])
        r = runner_mod.Runner(identity={"fingerprint": "SHA256:" + "A" * 43}, name=name, bind="127.0.0.1",
                              conductor=conductor, fetch=lambda off: ("", off))
        r._fetch_text = lambda rid: TEXTS[rid]          # the conductor's /api/remote-send-text, faked
        self.addCleanup(r.stop.set)
        return r

    def switch(self, on=True):
        """ON is the default (no file); off is this machine's opt-out file."""
        path = os.path.join(self.tmp, remotesig.OFF_FILE)
        if not on:
            open(path, "w").close()
        elif os.path.lexists(path):
            os.unlink(path)

    def feed(self, r, evs, sign=True):
        """Hand a batch to the runner exactly as its tail would, with the offsets of a real far bus. Requests are signed by the
        pinned conductor's key first (condition 2) unless `sign` is False or the line already carries a `sig`."""
        if sign:
            evs = [signed(e) if e.get("state") == "send-requested" and "sig" not in e else e for e in evs]
        text = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in evs)
        offsets, pos = [], 0
        for e in evs:
            offsets.append(pos)
            pos += len((json.dumps(e, ensure_ascii=False) + "\n").encode("utf-8"))
        r.handle_batch(text, pos)
        return offsets

    def local(self):
        text, _ = bus.read_from(0)
        return [ev for _raw, ev in bus.iter_events(text) if ev]

    def taken(self):
        """The lines the intake COPIED from the conductor's bus (its own refusal lines are `stopped`)."""
        return [e for e in self.local() if e.get("state") in runner_mod.REMOTE_SEND_KINDS and e.get("source") != "gb-intake"]

    def stopped(self):
        """(rid, reason) of every request the intake stopped and answered itself."""
        return [(e.get("rid"), e.get("reason")) for e in self.local()
                if e.get("state") == "send-request-refused" and e.get("source") == "gb-intake"]

    def mark(self):
        return os.path.lexists(os.path.join(self.tmp, remotesig.FLEET_OFF_MARK))


@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class IntakeRules(IntakeBase):

    def test_on_by_default_and_the_opt_out_file_stops_it(self):
        r = self.runner()
        self.feed(r, [line()])
        self.assertEqual(1, len(self.taken()), "a runner with a pinned conductor over a per-node link takes requests in")
        self.switch(False)
        self.feed(r, [line(rid="bbbbbbbbbbbbbbbb")])
        self.assertEqual(1, len(self.taken()), "remote-send-off: nothing more, and no restart needed")
        self.switch(True)
        self.feed(r, [line(rid="cccccccccccccccc")])
        self.assertEqual(2, len(self.taken()))

    def test_anything_at_the_opt_out_name_counts_as_off(self):
        try:
            os.symlink(os.path.join(self.tmp, "elsewhere"), os.path.join(self.tmp, remotesig.OFF_FILE))
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows Developer Mode/symlink privilege is unavailable")
            raise
        self.feed(self.runner(), [line()])
        self.assertEqual([], self.taken(), "a dangling symlink is still the operator saying off")

    def test_the_conductors_kill_mark_stops_it(self):
        r = self.runner()
        r.note_remote_send(answer("off"))
        self.assertTrue(self.mark())
        self.feed(r, [line()])
        self.assertEqual([], self.taken())
        r.note_remote_send(answer("on", _remote_send_proof=proof()))
        self.assertFalse(self.mark(), "the conductor's signed answer to this pull's nonce lifts it")
        self.feed(r, [line(rid="dddddddddddddddd")])
        self.assertEqual(1, len(self.taken()))

    def test_a_conductor_answer_that_does_not_name_its_fingerprint_counts_as_off(self):
        r = self.runner()
        r.note_remote_send({"_remote_send": "on", "_fingerprint_stated": False})
        self.assertTrue(os.path.exists(os.path.join(self.tmp, remotesig.FLEET_OFF_MARK)), "an impostor that says nothing")
        r.note_remote_send({"_remote_send": "", "_fingerprint_stated": True})
        self.assertTrue(os.path.exists(os.path.join(self.tmp, remotesig.FLEET_OFF_MARK)), "an older conductor that says nothing")

    def test_the_text_is_fetched_kept_owner_only_and_only_when_it_matches_the_signed_sha(self):
        r = self.runner()
        self.feed(r, [line(text="type me")])
        rec = remotesig.read_text(self.tmp, "0123456789abcdef", TS)
        self.assertEqual("type me", rec and rec["text"])
        if os.name != "nt":
            self.assertEqual(0o600, os.stat(remotesig.text_path(self.tmp, "0123456789abcdef")).st_mode & 0o777)
        TEXTS["aaaaaaaaaaaaaaaa"] = "swapped"                      # the conductor serves other text than it signed
        ev = signed(line(rid="aaaaaaaaaaaaaaaa", text="the signed one"))
        TEXTS["aaaaaaaaaaaaaaaa"] = "swapped"
        self.feed(r, [ev])
        self.assertIsNone(remotesig.read_text(self.tmp, "aaaaaaaaaaaaaaaa", TS), "a mismatch is not kept")
        self.assertIn("aaaaaaaaaaaaaaaa", [e["rid"] for e in self.taken()], "the line is still taken in: the target answers it")

    def test_a_line_holding_unicode_line_breaks_is_taken_in_whole(self):
        # the conductor's bus is written with ensure_ascii=False, so U+0085, U+2028/2029, \x0b, \x0c, \x1c-\x1e can sit raw
        # inside a JSON string; the runner splits on "\n" only, or the request is cut in two and silently dropped
        r = self.runner()
        odd = "a\u0085b\u2028c\u2029d\x0be\x0cf\x1cg\x1dh\x1ei"
        self.feed(r, [line(text="x\u0085y", sender=odd), line(rid="aaaaaaaaaaaaaaaa", sender="plain")])
        got = self.taken()
        self.assertEqual(["0123456789abcdef", "aaaaaaaaaaaaaaaa"], [e["rid"] for e in got])
        # taken in whole; the claim is a token (federation.REMOTE_SEND_SPECS), so one holding control and separator characters
        # is dropped rather than cleaned into shape, and a plain one crosses as it is
        self.assertNotIn("sender", got[0])
        self.assertEqual("plain", got[1]["sender"])
        self.assertEqual("x\u0085y", remotesig.read_text(self.tmp, "0123456789abcdef", TS)["text"])

    def test_bus_split_lines_is_newline_only(self):
        self.assertEqual(['{"a":"x\u2028y"}\n', '{"b":"\u0085"}\n', "tail"],
                         bus.split_lines('{"a":"x\u2028y"}\n{"b":"\u0085"}\ntail', True))
        self.assertEqual(["a\x0bb", "c"], bus.split_lines("a\x0bb\nc\n"))
        self.assertEqual([], bus.split_lines(""))

    def test_no_line_carries_the_text(self):
        r = self.runner()
        self.feed(r, [line(text="secret words")])
        self.assertNotIn("secret words", json.dumps(self.local()))

    def test_only_the_four_remote_send_kinds(self):
        self.switch()
        r = self.runner()
        kinds = ("send-requested", "send-request-accepted", "send-request-refused", "send-request-outcome")
        self.assertEqual(kinds, runner_mod.REMOTE_SEND_KINDS)
        self.feed(r, [line(k, rid="%016x" % i) for i, k in enumerate(kinds)])
        self.assertEqual(sorted(kinds), sorted(e["state"] for e in self.taken()))
        n = len(self.local())
        self.feed(r, [line("sent", mid="m.1"), line("lane-mail"), line("send-refused"), line("send-requested-x"),
                      line("job-queued"), line("runner-health")])
        self.assertEqual(n, len(self.local()), "any other kind addressed to this machine stays on the conductor's bus")

    def test_only_when_to_host_is_this_machine(self):
        self.switch()
        r = self.runner()
        self.feed(r, [line(to_host="runner-z"), line(to_host=None), line(to_host=""), line(to_host=ME + "x")])
        self.assertEqual([], self.taken())
        self.feed(r, [line(to_host="RUNNER-B", rid="cccccccccccccccc")])
        self.assertEqual(1, len(self.taken()), "the match is by name, case-insensitive")

    def test_verbatim_plus_the_conductors_own_stamp(self):
        self.switch()
        r = self.runner()
        own = signed(line(sender="operator-b", actor="x", text="héllo — non-ascii"))
        offsets = self.feed(r, [line(to_host="runner-z"), own])
        got = self.taken()[0]
        self.assertEqual(CONDUCTOR, got["origin"], "a line with no origin is the conductor's own: stamped with ITS name")
        self.assertEqual(offsets[1], got["origin_offset"], "and the offset it has on the conductor's bus")
        stripped = dict(got)
        stripped.pop("origin")
        stripped.pop("origin_offset")
        self.assertEqual(own, stripped, "verbatim: nothing else changed, no schema marker added")

    def test_an_already_stamped_line_is_refused_not_copied(self):
        """Condition 3. A line that says the conductor's mirror carried it from a third machine is a claim any writer of the
        conductor's bus can make, so it is refused, well formed or not; only the conductor's own lines are taken in."""
        self.switch()
        r = self.runner()
        came = federation.mirrored_line(line(), "runner-a", 7)               # looks exactly like the mirror's own stamp
        forged = dict(line(rid="fedcba9876543210"), origin=CONDUCTOR, origin_offset=3)   # even naming the conductor
        own = line(rid="aaaaaaaaaaaaaaaa")
        self.feed(r, [came, forged, own])
        got = self.taken()
        self.assertEqual(["aaaaaaaaaaaaaaaa"], [e["rid"] for e in got], "only the conductor's own line is taken in")
        self.assertEqual(CONDUCTOR, got[0]["origin"], "and stamped here, with the conductor's name")

    def test_malformed_stamps_and_its_own_line_coming_back_are_refused(self):
        self.switch()
        r = self.runner()
        self.feed(r, [line(origin="runner-a"),                               # origin without the offset a mirror always adds
                      line(origin="runner-a", origin_offset="7"),
                      line(origin="runner-a", origin_offset=-1),
                      line(origin="runner-a", origin_offset=True),
                      line(origin="bad name!", origin_offset=3),
                      line(origin=ME, origin_offset=3),                      # this machine's own line, mirrored back
                      line(origin=ME.upper(), origin_offset=4),
                      line(origin_offset=9)])                                # an offset with no origin
        self.assertEqual([], self.taken())

    def test_a_stamped_line_is_refused_whatever_it_names(self):
        self.switch()
        r = self.runner()
        self.feed(r, [federation.mirrored_line(line(rid="%016x" % i), name, 5) for i, name in
                      enumerate(("runner-a", CONDUCTOR, CONDUCTOR.upper(), "box-z"))])
        self.assertEqual([], self.taken())

    def test_a_taken_in_line_is_not_mirrored_back(self):
        self.switch()
        r = self.runner()
        self.feed(r, [line()])
        got = self.taken()[0]
        self.assertTrue(federation.is_mirrored(got), "it carries an origin, so the mirror skips it: no echo")

    def test_a_runner_without_a_conductor_takes_nothing_in(self):
        self.switch()
        r = self.runner()
        r.conductor = {}                                  # no conductor.json: this machine IS the conductor
        self.feed(r, [line()])
        self.assertEqual([], self.taken(), "on the conductor itself the bus is already local: nothing to copy")


if __name__ == "__main__":
    unittest.main()


class FleetSwitch(tf._MirrorCase):
    """Condition 6: the conductor's mirror drops every remote-send line while its kill file is there (and, condition 4, when the
    peer is reached without a per-node credential)."""

    def setUp(self):
        super().setUp()
        self.peer["fingerprint"] = tf.ORIGIN_FP
        transport.create_peer_cred(self.peer["fingerprint"])
        tf._OriginHandler.token = transport.read_peer_cred(self.peer["fingerprint"])   # the origin now expects the per-node secret

    def mirrored_rids(self):
        return [e.get("rid") for e in self.local_events() if e and e.get("rid")]

    def test_on_by_default_and_the_kill_file_stops_the_next_line(self):
        self.set_origin([line(rid="1111111111111111")])
        federation.mirror_once(self.peer)
        self.assertEqual(["1111111111111111"], self.mirrored_rids())
        open(os.path.join(self.tmp, federation.REMOTE_SEND_OFF), "w").close()
        self.set_origin([line(rid="1111111111111111"), line(rid="2222222222222222")])
        result = federation.mirror_once(self.peer)
        self.assertEqual(["1111111111111111"], self.mirrored_rids(), "killed: the new line is dropped")
        self.assertEqual(1, result.skipped_switched_off)

    def test_killed_it_carries_no_remote_send_kind_and_everything_else_as_before(self):
        open(os.path.join(self.tmp, federation.REMOTE_SEND_OFF), "w").close()
        reqs = [line(state=k, rid="%016x" % i) for i, k in enumerate(federation.REMOTE_SEND_KINDS)]
        other = {"ts": 1786979563, "session": "alpha", "window": "", "state": "done", "msg": "m"}
        self.set_origin(reqs + [other])
        result = federation.mirror_once(self.peer)
        self.assertEqual([], self.mirrored_rids())
        self.assertEqual(len(reqs), result.skipped_switched_off)
        self.assertEqual(1, result.mirrored)

    def test_a_legacy_link_carries_none(self):
        os.unlink(transport.peer_creds_path(self.peer["fingerprint"]))   # no per-node credential for this peer any more
        tf._OriginHandler.token = self.token                          # so it is reached with the legacy shared token
        self.set_origin([line(rid="3333333333333333")])
        result = federation.mirror_once(self.peer)
        self.assertEqual([], self.mirrored_rids())
        self.assertEqual(1, result.skipped_switched_off)

@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class SignedOverAPerNodeLink(IntakeBase):
    """Conditions 2 and 4: a request is taken in only when the pinned conductor signed it, and only over a per-node link."""

    def test_an_unsigned_request_is_refused(self):
        self.switch()
        r = self.runner()
        self.feed(r, [line()], sign=False)
        self.assertEqual([], self.taken())

    def test_a_request_changed_after_signing_is_refused(self):
        self.switch()
        r = self.runner()
        good = signed(line())
        self.feed(r, [dict(good, text_sha256="0" * 64), dict(good, rid="fedcba9876543210"), dict(good, session="beta")])
        self.assertEqual([], self.taken())

    def test_a_request_signed_by_another_key_is_refused(self):
        self.switch()
        r = self.runner()
        self.feed(r, [signed(line(), name="impostor")])
        self.assertEqual([], self.taken(), "a machine at the conductor's address with its own key types nothing")

    def test_the_signer_is_signed_and_must_be_the_pinned_conductor(self):
        self.switch()
        r = self.runner()
        pinned = _key()[2]
        other = _key("impostor")[2]
        good = signed(line())
        self.assertEqual(pinned, good["signer"])
        self.feed(r, [dict(good, signer=other),                                       # renamed after signing
                      signed(line(rid="aaaaaaaaaaaaaaaa"), signer=other),             # the conductor's key, another name
                      signed(line(rid="bbbbbbbbbbbbbbbb"), signer=""),                # no name at all
                      dict(signed(line(rid="cccccccccccccccc")), signer=None),        # the field dropped
                      signed(line(rid="dddddddddddddddd"), name="impostor", signer=pinned)])   # an impostor claiming the name
        self.assertEqual([], self.taken())
        for ev, why in ((dict(good, signer=other), "not-the-conductor"),
                        (signed(line(), name="impostor", signer=pinned), "not-the-conductor"),
                        (dict(good, sig=signed(line(), signer=other)["sig"]), "bad-signature")):
            self.assertEqual(why, remotesig.verify(ev, pinned))

    def test_no_pinned_fingerprint_refuses_everything(self):
        self.switch()
        r = self.runner(conductor={"name": CONDUCTOR})
        self.feed(r, [line(), line(state="send-request-accepted", rid="aaaaaaaaaaaaaaaa")])
        self.assertEqual([], self.taken())

    def test_a_legacy_token_link_takes_nothing_in(self):
        self.switch()
        r = self.runner(per_node=False)
        self.feed(r, [line(), line(state="send-request-outcome", rid="aaaaaaaaaaaaaaaa")])
        self.assertEqual([], self.taken(), "no peer-creds for the conductor: the legacy token is not enough (condition 4)")

    def test_a_signed_request_over_a_per_node_link_is_taken_in_and_answers_need_no_signature(self):
        self.switch()
        r = self.runner()
        self.feed(r, [line(), line(state="send-request-refused", rid="aaaaaaaaaaaaaaaa")])
        got = self.taken()
        self.assertEqual(["0123456789abcdef", "aaaaaaaaaaaaaaaa"], [e["rid"] for e in got])
        self.assertTrue(got[0]["sig"] and got[0]["sig_pub"], "the signature travels with the line, for the target to check again")


class SignatureVector(unittest.TestCase):
    """The signed bytes are a contract with brainstem (_stem_remote_send.signed_payload): the same vector is pinned there."""

    def test_the_canonical_payload(self):
        ev = {"rid": "0123456789abcdef", "to_host": "Runner-B", "session": "alpha", "ts": 1786979563,
              "text_sha256": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824", "last_msg": "ignored",
              "signer": "SHA256:" + "Q" * 43}
        self.assertEqual(
            b'{"rid":"0123456789abcdef","session":"alpha","signer":"SHA256:QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ",'
            b'"text_sha256":"2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824","to_host":"runner-b",'
            b'"ts":1786979563,"v":3}',
            remotesig.signed_payload(ev))

    def test_the_namespace(self):
        self.assertEqual("gb-remote-send@v1", remotesig.NAMESPACE)


_BRAINSTEM_RS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "brainstem", "bin", "_stem_remote_send.py")


@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class TheShippedDefaultIsOff(IntakeBase):
    """The security owner's ruling for merging M1 (2026-12-09): the build ships REMOTE_SEND_DEFAULT_ON = False, so a runner with
    everything default-on would need (a pinned conductor over a per-node link, a request that conductor signed, its kill off)
    takes nothing in, and fetches no text, until the operator's `remote-send-intake` file is there."""

    def setUp(self):
        super().setUp()
        remotesig.REMOTE_SEND_DEFAULT_ON = SHIPPED_DEFAULT_ON           # undo IntakeBase's pin: this class tests the shipped value

    def test_a_qualifying_runner_takes_in_nothing_without_the_intake_file(self):
        self.assertIs(False, remotesig.REMOTE_SEND_DEFAULT_ON)
        r = self.runner()
        fetched = []
        r._fetch_text = lambda rid: fetched.append(rid) or TEXTS[rid]
        r.note_remote_send(answer("on", _remote_send_proof=proof()))   # the conductor says on, with its signed proof
        self.feed(r, [line()])
        self.assertEqual([], self.taken(), "shipped default, no remote-send-intake: nothing taken in")
        self.assertEqual([], fetched, "and no text crossed to this machine")
        self.assertFalse(r.intake_enabled())
        open(os.path.join(self.tmp, remotesig.INTAKE_FILE), "w").close()
        self.feed(r, [line(rid="abababababababab")])
        self.assertEqual(["abababababababab"], [e["rid"] for e in self.taken()], "the explicit opt-in file is the one way in")


@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class TheDefaultIsOneConstant(IntakeBase):
    """remotesig.REMOTE_SEND_DEFAULT_ON: True = intake on for the pinned conductor over a per-node link with no file; False = the
    per-pair opt-in (`remote-send-intake`). The floors (opt-out, kill mark, signature, per-node link) apply either way."""

    def _with(self, value):
        saved = remotesig.REMOTE_SEND_DEFAULT_ON
        remotesig.REMOTE_SEND_DEFAULT_ON = value
        self.addCleanup(setattr, remotesig, "REMOTE_SEND_DEFAULT_ON", saved)

    def test_the_shipped_default_is_off(self):
        self.assertIs(False, SHIPPED_DEFAULT_ON, "default-on waits for the operator's own words (the merge ruling, 2026-12-09)")

    def test_on_takes_in_with_no_file(self):
        self._with(True)
        self.feed(self.runner(), [line()])
        self.assertEqual(1, len(self.taken()))
        self.assertFalse(os.path.lexists(os.path.join(self.tmp, remotesig.INTAKE_FILE)))

    def test_off_takes_in_nothing_until_the_opt_in_file_is_there(self):
        self._with(False)
        r = self.runner()
        self.feed(r, [line()])
        self.assertEqual([], self.taken(), "opt-in build, no remote-send-intake file: nothing")
        path = os.path.join(self.tmp, remotesig.INTAKE_FILE)
        open(path, "w").close()
        self.feed(r, [line(rid="aaaaaaaaaaaaaaaa")])
        self.assertEqual(1, len(self.taken()), "the opt-in file turns it on")
        self.feed(r, [line(rid="bbbbbbbbbbbbbbbb")], sign=False)
        self.assertEqual(1, len(self.taken()), "and the signature floor still applies")
        self.switch(False)
        self.feed(r, [line(rid="cccccccccccccccc")])
        self.assertEqual(1, len(self.taken()), "and the opt-out still wins")

    def test_off_a_symlinked_opt_in_file_does_not_count(self):
        self._with(False)
        target = os.path.join(self.tmp, "elsewhere")
        open(target, "w").close()
        try:
            os.symlink(target, os.path.join(self.tmp, remotesig.INTAKE_FILE))
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows Developer Mode/symlink privilege is unavailable")
            raise
        self.feed(self.runner(), [line()])
        self.assertEqual([], self.taken())

    @unittest.skipUnless(os.path.isfile(_BRAINSTEM_RS), "brainstem is not beside this checkout")
    def test_brainstem_and_galaxy_brain_agree(self):
        with open(_BRAINSTEM_RS, encoding="utf-8") as f:
            src = f.read()
        import re as _re
        m = _re.search(r"^REMOTE_SEND_DEFAULT_ON = (True|False)$", src, _re.M)
        self.assertIsNotNone(m, "brainstem names the default in one constant")
        self.assertEqual(str(SHIPPED_DEFAULT_ON), m.group(1), "the two halves of one switch must agree (as shipped)")
        m = _re.search(r'^SIG_NAMESPACE = "([^"]+)"$', src, _re.M)
        self.assertEqual(remotesig.NAMESPACE, m and m.group(1), "and sign in the same namespace")


@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class OnNeedsTheConductorsProof(IntakeBase):
    """Finding F1 of the #2 review (8f23ba31): the `X-GB-Remote-Send` header and the fingerprint header are claims, so an
    impostor at the conductor's address could say `on` and clear the kill mark. Off is believed from anyone; the mark is
    cleared only by the pinned conductor's signature over the nonce THIS pull sent."""

    def killed(self):
        r = self.runner()
        r.note_remote_send(answer("off"))
        self.assertTrue(self.mark())
        return r

    def test_an_on_header_with_no_proof_never_clears_the_mark(self):
        r = self.killed()
        for said in (answer("on"), answer("on", nonce=""), answer("on", _remote_send_proof=""),
                     answer("on", _remote_send_proof="bm90IGEgcHJvb2Y="), answer("on", _remote_send_proof="x" * 9000)):
            r.note_remote_send(said)
            self.assertTrue(self.mark(), "an impostor's unsigned `on` (%r) leaves the kill where it is" % sorted(said))
        self.feed(r, [line()])
        self.assertEqual([], self.taken(), "and nothing is taken in")

    def test_a_proof_by_another_key_or_naming_another_signer_does_not_clear_it(self):
        r = self.killed()
        r.note_remote_send(answer("on", _remote_send_proof=proof(name="impostor")))
        self.assertTrue(self.mark(), "signed, but not by the pinned conductor")
        r.note_remote_send(answer("on", _remote_send_proof=proof(name="impostor", edit={"signer": _key()[2]})))
        self.assertTrue(self.mark(), "an impostor's signature under the conductor's name")
        r.note_remote_send(answer("on", _remote_send_proof=proof(name="impostor", edit={"signer": _key()[2], "sig_pub": _key()[1]})))
        self.assertTrue(self.mark(), "and with the conductor's public key pasted in")

    def test_an_old_proof_shown_again_does_not_clear_it(self):
        r = self.killed()
        old = proof(nonce="cd" * 16)                              # genuine, made for an earlier pull (before the kill)
        r.note_remote_send(answer("on", _remote_send_proof=old))
        self.assertTrue(self.mark(), "a replayed proof answers another nonce")
        r.note_remote_send(answer("on", nonce="", _remote_send_proof=old))
        self.assertTrue(self.mark(), "and a pull that sent no nonce proves nothing")

    def test_a_proof_changed_after_signing_does_not_clear_it(self):
        r = self.killed()
        for signed_as, edit in (({"epoch": 7}, {"epoch": 0}), ({"state": "off"}, {"state": "on"}), ({}, {"ts": 5}),
                                ({"nonce": "cd" * 16}, {"nonce": NONCE})):
            r.note_remote_send(answer("on", _remote_send_proof=proof(edit=edit, **signed_as)))
            self.assertTrue(self.mark(), "edited after signing: %r" % (edit,))
        r.note_remote_send(answer("on", _remote_send_proof=proof(state="off")))
        self.assertTrue(self.mark(), "a signed statement that does not say on")

    def test_a_proof_with_the_header_saying_off_or_no_fingerprint_does_not_clear_it(self):
        r = self.killed()
        r.note_remote_send(answer("off", _remote_send_proof=proof()))
        self.assertTrue(self.mark(), "off is believed from anyone")
        r.note_remote_send(answer("on", stated=False, _remote_send_proof=proof()))
        self.assertTrue(self.mark())

    def test_the_conductors_proof_for_this_pull_clears_it_and_records_the_kill_epoch(self):
        r = self.killed()
        r.note_remote_send(answer("on", _remote_send_proof=proof(epoch=TS - 50)))
        self.assertFalse(self.mark())
        self.assertEqual(TS - 50, remotesig.read_kill_epoch(self.tmp))
        r.note_remote_send(answer("on", _remote_send_proof=proof(epoch=TS - 90)))
        self.assertEqual(TS - 50, remotesig.read_kill_epoch(self.tmp), "the epoch never goes down")

    def test_with_no_mark_an_on_with_no_new_proof_is_believed_only_to_the_ttl(self):
        r = self.runner()
        self.assertTrue(r.remote_send_proof_due(), "nothing proven yet: the first pull asks")
        r.note_remote_send(answer("on", _remote_send_proof=proof()))
        self.assertFalse(self.mark())
        self.assertFalse(r.remote_send_proof_due(), "just proven: the next pulls carry no nonce")
        r.note_remote_send(answer("on", nonce=""))
        self.assertTrue(r._remote_send_meta["proven"])
        r._remote_send_proven_at -= remotesig.PROOF_ASK_S + 1     # past the ask time, inside the TTL
        self.assertTrue(r.remote_send_proof_due(), "then every pull asks")
        r.note_remote_send(answer("on"))                          # asked, nothing proven came back (one failed signing)
        self.assertFalse(self.mark(), "one miss inside the TTL is a retry, not an off")
        self.assertTrue(r.remote_send_proof_due())
        r.note_remote_send(answer("on", _remote_send_proof=proof()))
        self.assertFalse(r.remote_send_proof_due(), "the retry proved it")
        r._remote_send_proven_at -= remotesig.PROOF_TTL_S + 1     # an impostor took the address over: the TTL runs out
        r.note_remote_send(answer("on"))
        self.assertTrue(self.mark(), "an `on` nobody has proven for PROOF_TTL_S is off")
        self.assertFalse(r._remote_send_meta["proven"])
        r.note_remote_send(answer("on", nonce=""))
        self.assertTrue(self.mark(), "and only a proof lifts it")
        self.assertTrue(r.remote_send_proof_due(), "with the mark there every pull asks")

    def test_off_inside_the_ttl_is_off_at_once(self):
        r = self.runner()
        r.note_remote_send(answer("on", _remote_send_proof=proof()))
        r.note_remote_send(answer("off", nonce=""))
        self.assertTrue(self.mark())
        self.assertFalse(r._remote_send_meta["proven"])
        r.note_remote_send(answer("on", nonce=""))
        self.assertTrue(self.mark(), "the earlier proof does not carry over a kill")

    def test_a_daemons_intake_is_off_until_on_is_proven(self):
        r = self.runner()
        r._fetch = None                                           # as gbd runs it: over the network, not a test's fetch
        self.assertFalse(r.intake_enabled(), "no answer yet")
        r._remote_send_meta = {"state": "on", "stated": True}     # what 8f23ba31 recorded for an impostor's header
        self.assertFalse(r.intake_enabled(), "a claimed on, unproven")
        r.note_remote_send(answer("on", _remote_send_proof=proof()))
        self.assertTrue(r.intake_enabled())

    def test_the_nonce_travels_and_the_proof_comes_back_through_the_transport(self):
        class Resp(object):
            headers = {transport.FINGERPRINT_HEADER: _key()[2], transport.REMOTE_SEND_HEADER: "on",
                       transport.REMOTE_SEND_PROOF_HEADER: "the-proof"}
        peer = {"_remote_send_nonce": NONCE}
        transport._note_remote_send(peer, Resp())
        self.assertEqual(("on", True, "the-proof"),
                         (peer["_remote_send"], peer["_fingerprint_stated"], peer["_remote_send_proof"]))
        del Resp.headers[transport.REMOTE_SEND_PROOF_HEADER]
        transport._note_remote_send(peer, Resp())
        self.assertEqual("", peer["_remote_send_proof"], "no header, no proof (never the last pull's)")

    def test_verify_statement_reasons(self):
        pin = _key()[2]
        self.assertEqual("", remotesig.verify_statement(proof(), pin, NONCE)[0])
        self.assertEqual(5, remotesig.verify_statement(proof(epoch=5), pin, NONCE)[1]["epoch"])
        self.assertEqual("no-pinned-conductor", remotesig.verify_statement(proof(), "", NONCE)[0])
        self.assertEqual("no-nonce", remotesig.verify_statement(proof(), pin, "")[0])
        self.assertEqual("unsigned", remotesig.verify_statement("", pin, NONCE)[0])
        self.assertEqual("stale-proof", remotesig.verify_statement(proof(), pin, "ef" * 16)[0])
        self.assertEqual("not-the-conductor", remotesig.verify_statement(proof(name="impostor"), pin, NONCE)[0])
        self.assertEqual("bad-signature", remotesig.verify_statement(proof(epoch=1, edit={"epoch": 2}), pin, NONCE)[0])
        self.assertEqual("not-on", remotesig.verify_statement(proof(state="off"), pin, NONCE)[0])
        self.assertNotEqual(remotesig.NAMESPACE, remotesig.STATE_NAMESPACE, "a request signature is never a state proof")


@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class AStoppedRequestIsDead(IntakeBase):
    """Finding F7 of the #2 review (8f23ba31, the two-machine run): a request dropped at the intake by an off switch was not
    claimed, so when the runner's position on the conductor's bus went back it was read again and TYPED 171 s later with the
    switch off again. Now a signed request the intake stops is claimed as refused, durably, and answered with a reason."""

    def replay(self, r, evs, restart=False):
        """The conductor's bus read again from the start (what a position that went back does), optionally after a restart."""
        if restart:
            r = self.runner()
        self.feed(r, evs)
        return r

    def test_stopped_by_the_opt_out_then_read_again_with_the_switch_back_on(self):
        r = self.runner()
        ev = signed(line(rid="b0b0b0b0b0b0b0b0"))
        self.switch(False)
        self.feed(r, [ev])
        self.assertEqual([], self.taken())
        self.assertEqual([("b0b0b0b0b0b0b0b0", "switched-off")], self.stopped(), "answered with the reason, once")
        refusal = [e for e in self.local() if e.get("source") == "gb-intake"][0]
        self.assertEqual((CONDUCTOR, ME, ""), (refusal["to_host"], refusal["from_host"], refusal["last_msg"]))
        self.assertNotIn("origin", refusal, "its own line: the conductor's mirror carries it back to the sender")
        self.assertIn("b0b0b0b0b0b0b0b0", open(os.path.join(self.tmp, remotesig.INTAKE_SEEN_FILE)).read())
        self.switch(True)                                         # the operator opts back in, inside the 300 s window
        self.replay(r, [ev])
        self.replay(r, [ev], restart=True)
        self.assertEqual([], self.taken(), "the stopped request is never taken in: nothing can type it later")
        self.assertEqual(1, len(self.stopped()), "and it is not answered twice")
        self.assertIsNone(remotesig.read_text(self.tmp, "b0b0b0b0b0b0b0b0", TS), "its text was never fetched")
        self.feed(r, [line(rid="b1b1b1b1b1b1b1b1")])
        self.assertEqual(["b1b1b1b1b1b1b1b1"], [e["rid"] for e in self.taken()], "a NEW request after the switch is fine")

    def test_stopped_by_the_kill_mark_then_read_again_after_the_kill_is_lifted(self):
        r = self.runner()
        ev = signed(line(rid="c0c0c0c0c0c0c0c0"))
        r.note_remote_send(answer("off"))
        self.feed(r, [ev])
        self.assertEqual([("c0c0c0c0c0c0c0c0", "switched-off")], self.stopped())
        r.note_remote_send(answer("on", _remote_send_proof=proof()))
        self.replay(r, [ev])
        self.replay(r, [ev], restart=True)
        self.assertEqual([], self.taken())

    def test_the_position_going_back_replays_nothing_into_the_local_bus(self):
        r = self.runner()
        first, second = signed(line(rid="d0d0d0d0d0d0d0d0")), signed(line(rid="d1d1d1d1d1d1d1d1"))
        self.switch(False)
        self.feed(r, [first])                                     # stopped at the intake
        self.switch(True)
        text = "".join(json.dumps(e) + "\n" for e in (first, second))
        r.handle_batch(text, len(text.encode()))                  # the whole bus so far: `second` is taken in
        far = bus.read_cursor(r.cursor_path())[0]
        self.assertEqual(len(text.encode()), far)
        r.handle_batch("", 10)                                    # a shorter answer (an impostor, or a shrunk bus)
        self.assertEqual(10, bus.read_cursor(r.cursor_path())[0], "the position goes back: that is how a far-end shrink reads")
        r.handle_batch(text, len(text.encode()))                  # the real bus again, read from the earlier position
        self.assertEqual(["d1d1d1d1d1d1d1d1"], [e["rid"] for e in self.taken()],
                         "the stopped request stays dead and the taken one is not copied twice")

    def test_signed_at_or_before_the_kill_epoch_is_stopped_whatever_the_mark_says(self):
        r = self.runner()
        r.note_remote_send(answer("on", _remote_send_proof=proof(epoch=TS)))     # the kill was on until TS, then lifted
        self.assertFalse(self.mark())
        self.feed(r, [line(rid="e0e0e0e0e0e0e0e0", ts=TS - 30), line(rid="e1e1e1e1e1e1e1e1", ts=TS),
                      line(rid="e2e2e2e2e2e2e2e2", ts=TS + 1)])
        self.assertEqual([("e0e0e0e0e0e0e0e0", "stopped-by-kill"), ("e1e1e1e1e1e1e1e1", "stopped-by-kill")], self.stopped(),
                         "a request this runner never saw during the kill (it was cut off) is still dead")
        self.assertEqual(["e2e2e2e2e2e2e2e2"], [e["rid"] for e in self.taken()], "one signed after the kill was lifted is typed")

    def test_an_expired_or_undated_request_is_stopped_for_good(self):
        r = self.runner()
        self.feed(r, [line(rid="f0f0f0f0f0f0f0f0", ts=TS - remotesig.EXPIRES_S - 5)])
        self.assertEqual([("f0f0f0f0f0f0f0f0", "expired")], self.stopped())
        self.assertEqual([], self.taken())
        self.assertEqual("expired", r.intake_stop_reason({"ts": None}))
        self.assertEqual("expired", r.intake_stop_reason({"ts": True}))
        self.assertEqual("", r.intake_stop_reason({"ts": TS}, now=TS + remotesig.EXPIRES_S))
        self.assertEqual("expired", r.intake_stop_reason({"ts": TS}, now=TS + remotesig.EXPIRES_S + 1))

    def test_an_unsigned_line_claims_nothing_even_while_switched_off(self):
        r = self.runner()
        self.switch(False)
        self.feed(r, [line(rid="a5a5a5a5a5a5a5a5")], sign=False)
        self.feed(r, [signed(line(rid="a5a5a5a5a5a5a5a5"), name="impostor")])
        self.assertEqual([], self.stopped(), "no answer and no claim for a line the conductor did not sign")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, remotesig.INTAKE_SEEN_FILE)))
        self.switch(True)
        self.feed(r, [line(rid="a5a5a5a5a5a5a5a5")])
        self.assertEqual(1, len(self.taken()), "so a local writer cannot burn a real request's id at the intake")

    def test_a_request_taken_in_is_copied_once(self):
        r = self.runner()
        ev = signed(line(rid="abababababababab"))
        self.feed(r, [ev])
        self.replay(r, [ev])
        self.replay(r, [ev], restart=True)
        self.assertEqual(1, len(self.taken()))

    def test_the_claims_are_capped_and_survive_a_restart(self):
        seen = remotesig.IntakeSeen(self.tmp, max_ids=3)
        for i in range(5):
            self.assertTrue(seen.claim("%016x" % i))
        again = remotesig.IntakeSeen(self.tmp, max_ids=3)
        self.assertEqual(["%016x" % i for i in (2, 3, 4)], again.order)
        self.assertFalse(again.claim("not-an-id"))
        if os.name != "nt":
            self.assertEqual(0o600, os.stat(again.path).st_mode & 0o777)


@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class AClaimThatCannotBeWrittenHoldsTheBatch(IntakeBase):
    """N4 of the M1 review: a stopped request whose claim cannot be written (a full disk, a read-only state dir) was only
    logged, so it stayed revivable by a later re-read once the opt-out was lifted. Now the batch is HELD at that line: nothing
    is answered, the cursor stays behind it, and it is decided again (and claimed) once the claim can be written."""

    def unwritable(self):
        path = os.path.join(self.tmp, remotesig.INTAKE_SEEN_FILE)
        os.mkdir(path)                                       # a claim cannot be appended to a directory
        return path

    def test_stopped_but_unclaimed_holds_the_cursor_and_answers_nothing(self):
        r = self.runner()
        self.unwritable()
        filler = {"ts": TS, "session": "x", "window": "", "state": "done", "msg": "padding", "last_msg": ""}
        ev, after = signed(line(rid="e0e0e0e0e0e0e0e0")), signed(line(rid="e1e1e1e1e1e1e1e1"))
        self.switch(False)
        offsets = self.feed(r, [filler, ev, after])
        self.assertEqual([], self.stopped(), "no answer while the decision cannot be recorded, and nothing past it is decided")
        self.assertGreater(offsets[1], 0)
        self.assertEqual(offsets[1], bus.read_cursor(r.cursor_path())[0], "the cursor stays BEHIND the held line")
        self.assertEqual([], self.taken())

    def test_the_hold_repeats_until_the_claim_can_be_written(self):
        r = self.runner()
        seen_path = self.unwritable()
        ev = signed(line(rid="e2e2e2e2e2e2e2e2"))
        self.switch(False)
        for _ in range(3):
            self.feed(r, [ev])
            self.assertEqual([], self.stopped())
        os.rmdir(seen_path)                                  # the disk recovers
        self.feed(r, [ev])
        self.assertEqual([("e2e2e2e2e2e2e2e2", "switched-off")], self.stopped(), "answered once, after the disk recovered")
        self.switch(True)
        self.feed(r, [ev])
        self.assertEqual([], self.taken(), "and never revived")


@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class TheFirstProofAfterAStartGetsOneRetry(IntakeBase):
    """N5 of the M1 review: right after a gbd (re)start no proof has been verified, so one failed or slow signing on the
    conductor set the mark and stopped the requests in that batch for good. Now such a request is HELD once (the cursor stays
    behind it) and decided on the next pull: taken in when that pull is proven, stopped and claimed when it is not."""

    def daemon(self):
        r = self.runner()
        r._fetch = None                                    # as gbd runs it: the proof decides, not a test's fetch
        return r

    def test_one_failed_first_proof_does_not_kill_the_request(self):
        r = self.daemon()
        ev = signed(line(rid="f0f0f0f0f0f0f0f0"))
        r.note_remote_send(answer("on"))                   # the first pull since start: the conductor's signing failed
        self.assertTrue(self.mark())
        offsets = self.feed(r, [ev])
        self.assertEqual(([], []), (self.stopped(), self.taken()), "held, not stopped")
        self.assertEqual(offsets[0], bus.read_cursor(r.cursor_path())[0])
        r.note_remote_send(answer("on", _remote_send_proof=proof()))     # the next pull is proven
        self.feed(r, [ev])
        self.assertEqual(["f0f0f0f0f0f0f0f0"], [e["rid"] for e in self.taken()], "the real request is delivered")
        self.assertEqual([], self.stopped())

    def test_held_only_once_then_stopped_and_claimed(self):
        r = self.daemon()
        ev = signed(line(rid="f1f1f1f1f1f1f1f1"))
        r.note_remote_send(answer("on"))
        self.feed(r, [ev])
        self.assertEqual([], self.stopped())
        r.note_remote_send(answer("on"))                   # still nothing proven on the retry: fail closed, as before
        self.feed(r, [ev])
        self.assertEqual([("f1f1f1f1f1f1f1f1", "switched-off")], self.stopped())
        r.note_remote_send(answer("on", _remote_send_proof=proof()))
        self.feed(r, [ev])
        self.assertEqual([], self.taken(), "claimed: never revived")

    # ----- C1 of the N2-N6 review: one hold per start, and never for a request the retry could only stop -----

    def test_one_hold_covers_the_batch_not_one_per_id(self):
        r = self.daemon()
        evs = [signed(line(rid="%016x" % (0xa0 + i))) for i in range(5)]
        r.note_remote_send(answer("on"))
        self.feed(r, evs)
        self.assertEqual([], self.stopped(), "the first request held the batch")
        r.note_remote_send(answer("on"))                   # the retry pull: still unproven
        self.feed(r, evs)
        self.assertEqual(sorted("%016x" % (0xa0 + i) for i in range(5)), sorted(rid for rid, _ in self.stopped()),
                         "the retry decides EVERY request in one tick: no second hold, for any id")
        self.assertEqual({"switched-off"}, {why for _, why in self.stopped()})
        r.note_remote_send(answer("on"))
        self.feed(r, [signed(line(rid="a9a9a9a9a9a9a9a9"))])
        self.assertIn(("a9a9a9a9a9a9a9a9", "switched-off"), self.stopped(), "and nothing is held later in that start")

    def test_an_expired_or_killed_request_is_never_held(self):
        r = self.daemon()
        r.note_remote_send(answer("on"))
        old = signed(line(rid="b5b5b5b5b5b5b5b5", ts=TS - remotesig.EXPIRES_S - 5))
        remotesig.raise_kill_epoch(self.tmp, TS - 10)
        killed = signed(line(rid="b6b6b6b6b6b6b6b6", ts=TS - 20))
        self.feed(r, [old, killed])
        self.assertEqual([("b5b5b5b5b5b5b5b5", "switched-off"), ("b6b6b6b6b6b6b6b6", "switched-off")], self.stopped(),
                         "stopped at once, no hold: a retry could only stop them too")
        self.assertFalse(getattr(r, "_remote_send_first_hold_used", False), "the one hold is still unspent")

    def test_the_conductor_saying_off_is_never_held(self):
        r = self.daemon()
        r.note_remote_send(answer("off"))
        self.feed(r, [signed(line(rid="b7b7b7b7b7b7b7b7"))])
        self.assertEqual([("b7b7b7b7b7b7b7b7", "switched-off")], self.stopped(), "the kill, believed at once")
        r2 = self.daemon()
        r2.note_remote_send(answer("on", stated=False))     # an answer naming no fingerprint: off, never held
        self.feed(r2, [signed(line(rid="b8b8b8b8b8b8b8b8"))])
        self.assertIn(("b8b8b8b8b8b8b8b8", "switched-off"), self.stopped())

    # ----- C2 of the N2-N6 review: the state changes between the hold and the retry -----

    def held(self, rid):
        r = self.daemon()
        ev = signed(line(rid=rid))
        r.note_remote_send(answer("on"))
        self.feed(r, [ev])
        self.assertEqual([], self.stopped(), "held")
        return r, ev

    def test_an_opt_out_created_after_the_hold_stops_it_at_the_retry(self):
        r, ev = self.held("c5c5c5c5c5c5c5c5")
        self.switch(False)                                 # the operator opts out while the request is held
        r.note_remote_send(answer("on", _remote_send_proof=proof()))     # even with the conductor's proof on the retry
        self.feed(r, [ev])
        self.assertEqual([("c5c5c5c5c5c5c5c5", "switched-off")], self.stopped())
        self.assertEqual([], self.taken())

    def test_a_retry_proof_whose_epoch_reaches_the_request_stops_it_as_killed(self):
        r, ev = self.held("c6c6c6c6c6c6c6c6")
        r.note_remote_send(answer("on", _remote_send_proof=proof(epoch=ev["ts"])))   # killed until the request's own second
        self.assertFalse(self.mark(), "the retry is proven on")
        self.feed(r, [ev])
        self.assertEqual([("c6c6c6c6c6c6c6c6", "stopped-by-kill")], self.stopped())
        self.assertEqual([], self.taken())

    def test_a_request_that_expires_while_held_is_stopped_as_expired(self):
        r, ev = self.held("c7c7c7c7c7c7c7c7")
        saved = remotesig.EXPIRES_S
        remotesig.EXPIRES_S = -1                           # the clock passes the request's 300 s while it is held
        self.addCleanup(setattr, remotesig, "EXPIRES_S", saved)
        r.note_remote_send(answer("on", _remote_send_proof=proof()))
        self.feed(r, [ev])
        self.assertEqual([("c7c7c7c7c7c7c7c7", "expired")], self.stopped())
        self.assertEqual([], self.taken())

    def test_no_hold_once_a_proof_was_verified_since_start_or_for_the_operators_off(self):
        r = self.daemon()
        r.note_remote_send(answer("on", _remote_send_proof=proof()))
        r.note_remote_send(answer("off"))                  # a real kill after a proven start: stopped at once
        self.feed(r, [signed(line(rid="f2f2f2f2f2f2f2f2"))])
        self.assertEqual([("f2f2f2f2f2f2f2f2", "switched-off")], self.stopped())
        r2 = self.daemon()                                 # a fresh start, and this machine's own opt-out: never held
        self.switch(False)
        self.feed(r2, [signed(line(rid="f3f3f3f3f3f3f3f3"))])
        self.assertIn(("f3f3f3f3f3f3f3f3", "switched-off"), self.stopped())


@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class TheOptOutInEitherStateDir(IntakeBase):
    """Finding F3 of the #2 review (8f23ba31): `remote-send-off` in brainstem's state dir is documented as equal to the one in
    galaxy-brain's, but gbd read only its own, so the text still crossed to an opted-out machine."""

    def cockpit(self):
        d = tempfile.mkdtemp(prefix="gb-intake-cc-")
        self.addCleanup(shutil.rmtree, d, True)
        os.environ["CC_COCKPIT_STATE"] = d
        return d

    def test_brainstems_opt_out_stops_the_intake_before_any_text_is_fetched(self):
        cc = self.cockpit()
        r = self.runner()
        fetched = []
        r._fetch_text = lambda rid: fetched.append(rid) or TEXTS[rid]
        open(os.path.join(cc, remotesig.OFF_FILE), "w").close()
        self.feed(r, [line()])
        self.assertEqual(([], [], [("0123456789abcdef", "switched-off")]), (self.taken(), fetched, self.stopped()))
        os.unlink(os.path.join(cc, remotesig.OFF_FILE))
        self.feed(r, [line(rid="1111111111111111")])
        self.assertEqual(["1111111111111111"], fetched)

    def test_on_the_conductor_it_is_the_kill_switch_too(self):
        cc = self.cockpit()
        self.assertTrue(federation.remote_send_on())
        open(os.path.join(cc, remotesig.OFF_FILE), "w").close()
        self.assertFalse(federation.remote_send_on(), "the mirror, the text route and the bus header all read this")
        self.assertTrue(federation.remote_send_on(self.tmp), "an explicit dir is that dir only")
        self.assertEqual((False, TS), remotesig.observe_kill(now=TS), "and the conductor's kill epoch follows it")

    def test_a_scratch_state_dir_never_looks_in_the_real_cockpit(self):
        os.environ.pop("CC_COCKPIT_STATE", None)
        self.assertEqual("", remotesig.cockpit_state(), "GB_STATE is a scratch dir here: ~/.cockpit is not consulted")


class TheKillEpoch(IntakeBase):

    def test_it_follows_the_clock_while_killed_and_stays_after(self):
        self.assertEqual((True, 0), remotesig.observe_kill(self.tmp, now=100))
        self.switch(False)
        self.assertEqual((False, 100), remotesig.observe_kill(self.tmp, now=100))
        self.assertEqual((False, 160), remotesig.observe_kill(self.tmp, now=160))
        self.assertEqual((False, 160), remotesig.observe_kill(self.tmp, now=150), "never down")
        self.switch(True)
        self.assertEqual((True, 160), remotesig.observe_kill(self.tmp, now=900), "lifted: the epoch is the last moment it was on")

    def test_threads_racing_to_raise_it_land_the_newest_and_leave_no_temp(self):
        """N6 of the M1 review: the api threads and the tick thread raise the epoch at once. A temp name shared by a process's
        threads let one truncate another's write and the lower observation could land last."""
        import random
        import threading
        epochs = list(range(1000, 1400))
        random.Random(6).shuffle(epochs)
        chunks = [epochs[i::16] for i in range(16)]
        seen_down = []

        def worker(mine):
            for e in mine:
                before = remotesig.read_kill_epoch(self.tmp)
                remotesig.raise_kill_epoch(self.tmp, e)
                if remotesig.read_kill_epoch(self.tmp) < before:
                    seen_down.append((before, e))
        threads = [threading.Thread(target=worker, args=(c,)) for c in chunks]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(1399, remotesig.read_kill_epoch(self.tmp), "the newest observation is on record")
        self.assertEqual([], seen_down, "never down, even mid-race")
        self.assertEqual([remotesig.KILL_EPOCH_FILE],
                         sorted(n for n in os.listdir(self.tmp) if n.startswith(remotesig.KILL_EPOCH_FILE)), "no temp left")
        if os.name != "nt":
            self.assertEqual(0o600, os.stat(os.path.join(self.tmp, remotesig.KILL_EPOCH_FILE)).st_mode & 0o777)
        self.assertEqual(1399, remotesig.raise_kill_epoch(self.tmp, 5), "lower is refused")

    def test_an_unreadable_record_counts_as_its_own_time(self):
        path = os.path.join(self.tmp, remotesig.KILL_EPOCH_FILE)
        with open(path, "w") as f:
            f.write("garbage")
        self.assertGreaterEqual(remotesig.read_kill_epoch(self.tmp), int(os.stat(path).st_mtime))
        self.assertEqual(0, remotesig.read_kill_epoch(os.path.join(self.tmp, "nowhere")))


@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class AnImpostorOverTheWire(IntakeBase):
    """The two-machine run's probes (i) and "Odd" on 8f23ba31, on one machine over real HTTP: a runner as gbd runs it (its own
    `transport.fetch_since`), a conductor that is killed, and an impostor at the conductor's address that names the conductor's
    fingerprint, says `on`, replays an old proof, answers with a shorter bus, and serves a request the conductor signed before
    the kill. The mark stays, nothing is taken in, and the request stays dead once the real conductor is back and lifted."""

    def setUp(self):
        IntakeBase.setUp(self)
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.mode = {"say": "on", "prove": True, "replay": None, "bus": b"", "fp": _key()[2]}
        self.proofs, self.nonces = [], []
        test = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                start = int(self.path.split("from=")[1]) if "from=" in self.path else 0
                data = test.mode["bus"]
                if start > len(data):
                    start = 0                                      # a past-EOF read replays from 0 (bus.read_from)
                body = data[start:]
                nonce = self.headers.get(transport.REMOTE_SEND_NONCE_HEADER) or ""
                test.nonces.append(nonce)
                self.send_response(200)
                self.send_header(transport.FINGERPRINT_HEADER, test.mode["fp"])
                self.send_header(transport.OFFSET_HEADER, str(start))
                self.send_header(transport.REMOTE_SEND_HEADER, test.mode["say"])
                if test.mode["replay"]:
                    self.send_header(transport.REMOTE_SEND_PROOF_HEADER, test.mode["replay"])
                elif test.mode["prove"] and nonce and test.mode["say"] == "on":
                    test.proofs.append(proof(nonce=nonce, epoch=test.mode.get("epoch", 0)))
                    self.send_header(transport.REMOTE_SEND_PROOF_HEADER, test.proofs[-1])
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        fp = _key()[2]
        transport.create_peer_cred(fp)
        self.r = runner_mod.Runner(identity={"fingerprint": "SHA256:" + "A" * 43}, name=ME, bind="127.0.0.1",
                                   conductor={"name": CONDUCTOR, "fingerprint": fp, "host": "127.0.0.1",
                                              "port": self.server.server_address[1]})
        self.r._fetch_text = lambda rid: TEXTS[rid]
        self.addCleanup(self.r.stop.set)

    def bus_of(self, *evs):
        self.mode["bus"] = "".join(json.dumps(e) + "\n" for e in evs).encode("utf-8")

    def tick(self):
        rep = self.r.tick()
        self.assertEqual("", rep["fetch_error"])

    def test_the_kill_holds_against_an_impostor_and_the_stopped_request_never_types(self):
        before, inflight, filler = (signed(line(rid="1a1a1a1a1a1a1a1a")), signed(line(rid="2b2b2b2b2b2b2b2b")),
                                    {"ts": TS, "session": "x", "state": "done", "msg": "padding " * 40})
        self.bus_of(filler, before)
        self.tick()                                                # the real conductor, on: proven, taken in
        self.assertTrue(self.nonces[-1], "the first pull asks for proof")
        self.assertFalse(self.mark())
        self.assertEqual(["1a1a1a1a1a1a1a1a"], [e["rid"] for e in self.taken()])
        captured = self.proofs[-1]                                 # what an impostor holding the bearer could have fetched

        self.mode.update(say="off")                                # THE KILL
        self.tick()
        self.assertTrue(self.mark(), "off is believed at once")

        self.bus_of(inflight)                                      # THE IMPOSTOR: a shorter bus holding a pre-kill signed request
        for attack in ({"say": "on", "prove": False}, {"say": "on", "replay": captured}, {"say": "on", "replay": "AAAA"}):
            self.mode.update(prove=False, replay=None)
            self.mode.update(attack)
            self.tick()
            self.assertTrue(self.mark(), "an unproven `on` never lifts the kill: %r" % sorted(attack))
            self.assertTrue(self.nonces[-1], "every pull under the mark carries a fresh nonce")
        self.assertEqual(len(set(self.nonces) - {""}), len([n for n in self.nonces if n]), "and never the same nonce twice")
        self.assertEqual(["1a1a1a1a1a1a1a1a"], [e["rid"] for e in self.taken()], "nothing was taken in under the kill")
        self.assertEqual([("2b2b2b2b2b2b2b2b", "switched-off")], self.stopped(), "the in-flight request was stopped, with a reason")

        self.mode.update(say="on", prove=True, replay=None)        # the real conductor is back, the kill LIFTED,
        self.bus_of(filler, before, inflight)                      # and its longer bus is read again from an earlier position
        self.tick()
        self.assertFalse(self.mark(), "the conductor's own proof lifts it")
        self.tick()
        self.assertEqual(["1a1a1a1a1a1a1a1a"], [e["rid"] for e in self.taken()],
                         "the request stopped under the kill is NOT typed later (8f23ba31 typed it 171 s on)")
        self.assertEqual(1, len(self.stopped()))


class ProofSigningIsBounded(unittest.TestCase):
    """N3 of the M1 review: the conductor signs a proof (one `ssh-keygen -Y sign` spawn) for any per-node peer that sends a
    well-formed nonce on a bus read. `remotesig.sign_statement_limited` bounds that per peer: one new signature per
    PROOF_SIGN_MIN_S, the same nonce answered from the proof already made, and an honest runner's cadence (one pull per
    POLL_S) never refused."""

    def setUp(self):
        remotesig.reset_proof_limits()
        self.addCleanup(remotesig.reset_proof_limits)
        self.signed = []

    def sign(self, nonce, epoch):
        self.signed.append(nonce)
        return "proof-%s-%d" % (nonce, epoch), ""

    def ask(self, caller, nonce, at, epoch=0):
        return remotesig.sign_statement_limited(caller, nonce, epoch, mono=at, sign=self.sign)

    def test_a_flood_from_one_peer_signs_once_per_window(self):
        answers = [self.ask("SHA256:peer-a", "%032x" % i, 100.0 + (i - 1) * 0.002) for i in range(1, 501)]
        self.assertEqual(1, len(self.signed), "500 nonces inside one window: one spawn")
        self.assertEqual(("proof-%032x-0" % 1, ""), answers[0])
        self.assertEqual({("", remotesig.RATE_LIMITED)}, set(answers[1:]))
        self.assertEqual(("proof-%032x-0" % 1, ""), self.ask("SHA256:peer-a", "%032x" % 1, 104.0),
                         "the same nonce again is answered from the proof already made")
        self.assertEqual(1, len(self.signed))
        self.assertTrue(self.ask("SHA256:peer-a", "ff" * 16, 100.0 + remotesig.PROOF_SIGN_MIN_S)[0], "the next window signs")
        self.assertEqual(2, len(self.signed))

    def test_over_a_long_flood_the_signatures_are_bounded_by_time_not_by_requests(self):
        for i in range(6000):                                        # 60 s of a peer asking every 10 ms
            self.ask("SHA256:peer-a", "%032x" % (i + 1), 1000.0 + i * 0.01)
        self.assertLessEqual(len(self.signed), int(60 / remotesig.PROOF_SIGN_MIN_S) + 1)

    def test_an_honest_runner_at_its_poll_cadence_is_always_answered(self):
        for i in range(30):
            value, problem = self.ask("SHA256:peer-a", "%032x" % (i + 1), 500.0 + i * runner_mod.POLL_S)
            self.assertEqual("", problem, "pull %d" % i)
            self.assertTrue(value)
        self.assertEqual(30, len(self.signed))

    def test_peers_are_bounded_separately(self):
        self.assertTrue(self.ask("SHA256:peer-a", "aa" * 16, 10.0)[0])
        self.assertTrue(self.ask("SHA256:peer-b", "bb" * 16, 10.0)[0], "one peer's flood does not starve another")
        self.assertEqual("", self.ask("SHA256:peer-a", "cc" * 16, 10.5)[0])

    def test_a_failed_signing_is_not_retried_inside_the_window_and_malformed_asks_spawn_nothing(self):
        def failing(nonce, epoch):
            self.signed.append(nonce)
            return "", "ssh-keygen could not sign (rc 1)"
        self.assertEqual(("", "ssh-keygen could not sign (rc 1)"),
                         remotesig.sign_statement_limited("SHA256:peer-a", "aa" * 16, 0, mono=1.0, sign=failing))
        self.assertEqual(("", remotesig.RATE_LIMITED),
                         remotesig.sign_statement_limited("SHA256:peer-a", "aa" * 16, 0, mono=1.1, sign=failing))
        self.assertEqual(1, len(self.signed))
        for caller, nonce in (("", "aa" * 16), ("SHA256:peer-c", "zz" * 16), ("SHA256:peer-c", "")):
            self.assertEqual("", self.ask(caller, nonce, 50.0)[0])
        self.assertEqual(1, len(self.signed))

    def test_the_caller_table_cannot_grow_without_bound(self):
        n = remotesig.PROOF_SIGN_CALLERS_MAX + 50
        for i in range(n):
            self.ask("SHA256:peer-%d" % i, "%032x" % (i + 1), 10.0)
        self.assertLessEqual(len(remotesig._PROOF_LAST), remotesig.PROOF_SIGN_CALLERS_MAX)
        self.assertEqual(remotesig.PROOF_SIGN_CALLERS_MAX, len(self.signed), "callers past the cap get no spawn")
        self.assertTrue(self.ask("SHA256:late", "ab" * 16, 10.0 + remotesig.PROOF_SIGN_MIN_S)[0], "pruned once the window passed")


class TextFetchIsPinned(unittest.TestCase):
    """The runner's fetch of a request's text (`transport.fetch_remote_text`): per-node credential only, and the answer must NAME
    the pinned fingerprint. An impostor at the conductor's address that says nothing, or names another key, gets no text taken."""

    FP = "SHA256:" + "D" * 43

    def setUp(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.tmp = tempfile.mkdtemp(prefix="gb-textfetch-")
        self._saved = {k: os.environ.get(k) for k in ("GB_STATE", "FABRIC_STATE")}
        os.environ["GB_STATE"] = os.environ["FABRIC_STATE"] = self.tmp
        self.answer = {"fp": self.FP, "body": {"rid": "0123456789abcdef", "text": "hi"}}
        test = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(test.answer["body"]).encode()
                self.send_response(200)
                if test.answer["fp"]:
                    self.send_header(transport.FINGERPRINT_HEADER, test.answer["fp"])
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.peer = {"name": "cond", "host": "127.0.0.1", "port": self.server.server_address[1], "fingerprint": self.FP}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_no_per_node_credential_sends_nothing(self):
        with self.assertRaises(transport.Unauthorized):
            transport.fetch_remote_text(self.peer, "0123456789abcdef")

    def test_the_pinned_conductor_answers(self):
        transport.create_peer_cred(self.FP)
        self.assertEqual("hi", transport.fetch_remote_text(self.peer, "0123456789abcdef"))

    def test_an_impostor_that_names_no_fingerprint_is_refused(self):
        transport.create_peer_cred(self.FP)
        self.answer["fp"] = ""
        with self.assertRaises(transport.WrongPeer):
            transport.fetch_remote_text(self.peer, "0123456789abcdef")

    def test_an_impostor_naming_another_key_is_refused(self):
        transport.create_peer_cred(self.FP)
        self.answer["fp"] = "SHA256:" + "E" * 43
        with self.assertRaises(transport.WrongPeer):
            transport.fetch_remote_text(self.peer, "0123456789abcdef")

    def test_an_answer_for_another_request_is_refused(self):
        transport.create_peer_cred(self.FP)
        self.answer["body"] = {"rid": "fedcba9876543210", "text": "other"}
        with self.assertRaises(transport.Unreachable):
            transport.fetch_remote_text(self.peer, "0123456789abcdef")
