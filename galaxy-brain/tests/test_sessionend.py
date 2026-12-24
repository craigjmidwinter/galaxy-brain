"""LN-04: ending a session on another node by a signed `session-end-requested`.

PENDING C-01a: until the contracts epic lands, `remotesig.BODY_KEYS` has no entry for
`session-end-requested`, so `exec_payload` would sign `body: null` and leave the `sess` body
unprotected, and `EXEC_KINDS` does not list it. Every test here runs under `_c01a()`, which patches
both module-level tables with exactly what C-01a adds. After C-01a the patch is a no-op, so these
tests are green before and after it.

Every test runs in a temp GB_STATE/FABRIC_STATE/GB_BUS/FABRIC_BUS, with GB_TMUX/FABRIC_TMUX pointing
at a path that is not an executable (no tmux is ever reached).
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import bus, events, remotesig, sessionend, transport  # noqa: E402
from galaxybrain import runner as runner_mod  # noqa: E402
from galaxybrain import sessions as sessions_mod  # noqa: E402

KEYGEN = shutil.which("ssh-keygen")
NODE = "endnode"
FP_NODE = "SHA256:" + "N" * 43
FP_OTHER = "SHA256:" + "O" * 43
GB_CLI = os.path.join(REPO_ROOT, "bin", "gb")
STATE = sessionend.REQUEST_STATE


def _c01a():
    """The two C-01a table entries, patched in for the duration (see the module docstring)."""
    kinds = remotesig.EXEC_KINDS
    if STATE not in kinds:
        kinds = tuple(kinds) + (STATE,)
    stack = [mock.patch.object(remotesig, "EXEC_KINDS", kinds),
             mock.patch.dict(remotesig.BODY_KEYS, {STATE: "sess"})]
    return stack


class FakeRunner(object):
    """The slice of runner.Runner that sessionend.handle uses, recording what it is asked to do."""

    def __init__(self, pin, fingerprint=FP_NODE, name=NODE):
        self.name = name
        self.fingerprint = fingerprint
        self.source = "runner/%s" % name
        self.pin = pin
        self.replays_dropped = 0
        self.emitted = []
        self.unverified = []
        self.logs = []

    def for_me(self, assignee):
        return isinstance(assignee, dict) and assignee.get("fingerprint") == self.fingerprint

    def exec_signature_problem(self, ev):
        return remotesig.verify_exec(ev, self.pin)

    def exec_seen(self):
        return remotesig.ExecSeen(os.path.join(os.environ["GB_STATE"], "exec-seen.json"))

    def mark_seen(self, ev):
        self.exec_seen().add(remotesig.exec_seen_key(ev), ev.get("ts"))

    def refuse_unverified(self, kind, reason, job_id=None, assignee=None, name=None):
        self.unverified.append((kind, reason, name))
        return True

    def emit(self, ev):
        problems = events.validate(ev)
        if problems:
            raise AssertionError("invalid event: %s" % problems)
        self.emitted.append(ev)
        return True

    def log(self, message):
        self.logs.append(message)


def _tripwire(*a, **kw):
    raise AssertionError("sessions.end was called")


class _Case(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-sessionend-")
        keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS", "CC_COCKPIT_STATE", "GB_CONDUCTOR",
                "FABRIC_CONDUCTOR", "GB_TMUX", "FABRIC_TMUX", "GB_RUNNER_NAME", "FABRIC_RUNNER_NAME")
        self._saved = {k: os.environ.get(k) for k in keys}
        os.environ["GB_STATE"] = os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["GB_TMUX"] = os.environ["FABRIC_TMUX"] = os.path.join(self.tmp, "there-is-no-tmux-here")
        for k in ("CC_COCKPIT_STATE", "GB_CONDUCTOR", "FABRIC_CONDUCTOR", "GB_RUNNER_NAME", "FABRIC_RUNNER_NAME"):
            os.environ.pop(k, None)
        self.addCleanup(self._restore)
        for p in _c01a():
            p.start()
            self.addCleanup(p.stop)
        self.inventory = {FP_NODE: {"name": NODE, "labels": {}}, FP_OTHER: {"name": "othernode", "labels": {}}}

    def _restore(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def bus_events(self, state=None):
        text, _ = bus.read_from(0)
        return [ev for _raw, ev in bus.iter_events(text) if ev and (state is None or ev.get("state") == state)]


class TestSessionErrorCode(_Case):

    def test_default_code_is_error(self):
        self.assertEqual("error", sessions_mod.SessionError("x").code)
        self.assertEqual("error", sessions_mod.NoSuchSession("x").code)
        self.assertEqual("kill-failed", sessions_mod.SessionError("x", code="kill-failed").code)
        self.assertEqual("x", str(sessions_mod.SessionError("x", code="kill-failed")))

    def test_end_without_a_record_raises_no_record(self):
        with self.assertRaises(sessions_mod.SessionError) as cm:
            sessions_mod.end("fabtest-nothing", "requested")
        self.assertEqual("no-record", cm.exception.code)

    def test_rule_mapping(self):
        for code in ("no-record", "identity-mismatch", "kill-failed"):
            self.assertEqual(code, sessionend.rule_for(sessions_mod.SessionError("x", code=code)))
        self.assertEqual("kill-failed", sessionend.rule_for(sessions_mod.SessionError("x")))
        self.assertEqual("kill-failed", sessionend.rule_for(sessions_mod.TmuxMissing("x")))
        self.assertEqual("kill-failed", sessionend.rule_for(ValueError("x")))


class TestRequestEndRefusals(_Case):
    """Every refusal appends nothing; none needs ssh-keygen."""

    def test_refusals_append_nothing(self):
        for name, node, reason, code in (("a b", NODE, "requested", "bad-name"),
                                         ("a.b", NODE, "requested", "bad-name"),
                                         ("fabtest-x", NODE, "Free text!", "bad-reason"),
                                         ("fabtest-x", "nosuchnode", "requested", "unknown-node"),
                                         ("fabtest-x", "", "requested", "unknown-node")):
            with mock.patch.object(remotesig, "sign_exec", side_effect=AssertionError("signed")):
                with self.assertRaises(sessionend.SessionEndError) as cm:
                    sessionend.request_end(name, node, reason, inventory=self.inventory)
            self.assertEqual(code, cm.exception.code)
            self.assertIn(cm.exception.code, sessionend.ERROR_CODES)
        self.assertEqual([], self.bus_events())

    def test_a_signing_problem_appends_nothing(self):
        with mock.patch.object(remotesig, "sign_exec", return_value="no ssh-keygen to sign with"):
            with self.assertRaises(sessionend.SessionEndError) as cm:
                sessionend.request_end("fabtest-x", NODE, inventory=self.inventory)
        self.assertEqual("unsigned", cm.exception.code)
        self.assertEqual([], self.bus_events())


@unittest.skipUnless(KEYGEN, "needs ssh-keygen (the conductor's signature)")
class TestSigned(_Case):

    def setUp(self):
        _Case.setUp(self)
        self.pin = transport.ensure_identity()["fingerprint"]       # this state signs as the conductor
        self.runner = FakeRunner(self.pin)

    def request(self, name="fabtest-work", ts=None, sign=True, fingerprint=FP_NODE, reason="requested"):
        payload = {"assignee": {"name": NODE, "fingerprint": fingerprint}, "reason": reason,
                   "requested_by": "dispatch", "req_id": "r-0123456789ab"}
        ev = events.session_event(STATE, NODE, name, payload, "end of session %s requested on %s" % (name, NODE),
                                  "dispatch")
        if ts is not None:
            ev["ts"] = ts
        if sign:
            self.assertEqual("", remotesig.sign_exec(ev))
        return ev

    # ----- request_end ---------------------------------------------------------------------------

    def test_request_end_appends_one_signed_valid_line(self):
        ev = sessionend.request_end("fabtest-work", NODE, "lane-down", inventory=self.inventory)
        lines = self.bus_events()
        self.assertEqual(1, len(lines))
        line = lines[0]
        self.assertEqual([], events.validate(line))
        self.assertEqual(STATE, line["state"])
        self.assertEqual("fsession/%s/fabtest-work" % NODE, line["session"])
        sess = line["sess"]
        self.assertEqual({"name": NODE, "fingerprint": FP_NODE}, sess["assignee"])
        self.assertEqual("lane-down", sess["reason"])
        self.assertEqual("dispatch", sess["requested_by"])
        self.assertRegex(sess["req_id"], r"^r-[0-9a-f]{12}$")
        self.assertEqual(ev["sess"]["req_id"], sess["req_id"])
        self.assertEqual("", remotesig.verify_exec(line, self.pin))
        tampered = json.loads(json.dumps(line))
        tampered["sess"]["name"] = "fabtest-other"
        self.assertEqual("bad-signature", remotesig.verify_exec(tampered, self.pin))

    def test_request_end_accepts_the_fingerprint_as_node(self):
        ev = sessionend.request_end("fabtest-work", FP_OTHER, inventory=self.inventory)
        self.assertEqual({"name": "othernode", "fingerprint": FP_OTHER}, ev["sess"]["assignee"])

    # ----- handle ---------------------------------------------------------------------------------

    def test_unsigned_is_refused_before_sessions_end(self):
        with mock.patch.object(sessions_mod, "end", side_effect=_tripwire):
            self.assertTrue(sessionend.handle(self.runner, self.request(sign=False)))
        self.assertEqual([(STATE, "unsigned", "fabtest-work")], self.runner.unverified)
        self.assertEqual([], self.runner.emitted)
        self.assertEqual(0, self.runner.exec_seen().live())

    def test_a_tampered_body_is_refused_before_sessions_end(self):
        ev = self.request()
        ev["sess"]["reason"] = "other"
        with mock.patch.object(sessions_mod, "end", side_effect=_tripwire):
            self.assertTrue(sessionend.handle(self.runner, ev))
        self.assertEqual([(STATE, "bad-signature", "fabtest-work")], self.runner.unverified)

    def test_signed_by_someone_else_is_refused(self):
        other = FakeRunner(FP_OTHER)
        with mock.patch.object(sessions_mod, "end", side_effect=_tripwire):
            self.assertTrue(sessionend.handle(other, self.request()))
        self.assertEqual([(STATE, "not-the-conductor", "fabtest-work")], other.unverified)

    def test_not_for_me_is_ignored(self):
        with mock.patch.object(sessions_mod, "end", side_effect=_tripwire):
            self.assertFalse(sessionend.handle(self.runner, self.request(fingerprint=FP_OTHER)))
        self.assertEqual(([], []), (self.runner.emitted, self.runner.unverified))

    def test_another_state_is_ignored(self):
        ev = self.request()
        ev["state"] = "session-requested"
        with mock.patch.object(sessions_mod, "end", side_effect=_tripwire):
            self.assertFalse(sessionend.handle(self.runner, ev))

    def test_an_unsafe_name_is_dropped_without_a_bus_line(self):
        ev = self.request()
        ev["sess"]["name"] = "../etc"
        with mock.patch.object(sessions_mod, "end", side_effect=_tripwire):
            self.assertFalse(sessionend.handle(self.runner, ev))
        self.assertEqual(([], []), (self.runner.emitted, self.runner.unverified))

    def test_a_valid_request_ends_and_a_replay_is_dropped(self):
        ev = self.request(reason="lane-down")
        with mock.patch.object(sessions_mod, "end", return_value={}) as end:
            self.assertTrue(sessionend.handle(self.runner, ev))
            self.assertTrue(sessionend.handle(self.runner, json.loads(json.dumps(ev))))
        end.assert_called_once_with("fabtest-work", "lane-down")
        self.assertEqual(1, self.runner.replays_dropped)
        self.assertEqual([], self.runner.emitted)          # session-ended is sessions.end's own line

    def test_marked_seen_before_acting(self):
        ev = self.request()
        seen_at_call = []

        def end(name, reason):
            seen_at_call.append(remotesig.exec_seen_key(ev) in self.runner.exec_seen())
            raise RuntimeError("half-way")

        with mock.patch.object(sessions_mod, "end", side_effect=end):
            self.assertTrue(sessionend.handle(self.runner, ev))
            self.assertTrue(sessionend.handle(self.runner, ev))      # a replay after a crash kills nothing
        self.assertEqual([True], seen_at_call)
        self.assertEqual(["kill-failed"], [e["sess"]["rule"] for e in self.runner.emitted])
        self.assertNotIn("half-way", json.dumps(self.runner.emitted))

    def test_a_crash_mid_handler_then_replay_ends_nothing_twice(self):
        class _Crash(BaseException):     # not an Exception: handle() does not catch it, as if the daemon died
            pass

        calls = []

        def end(name, reason):
            calls.append((name, reason))
            if len(calls) == 1:
                raise _Crash()
            return {}

        ev = self.request(reason="lane-down")
        line = json.dumps(ev)
        with mock.patch.object(sessions_mod, "end", side_effect=end):
            with self.assertRaises(_Crash):
                sessionend.handle(self.runner, ev)
            restarted = FakeRunner(self.pin)      # nothing in memory carries over, only the persisted seen-set
            self.assertTrue(sessionend.handle(restarted, json.loads(line)))
        self.assertEqual([("fabtest-work", "lane-down")], calls)
        self.assertEqual(1, restarted.replays_dropped)
        self.assertEqual(([], []), (restarted.emitted, restarted.unverified))
        self.assertIn(remotesig.exec_seen_key(ev), restarted.exec_seen())

    def test_no_record_yields_session_end_refused(self):
        self.assertTrue(sessionend.handle(self.runner, self.request(name="fabtest-gone")))  # the real sessions.end
        self.assertEqual(1, len(self.runner.emitted))
        out = self.runner.emitted[0]
        self.assertEqual([], events.validate(out))
        self.assertEqual("session-end-refused", out["state"])
        self.assertEqual("fsession/%s/fabtest-gone" % NODE, out["session"])
        self.assertEqual({"name": "fabtest-gone", "rule": "no-record", "req_id": "r-0123456789ab",
                          "runner": NODE}, out["sess"])
        self.assertNotIn("no such gb session", json.dumps(out))

    def test_identity_mismatch_and_kill_failed_map_without_prose(self):
        for code, rule in (("identity-mismatch", "identity-mismatch"), ("kill-failed", "kill-failed"),
                           ("error", "kill-failed")):
            runner = FakeRunner(self.pin)
            ev = self.request(name="fabtest-%s" % code)
            secret = "PROSE-%s refusing to kill" % code
            with mock.patch.object(sessions_mod, "end", side_effect=sessions_mod.SessionError(secret, code=code)):
                self.assertTrue(sessionend.handle(runner, ev))
            self.assertEqual([rule], [e["sess"]["rule"] for e in runner.emitted])
            self.assertNotIn("PROSE", json.dumps(runner.emitted))
            self.assertEqual([], events.validate(runner.emitted[0]))

    def test_stale_is_refused_and_nothing_ends(self):
        ev = self.request(ts=int(time.time()) - remotesig.EXEC_MAX_AGE_S - 60)
        with mock.patch.object(sessions_mod, "end", side_effect=_tripwire):
            self.assertTrue(sessionend.handle(self.runner, ev))
        self.assertEqual(["stale-signature"], [e["sess"]["rule"] for e in self.runner.emitted])
        self.assertEqual(0, self.runner.exec_seen().live())

    def test_a_full_seen_set_refuses(self):
        with mock.patch.object(remotesig.ExecSeen, "has_room", return_value=False), \
                mock.patch.object(sessions_mod, "end", side_effect=_tripwire):
            self.assertTrue(sessionend.handle(self.runner, self.request()))
        self.assertEqual([remotesig.SEEN_SET_FULL], [e["sess"]["rule"] for e in self.runner.emitted])
        self.assertTrue(any("ALARM" in line for line in self.runner.logs))

    def test_the_real_runner_has_the_interface(self):
        r = runner_mod.Runner(identity={"fingerprint": FP_NODE}, name=NODE, bind="127.0.0.1",
                              conductor={"name": "conductor", "fingerprint": self.pin},
                              fetch=lambda off: bus.read_from(off))
        self.addCleanup(r.stop.set)
        with mock.patch.object(sessions_mod, "end", side_effect=_tripwire):
            self.assertTrue(sessionend.handle(r, self.request(sign=False)))
        ev = self.request()
        with mock.patch.object(sessions_mod, "end", return_value={}) as end:
            self.assertTrue(sessionend.handle(r, ev))
            self.assertTrue(sessionend.handle(r, ev))
        end.assert_called_once_with("fabtest-work", "requested")
        self.assertEqual(1, r.replays_dropped)

    # ----- the CLI --------------------------------------------------------------------------------

    def load_cli(self):
        loader = SourceFileLoader("gb_cli_sessionend", GB_CLI)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    def run_cli(self, argv):
        cli = self.load_cli()
        saved = (sys.stdout, sys.stderr)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        try:
            code = cli.main(argv)
            return code, sys.stdout.getvalue(), sys.stderr.getvalue()
        finally:
            sys.stdout, sys.stderr = saved

    def write_inventory(self):
        with open(os.path.join(self.tmp, "runners"), "w", encoding="utf-8") as f:
            f.write("%s %s os=linux\n" % (FP_NODE, NODE))

    def test_cli_node_appends_one_signed_line(self):
        self.write_inventory()
        code, stdout, _ = self.run_cli(["session", "end", "fabtest-work", "--node", NODE])
        self.assertEqual(0, code)
        self.assertEqual("requested end of fabtest-work on %s\n" % NODE, stdout)
        lines = self.bus_events()
        self.assertEqual([STATE], [ev["state"] for ev in lines])
        self.assertEqual([], events.validate(lines[0]))
        self.assertEqual("requested", lines[0]["sess"]["reason"])
        self.assertEqual("", remotesig.verify_exec(lines[0], self.pin))

    def test_cli_node_json(self):
        self.write_inventory()
        code, stdout, _ = self.run_cli(["session", "end", "fabtest-work", "--node", NODE, "--reason", "lane-down",
                                        "--json"])
        self.assertEqual(0, code)
        doc = json.loads(stdout)
        self.assertEqual(("requested", NODE, "lane-down"), (doc["outcome"], doc["node"], doc["reason"]))
        self.assertEqual(self.bus_events()[0]["sess"]["req_id"], doc["req_id"])

    def test_cli_unknown_node_exits_2_and_appends_nothing(self):
        code, _stdout, stderr = self.run_cli(["session", "end", "fabtest-work", "--node", "nosuchnode"])
        self.assertEqual(2, code)
        self.assertIn("refused (unknown-node)", stderr)
        self.assertEqual([], self.bus_events())

    def test_cli_without_node_is_unchanged(self):
        with mock.patch.object(sessionend, "request_end", side_effect=AssertionError("requested")):
            code, _stdout, stderr = self.run_cli(["session", "end", "fabtest-not-a-session"])
        self.assertEqual(1, code)
        self.assertIn("no such gb session", stderr)
        self.assertEqual([], self.bus_events())


if __name__ == "__main__":
    unittest.main()
