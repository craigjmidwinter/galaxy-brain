"""H1, Option 1: a runner takes in the remote-send lines addressed to it, and where `origin` comes from (for review).

Two halves, because the trust claim has two halves:

  1. THE MIRROR (conductor side) is where `origin` is born. It comes from the connection: the peer name the conductor itself holds
     for the machine it fetched from, never from the line's body. A body that carries its own `origin` is skipped, not copied, so a
     runner cannot forge who a line came from; and a line already stamped is never stamped again, so a middle hop cannot rename it.
  2. THE INTAKE (runner side) takes in only the four remote-send kinds, only when `to_host` is this machine, verbatim; stamps a
     conductor's OWN line with the conductor's name from this runner's own conductor.json; copies an already-stamped line as it came
     (never restamped); refuses malformed stamps and its own line coming back; and is OFF unless the operator's switch file exists.
"""
import json
import os
import shutil
import tempfile
import unittest

from galaxybrain import bus, events, federation, runner as runner_mod

try:
    from . import test_federation as tf
except ImportError:                                     # run with `-s tests`
    import test_federation as tf

ME = "runner-b"
CONDUCTOR = "conductor-a"


def line(state="send-requested", **kw):
    ev = {"ts": 1786979563, "session": "alpha", "window": "", "state": state, "source": "sender",
          "rid": "0123456789abcdef", "to_host": ME, "last_msg": "hello", "msg": "m"}
    ev.update(kw)
    return {k: v for k, v in ev.items() if v is not None}


class MirrorStampsFromTheConnection(tf._MirrorCase):
    """The conductor's mirror: `origin` is the peer name it holds, whatever the line says about itself."""

    def test_origin_is_the_peer_name_not_the_body(self):
        body = line(sender="someone-else", from_host="box-z", requester="box-q")
        self.set_origin([body])
        federation.mirror_once(self.peer)
        copies = [e for e in self.local_events() if e and e.get("rid") == body["rid"]]
        self.assertEqual(1, len(copies))
        self.assertEqual(self.peer_name, copies[0]["origin"], "the stamp is the connection's peer name")
        for k in ("sender", "from_host", "requester"):
            self.assertEqual(body[k], copies[0][k], "the body's own claims are kept as claims, and are not the origin")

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


class IntakeBase(unittest.TestCase):

    def setUp(self):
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

    def runner(self, conductor=None, name=ME):
        conductor = {"name": CONDUCTOR} if conductor is None else conductor
        r = runner_mod.Runner(identity={"fingerprint": "SHA256:" + "A" * 43}, name=name, bind="127.0.0.1",
                              conductor=conductor, fetch=lambda off: ("", off))
        self.addCleanup(r.stop.set)
        return r

    def switch(self, on=True):
        path = os.path.join(self.tmp, runner_mod.INTAKE_SWITCH)
        if on:
            open(path, "w").close()
        elif os.path.exists(path):
            os.unlink(path)

    def feed(self, r, evs):
        """Hand a batch to the runner exactly as its tail would, with the offsets of a real far bus."""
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
        return [e for e in self.local() if e.get("state") in runner_mod.REMOTE_SEND_KINDS]


class IntakeRules(IntakeBase):

    def test_off_by_default(self):
        r = self.runner()
        self.feed(r, [line()])
        self.assertEqual([], self.taken(), "no switch file, nothing is taken in")
        self.switch(True)
        self.feed(r, [line()])
        self.assertEqual(1, len(self.taken()))
        self.switch(False)
        self.feed(r, [line(rid="bbbbbbbbbbbbbbbb")])
        self.assertEqual(1, len(self.taken()), "switched off again, and no restart needed")

    def test_a_symlink_in_the_switch_place_does_not_count(self):
        try:
            os.symlink(os.path.join(self.tmp, "elsewhere"), os.path.join(self.tmp, runner_mod.INTAKE_SWITCH))
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows Developer Mode/symlink privilege is unavailable")
            raise
        self.feed(self.runner(), [line()])
        self.assertEqual([], self.taken())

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
        own = line(sender="operator-b", actor="x", last_msg="héllo — non-ascii")
        offsets = self.feed(r, [line(to_host="runner-z"), own])
        got = self.taken()[0]
        self.assertEqual(CONDUCTOR, got["origin"], "a line with no origin is the conductor's own: stamped with ITS name")
        self.assertEqual(offsets[1], got["origin_offset"], "and the offset it has on the conductor's bus")
        stripped = dict(got)
        stripped.pop("origin")
        stripped.pop("origin_offset")
        self.assertEqual(own, stripped, "verbatim: nothing else changed, no schema marker added")

    def test_an_already_stamped_line_is_copied_as_it_came_never_restamped(self):
        self.switch()
        r = self.runner()
        came = federation.mirrored_line(line(), "runner-a", 7)               # the conductor's mirror stamped it
        self.feed(r, [came])
        got = self.taken()[0]
        self.assertEqual(came, got)
        self.assertEqual(("runner-a", 7), (got["origin"], got["origin_offset"]), "not renamed to the conductor, not moved")
        with self.assertRaises(ValueError):
            federation.mirrored_line(got, CONDUCTOR, 0)                      # and nothing can stamp it again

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
