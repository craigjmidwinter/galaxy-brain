"""C3: the runner verifies exec signatures CENTRALLY before an extension handler or a tick hook acts on an exec kind.

What is held here:

* an extension request (`project-open-requested`, `project-evict-requested`, `session-end-requested`) reaches its module
  only when it is addressed to this runner AND signed by the pinned conductor; an unsigned or wrongly signed line is
  refused the way the built-in kinds refuse one (`refuse_unverified`), and the module is neither imported nor called;
* every member of `remotesig.EXEC_KINDS` that `handle_event` acts on goes through `exec_signature_problem`;
* a handler that raises, or a module that is there but fails to import, decides its line (the cursor moves past it),
  so it cannot stop the runner reading its bus; a raising tick hook does not stop that tick's fetch;
* R1: the dispatcher also refuses a line signed outside the freshness window (`stale-signature`) or one the seen-set has
  no room for (`seen-set-full`) before the module is imported, and marks every line it hands over seen AFTER the call
  (returned, returned False or raised), so a replay is refused centrally even when a handler forgets to mark it, while
  a real handler that checks the same seen-set first still acts (the lanes epic's `sessionend.py`, loaded test-locally);
* tick hooks get one verified way in (`verified_exec`, `verified_exec_events`), and a static guard makes any hook module
  that names an exec kind use it.

Stubs go in `sys.modules`, as in test_runner.ExtensionHooks. Valid signatures are real ones: `remotesig.sign_exec` with
this test state's gb identity, which the test runner pins (test_runner.RunnerTestCase.make_runner).
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import re
import subprocess
import sys
import time
import types
import unittest
from unittest import mock

import galaxybrain
from galaxybrain import bus, events, remotesig, runner as runner_mod

try:
    from . import test_runner as tr
except ImportError:                                     # run with `-s tests`
    import test_runner as tr

EXT_NAMES = ("projectops", "sessionend", "lanefacts", "housekeeping")
ME = {"name": tr.RUNNER, "fingerprint": tr.FP}
SOMEONE_ELSE = {"name": "elsewhere", "fingerprint": tr.OTHER_FP}


class ExtFixtures(tr.RunnerTestCase):
    """The stubs and signed-line builders, shared by the classes below (no tests of its own)."""

    def setUp(self):
        super(ExtFixtures, self).setUp()
        self.calls = []
        patcher = mock.patch.dict(sys.modules, dict(("galaxybrain." + n, None) for n in EXT_NAMES))
        patcher.start()
        self.addCleanup(patcher.stop)

    # ----- fixtures -------------------------------------------------------

    def stub(self, name, **functions):
        module = types.ModuleType("galaxybrain." + name)
        module.__dict__.update(functions)
        sys.modules["galaxybrain." + name] = module
        return module

    def recorder(self, name, result=True):
        def record(*args):
            self.calls.append((name,) + args)
            return result
        return record

    def stub_handlers(self):
        self.stub("projectops", handle=self.recorder("projectops"))
        self.stub("sessionend", handle=self.recorder("sessionend"))

    def ext_event(self, state, sign=True, assignee=None, ts=None):
        ev = events.base("x/%s" % state, state, msg="m", source="conductor", ts=ts)
        ev[remotesig.BODY_KEYS[state]] = {"name": "n1", "req_id": "r-000000000001",
                                          "assignee": dict(ME if assignee is None else assignee)}
        if sign:
            self.assertEqual("", remotesig.sign_exec(ev))
        return ev

    def logging_runner(self, **kwargs):
        daemon = self.make_runner(**kwargs)
        lines = []
        daemon.log = lines.append
        return daemon, lines

    def cursor(self, daemon):
        return bus.read_cursor(daemon.cursor_path())[0]

    def bus_size(self):
        return os.path.getsize(bus.bus_path())



class ExtExecVerification(ExtFixtures):

    # ----- refusal before dispatch ------------------------------------------

    def test_an_unsigned_project_open_is_refused_and_the_module_is_not_called(self):
        self.stub_handlers()
        daemon, lines = self.logging_runner()
        self.assertIs(True, daemon.handle_event(self.ext_event("project-open-requested", sign=False)))
        self.assertEqual([], self.calls)
        self.assertEqual(1, daemon.signature_refusals[("project-open-requested", "unsigned")])
        self.assertTrue(any("refused an unverified project-open-requested (unsigned)" in line for line in lines), lines)

    def test_an_unsigned_session_end_is_refused_and_the_module_is_not_called(self):
        self.stub_handlers()
        daemon, _lines = self.logging_runner()
        self.assertIs(True, daemon.handle_event(self.ext_event("session-end-requested", sign=False)))
        self.assertEqual([], self.calls)
        self.assertEqual(1, daemon.signature_refusals[("session-end-requested", "unsigned")])

    def test_a_line_signed_by_a_key_that_is_not_the_pinned_conductor_is_refused(self):
        self.stub_handlers()
        daemon, _lines = self.logging_runner(conductor={"name": "conductor", "fingerprint": "SHA256:" + "Q" * 43})
        for state in ("project-open-requested", "project-evict-requested", "session-end-requested"):
            self.assertIs(True, daemon.handle_event(self.ext_event(state)))
            self.assertEqual(1, daemon.signature_refusals[(state, "not-the-conductor")])
        self.assertEqual([], self.calls)

    def test_a_tampered_body_is_refused(self):
        self.stub_handlers()
        daemon, _lines = self.logging_runner()
        ev = self.ext_event("project-evict-requested")
        ev["proj"]["name"] = "n2"                         # changed after signing
        self.assertIs(True, daemon.handle_event(ev))
        self.assertEqual([], self.calls)
        self.assertEqual(1, daemon.signature_refusals[("project-evict-requested", "bad-signature")])

    def test_a_correctly_signed_line_reaches_its_module(self):
        self.stub_handlers()
        daemon, _lines = self.logging_runner()
        expected = []
        for state, name in (("project-open-requested", "projectops"), ("project-evict-requested", "projectops"),
                            ("session-end-requested", "sessionend")):
            ev = self.ext_event(state)
            self.assertIs(True, daemon.handle_event(ev))
            expected.append((name, daemon, ev))
        self.assertEqual(expected, self.calls)

    def test_an_unsigned_line_does_not_even_import_the_module(self):
        daemon, _lines = self.logging_runner()
        with mock.patch.object(runner_mod, "_ext_module") as ext:
            self.assertIs(True, daemon.handle_event(self.ext_event("session-end-requested", sign=False)))
        ext.assert_not_called()

    def test_another_runners_line_costs_no_signature_check_and_reaches_nothing(self):
        self.stub_handlers()
        daemon, _lines = self.logging_runner()
        with mock.patch.object(daemon, "exec_signature_problem", return_value="") as check:
            self.assertIs(False, daemon.handle_event(self.ext_event("project-open-requested", assignee=SOMEONE_ELSE)))
        check.assert_not_called()
        self.assertEqual([], self.calls)

    def test_a_replay_of_a_decided_line_is_dropped_before_any_check(self):
        self.stub_handlers()
        daemon, _lines = self.logging_runner()
        ev = self.ext_event("session-end-requested")
        daemon.mark_seen(ev)
        with mock.patch.object(daemon, "exec_signature_problem", return_value="") as check:
            self.assertIs(True, daemon.handle_event(ev))
        check.assert_not_called()
        self.assertEqual(1, daemon.replays_dropped)
        self.assertEqual([], self.calls)

    def test_without_the_module_a_verified_line_is_still_not_ours(self):
        daemon, _lines = self.logging_runner()
        self.assertIs(False, daemon.handle_event(self.ext_event("project-open-requested")))

    # ----- no exec kind reaches a handler unverified ------------------------

    def test_the_kind_tables_cover_exactly_the_exec_kinds(self):
        ext = [kind for kind, _module in runner_mod.EXT_EXEC_HANDLERS]
        self.assertEqual(len(ext), len(set(ext)))
        self.assertEqual(set(), set(ext) & set(runner_mod.BUILTIN_EXEC_KINDS))
        self.assertEqual(set(remotesig.EXEC_KINDS), set(ext) | set(runner_mod.BUILTIN_EXEC_KINDS))

    def test_every_exec_kind_handle_event_acts_on_goes_through_the_signature_check(self):
        self.stub_handlers()
        daemon, _lines = self.logging_runner()
        for kind in remotesig.EXEC_KINDS:
            if kind == "job-queued":
                ev = events.job_event(kind, "", self.spec_dict(), "q", "conductor")
                ev["job"]["assignee"] = dict(ME)
            elif kind == "job-cancel-requested":
                spec = self.spec_dict()
                daemon.running[spec["job_id"]] = {"pid": 0}       # a job held here: the cancel could stop something
                ev = events.job_event(kind, spec["job_id"], {"job_id": spec["job_id"]}, "c", "conductor")
            elif kind == "session-requested":
                ev = events.base("x/s", kind, msg="m", source="conductor")
                ev["sess"] = {"name": "s1", "assignee": dict(ME)}
            else:
                ev = self.ext_event(kind, sign=False)
            with mock.patch.object(daemon, "exec_signature_problem", return_value="unsigned") as check, \
                    mock.patch.object(daemon, "cancel_running") as kill:
                daemon.handle_event(ev)
            self.assertTrue(check.called, "%s reached handle_event's handler without a signature check" % kind)
            self.assertIs(ev, check.call_args[0][0])
            kill.assert_not_called()
            daemon.running.clear()
        self.assertEqual([], self.calls)

    def test_only_dispatch_ext_calls_an_extension_handler(self):
        """Static: the runner calls a module's `handle` in exactly one place, `_dispatch_ext`."""
        with open(runner_mod.__file__, encoding="utf-8") as f:
            source = f.read()
        self.assertEqual(1, len(re.findall(r"\.handle\(self, ev\)", source)))
        body = source.split("def _dispatch_ext(", 1)[1].split("\n    def ", 1)[0]
        self.assertIn("module.handle(self, ev)", body)
        self.assertLess(body.index("exec_signature_problem(ev)"), body.index("_ext_module(module_name)"))

    # ----- a raising extension cannot stall the bus --------------------------

    def test_a_raising_handler_decides_its_line_and_the_batch_goes_on(self):
        def boom(_runner, _ev):
            raise RuntimeError("payload text that must not be logged")
        self.stub("projectops", handle=boom)
        self.stub("sessionend", handle=self.recorder("sessionend"))
        repo, sha = self.make_repo()
        self.assertTrue(bus.append(self.ext_event("project-open-requested")))
        spec = self.spec_dict(repo=repo, ref=sha, needs=["C3_NOT_HELD"])
        self.queue(spec)
        self.assertTrue(bus.append(self.ext_event("session-end-requested")))
        size = self.bus_size()                            # this runner's own refusal lands on the same bus
        daemon, lines = self.logging_runner()
        report = daemon.tick()
        self.assertEqual(3, report["handled"])
        self.assertEqual(size, self.cursor(daemon), "the cursor must move past the raising line")
        self.assertIn("job-refused", self.states_for(spec["job_id"]))
        self.assertEqual(["sessionend"], [c[0] for c in self.calls])
        raised = [line for line in lines if "raised" in line]
        self.assertEqual(["projectops handle raised RuntimeError: project-open-requested line decided, not acted on"],
                         raised)
        self.assertFalse(any("payload text" in line for line in lines))
        self.assertEqual(0, daemon.tick()["handled"], "nothing is replayed")
        self.assertEqual(["sessionend"], [c[0] for c in self.calls])

    def test_a_present_but_broken_module_does_not_stall_the_bus(self):
        package = os.path.join(self.tmp, "ext")
        os.makedirs(package)
        with open(os.path.join(package, "projectops.py"), "w", encoding="utf-8") as f:
            f.write("import no_such_dependency_c3\n")
        sys.modules.pop("galaxybrain.projectops", None)            # make it importable, from the extra path
        self.stub("sessionend", handle=self.recorder("sessionend"))
        for _ in range(2):
            self.assertTrue(bus.append(self.ext_event("project-open-requested")))
        self.assertTrue(bus.append(self.ext_event("session-end-requested")))
        daemon, lines = self.logging_runner()
        with mock.patch.object(galaxybrain, "__path__", [package] + list(galaxybrain.__path__)):
            importlib.invalidate_caches()
            report = daemon.tick()
        self.assertEqual(3, report["handled"])
        self.assertEqual(self.bus_size(), self.cursor(daemon))
        self.assertEqual(["sessionend"], [c[0] for c in self.calls])
        broken = [line for line in lines if "could not be imported" in line]
        self.assertEqual(["projectops could not be imported (ModuleNotFoundError): project-open-requested line decided, "
                          "not acted on"], broken, "logged once per tick")

    def test_built_in_kinds_keep_stop_and_replay(self):
        """Unchanged for job-queued: an exception out of its handler stops the batch and the cursor stays put."""
        self.queue(self.spec_dict())
        daemon, _lines = self.logging_runner()
        with mock.patch.object(daemon, "handle_queued", side_effect=RuntimeError("x")):
            self.assertEqual(0, daemon.tick()["handled"])
        self.assertEqual(0, self.cursor(daemon))

    # ----- R1: freshness, room, and the dispatcher's mark -----------------------

    def test_the_same_signed_line_twice_in_one_batch_is_acted_on_once(self):
        self.stub_handlers()
        ev = self.ext_event("project-open-requested")
        self.assertTrue(bus.append(ev))
        self.assertTrue(bus.append(ev))
        daemon, _lines = self.logging_runner()
        report = daemon.tick()
        self.assertEqual(2, report["handled"])
        self.assertEqual(["projectops"], [c[0] for c in self.calls])
        self.assertEqual(1, daemon.replays_dropped)
        self.assertEqual(self.bus_size(), self.cursor(daemon), "the cursor moves past both copies")

    def test_the_same_signed_line_in_two_ticks_is_acted_on_once(self):
        self.stub_handlers()
        ev = self.ext_event("session-end-requested")
        self.assertTrue(bus.append(ev))
        daemon, _lines = self.logging_runner()
        self.assertEqual(1, daemon.tick()["handled"])
        self.assertTrue(bus.append(ev))
        self.assertEqual(1, daemon.tick()["handled"])
        self.assertEqual(["sessionend"], [c[0] for c in self.calls])
        self.assertEqual(1, daemon.replays_dropped)
        again, _ = self.logging_runner()                  # a restarted daemon: the seen-set is on disk
        self.assertIs(True, again.handle_event(ev))
        self.assertEqual(1, again.replays_dropped)
        self.assertEqual(1, len(self.calls))

    def test_a_handler_that_does_not_mark_still_gets_its_replay_refused(self):
        self.stub_handlers()                              # the recorder never calls mark_seen
        daemon, _lines = self.logging_runner()
        ev = self.ext_event("project-evict-requested")
        self.assertNotIn(remotesig.exec_seen_key(ev), daemon.exec_seen())
        self.assertIs(True, daemon.handle_event(ev))
        self.assertIn(remotesig.exec_seen_key(ev), daemon.exec_seen(), "the dispatcher marked it")
        self.assertIs(True, daemon.handle_event(ev))
        self.assertEqual(1, len(self.calls))
        self.assertEqual(1, daemon.replays_dropped)

    def test_a_handler_returning_false_is_marked_too(self):
        self.stub("projectops", handle=self.recorder("projectops", result=False))
        daemon, _lines = self.logging_runner()
        ev = self.ext_event("project-open-requested")
        self.assertIs(False, daemon.handle_event(ev))
        self.assertIs(True, daemon.handle_event(ev))
        self.assertEqual(1, len(self.calls))

    def test_a_raising_handler_still_marks_its_line_and_a_replay_is_refused(self):
        def boom(runner, ev):
            self.calls.append(("boom", runner, ev))
            raise RuntimeError("x")
        self.stub("sessionend", handle=boom)
        daemon, _lines = self.logging_runner()
        ev = self.ext_event("session-end-requested")
        self.assertIs(True, daemon.handle_event(ev))
        self.assertIn(remotesig.exec_seen_key(ev), daemon.exec_seen())
        self.assertIs(True, daemon.handle_event(ev))
        self.assertEqual(1, len(self.calls))
        self.assertEqual(1, daemon.replays_dropped)

    def test_a_mark_that_raises_is_logged_and_the_line_is_still_decided(self):
        self.stub_handlers()
        daemon, lines = self.logging_runner()
        with mock.patch.object(daemon, "mark_seen", side_effect=RuntimeError("disk")):
            self.assertIs(True, daemon.handle_event(self.ext_event("project-open-requested")))
        self.assertEqual(1, len(self.calls))
        self.assertIn("ALARM: marking a decided project-open-requested seen raised RuntimeError", lines)

    def test_a_stale_signed_line_is_refused_and_the_module_not_imported(self):
        daemon, lines = self.logging_runner()
        old = int(time.time()) - remotesig.EXEC_MAX_AGE_S - 60
        future = int(time.time()) + remotesig.EXEC_MAX_FUTURE_S + 60
        for ts in (old, future):
            ev = self.ext_event("session-end-requested", ts=ts)
            self.assertEqual("", daemon.exec_signature_problem(ev), "a genuine signature, only the time is wrong")
            with mock.patch.object(runner_mod, "_ext_module") as ext:
                self.assertIs(True, daemon.handle_event(ev))
            ext.assert_not_called()
            self.assertNotIn(remotesig.exec_seen_key(ev), daemon.exec_seen(), "a stale line is not marked")
        self.assertEqual(2, daemon.signature_refusals[("session-end-requested", remotesig.STALE_SIGNATURE)])
        self.assertEqual(1, len([line for line in lines if "(stale-signature)" in line]), "rate-limited")

    def test_a_stale_signed_line_never_reaches_a_present_handler(self):
        self.stub_handlers()
        daemon, _lines = self.logging_runner()
        ev = self.ext_event("project-open-requested", ts=int(time.time()) - 3600)
        self.assertIs(True, daemon.handle_event(ev))
        self.assertEqual([], self.calls)

    def test_a_full_seen_set_refuses_and_calls_nothing(self):
        self.stub_handlers()
        daemon, lines = self.logging_runner()
        ev = self.ext_event("project-open-requested")
        with mock.patch.object(remotesig.ExecSeen, "has_room", return_value=False), \
                mock.patch.object(runner_mod, "_ext_module") as ext:
            self.assertIs(True, daemon.handle_event(ev))
        ext.assert_not_called()
        self.assertEqual([], self.calls)
        self.assertNotIn(remotesig.exec_seen_key(ev), daemon.exec_seen(), "refused, not decided: a later copy may run")
        self.assertEqual(1, daemon.signature_refusals[("project-open-requested", remotesig.SEEN_SET_FULL)])
        self.assertTrue(any(line.startswith("ALARM:") and remotesig.SEEN_SET_FULL in line for line in lines), lines)
        self.assertIs(True, daemon.handle_event(ev), "room again: the same line now runs")
        self.assertEqual(1, len(self.calls))

    def test_the_order_in_dispatch_ext(self):
        """Static: replay, signature, freshness, room, import, call, then the mark in a finally."""
        with open(runner_mod.__file__, encoding="utf-8") as f:
            body = f.read().split("def _dispatch_ext(", 1)[1].split("\n    def ", 1)[0]
        code = body.split('"""', 2)[2]
        marks = ["in seen:", "exec_signature_problem(ev)", "exec_freshness(ev)", "has_room()",
                 "_ext_module(module_name)", "module.handle(self, ev)", "finally:", "self.mark_seen(ev)"]
        at = [code.index(m) for m in marks]
        self.assertEqual(sorted(at), at)
        self.assertEqual(1, code.count("mark_seen("), "marked once, after the call, never before it")

    # ----- tick hooks ---------------------------------------------------------

    def test_a_raising_tick_hook_does_not_stop_the_same_tick_fetching_and_handling_the_bus(self):
        def boom(_runner):
            raise RuntimeError("hook")
        self.stub("lanefacts", tick=boom)
        self.stub("housekeeping", tick=boom)
        self.stub("sessionend", handle=self.recorder("sessionend"))
        ev = self.ext_event("session-end-requested")
        self.assertTrue(bus.append(ev))
        daemon, lines = self.logging_runner()
        report = daemon.tick()
        self.assertEqual("", report["fetch_error"])
        self.assertEqual(1, report["handled"])
        self.assertEqual([("sessionend", daemon, ev["sig"])], [(c[0], c[1], c[2]["sig"]) for c in self.calls])
        self.assertEqual(["lanefacts tick failed: RuntimeError", "housekeeping tick failed: RuntimeError"],
                         [line for line in lines if "tick failed" in line])

    def test_verified_exec(self):
        daemon, _lines = self.logging_runner()
        self.assertTrue(daemon.verified_exec(self.ext_event("project-open-requested")))
        self.assertFalse(daemon.verified_exec(self.ext_event("project-open-requested", sign=False)))
        self.assertFalse(daemon.verified_exec(self.ext_event("session-end-requested", ts=int(time.time()) - 3600)),
                         "a stale line is not verified")
        signed_other = events.base("x/y", "job-done", msg="m", source="conductor")
        signed_other["job"] = {"job_id": "j"}
        self.assertEqual("", remotesig.sign_exec(signed_other))
        self.assertFalse(daemon.verified_exec(signed_other), "only exec kinds")
        self.assertFalse(daemon.verified_exec(None))
        self.assertFalse(daemon.verified_exec(["not", "a", "dict"]))

    def test_verified_exec_events_yields_only_verified_lines_addressed_here(self):
        daemon, _lines = self.logging_runner()
        good = self.ext_event("project-open-requested")
        lines = [good, self.ext_event("project-open-requested", assignee=SOMEONE_ELSE),
                 self.ext_event("session-end-requested", sign=False), events.base("x/z", "job-done", source="c")]
        text = "".join(bus.json.dumps(ev) + "\n" for ev in lines) + "not json\n\n"
        real = daemon.exec_signature_problem
        with mock.patch.object(daemon, "exec_signature_problem", side_effect=real) as check:
            found = list(daemon.verified_exec_events(text))
        self.assertEqual([good["sig"]], [ev["sig"] for ev in found])
        self.assertEqual(2, check.call_count, "another runner's line costs no ssh-keygen")
        everyone = list(daemon.verified_exec_events(text, addressed=False))
        self.assertEqual(2, len(everyone))


class RealSessionEndCompat(ExtFixtures):
    """R1 COMPATIBILITY: the lanes epic's real `sessionend.py` checks the runner's seen-set first and marks before it acts.
    The dispatcher marks only AFTER the call, so the real handler still acts once, and a replay is still refused.

    The module is read from the lanes epic's branch with `git show` into a temp dir and loaded as
    `galaxybrain.sessionend` for this test only (never committed here); skipped when that ref is not available. Its
    session-ending side effect (`sessions.end`) is stubbed.
    """

    REF = "origin/epic/lanes:galaxy-brain/galaxybrain/sessionend.py"

    def load_real_sessionend(self):
        repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        try:
            source = subprocess.run(["git", "show", self.REF], cwd=repo, capture_output=True, check=True,
                                    timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            self.skipTest("the lanes epic's sessionend.py is not available here")
        path = os.path.join(self.tmp, "lanes-ext", "sessionend.py")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as f:
            f.write(source)
        spec = importlib.util.spec_from_file_location("galaxybrain.sessionend", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["galaxybrain.sessionend"] = module        # setUp's patch.dict restores it
        spec.loader.exec_module(module)
        ended = []
        module.sessions_mod = types.SimpleNamespace(
            end=lambda name, reason: ended.append((name, reason)),
            SessionError=type("SessionError", (Exception,), {}))
        return module, ended

    def test_the_real_handler_acts_once_and_its_replay_is_refused(self):
        module, ended = self.load_real_sessionend()
        ev = module.request_end("s1", tr.RUNNER, "requested", inventory={tr.FP: {"name": tr.RUNNER}})
        self.assertTrue(bus.append(ev))                    # the same signed line twice on the bus
        daemon, lines = self.logging_runner()
        real_handle = module.handle
        with mock.patch.object(module, "handle", side_effect=real_handle) as handle, \
                mock.patch.object(daemon, "mark_seen", wraps=daemon.mark_seen) as mark:
            report = daemon.tick()
            self.assertEqual(2, report["handled"])
            self.assertEqual([("s1", "requested")], ended, "acted on exactly once")
            self.assertEqual(1, handle.call_count, "the replay never reached the module")
            self.assertEqual(2, mark.call_count, "the handler's own mark, then the dispatcher's")
            self.assertEqual(1, daemon.replays_dropped)
            self.assertIs(True, daemon.handle_event(ev))     # a later tick's copy
            self.assertEqual(1, len(ended))
        self.assertFalse(any("raised" in line for line in lines), lines)
        self.assertEqual(self.bus_size(), self.cursor(daemon))


class HookModulesUseTheVerifiedWayIn(unittest.TestCase):
    """STATIC GUARD (C3). Passes vacuously while the modules are absent; bites when they merge.

    * A tick hook (runner.TICK_HOOKS) gets the whole runner, so nothing at runtime stops it acting on an exec line it read
      itself: one that names any remotesig.EXEC_KINDS member must use `verified_exec` / `verified_exec_events`.
    * An extension request handler is only called through `_dispatch_ext`, which verified the line already; it must still
      check the signature itself (`exec_signature_problem` or `verified_exec`), so it stays safe if it is ever called
      from somewhere else.
    """

    def source(self, name):
        path = os.path.join(os.path.dirname(galaxybrain.__file__), name + ".py")
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as f:
            return f.read()

    @staticmethod
    def names_an_exec_kind(text):
        return any(('"%s"' % kind) in text or ("'%s'" % kind) in text for kind in remotesig.EXEC_KINDS)

    def test_tick_hooks_act_on_exec_kinds_only_through_verified_exec(self):
        for name in runner_mod.TICK_HOOKS:
            text = self.source(name)
            if text is None or not self.names_an_exec_kind(text):
                continue
            self.assertIn("verified_exec", text,
                          "%s names an exec kind but does not use Runner.verified_exec / verified_exec_events" % name)

    def test_extension_handlers_check_the_signature_themselves_too(self):
        for name in sorted(set(module for _kind, module in runner_mod.EXT_EXEC_HANDLERS)):
            text = self.source(name)
            if text is None:
                continue
            self.assertTrue("exec_signature_problem" in text or "verified_exec" in text,
                            "%s handles an exec kind without checking its signature" % name)


if __name__ == "__main__":
    unittest.main()
