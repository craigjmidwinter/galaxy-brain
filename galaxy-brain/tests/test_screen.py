"""GET /api/sessions/<name>/screen — the rendered screen of a gb session (rubric H2).

The security review of the design (REVIEW-brainstem-design-H2-remote-screen-2026-11-28) set six
conditions; this file checks the four that live in gbd, each by name:

* C1 visible screen only — `capture_screen` hands capture-pane no `-S`/`-E`, and against a real
  tmux (private server) a line that scrolled off the top is not in the answer;
* C2 escapes filtered server-side — `screen.sanitize` keeps SGR and `\\n`/`\\t` only;
* C3 no target injection — the name is validated and looked up, the pane comes from tmux's
  answer for the record's exact name and must match the record's identity, and argv is a list;
* C4 rate limits — one capture per client per session per second, ten per second per daemon,
  two in flight, all answered 429 with `retry_after`; plus the 256 KiB cap.

N1's counters in `/api/health` are checked too. Nothing here touches a real tmux server other
than a private one started with `-L fabtest-screen-<pid>-<n> -f /dev/null`, under the same
three guards as tests/test_sessions.py. Every test writes only inside a `mkdtemp()`.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest

import galaxybrain
from galaxybrain import api, events, screen, sessions, transport

try:
    from tests import _tmux_private
except ImportError:      # tests/ itself is the top level and the repo root is not on sys.path
    import _tmux_private

from tests.test_api import (ApiTestCase, LOCAL_RUNNER_FP, LOCAL_RUNNER_NAME,
                            LOCAL_RUNNER_SECRET, RUNNER_FP, provision_local_credential,
                            raw_request)

HAVE_TMUX = shutil.which("tmux") is not None
PREFIX = "fabtest-"
ESC = "\x1b"


# ============================================================================
# C2: the escape filter
# ============================================================================


class Sanitize(unittest.TestCase):
    def test_bidi_and_format_controls_are_stripped_but_zwj_kept(self):
        # review N2: text nodes stop script, not display spoofing
        raw = "a\u202eb\u2066c\u2069d\u200ee\u200ff\u00adg\ufeffh \U0001F468\u200d\U0001F469"
        self.assertEqual("abcdefgh \U0001F468\u200d\U0001F469", screen.sanitize(raw))

    def test_sgr_colour_is_kept_byte_for_byte(self):
        for sgr in (ESC + "[0m", ESC + "[1;31m", ESC + "[38;5;208m", ESC + "[38:2::10:20:30m",
                    ESC + "[m"):
            self.assertEqual("a" + sgr + "b", screen.sanitize("a" + sgr + "b"), repr(sgr))

    def test_newline_and_tab_survive(self):
        self.assertEqual("a\tb\nc\n", screen.sanitize("a\tb\nc\n"))

    def test_osc_8_hyperlinks_52_clipboard_and_titles_are_removed(self):
        cases = (
            ESC + "]8;;https://example.invalid/x" + ESC + "\\link" + ESC + "]8;;" + ESC + "\\",
            ESC + "]52;c;c2VjcmV0" + "\x07",
            ESC + "]52;c;c2VjcmV0" + ESC + "\\",
            ESC + "]0;window title\x07",
            ESC + "]2;title" + ESC + "\\",
            "\x9d52;c;c2VjcmV0\x07",                   # 8-bit OSC
        )
        for raw in cases:
            out = screen.sanitize("<" + raw + ">")
            self.assertNotIn(ESC, out, repr(raw))
            self.assertNotIn("c2VjcmV0", out, repr(raw))
            self.assertNotIn("example.invalid", out, repr(raw))
            self.assertNotIn("title", out, repr(raw))
        self.assertEqual("<link>", screen.sanitize("<" + cases[0] + ">"))

    def test_dcs_and_tmux_passthrough_are_removed(self):
        passthrough = ESC + "Ptmux;" + ESC + ESC + "]52;c;c2VjcmV0\x07" + ESC + "\\"
        for raw in (ESC + "P1$r0m" + ESC + "\\", passthrough, ESC + "_apc" + ESC + "\\",
                    ESC + "^pm" + ESC + "\\", ESC + "Xsos" + ESC + "\\",
                    "\x90dcs\x9c"):
            out = screen.sanitize("[" + raw + "]")
            self.assertNotIn(ESC, out, repr(raw))
            self.assertNotIn("c2VjcmV0", out, repr(raw))

    def test_every_non_sgr_csi_is_removed(self):
        for raw in (ESC + "[2J", ESC + "[5;10H", ESC + "[?25l", ESC + "[?1049h", ESC + "[K",
                    ESC + "[3A", ESC + "[6n", ESC + "[>c", ESC + "[1 q", ESC + "[1$m",
                    "\x9b2J", "\x9b31m"):
            self.assertEqual("xy", screen.sanitize("x" + raw + "y"), repr(raw))

    def test_two_byte_escapes_and_a_lone_esc_are_removed(self):
        for raw in (ESC + "7", ESC + "8", ESC + "c", ESC + "(B", ESC + "="):
            self.assertEqual("xy", screen.sanitize("x" + raw + "y"), repr(raw))
        # A lone ESC: at the end, or before a byte that cannot finish an escape.
        self.assertEqual("x", screen.sanitize("x" + ESC))
        self.assertEqual("x\ny", screen.sanitize("x" + ESC + "\ny"))

    def test_c0_and_c1_controls_except_newline_and_tab_are_removed(self):
        # One at a time: an 8-bit OSC/DCS introducer swallows what follows until its
        # terminator, which is the safe direction and is tested above.
        for c in [c for c in range(0, 32) if c not in (9, 10, 27)] + [0x7f] + \
                list(range(0x80, 0xa0)):
            out = screen.sanitize("a" + chr(c) + "\n")
            self.assertTrue(out in ("a\n", "a"), (hex(c), out))
            self.assertNotIn(chr(c), out, hex(c))
        self.assertEqual("a\nb", screen.sanitize("a\r\nb"))

    def test_an_oversized_sgr_is_not_colour(self):
        self.assertEqual("xy", screen.sanitize("x" + ESC + "[" + "1;" * 40 + "m" + "y"))

    def test_html_is_left_as_text_for_the_client_to_escape(self):
        # The server's job is escapes; the cockpit renders text nodes. A tag is just text here.
        self.assertEqual("<script>x</script>", screen.sanitize("<script>x</script>"))

    def test_no_escape_other_than_sgr_survives_a_random_soup(self):
        import random
        rng = random.Random(20261128)
        alphabet = [ESC, "[", "]", "P", "\\", "\x07", "m", ";", "1", "3", "H", "\x9b", "\x9d",
                    "\x9c", "a", "\n", "\r", "\x00"]
        for _ in range(500):
            raw = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
            out = screen.sanitize(raw)
            residue = screen._SGR_SPLIT.sub("", out)
            self.assertNotIn(ESC, residue, repr(raw))
            for ch in residue:
                self.assertTrue(ch in "\n\t" or (ord(ch) >= 32 and not 0x7f <= ord(ch) <= 0x9f),
                                repr((raw, out)))


class CapJsonBytes(unittest.TestCase):
    def test_under_the_cap_is_unchanged(self):
        self.assertEqual(("abc\n", False), screen.cap_json_bytes("abc\n", 100))

    def test_over_the_cap_is_cut_to_at_most_the_cap_on_the_wire(self):
        text = (ESC + "[31m" + "é" * 50 + ESC + "[0m\n") * 50
        out, cut = screen.cap_json_bytes(text, 1000)
        self.assertTrue(cut)
        self.assertLessEqual(len(json.dumps(out, ensure_ascii=False).encode("utf-8")) - 2, 1000)
        self.assertTrue(text.startswith(out))

    def test_an_sgr_is_never_split(self):
        text = "ab" + ESC + "[38;5;208m" + "c"
        for limit in range(0, 30):
            out, _cut = screen.cap_json_bytes(text, limit)
            self.assertEqual(out, screen.sanitize(out), (limit, out))
            self.assertFalse(out.endswith(ESC), limit)

    def test_the_default_is_256_kib(self):
        self.assertEqual(256 * 1024, screen.SCREEN_MAX_BYTES)
        out, cut = screen.cap_json_bytes("x" * (300 * 1024))
        self.assertTrue(cut)
        self.assertEqual(256 * 1024, len(out))


# ============================================================================
# C4: the gate
# ============================================================================


class Clock(object):
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Gate(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.gate = screen.ScreenGate(clock=self.clock)

    def take(self, client="c", session="s"):
        ok, retry, scope = self.gate.admit(client, session)
        if ok:
            self.gate.release(client)
        return ok, retry, scope

    def test_one_per_client_per_session_per_second(self):
        self.assertTrue(self.take()[0])
        ok, retry, scope = self.take()
        self.assertFalse(ok)
        self.assertEqual("client", scope)
        self.assertGreater(retry, 0)
        self.assertLessEqual(retry, 1.0)
        self.assertTrue(self.take("c", "other")[0])
        self.assertTrue(self.take("d", "s")[0])
        self.clock.t += 1.0
        self.assertTrue(self.take()[0])

    def test_a_refusal_does_not_move_the_clients_clock(self):
        self.assertTrue(self.take()[0])
        self.clock.t += 0.6
        self.assertFalse(self.take()[0])
        self.clock.t += 0.4
        self.assertTrue(self.take()[0])

    def test_at_most_ten_captures_a_second_daemon_wide(self):
        for i in range(10):
            self.assertTrue(self.take("c%d" % i)[0], i)
        ok, retry, scope = self.take("c99")
        self.assertEqual((False, "global"), (ok, scope))
        self.assertGreater(retry, 0)
        self.clock.t += 1.0
        self.assertTrue(self.take("c99")[0])

    def test_at_most_two_in_flight(self):
        self.assertTrue(self.gate.admit("a", "s")[0])
        self.assertTrue(self.gate.admit("b", "s")[0])
        ok, retry, scope = self.gate.admit("c", "s")
        self.assertEqual((False, "inflight"), (ok, scope))
        self.assertGreater(retry, 0)
        self.gate.release("a")
        self.assertTrue(self.gate.admit("c", "s")[0])

    def test_counters_are_counts_only(self):
        self.take("peer:alpha")
        self.take("peer:alpha")
        ok, _r, _s = self.gate.admit("peer:beta", "s")
        self.gate.release("peer:beta", ok=False)
        c = self.gate.counters()
        self.assertEqual(1, c["served"])
        self.assertEqual(1, c["refused"])
        self.assertEqual(1, c["failed"])
        self.assertEqual({"peer:alpha": 1}, c["by_peer"])
        self.assertNotIn("s", json.dumps(c["by_peer"]).replace("peer:alpha", ""))


# ============================================================================
# C1 + C3: capture_screen, against a scripted tmux
# ============================================================================


class _StateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-screen-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS", "GB_TMUX_SOCKET",
                "FABRIC_TMUX_SOCKET", "GB_SESSION_BACKEND", "CC_COCKPIT_STATE", "TMUX_TMPDIR",
                "TMUX")
        saved = dict((k, os.environ.get(k)) for k in keys)

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)
        for k in ("GB_STATE", "FABRIC_STATE"):
            os.environ[k] = os.path.join(self.tmp, "state")
        for k in ("GB_BUS", "FABRIC_BUS"):
            os.environ[k] = os.path.join(self.tmp, "bus.jsonl")
        for k in ("CC_COCKPIT_STATE", "TMUX", "GB_TMUX_SOCKET", "FABRIC_TMUX_SOCKET"):
            os.environ.pop(k, None)
        os.environ["GB_SESSION_BACKEND"] = "tmux"

    def record(self, name, **extra):
        rec = {"name": name, "runner": "fabtest-runner", "kind": "pinned", "tmux": name,
               "backend": "tmux", "tmux_created": "1786979563", "tmux_socket": "",
               "command": [], "cwd": "", "labels": {}, "needs": [], "spec_sha256": "",
               "created": 1786979563, "subject": events.session_subject("fabtest-runner", name),
               "ended_at": 0, "reason": ""}
        rec.update(extra)
        sessions._write_record(rec)
        return rec


class ScriptedCapture(_StateCase):
    def setUp(self):
        _StateCase.setUp(self)
        self.calls = []
        self.panes = "%7 fabtest-a 1786979563 120 40\n"
        self.screen = "hello " + ESC + "[31mred" + ESC + "[0m" + ESC + "]52;c;c2VjcmV0\x07" + \
            ESC + "[5;5H\n"
        saved_tmux, saved_req = sessions._tmux, sessions._require_tmux
        sessions._tmux = self.fake_tmux
        sessions._require_tmux = lambda what: None
        self.addCleanup(setattr, sessions, "_tmux", saved_tmux)
        self.addCleanup(setattr, sessions, "_require_tmux", saved_req)

    def fake_tmux(self, args, timeout=None):
        self.assertIsInstance(args, list, "tmux argv must be a list, never a shell string")
        self.calls.append(list(args))
        if args[0] == "list-panes":
            return 0, self.panes, ""
        if args[0] == "capture-pane":
            return 0, self.screen, ""
        return 1, "", "unexpected"

    def test_the_answer_is_filtered_and_sized(self):
        self.record("fabtest-a", tmux_pane="%7")
        shot = sessions.capture_screen("fabtest-a")
        self.assertEqual("hello " + ESC + "[31mred" + ESC + "[0m\n", shot["text"])
        self.assertEqual((120, 40), (shot["cols"], shot["rows"]))
        self.assertFalse(shot["truncated"])
        self.assertEqual(len(shot["text"].encode("utf-8")), shot["bytes"])

    def test_c1_capture_pane_is_the_visible_screen_only(self):
        self.record("fabtest-a")
        sessions.capture_screen("fabtest-a")
        cap = [c for c in self.calls if c[0] == "capture-pane"]
        self.assertEqual([["capture-pane", "-p", "-e", "-N", "-t", "%7"]], cap)
        for flag in ("-S", "-E", "-J", "-a"):
            self.assertNotIn(flag, cap[0])

    def test_c3_the_lookup_uses_the_exact_match_target(self):
        self.record("fabtest-a")
        sessions.capture_screen("fabtest-a")
        lookup = self.calls[0]
        self.assertEqual("list-panes", lookup[0])
        self.assertIn("=fabtest-a", lookup)

    def test_c3_bad_names_never_reach_tmux(self):
        for bad in ("../x", "a;b", "=fabtest-a", "%7", "a:b", "a.b", "", "x" * 65, "-t"):
            self.assertRaises(sessions.NoSuchSession, sessions.capture_screen, bad)
        self.assertEqual([], self.calls)

    def test_c3_an_unknown_name_never_reaches_tmux(self):
        self.assertRaises(sessions.NoSuchSession, sessions.capture_screen, "fabtest-none")
        self.assertEqual([], self.calls)
        self.assertFalse(sessions.has_record("fabtest-none"))
        self.assertFalse(sessions.has_record("../etc"))

    def test_c3_a_recycled_name_is_no_pane(self):
        self.record("fabtest-a", tmux_created="1")
        self.assertRaises(sessions.NoPane, sessions.capture_screen, "fabtest-a")
        self.assertEqual([], [c for c in self.calls if c[0] == "capture-pane"])

    def test_c3_a_pane_other_than_the_recorded_one_is_no_pane(self):
        self.record("fabtest-a", tmux_pane="%3")
        self.assertRaises(sessions.NoPane, sessions.capture_screen, "fabtest-a")
        self.assertEqual([], [c for c in self.calls if c[0] == "capture-pane"])

    def test_c3_an_unusable_pane_id_is_never_a_target(self):
        self.panes = "-a fabtest-a 1786979563 80 24\n"
        self.record("fabtest-a")
        self.assertRaises(sessions.NoPane, sessions.capture_screen, "fabtest-a")
        self.assertEqual([], [c for c in self.calls if c[0] == "capture-pane"])

    def test_no_live_pane_is_no_pane(self):
        self.panes = ""
        self.record("fabtest-a")
        self.assertRaises(sessions.NoPane, sessions.capture_screen, "fabtest-a")

    def test_an_empty_capture_is_an_error_never_an_empty_answer(self):
        self.screen = ESC + "]0;only a title\x07"
        self.record("fabtest-a")
        self.assertRaises(sessions.SessionError, sessions.capture_screen, "fabtest-a")

    def test_a_wezterm_session_is_backend_unavailable(self):
        self.record("fabtest-w", backend="wezterm")
        self.assertRaises(sessions.SessionBackendMissing, sessions.capture_screen, "fabtest-w")
        self.assertEqual([], self.calls)


# ============================================================================
# The route, over a live socket
# ============================================================================


class FakeScreenSessions(object):
    """A sessions module with only what the screen route calls."""

    def __init__(self):
        self.raise_ = None
        self.calls = []

    def list_sessions(self):
        return []

    def has_record(self, name):
        return name in ("orchard", "nopane", "wedged")

    def capture_screen(self, name):
        self.calls.append(name)
        if name == "nopane":
            raise sessions.NoPane("session nopane has no live pane")
        if name == "wedged":
            raise sessions.TmuxMissing("could not execute '/secret/path/tmux'")
        if self.raise_ is not None:
            raise self.raise_
        return {"name": name, "cols": 80, "rows": 24, "captured_at": 1786979563,
                "text": "MARKER " + ESC + "[32mok" + ESC + "[0m\n", "truncated": False,
                "bytes": 20}


class ScreenRoute(ApiTestCase):
    def setUp(self):
        ApiTestCase.setUp(self)
        self.fake = FakeScreenSessions()
        module = types.ModuleType("galaxybrain.sessions")
        for attr in ("list_sessions", "has_record", "capture_screen"):
            setattr(module, attr, getattr(self.fake, attr))
        saved_module = sys.modules.get("galaxybrain.sessions")
        saved_attr = getattr(galaxybrain, "sessions", None)
        sys.modules["galaxybrain.sessions"] = module
        galaxybrain.sessions = module

        def restore():
            if saved_module is None:
                sys.modules.pop("galaxybrain.sessions", None)
            else:
                sys.modules["galaxybrain.sessions"] = saved_module
            if saved_attr is None:
                try:
                    delattr(galaxybrain, "sessions")
                except AttributeError:
                    pass
            else:
                galaxybrain.sessions = saved_attr
        self.addCleanup(restore)
        saved_gate = screen.GATE
        screen.GATE = screen.ScreenGate()
        self.addCleanup(setattr, screen, "GATE", saved_gate)
        _ctx, self.host, self.port = self.start(api.Context(name="testrunner",
                                                            fingerprint=RUNNER_FP,
                                                            bind="127.0.0.1"))

    def get(self, path, headers=None, **kw):
        status, hdrs, body = raw_request(self.host, self.port, "GET", path, headers, **kw)
        try:
            payload = json.loads(body) if body else None
        except ValueError:
            payload = body
        return status, hdrs, payload

    def test_200_carries_the_screen_and_says_what_it_is(self):
        status, _h, body = self.get("/api/sessions/orchard/screen")
        self.assertEqual(200, status, body)
        self.assertEqual("orchard", body["name"])
        self.assertIn("MARKER", body["text"])
        self.assertEqual((80, 24), (body["cols"], body["rows"]))
        self.assertEqual("read-only", body["mode"])
        self.assertIs(False, body["scrollback"])

    def test_it_is_not_attach_and_emits_nothing(self):
        self.get("/api/sessions/orchard/screen")
        states = [e.get("state") for e in self.bus_lines() if e]
        self.assertNotIn("session-attached", states)
        self.assertNotIn("session-detached", states)

    def test_unknown_session_is_404_without_a_capture(self):
        status, _h, body = self.get("/api/sessions/nosuch/screen")
        self.assertEqual(404, status)
        self.assertEqual("no such session", body["error"])
        status, _h, _b = self.get("/api/sessions/..%2Fetc/screen")
        self.assertEqual(404, status)
        self.assertEqual([], self.fake.calls)

    def test_no_pane_is_409(self):
        status, _h, body = self.get("/api/sessions/nopane/screen")
        self.assertEqual(409, status)
        self.assertEqual("no-pane", body["code"])

    def test_backend_unavailable_is_503_and_names_no_path(self):
        status, _h, body = self.get("/api/sessions/wedged/screen")
        self.assertEqual(503, status)
        self.assertEqual("backend-unavailable", body["code"])
        self.assertNotIn("/secret/path", json.dumps(body))

    def test_no_sessions_module_is_503(self):
        saved = api.sessions_module
        api.sessions_module = lambda: None
        self.addCleanup(setattr, api, "sessions_module", saved)
        status, _h, body = self.get("/api/sessions/orchard/screen")
        self.assertEqual(503, status)
        self.assertEqual("backend-unavailable", body["code"])

    def test_c4_a_second_read_inside_a_second_is_429_with_retry_after(self):
        self.assertEqual(200, self.get("/api/sessions/orchard/screen")[0])
        status, hdrs, body = self.get("/api/sessions/orchard/screen")
        self.assertEqual(429, status)
        self.assertEqual("client", body["scope"])
        self.assertGreater(body["retry_after"], 0)
        self.assertEqual("1", hdrs.get("retry-after"))
        self.assertEqual(1, len(self.fake.calls), "a refused read must not capture")

    def test_n1_health_counts_reads_without_content(self):
        self.get("/api/sessions/orchard/screen")
        self.get("/api/sessions/orchard/screen")
        _s, _h, health = self.get("/api/health")
        counters = health["screen"]
        self.assertEqual(1, counters["served"])
        self.assertEqual(1, counters["refused"])
        self.assertNotIn("MARKER", json.dumps(counters))
        self.assertNotIn("orchard", json.dumps(counters))
        _s, _h, anon = self.get("/api/health", bare=True)
        self.assertNotIn("screen", anon)

    def test_the_reader_set_is_streams(self):
        route = [r for r in api.ROUTES if r.path == "/api/sessions/<name>/screen"][0]
        self.assertEqual(("GET",), route.methods)
        self.assertTrue(route.legacy, "on the legacy list: /stream already gives that token a superset")
        self.assertIn(route.path, api.LEGACY_PATHS)
        self.assertNotIn(route.path, api.RUNNER_PATHS)
        self.assertNotIn(route.path, api.ANONYMOUS_PATHS)
        self.assertIn(route.path, api.CONTRACT_PATHS)
        self.assertIn("SENSITIVE", route.note)
        self.assertEqual([], api.route_table_problems())

    def test_a_bare_or_unknown_caller_is_401(self):
        self.assertEqual(401, self.get("/api/sessions/orchard/screen", bare=True)[0])
        self.assertEqual(401, self.get("/api/sessions/orchard/screen",
                                       {"Authorization": "Bearer " + "9f" * 32})[0])
        self.assertEqual([], self.fake.calls)

    def test_a_runner_credential_is_403(self):
        provision_local_credential(LOCAL_RUNNER_FP, LOCAL_RUNNER_NAME, LOCAL_RUNNER_SECRET,
                                   role="runner", callee_fp=RUNNER_FP)
        status, _h, _b = self.get("/api/sessions/orchard/screen",
                                  {"Authorization": "Bearer " + LOCAL_RUNNER_SECRET})
        self.assertEqual(403, status)
        self.assertEqual([], self.fake.calls)

    def test_the_legacy_shared_token_reaches_screen_like_stream(self):
        # Security review of H2: the legacy token already reads the whole ring through
        # /stream, so /screen (a subset) is on its list until #4b retires the token.
        value = transport.ensure_token()
        open(transport.legacy_switch_path(), "w").close()
        status, _h, _b = self.get("/api/sessions/orchard/screen",
                                  {"Authorization": "Bearer " + value})
        self.assertNotIn(status, (401, 403))

    def test_every_other_method_is_405(self):
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            status, _h, _b = raw_request(self.host, self.port, method,
                                         "/api/sessions/orchard/screen")
            self.assertEqual(405, status, method)
        self.assertEqual([], self.fake.calls)


# ============================================================================
# C1 against a real tmux, on a private server
# ============================================================================


@unittest.skipUnless(HAVE_TMUX, "tmux is not installed")
class RealTmuxScreen(_StateCase):
    """A real pane on a private tmux server: the screen has the marker a cursor-addressed
    redraw put there, and NOT the lines that scrolled into history (C1), and no OSC (C2)."""

    _n = [0]

    def setUp(self):
        _StateCase.setUp(self)
        RealTmuxScreen._n[0] += 1
        self.label = "fabtest-screen-%d-%d" % (os.getpid(), RealTmuxScreen._n[0])
        os.environ["GB_TMUX_SOCKET"] = self.label
        # One helper for every private server (tests/_tmux_private.py): its dir is /tmp/fmux-*
        # like the others', the server's PID is recorded at the test's new-session, and teardown
        # removes the dir only after the server is confirmed dead.
        self.server = _tmux_private.PrivateServer(self.label, PREFIX)
        self.socket_home = self.server.socket_home
        os.environ["TMUX_TMPDIR"] = self.socket_home
        self.addCleanup(self._kill_private_server)

    def _raw(self, args, check=False):
        return self.server.run(args, check=check)      # always `tmux -L <label>`

    def _kill_private_server(self):
        self.server.teardown()     # the fabtest-only guard, kill-server, then confirmed dead by PID

    @unittest.skipIf(os.name == "nt", "the pane runs a POSIX sh loop (printf, $((...)), sleep); psmux "
                     "on Windows has no sh. The capture rule itself is covered by the fake-tmux tests")
    def test_the_visible_screen_and_nothing_above_it(self):
        name = PREFIX + "tui"
        script = ("i=1; while [ $i -le 200 ]; do printf 'HIST-%04d\\n' $i; i=$((i+1)); done; "
                  "printf '\\033[3;5HMARK-H2\\033]52;c;c2VjcmV0\\007\\033[1;31mRED\\033[0m'; "
                  "sleep 600")
        self._raw(["-f", "/dev/null", "new-session", "-d", "-x", "80", "-y", "24", "-s", name,
                   "--", "sh", "-c", script], check=True)
        _c, out = self._raw(["list-panes", "-s", "-t", "=" + name, "-F",
                             "#{pane_id} #{session_created}"], check=True)
        pane, created = out.split()[:2]
        self.record(name, tmux_created=created, tmux_pane=pane)
        deadline = time.time() + 10
        shot = None
        while time.time() < deadline:
            shot = sessions.capture_screen(name)
            if "MARK-H2" in shot["text"] and "RED" in shot["text"]:
                break
            time.sleep(0.1)
        self.assertIn("MARK-H2", shot["text"])
        self.assertIn("RED", shot["text"])
        self.assertIn(ESC + "[", shot["text"].split("RED")[0], "the colour survives as SGR")
        self.assertNotIn("HIST-0001", shot["text"], "C1: scrollback must never be read")
        self.assertNotIn("c2VjcmV0", shot["text"])
        self.assertEqual((80, 24), (shot["cols"], shot["rows"]))
        self.assertEqual(shot["text"], screen.sanitize(shot["text"]))


def tearDownModule():
    """No private tmux server outlives this module (tests/_tmux_private.py, check_module)."""
    _tmux_private.check_module(__name__)


if __name__ == "__main__":
    unittest.main()
