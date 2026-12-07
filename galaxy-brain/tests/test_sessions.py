"""sessions.py — the read-only half of attach, proved structurally and against real tmux.

TWO THINGS THIS FILE IS RESPONSIBLE FOR, and the first is not a normal test.

1. **The security boundary, checked mechanically.** CONTRACT §7 says no runner exposes
   keystroke entry off-box, and §11 says "do not add an input parameter for later". A comment
   cannot enforce that; the next builder to touch `sessions.py` will be helpful. So
   `ReadOnlyStructureTestCase` reads the module's own syntax tree and asserts that no public
   callable takes a parameter whose name suggests input, that no callable is *named* like one,
   and that no tmux verb which types into a pane appears in any string the module passes to
   tmux. If somebody adds `send_keys(name, keys)`, this file goes red before anything reaches
   the wire.

2. **alice's live tmux fleet is not touched.** He had 11 real sessions running while this was
   written, and killing one destroys running work. Three independent guards, any one of which
   would be enough:
   * every tmux command in these tests goes to a **private tmux server** (`tmux -L
     fabtest-<pid>-<n>`, via `FABRIC_TMUX_SOCKET`), bootstrapped with `-f /dev/null` so it
     does not even read `~/.tmux.conf`. A different server cannot see the default server's
     sessions, so there is nothing there to kill;
   * every session name begins with `fabtest-`, and `_guarded_kill` asserts that prefix before
     any kill runs;
   * teardown kills only that private server, and asserts first that every session on it
     carries the prefix.

   Nothing here ever runs `tmux` without `-L`, and nothing here lists the default server.

Per CONTRACT §0 rule 2 every test sets `FABRIC_STATE` and `FABRIC_BUS` inside a
`tempfile.mkdtemp()`. Nothing is written outside it, and no host is contacted.
"""
from __future__ import annotations

import ast
import inspect
import os
import sys
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from galaxybrain import bus, events, sessions

try:
    from tests import _tmux_private
except ImportError:      # tests/ itself is the top level and the repo root is not on sys.path
    import _tmux_private

HAVE_TMUX = shutil.which("tmux") is not None


# PORTABLE PANE COMMANDS (Windows tier 0). A real-tmux test's session runs under /bin/sh on POSIX and under
# PowerShell on psmux (Windows), so `sh -c`, `/bin/sh` and `true` exist on one and not the other. Python runs
# on both, and sessions' own quoting (_session_command) is right for both shells. The code is one line and
# uses single quotes only: Windows PowerShell 5.1 drops embedded double quotes when it hands an argument to
# a native program.
def py(code):
    return [sys.executable, "-c", code]


def raw_command(code):
    """One shell-command string for a RAW `tmux new-session` (no `--`), quoted for this OS's pane shell."""
    return sessions._session_command(py(code))


# BOUNDED: 3000 ticks at 0.2 s is about 10 minutes, so a server that escapes every cleanup still
# goes quiet on its own (an unbounded ticker kept leaked servers printing for days). And it
# dies with its output: once the pane or pipe is gone, print raises and the loop ends.
TICKER = "import time; [(print('tick', flush=True), time.sleep(0.2)) for _ in range(3000)]"
SLEEP_600 = "import time; time.sleep(600)"

#: Every tmux session these tests create starts with this. `_guarded_kill` refuses anything
#: else, so a bug in the tests cannot reach a session somebody is working in.
PREFIX = "fabtest-"

#: Parameter names that would mean input reaching a session. From the brief and CONTRACT §7.
INPUT_PARAM_NAMES = ("keys", "input", "text", "data", "send", "write", "keystrokes",
                     "stdin", "paste", "type")

#: Callable names that would mean the same thing.
INPUT_CALLABLE_WORDS = ("send", "write", "type", "paste", "keys", "inject", "input")

#: tmux verbs that put input into a pane, plus pipe-pane's input direction. None of these may
#: appear in a string this module hands to tmux.
FORBIDDEN_TMUX_ARGS = ("send-keys", "send-prefix", "paste-buffer", "set-buffer",
                       "load-buffer", "respawn-pane", "respawn-window", "-I")


class _StateTestCase(unittest.TestCase):
    """Common fixture: a throwaway state dir and bus, restored on teardown."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-sessions-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved_env = {}
        for key in ("FABRIC_STATE", "FABRIC_BUS", "FABRIC_TMUX", "FABRIC_TMUX_SOCKET", "GB_TMUX", "GB_TMUX_SOCKET",
                    "GB_SESSION_BACKEND", "FABRIC_SESSION_BACKEND",
                    "CC_COCKPIT_STATE", "TMUX_TMPDIR", "TMUX"):
            self._saved_env[key] = os.environ.get(key)
        self.addCleanup(self._restore_env)
        os.environ["GB_STATE"] = os.path.join(self.tmp, "state")
        os.environ["FABRIC_STATE"] = os.path.join(self.tmp, "state")
        os.environ["GB_BUS"] = os.path.join(self.tmp, "bus.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "bus.jsonl")
        os.environ["GB_SESSION_BACKEND"] = "tmux"
        os.environ.pop("GB_TMUX", None)
        os.environ.pop("FABRIC_TMUX", None)
        os.environ.pop("GB_TMUX_SOCKET", None)
        os.environ.pop("FABRIC_TMUX_SOCKET", None)
        os.environ.pop("CC_COCKPIT_STATE", None)     # never resolve to alice's real bus
        os.environ.pop("TMUX", None)                 # never inherit the caller's tmux client

    def _restore_env(self):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # --- helpers ------------------------------------------------------------

    def bus_events(self, state=None):
        text, _offset = bus.read_from(0)
        out = []
        for line in text.splitlines():
            ev = bus.parse(line)
            if ev is None:
                continue
            if state is None or ev.get("state") == state:
                out.append(ev)
        return out

    def make_record(self, name, runner="fabtest-runner", **extra):
        """A session record and an empty buffer, without needing tmux.

        Uses the module's own writer on purpose: a hand-rolled JSON file in a test would drift
        from what `create()` actually writes.
        """
        rec = {"name": name, "runner": runner, "kind": "pinned", "tmux": name,
               "tmux_created": "0", "tmux_socket": "", "command": [], "cwd": "",
               "labels": {}, "needs": [], "spec_sha256": "", "created": 1786979563,
               "subject": events.session_subject(runner, name),
               "ended_at": 0, "reason": ""}
        rec.update(extra)
        sessions._write_record(rec)
        sessions._reset_stream(name)
        return rec

    def append_output(self, name, payload):
        """Append raw bytes to a session's buffer the way tmux's pipe would."""
        fd = os.open(sessions.stream_path(name), os.O_WRONLY | os.O_APPEND |
                     getattr(os, "O_BINARY", 0))
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)


# ============================================================================
# 1. The security boundary, checked against the module's own syntax tree.
# ============================================================================


class _ExplodingSubprocess(object):
    """Any attribute access is a test failure — used to prove nothing is ever spawned."""

    def __getattr__(self, item):
        raise AssertionError("sessions.py touched subprocess.%s when it must not" % item)


class ReadOnlyStructureTestCase(unittest.TestCase):
    def setUp(self):
        self.source = inspect.getsource(sessions)
        self.tree = ast.parse(self.source)

    def _own_callables(self):
        """(qualified_name, callable) for everything this module defines, methods included.

        Filtered to `__module__ == galaxybrain.sessions` so an imported helper's signature is
        not this file's business — what matters is that nothing *here* grows an input path.
        """
        out = []
        for name, obj in vars(sessions).items():
            if name.startswith("_"):
                continue
            if inspect.isfunction(obj) and obj.__module__ == sessions.__name__:
                out.append((name, obj))
            elif inspect.isclass(obj) and obj.__module__ == sessions.__name__:
                for meth_name, meth in vars(obj).items():
                    if inspect.isfunction(meth):
                        out.append(("%s.%s" % (name, meth_name), meth))
        return out

    def test_no_public_callable_accepts_an_input_parameter(self):
        checked = 0
        for qualname, func in self._own_callables():
            params = list(inspect.signature(func).parameters)
            checked += 1
            for param in params:
                lowered = param.lower().strip("_")
                self.assertNotIn(
                    lowered, INPUT_PARAM_NAMES,
                    "%s takes %r — CONTRACT §7/§11 forbid any parameter through which input "
                    "could reach a gb session, including an unused one" % (qualname, param))
        self.assertGreater(checked, 8, "the callable sweep found almost nothing; it is broken")

    def test_no_public_callable_is_named_like_an_input_path(self):
        for qualname, _func in self._own_callables():
            leaf = qualname.split(".")[-1].lower()
            words = [w for w in leaf.replace(".", "_").split("_") if w]
            for word in words:
                self.assertNotIn(word, INPUT_CALLABLE_WORDS,
                                 "%s is named like an input path" % qualname)

    def test_no_keystroke_verb_appears_in_the_source(self):
        # The brief's plain check. The module docstring deliberately does not contain this
        # literal, so the assertion stays this simple.
        self.assertNotIn("send-keys", self.source)

    def _string_constants(self):
        """Every string constant in the module, minus docstrings.

        Docstrings are excluded so the module can explain a boundary in prose (it names
        pipe-pane's `-I` direction to say it is never used, and names the two observer-lifecycle
        events to say it never appends them) while the checks stay exact about the strings that
        actually become argv or bus payloads.
        """
        docstrings = set()
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
                doc = ast.get_docstring(node, clean=False)
                if doc is not None:
                    docstrings.add(doc)
        return [n.value for n in ast.walk(self.tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
                and n.value not in docstrings]

    def test_no_forbidden_tmux_argument_is_ever_constructed(self):
        constants = self._string_constants()
        self.assertTrue(constants, "found no string constants; the check is broken")
        for value in constants:
            for forbidden in FORBIDDEN_TMUX_ARGS:
                if forbidden == "-I":
                    self.assertNotEqual(value.strip(), "-I",
                                        "pipe-pane's input direction must never be built")
                else:
                    self.assertNotIn(forbidden, value,
                                     "string %r contains the tmux verb %r, which types into "
                                     "a pane" % (value, forbidden))

    def test_the_check_is_not_vacuous(self):
        """It must be possible for this check to fire, and the read half must really be here."""
        self.assertIn("pipe-pane", self.source)
        self.assertIn("send-keys", "tmux send-keys -t x hello")   # the needle exists

    def test_module_docstring_explains_the_absence(self):
        doc = sessions.__doc__ or ""
        for phrase in ("READ-ONLY", "keystroke entry off-box", "not an oversight"):
            self.assertIn(phrase, doc,
                          "the module docstring must record WHY there is no input path, so a "
                          "later reader cannot mistake the absence for a gap")

    def test_mode_has_exactly_one_value(self):
        self.assertEqual(sessions.MODE_READ_ONLY, "read-only")

    def test_this_module_never_emits_the_observer_lifecycle(self):
        """CONTRACT §16.17: `api.py` is the single emitter and this module stays silent.

        Checked mechanically for the same reason the tmux verbs are. A `StreamReader` here used
        to append both events; nothing wired it to the route, so the double-count was latent
        rather than visible — the worst kind. It is deleted, and this fails if it comes back:
        two emitters would make the cockpit's observer count wrong exactly when someone
        finally used the convenient reader.
        """
        for state in ("session-attached", "session-detached"):
            for value in self._string_constants():
                self.assertNotIn(state, value,
                                 "string %r builds %r — the observer lifecycle belongs to "
                                 "api.py alone (CONTRACT §16.17)" % (value, state))
        for name in ("open_stream", "StreamReader"):
            self.assertFalse(hasattr(sessions, name),
                             "%s was deleted as a double-count trap; it must not return "
                             "without a ruling that changes §16.17" % name)


class AttachHintTestCase(_StateTestCase):
    def test_returns_the_contract_literal(self):
        self.assertEqual(sessions.attach_hint("host-a", "orchard"),
                         "ssh -t host-a tmux attach -t orchard")

    def test_spawns_nothing(self):
        """attach_hint is text for a human. The daemon never runs it."""
        saved = sessions.subprocess
        sessions.subprocess = _ExplodingSubprocess()
        try:
            hint = sessions.attach_hint("host-a", "orchard")
        finally:
            sessions.subprocess = saved
        self.assertTrue(hint.startswith("ssh -t "))

    def test_refuses_names_that_could_inject_a_shell_command(self):
        for bad in ("space seed", "host-a; rm -rf /", "$(whoami)", "", "a:b"):
            with self.assertRaises(sessions.SessionError):
                sessions.attach_hint(bad, "orchard")
            with self.assertRaises(sessions.SessionError):
                sessions.attach_hint("host-a", bad)

    def test_names_the_private_server_when_one_is_configured(self):
        os.environ["GB_TMUX_SOCKET"] = "fabtest-label"
        os.environ["FABRIC_TMUX_SOCKET"] = "fabtest-label"
        self.assertEqual(sessions.attach_hint("host-a", "orchard"),
                         "ssh -t host-a tmux -L fabtest-label attach -t orchard")


# ============================================================================
# 2. Byte-offset semantics, wrap reporting, observer events — no tmux needed.
# ============================================================================


class ReadStreamTestCase(_StateTestCase):
    NAME = "fabtest-read"

    def setUp(self):
        _StateTestCase.setUp(self)
        self.rec = self.make_record(self.NAME)

    def test_empty_buffer_reads_as_nothing(self):
        self.assertEqual(sessions.read_stream(self.NAME, 0), ("", 0))

    def test_serves_whole_lines_and_advances_by_bytes(self):
        self.append_output(self.NAME, b"one\r\ntwo\r\n")
        text, offset = sessions.read_stream(self.NAME, 0)
        self.assertEqual(text, "one\r\ntwo\r\n")
        self.assertEqual(offset, 10)
        self.assertEqual(sessions.read_stream(self.NAME, offset), ("", 10))

    def test_half_written_trailing_line_is_left_for_the_next_call(self):
        """bus.read_from's rule: the writer is appending as we read."""
        self.append_output(self.NAME, b"complete\n")
        self.append_output(self.NAME, b"half-writ")
        text, offset = sessions.read_stream(self.NAME, 0)
        self.assertEqual(text, "complete\n")
        self.assertEqual(offset, 9)
        self.append_output(self.NAME, b"ten\n")
        text, offset = sessions.read_stream(self.NAME, offset)
        self.assertEqual(text, "half-written\n")
        self.assertEqual(offset, 22)
        self.assertEqual(offset, os.path.getsize(sessions.stream_path(self.NAME)))

    def test_a_lone_partial_line_yields_nothing_and_does_not_move(self):
        self.append_output(self.NAME, b"no newline yet")
        self.assertEqual(sessions.read_stream(self.NAME, 0), ("", 0))

    def test_offsets_count_raw_bytes_not_decoded_characters(self):
        """A pane can print anything, including bytes that are not UTF-8.

        `decode(errors="replace")` turns one bad byte into a three-byte replacement
        character, so counting the decoded text would advance the reader's cursor past bytes
        it never saw — permanently misaligned after the first binary blob.
        """
        payload = b"pre \xff\xfe post\n"
        self.append_output(self.NAME, payload)
        text, offset = sessions.read_stream(self.NAME, 0)
        self.assertEqual(offset, len(payload))
        self.assertNotEqual(offset, len(text.encode("utf-8")))
        self.assertEqual(sessions.read_stream(self.NAME, offset), ("", len(payload)))

    def test_bounds_report_the_window(self):
        self.append_output(self.NAME, b"12345\n")
        self.assertEqual(sessions.stream_bounds(self.NAME), (0, 6))

    def test_unknown_session_is_a_clear_refusal(self):
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.read_stream("fabtest-nope", 0)
        self.assertIn("fabtest-nope", str(caught.exception))

    def test_bad_offset_is_a_clear_refusal(self):
        with self.assertRaises(sessions.SessionError):
            sessions.read_stream(self.NAME, "twelve")

    def test_negative_offset_reads_from_the_start(self):
        self.append_output(self.NAME, b"x\n")
        self.assertEqual(sessions.read_stream(self.NAME, -5), ("x\n", 2))

    def test_missing_buffer_file_is_an_empty_answer_not_an_error(self):
        os.unlink(sessions.stream_path(self.NAME))
        self.assertEqual(sessions.read_stream(self.NAME, 3), ("", 3))


class RingWrapTestCase(_StateTestCase):
    """The bounded buffer: what a reader observes when it wraps past its offset."""

    NAME = "fabtest-wrap"

    def setUp(self):
        _StateTestCase.setUp(self)
        self.make_record(self.NAME)

    def _fill(self, lines, start=0):
        payload = b"".join(b"line %04d ..........\n" % i
                           for i in range(start, start + lines))
        self.append_output(self.NAME, payload)
        return payload

    def test_trim_is_a_noop_under_the_high_water_mark(self):
        self._fill(4)
        result = sessions.trim_stream(self.NAME, high_water=4096, keep=1024)
        self.assertFalse(result["trimmed"])
        self.assertEqual(sessions.stream_bounds(self.NAME)[0], 0)

    def test_wrap_is_reported_not_silently_misaligned(self):
        payload = self._fill(200)
        self.assertGreater(len(payload), 2048)
        stale = 100                       # a reader parked early in the buffer
        result = sessions.trim_stream(self.NAME, high_water=2048, keep=1024)
        self.assertTrue(result["trimmed"])
        dropped = result["dropped"]
        self.assertGreater(dropped, stale)
        base, end_offset = sessions.stream_bounds(self.NAME)
        self.assertEqual(base, dropped)
        self.assertEqual(end_offset, len(payload))

        text, offset = sessions.read_stream(self.NAME, stale)
        first = text.splitlines(True)[0]
        self.assertTrue(first.startswith(sessions.GAP_NOTICE_PREFIX), first)
        self.assertIn("%d bytes dropped" % (dropped - stale), first)
        # Resumed exactly at the oldest surviving byte, and the bytes served are the real
        # tail of the buffer — not the same length of bytes from somewhere else.
        self.assertEqual(offset, end_offset)
        served = text[len(first):]
        self.assertEqual(served.encode("utf-8"), payload[dropped:])
        # The oldest surviving line is whole: the cut is advanced past a newline.
        self.assertTrue(served.startswith("line "))

    def test_reader_at_or_after_the_base_sees_no_notice(self):
        payload = self._fill(200)
        result = sessions.trim_stream(self.NAME, high_water=2048, keep=1024)
        base = result["base"]
        text, offset = sessions.read_stream(self.NAME, base)
        self.assertNotIn(sessions.GAP_NOTICE_PREFIX, text)
        self.assertEqual(text.encode("utf-8"), payload[base:])
        self.assertEqual(offset, len(payload))

    def test_a_reader_ahead_of_the_buffer_is_told_too(self):
        """A session recreated under the same name starts a fresh buffer at zero.

        Replaying it silently would show new content at the old session's offsets.
        """
        self._fill(10)
        _text, far = sessions.read_stream(self.NAME, 0)
        sessions._reset_stream(self.NAME)
        self._fill(2, start=900)
        text, offset = sessions.read_stream(self.NAME, far)
        self.assertTrue(text.startswith(sessions.GAP_NOTICE_PREFIX))
        self.assertIn("past requested offset %d" % far, text)
        self.assertEqual(offset, sessions.stream_bounds(self.NAME)[1])

    def test_notice_bytes_are_not_counted_in_the_returned_offset(self):
        """§16 ruling 3's rule, restated for this stream: trust the offset, not len(text)."""
        payload = self._fill(200)
        sessions.trim_stream(self.NAME, high_water=2048, keep=1024)
        text, offset = sessions.read_stream(self.NAME, 0)
        self.assertTrue(text.startswith(sessions.GAP_NOTICE_PREFIX))
        self.assertEqual(offset, len(payload), "the offset is the buffer's true end")
        self.assertNotEqual(offset, 0 + len(text.encode("utf-8")),
                            "a caller computing offset+len(text) would drift; §16 ruling 3 "
                            "says trust the returned offset")

    def test_repeated_trims_accumulate_a_dropped_total(self):
        self._fill(200)
        sessions.trim_stream(self.NAME, high_water=2048, keep=1024)
        self._fill(200, start=500)
        second = sessions.trim_stream(self.NAME, high_water=2048, keep=1024)
        self.assertTrue(second["trimmed"])
        _offset, extra = bus.read_cursor(sessions.base_offset_path(self.NAME))
        self.assertGreater(extra.get("dropped_total"), 0)
        self.assertEqual(sessions.stream_bounds(self.NAME)[0], second["base"])

    def test_keep_must_be_smaller_than_the_high_water_mark(self):
        with self.assertRaises(sessions.SessionError):
            sessions.trim_stream(self.NAME, high_water=1024, keep=1024)

    def test_default_ring_size_is_bounded_and_documented(self):
        self.assertEqual(sessions.RING_BYTES, 256 * 1024)
        self.assertLess(sessions.RING_KEEP_BYTES, sessions.RING_BYTES)
        self.assertIn("live tail", (sessions.__doc__ or "").lower())


class PipeCommandTestCase(unittest.TestCase):
    """Row 35: psmux runs a pipe-pane command under PowerShell, where `cat` reads no stdin, so the
    ring on Windows stayed at 0 bytes. The Windows command is this Python with a copier."""

    def test_posix_command_is_cat_append(self):
        with mock.patch.object(sessions.os, "name", "posix"):
            self.assertEqual("cat >> '/s/my ring.stream'", sessions._pipe_command("/s/my ring.stream"))

    def test_windows_command_is_one_powershell_call_to_this_python(self):
        path = "D:\\scratch\\o'k\\gb\\s.stream"
        with mock.patch.object(sessions.os, "name", "nt"):
            cmd = sessions._pipe_command(path)
        self.assertTrue(cmd.startswith("& '"), cmd)
        self.assertNotIn("cat ", cmd)
        self.assertIn("'%s'" % path.replace("'", "''"), cmd, "the path is one PowerShell literal")
        self.assertIn("'%s'" % sessions._RING_COPIER.replace("'", "''"), cmd)

    def test_copier_appends_each_chunk_as_it_arrives(self):
        """Before stdin closes, the bytes so far are in the file: a live pane is not held back
        until 64 KiB or exit. The file is appended to, never truncated."""
        import sys
        with tempfile.TemporaryDirectory() as d:
            ring = os.path.join(d, "s.stream")
            with open(ring, "wb") as f:
                f.write(b"old|")
            proc = subprocess.Popen([sys.executable, "-c", sessions._RING_COPIER, ring],
                                    stdin=subprocess.PIPE)
            try:
                proc.stdin.write(b"\x1b[2Jglyphs with no newline")
                proc.stdin.flush()
                deadline = time.time() + 10
                while time.time() < deadline:
                    with open(ring, "rb") as f:
                        got = f.read()
                    if got != b"old|":
                        break
                    time.sleep(0.05)
                self.assertEqual(b"old|\x1b[2Jglyphs with no newline", got)
            finally:
                proc.stdin.close()
                proc.wait(10)
            self.assertEqual(0, proc.returncode)


class ReaderSideEffectsTestCase(_StateTestCase):
    """What serving a session's bytes may do to the session: nothing, and no tmux at all.

    This class used to test a `StreamReader`/`open_stream` pair that appended
    `session-attached`/`session-detached` on open and close. Both are deleted: CONTRACT §16.17
    makes `api.py` the single emitter of the observer lifecycle — it owns the stream an observer
    really opens and closes — and with the events gone the class added nothing over
    `read_stream` + `stream_bounds` while leaving a live double-count waiting for whoever wired
    it up. The lifecycle events are proved in `tests/test_api.py` against the HTTP route; what
    survives here is the assertion that never depended on them.
    """

    NAME = "fabtest-observed"
    RUNNER = "fabtest-runner"

    def setUp(self):
        _StateTestCase.setUp(self)
        self.make_record(self.NAME, runner=self.RUNNER)

    def test_reading_does_not_touch_the_session(self):
        """Reading is opening a file. It runs no tmux command, so tmux may even be broken."""
        self.append_output(self.NAME, b"hello\n")
        saved = sessions.subprocess
        sessions.subprocess = _ExplodingSubprocess()
        try:
            self.assertEqual(sessions.read_stream(self.NAME, 0), ("hello\n", 6))
            self.assertEqual(sessions.stream_bounds(self.NAME), (0, 6))
        finally:
            sessions.subprocess = saved

    def test_reading_emits_nothing_to_the_bus(self):
        """§16.17's other half: a silent reader is what makes one emitter true.

        A `session-attached` appended here would be the second copy of an event `api.py`
        already appends, and the cockpit's "who is watching this" counts observers.
        """
        self.append_output(self.NAME, b"hello\n")
        sessions.read_stream(self.NAME, 0)
        sessions.stream_bounds(self.NAME)
        self.assertEqual(self.bus_events("session-attached"), [])
        self.assertEqual(self.bus_events("session-detached"), [])


class RecordAndSpecTestCase(_StateTestCase):
    def test_state_lives_under_fabric_state(self):
        self.assertTrue(sessions.sessions_dir().startswith(os.environ["FABRIC_STATE"]))
        for path in (sessions.record_path("fabtest-x"), sessions.stream_path("fabtest-x"),
                     sessions.base_offset_path("fabtest-x"), sessions.lock_path("fabtest-x")):
            self.assertTrue(path.startswith(sessions.sessions_dir()), path)

    def test_names_cannot_traverse_or_confuse_a_target(self):
        for bad in ("../escape", "a/b", "a.b", "a:b", "", "-lead", "x" * 80, None, 7):
            with self.assertRaises(sessions.SessionError):
                sessions.stream_path(bad)

    def test_buffer_is_private_because_it_may_contain_a_printed_credential(self):
        self.make_record("fabtest-mode")
        mode = os.stat(sessions.stream_path("fabtest-mode")).st_mode & 0o777
        if os.name != "nt":
            self.assertEqual(mode, 0o600)
            self.assertEqual(os.stat(sessions.record_path("fabtest-mode")).st_mode & 0o777,
                             0o600)

    def test_spec_refuses_env_values(self):
        problems = sessions._spec_problems({"env": {"ANTHROPIC_API_KEY": "sk-secret"}})
        self.assertTrue(any("bus is replayed forever" in p for p in problems))

    def test_spec_refuses_a_shell_string_command(self):
        problems = sessions._spec_problems({"command": "rm -rf / # hello"})
        self.assertTrue(any("argv strings" in p for p in problems))

    def test_spec_accepts_the_documented_shape(self):
        self.assertEqual(sessions._spec_problems(
            {"kind": "pinned", "command": ["sh", "-c", "true"], "cwd": self.tmp,
             "labels": {"os": "darwin"}, "needs": ["ANTHROPIC_API_KEY"]}), [])

    def test_spec_refuses_a_missing_cwd(self):
        problems = sessions._spec_problems({"cwd": os.path.join(self.tmp, "nope")})
        self.assertTrue(any("cwd does not exist" in p for p in problems))

    def test_spec_accepts_an_empty_or_omitted_cwd(self):
        """An empty/omitted cwd means "use the runner's default dir", exactly as `dispatch`
        sends it — every `gb session request` without `--cwd` produces `cwd=""`. Rejecting
        it here refused every such session before it could start (the defect the first real
        session exercise surfaced). None and "" are both "not given"."""
        self.assertEqual([], [p for p in sessions._spec_problems(
            {"kind": "pinned", "command": ["true"], "cwd": ""}) if "cwd" in p])
        self.assertEqual([], [p for p in sessions._spec_problems(
            {"kind": "pinned", "command": ["true"]}) if "cwd" in p])

    def test_list_sessions_ignores_junk_and_sorts_newest_first(self):
        self.make_record("fabtest-old", created=1000)
        self.make_record("fabtest-new", created=2000)
        with open(os.path.join(sessions.sessions_dir(), "not-a-record.txt"), "w") as f:
            f.write("ignore me\n")
        with open(os.path.join(sessions.sessions_dir(), "broken.json"), "w") as f:
            f.write("{not json\n")
        names = [r["name"] for r in sessions.list_sessions()]
        self.assertEqual(names, ["fabtest-new", "fabtest-old"])

    def test_get_session_is_none_for_anything_unknown(self):
        self.assertIsNone(sessions.get_session("fabtest-missing"))
        self.assertIsNone(sessions.get_session("../escape"))


# ============================================================================
# 3. tmux absent — every function has a stated degradation, none a traceback.
# ============================================================================


class TmuxAbsentTestCase(_StateTestCase):
    """OQ9: the Windows runner is jobs-only, and a headless box may simply lack tmux."""

    NAME = "fabtest-notmux"

    def setUp(self):
        _StateTestCase.setUp(self)
        os.environ["GB_TMUX"] = os.path.join(self.tmp, "no-such-tmux")
        os.environ["FABRIC_TMUX"] = os.path.join(self.tmp, "no-such-tmux")

    def test_tmux_is_reported_missing(self):
        self.assertFalse(sessions.tmux_available())

    def test_list_sessions_is_an_empty_list(self):
        self.assertEqual(sessions.list_sessions(), [])

    def test_create_refuses_with_an_actionable_message_naming_tmux(self):
        with self.assertRaises(sessions.TmuxMissing) as caught:
            sessions.create("fabtest-runner", self.NAME, {"kind": "pinned"})
        message = str(caught.exception)
        self.assertIn("tmux", message)
        self.assertIn("install tmux", message.lower())
        self.assertIn("FABRIC_TMUX", message)
        self.assertIsInstance(caught.exception, sessions.SessionError)

    def test_stream_path_and_reads_still_answer(self):
        """A path and a file read need no tmux; a route that 500'd here would be absurd."""
        self.assertIsInstance(sessions.stream_path(self.NAME), str)
        self.make_record(self.NAME)
        self.assertEqual(sessions.read_stream(self.NAME, 0), ("", 0))
        self.append_output(self.NAME, b"printed before tmux vanished\n")
        text, offset = sessions.read_stream(self.NAME, 0)
        self.assertEqual(offset, 29)
        self.assertIn("printed", text)
        self.assertEqual(sessions.stream_bounds(self.NAME), (0, 29))

    def test_liveness_is_unknown_rather_than_false(self):
        self.make_record(self.NAME)
        rec = sessions.get_session(self.NAME)
        self.assertIsNone(rec["live"],
                          "a runner that lost tmux is not evidence the session died")

    def test_end_closes_the_books_and_stays_idempotent(self):
        self.make_record(self.NAME)
        first = sessions.end(self.NAME, "tmux went away")
        self.assertTrue(first["tmux_absent"])
        self.assertFalse(first["killed"])
        self.assertFalse(first["already_ended"])
        second = sessions.end(self.NAME, "again")
        self.assertTrue(second["already_ended"])
        self.assertEqual(len(self.bus_events("session-ended")), 1)

    def test_end_on_an_unknown_name_refuses_clearly(self):
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.end("fabtest-never", "cleanup")
        self.assertIn("no such gb session", str(caught.exception))

    def test_trim_without_a_buffer_is_a_noop(self):
        self.make_record(self.NAME)
        os.unlink(sessions.stream_path(self.NAME))
        self.assertFalse(sessions.trim_stream(self.NAME)["trimmed"])

    def test_attach_hint_is_unaffected(self):
        self.assertEqual(sessions.attach_hint("host-a", self.NAME),
                         "ssh -t host-a tmux attach -t %s" % self.NAME)

    def test_a_wedged_or_unreadable_socket_label_refuses(self):
        os.environ["GB_TMUX_SOCKET"] = "not a label"
        os.environ["FABRIC_TMUX_SOCKET"] = "not a label"
        with self.assertRaises(sessions.SessionError):
            sessions.tmux_socket()


# ============================================================================
# 4. Real tmux, on a private server, under a guarded prefix.
# ============================================================================


@unittest.skipUnless(HAVE_TMUX, "tmux is not installed")
class RealTmuxTestCase(_StateTestCase):
    """Against a real tmux server that this test starts and kills, and nothing else.

    See the module docstring for the three guards. Read them before editing this class.
    """

    _counter = [0]

    def setUp(self):
        _StateTestCase.setUp(self)
        RealTmuxTestCase._counter[0] += 1
        self.label = "fabtest-%d-%d" % (os.getpid(), RealTmuxTestCase._counter[0])
        os.environ["GB_TMUX_SOCKET"] = self.label
        os.environ["FABRIC_TMUX_SOCKET"] = self.label
        # The tmux server's socket is a file, and CONTRACT §0 rule 2 says tests write nothing
        # outside a mkdtemp() — so point TMUX_TMPDIR at one and the socket dies with it. Its
        # own short mkdtemp under /tmp rather than self.tmp: an AF_UNIX path is capped at 104
        # bytes and macOS's default TMPDIR (/var/folders/<hash>/...) is long enough to blow
        # that once tmux appends `tmux-<uid>/<label>`.
        # tests/_tmux_private.py makes that dir, records the server's PID once it exists, and
        # its teardown removes the dir only after the server is confirmed dead.
        self.server = _tmux_private.PrivateServer(self.label, PREFIX)
        self.socket_home = self.server.socket_home
        os.environ["TMUX_TMPDIR"] = self.socket_home
        self.addCleanup(self._kill_private_server)
        # Bootstrap the private server with NO config, so ~/.tmux.conf (hooks and all) is
        # never sourced by a server these tests own. Later commands join this server.
        self._raw_tmux(["-f", os.devnull, "new-session", "-d", "-s",
                        PREFIX + "bootstrap", raw_command(SLEEP_600)], check=True)

    # --- guarded plumbing ---------------------------------------------------

    def _raw_tmux(self, args, check=False):
        return self.server.run(args, check=check)      # always `tmux -L <label>`

    def _guarded_kill(self, name):
        """Kill one session by name. Refuses anything not created by these tests.

        `-t =<name>` is tmux's exact-match form; without the `=` tmux prefix-matches, which is
        precisely how a test could reach a session it did not create.
        """
        assert name.startswith(PREFIX), "refusing to kill %r: not a fabtest session" % (name,)
        self._raw_tmux(["kill-session", "-t", "=%s" % name])

    def _kill_private_server(self):
        """Kill the private server — after proving it holds only fabtest sessions — and confirm
        by PID that it died (tests/_tmux_private.py, PrivateServer.teardown)."""
        self.server.teardown()

    def _live(self, name):
        code, _out = self._raw_tmux(["has-session", "-t", "=%s" % name])
        return code == 0

    def _wait_for_bytes(self, name, minimum, timeout=None):
        """Wait for the pipe to have `minimum` bytes, and FAIL with what it actually saw.

        The timeout scales with the request. One caller wants 40 bytes and another wants
        8192 — two hundred times more — and a single flat deadline served the small ask
        generously while giving the large one the same ten seconds. Under load that is
        what it ran out of: caught at 1-in-5 on a machine running two suites at once,
        where the run took 81s instead of the usual 45s.

        This is a fragility in the test, not in `trim_stream`: the product only needs
        enough output to trim, and it does not care how long the shell took to produce
        it. So wait proportionally rather than asserting the machine is fast.

        **A LONGER DEADLINE IS NOT A FIX FOR EVERY FAILURE HERE, and treating it as one cost a
        red CI badge.** A pipe that is merely slow keeps growing, and waiting helps. A pipe
        whose producer has already finished is FROZEN, and waiting is useless — the count in
        the message below is then the final answer, not a near miss. If this fails, read the
        number: `0 bytes` or a figure that is suspiciously round and small means the producer
        stopped, and the test needs a producer that keeps producing, not a bigger timeout.
        """
        if timeout is None:
            timeout = max(10.0, minimum / 400.0)
        deadline = time.time() + timeout
        seen = -1
        while time.time() < deadline:
            try:
                seen = os.path.getsize(sessions.stream_path(name))
                if seen >= minimum:
                    return True
            except OSError:
                pass
            time.sleep(0.1)
        self.fail("pipe reached %s bytes in %.0fs, wanted %d (%s)"
                  % (seen if seen >= 0 else "no", timeout, minimum, name))

    def _create(self, name, command, **spec):
        spec.setdefault("kind", "pinned")
        spec["command"] = command
        spec.setdefault("cwd", self.tmp)
        rec = sessions.create("fabtest-runner", name, spec)
        self.addCleanup(self._guarded_kill, name)
        return rec

    # --- the tests ----------------------------------------------------------

    def test_the_private_server_is_isolated(self):
        """Sanity on the safety story itself: this server holds only what we created."""
        _code, out = self._raw_tmux(["list-sessions", "-F", "#{session_name}"])
        names = [l.strip() for l in out.splitlines() if l.strip()]
        self.assertEqual(names, [PREFIX + "bootstrap"])
        if os.name == "nt":
            return      # psmux keeps no socket under TMUX_TMPDIR; its isolation is the -L label (above)
        _code, out = self._raw_tmux(["display-message", "-p", "#{socket_path}"])
        self.assertTrue(out.strip().startswith(os.path.realpath(self.socket_home)),
                        "the socket must live inside the test's own tmpdir, not /tmp/tmux-*: "
                        "%r" % out.strip())

    def test_create_streams_output_and_lists_the_session(self):
        name = PREFIX + "stream"
        rec = self._create(name, py("import time; [(print('line', i, flush=True), time.sleep(0.05)) "
                                    "for i in range(200)]; time.sleep(30)"))
        self.assertEqual(rec["name"], name)
        self.assertEqual(rec["tmux"], name, "the tmux name IS the fabric name")
        self.assertEqual(rec["subject"], "fsession/fabtest-runner/%s" % name)
        self.assertTrue(rec["tmux_created"], "creation stamp is the session's identity")
        self.assertTrue(rec["live"])
        self.assertTrue(self._live(name))

        started = self.bus_events("session-started")
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0]["session"], rec["subject"])
        self.assertEqual(events.validate(started[0]), [])
        self.assertEqual(started[0]["sess"]["kind"], "pinned")
        self.assertEqual(started[0]["sess"]["tmux"], name)

        self._wait_for_bytes(name, 40)
        text, offset = sessions.read_stream(name, 0)
        # "line " and not "line 0": the pipe starts a moment after the pane does, so the very
        # first output can predate it. That is inherent to pipe-pane and documented in
        # create() — a session's buffer is a live tail from about now, never a transcript. A
        # job's log has no such gap because proc.spawn_to_file opens the file before the fork.
        self.assertIn("line ", text)
        self.assertGreater(offset, 0)
        text2, offset2 = sessions.read_stream(name, offset)
        self.assertGreaterEqual(offset2, offset)
        self.assertNotIn(sessions.GAP_NOTICE_PREFIX, text2)

        listed = sessions.list_sessions()
        self.assertEqual([r["name"] for r in listed], [name])
        self.assertTrue(listed[0]["live"])
        self.assertTrue(listed[0]["tmux_identity_matches"])
        if os.name == "nt":       # a mode means nothing there: the buffer's ACL is what is private
            from galaxybrain import creds
            self.assertTrue(creds._windows_acl_private(sessions.stream_path(name)),
                            "the session buffer must be private by its Windows ACL")
        else:
            self.assertEqual(os.stat(sessions.stream_path(name)).st_mode & 0o777, 0o600)

    def test_the_session_is_traceable_from_the_box(self):
        """`tmux show-environment` answers "what spec is this?" without trusting the daemon."""
        name = PREFIX + "trace"
        rec = self._create(name, ["sleep", "60"])
        _code, out = self._raw_tmux(["show-environment", "-t", "=%s" % name, "FABRIC_SPEC_SHA"])
        self.assertIn(rec["spec_sha256"], out)
        _code, out = self._raw_tmux(["show-environment", "-t", "=%s" % name, "FABRIC_SESSION"])
        self.assertIn(rec["subject"], out)

    def test_reading_leaves_the_session_running(self):
        """The whole reason sessions are tmux: only end() kills one.

        Three reads come and go against a real tmux session. Reading is all a reader does —
        the observer-lifecycle events belong to `api.py` (CONTRACT §16.17) and are counted in
        `tests/test_api.py`, so what is asserted here is the part tmux can answer: the pane is
        still alive afterwards.
        """
        name = PREFIX + "survive"
        self._create(name, py(TICKER))
        self._wait_for_bytes(name, 10)
        for _ in range(3):
            text, _offset = sessions.read_stream(name, 0)
            self.assertIn("tick", text)
        self.assertTrue(self._live(name), "reading must not kill the session")
        self.assertTrue(sessions.trim_stream(name)["trimmed"] is False)
        self.assertTrue(self._live(name), "a no-op trim must not kill the session")

    def test_end_kills_once_and_is_idempotent(self):
        name = PREFIX + "endtwice"
        self._create(name, ["sleep", "120"])
        self.assertTrue(self._live(name))
        first = sessions.end(name, "test done")
        self.assertTrue(first["killed"])
        self.assertFalse(first["already_ended"])
        self.assertFalse(self._live(name))
        second = sessions.end(name, "test done again")
        self.assertTrue(second["already_ended"])
        self.assertFalse(second["killed"], "nothing left to kill")
        ended = self.bus_events("session-ended")
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["sess"]["reason"], "test done")
        self.assertEqual(events.validate(ended[0]), [])

    def test_refuses_to_touch_a_session_the_fabric_did_not_create(self):
        """The guard that protects a human's running work."""
        name = PREFIX + "handmade"
        self._raw_tmux(["new-session", "-d", "-s", name, raw_command("import time; time.sleep(120)")],
                       check=True)
        self.addCleanup(self._guarded_kill, name)
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.create("fabtest-runner", name, {"kind": "pinned"})
        self.assertIn("did not create", str(caught.exception))
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.end(name, "not mine")
        self.assertIn("no record", str(caught.exception))
        self.assertTrue(self._live(name), "the hand-made session must still be running")
        self.assertEqual(sessions.list_sessions(), [],
                         "a session with no record is not a gb session")

    def test_a_recycled_tmux_name_is_refused_rather_than_killed(self):
        """A tmux name is not an identity, exactly as a bare pid is not (proc.py)."""
        name = PREFIX + "recycled"
        self._create(name, ["sleep", "120"])
        rec = sessions._read_record(name)
        rec["tmux_created"] = "1"          # as if a different session now wore the name
        sessions._write_record(rec)
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.end(name, "should refuse")
        self.assertIn("not the session the fabric started", str(caught.exception))
        self.assertTrue(self._live(name), "nothing may be killed on an identity mismatch")
        self.assertEqual(self.bus_events("session-ended"), [])

    def test_create_refuses_a_second_live_session_of_the_same_name(self):
        name = PREFIX + "dup"
        self._create(name, ["sleep", "120"])
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.create("fabtest-runner", name, {"kind": "pinned"})
        self.assertIn("already running", str(caught.exception))
        self.assertTrue(self._live(name))

    def test_trim_keeps_the_pipe_and_the_offsets_honest(self):
        """A real trim: stop the pipe, drop the front, restart, and report the gap."""
        name = PREFIX + "trim"
        # A CONTINUOUS producer, and the shape is the whole point. This was a BURST — 4000
        # lines as fast as `sh` could emit them, then `sleep 60` — and `pipe-pane` attaches a
        # moment AFTER the pane starts (stated in `create()` and in
        # `test_the_private_server_is_isolated` below: "the pipe starts a moment after the pane
        # does, so the very first output can predate it").
        #
        # So the burst raced the attach, and losing the race is PERMANENT: once those 4000
        # lines are gone the command sleeps, nothing more is ever written, and the byte count
        # is frozen at whatever the pipe caught. CI saw both halves of that on one rerun of one
        # commit — 0 bytes on 3.12 (attached after the burst) and 3836 bytes on 3.8 (attached
        # mid-burst, then frozen).
        #
        # Measured on Linux, sampling the ring buffer twice a second: the burst reads
        # [81364, 81364, 81364, 81364] — arrived, then flat forever — while this loop reads
        # [0, 5090, 15270, 20360] and keeps climbing. ~5 KiB/s, so 8192 arrives about two
        # seconds after the pipe attaches, whenever that is.
        #
        # I first met this failure as a timeout and scaled the deadline 10s -> 20.5s. That was
        # the wrong diagnosis: a frozen count does not care how long you wait, and the 20s in
        # the eventual failure message is the proof of it rather than a near miss.
        self._create(name, py("import time; [([print('aaaaaaaaaaaaaaaaaaaa', i, flush=True) "
                              "for i in range(200)], time.sleep(1)) for _ in iter(int, 1)]"))
        self._wait_for_bytes(name, 8192)
        result = sessions.trim_stream(name, high_water=4096, keep=2048)
        self.assertTrue(result["trimmed"])
        self.assertGreater(result["dropped"], 0)
        base, end_offset = sessions.stream_bounds(name)
        self.assertEqual(base, result["dropped"])
        self.assertLessEqual(end_offset - base, os.path.getsize(sessions.stream_path(name)))

        text, offset = sessions.read_stream(name, 0)
        self.assertTrue(text.startswith(sessions.GAP_NOTICE_PREFIX))
        self.assertIn("%d bytes dropped" % result["dropped"], text)
        self.assertGreaterEqual(offset, base)
        self.assertTrue(self._live(name), "a trim must never kill the session")

        # The pipe was restarted: bytes keep arriving, appended after the surviving tail.
        self._raw_tmux(["display-message", "-p", "=%s:" % name, "#{session_name}"])
        self.assertTrue(self._live(name))
        self.assertTrue(sessions.get_session(name)["tmux_identity_matches"])

    def test_recreating_over_a_dead_session_closes_its_books_first(self):
        """Two session-started for one subject with nothing between them is unreadable."""
        name = PREFIX + "reborn"
        self._create(name, ["sleep", "120"])
        self._guarded_kill(name)                     # as if the pane exited or a box rebooted
        self.assertFalse(self._live(name))
        rec = sessions.create("fabtest-runner", name, {"kind": "pinned",
                                                       "command": ["sleep", "120"],
                                                       "cwd": self.tmp})
        self.assertTrue(rec["live"])
        states = [ev["state"] for ev in self.bus_events()
                  if ev.get("session") == rec["subject"]]
        self.assertEqual(states, ["session-started", "session-ended", "session-started"])
        # The fresh buffer starts at zero, and a reader holding an old offset is told.
        self.assertEqual(sessions.stream_bounds(name)[0], 0)
        text, _offset = sessions.read_stream(name, 10 ** 6)
        self.assertTrue(text.startswith(sessions.GAP_NOTICE_PREFIX))

    def test_a_session_whose_command_exits_at_once_is_reported_not_crashed(self):
        """tmux drops a session whose only pane exited. Which side of the race wins varies —
        both outcomes must be clean, and neither may be a traceback or a half-written record.
        """
        name = PREFIX + "instant"
        try:
            rec = sessions.create("fabtest-runner", name,
                                  {"kind": "job", "command": py("pass"), "cwd": self.tmp})
        except sessions.SessionError as exc:
            self.assertIn("gone immediately", str(exc))
            self.assertIsNone(sessions.get_session(name),
                              "a create that refused must leave no record behind")
        else:
            self.addCleanup(self._guarded_kill, name)
            self.assertEqual(rec["name"], name)
            self.assertEqual(rec["kind"], "job")
            # The pane exits a moment later; end() must still close the books cleanly.
            ended = sessions.end(name, "command finished")
            self.assertTrue(ended["ended_at"])


class WezTermConductorRecoveryTestCase(_StateTestCase):
    """The native Windows shape: a dead conductor must come back even when Mind's Eye's
    board/hop splits keep its workspace alive (host-b, 2026-09-15)."""

    NAME = "conductor"
    DEAD = "gb-conductor-3edaab989743"

    def setUp(self):
        _StateTestCase.setUp(self)
        os.environ["GB_SESSION_BACKEND"] = "wezterm"
        self.rows = []
        self.created = []

        def fake_create(name, cwd="", command=(), stale_workspace=""):
            # The real create() spawns a fresh workspace; mirror only the contract that
            # matters here — it is not the dead one — and record what it was told to skip.
            self.created.append(stale_workspace)
            identity = {"pane_id": "7", "window_id": "9",
                        "workspace": "gb-conductor-318a86a3ba5b"}
            self.rows.append(dict(identity))
            return identity

        for attr, value in (("available", lambda: True),
                            ("panes", lambda: list(self.rows)),
                            ("create", fake_create)):
            patcher = mock.patch.object(sessions.wezterm_mod, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _dead_record(self):
        self.make_record(self.NAME, backend="wezterm", tmux_created="",
                         wezterm_identity={"pane_id": "1", "window_id": "1",
                                           "workspace": self.DEAD})

    def test_leftover_panes_in_our_own_dead_workspace_do_not_block_recovery(self):
        self._dead_record()
        # pane 1 is gone; only Mind's Eye's panels remain in the recorded workspace
        self.rows[:] = [{"pane_id": 2, "window_id": 1, "workspace": self.DEAD},
                        {"pane_id": 3, "window_id": 1, "workspace": self.DEAD}]
        rec = sessions.create("fabtest-runner", self.NAME,
                              {"kind": "pinned", "command": ["codex"]})
        self.assertEqual(rec["wezterm_identity"]["workspace"], "gb-conductor-318a86a3ba5b")
        self.assertEqual(self.created, [self.DEAD], "the dead workspace must be excluded, "
                         "not addressed")
        # the books were closed on the old one before the new one opened
        self.assertEqual([e["sess"]["reason"] for e in self.bus_events("session-ended")],
                         ["not running when a new session was created under this name"])

    def test_a_live_recorded_pane_is_still_not_restarted(self):
        self._dead_record()
        self.rows[:] = [{"pane_id": 1, "window_id": 1, "workspace": self.DEAD},
                        {"pane_id": 2, "window_id": 1, "workspace": self.DEAD}]
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.create("fabtest-runner", self.NAME, {"kind": "pinned"})
        self.assertIn("already running", str(caught.exception))
        self.assertEqual(self.created, [])

    def test_panes_in_an_unrecorded_namespace_workspace_still_refuse(self):
        self._dead_record()
        self.rows[:] = [{"pane_id": 2, "window_id": 1, "workspace": self.DEAD},
                        {"pane_id": 5, "window_id": 2, "workspace": "gb-conductor-0badc0ffee00"}]
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.create("fabtest-runner", self.NAME, {"kind": "pinned"})
        self.assertIn("somebody's running work", str(caught.exception))
        self.assertEqual(self.created, [])

    def test_no_record_at_all_still_refuses_a_namespace_workspace(self):
        self.rows[:] = [{"pane_id": 2, "window_id": 1, "workspace": self.DEAD}]
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.create("fabtest-runner", self.NAME, {"kind": "pinned"})
        self.assertIn("somebody's running work", str(caught.exception))
        self.assertEqual(self.created, [])


class CreateRefusesAnUnusableSpecTest(unittest.TestCase):
    """`sessions.create` validates before it touches tmux, and no test reached that refusal.

    (That first sentence was ASPIRATIONAL until 2026-08-31: the code called `_require_tmux`
    first, so these four failed rather than skipped on a tmux-less Linux box. The order was
    corrected to match this docstring, and `SpecIsValidatedBeforeTmuxIsRequiredTest` below now
    pins it without needing such a box.)

    Found by `tests/unreached_raises.py`. Reachable, just unexercised — and one of the four
    reasons it fires is CONTRACT §0 rule 5: a spec may not carry `env` values, because a spec
    arrives over a bus that is replayed forever in front of anyone. That is a credential-leak
    guard with no test on it.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-badspec-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS",
                     "GB_SESSION_BACKEND")
        self._saved = dict((k, os.environ.get(k)) for k in self.keys)
        for k in ("GB_STATE", "FABRIC_STATE"):
            os.environ[k] = self.tmp
        for k in ("GB_BUS", "FABRIC_BUS"):
            os.environ[k] = os.path.join(self.tmp, "events.jsonl")
        os.environ["GB_SESSION_BACKEND"] = "tmux"

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _refused(self, spec):
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.create("runner", "s1", spec)
        message = str(caught.exception)
        self.assertIn("session spec is not usable", message)
        return message

    def test_a_spec_carrying_env_values_is_refused(self):
        """CONTRACT section 0 rule 5. The bus is replayed forever in front of anyone."""
        message = self._refused({"env": {"GITHUB_TOKEN": "ghp_notarealsecret"}})
        self.assertIn("may not carry env", message)
        self.assertNotIn("ghp_notarealsecret", message,
                         "the refusal must not echo the value it is refusing")

    def test_an_unknown_kind_is_refused(self):
        self.assertIn("kind must be one of", self._refused({"kind": "bogus"}))

    def test_a_string_command_is_refused(self):
        """A pulled spec is remote text. One shell string would reach tmux's /bin/sh.

        The payload is deliberately harmless — the separator is the point, not the command
        after it.
        """
        self.assertIn("non-empty list", self._refused({"command": "echo hi; whoami"}))

    def test_a_cwd_that_does_not_exist_here_is_refused(self):
        self.assertIn("cwd does not exist", self._refused({"cwd": "/no/such/dir"}))


if __name__ == "__main__":      # pragma: no cover
    unittest.main()


class SpecIsValidatedBeforeTmuxIsRequiredTest(unittest.TestCase):
    """A malformed spec is refused as malformed even where tmux is absent.

    NOT a style preference about error ordering. `sessions.create` used to call
    `_require_tmux` first, so on a jobs-only runner every malformed spec came back as "tmux is
    not installed" — including a spec carrying `env` credentials, which is the CONTRACT
    section 0 rule 5 leak guard. The most security-relevant refusal in this module was
    unreachable on a supported platform shape.

    It went unnoticed because every machine that had ever run this suite had tmux.
    `CreateRefusesAnUnusableSpecTest`'s docstring even asserted the correct order — *"validates
    before it touches tmux"* — while the code did the opposite. Measured 2026-08-31 in a Linux
    container with no tmux, where those four tests failed rather than skipped.

    This case pins the order WITHOUT needing a tmux-less machine, by making `_require_tmux`
    raise unconditionally. So it fails on any developer box if the order is ever swapped back,
    rather than waiting for someone to run the suite on the one shape that exposes it.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved = {}
        for key in ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS",
                    "GB_SESSION_BACKEND"):
            self._saved[key] = os.environ.get(key)
        for key in ("GB_STATE", "FABRIC_STATE"):
            os.environ[key] = self.tmp
        for key in ("GB_BUS", "FABRIC_BUS"):
            os.environ[key] = os.path.join(self.tmp, "events.jsonl")
        os.environ["GB_SESSION_BACKEND"] = "tmux"
        self.addCleanup(self._restore)

        #: Stand in for a machine with no tmux, on any machine.
        self._real_require = sessions._require_tmux

        def _no_tmux(what):
            raise sessions.TmuxMissing("cannot %s: tmux is not installed" % what)

        sessions._require_tmux = _no_tmux
        self.addCleanup(setattr, sessions, "_require_tmux", self._real_require)

    def _restore(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _message(self, spec):
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.create("runner", "s1", spec)
        return str(caught.exception)

    def test_a_spec_carrying_env_is_refused_as_a_spec_not_as_missing_tmux(self):
        """The leak guard must be reachable on a jobs-only runner."""
        message = self._message({"env": {"GITHUB_TOKEN": "ghp_notarealsecret"}})
        self.assertIn("session spec is not usable", message)
        self.assertIn("may not carry env", message)
        self.assertNotIn("tmux is not installed", message)
        self.assertNotIn("ghp_notarealsecret", message,
                         "the refusal must not echo the value it is refusing")

    def test_a_string_command_is_refused_as_a_spec(self):
        message = self._message({"command": "echo hi; whoami"})
        self.assertIn("non-empty list", message)
        self.assertNotIn("tmux is not installed", message)

    def test_a_valid_spec_still_gets_the_tmux_refusal(self):
        """The reorder must not hide a genuinely missing tmux from a usable spec."""
        with self.assertRaises(sessions.TmuxMissing) as caught:
            sessions.create("runner", "s1", {"command": ["true"]})
        self.assertIn("tmux is not installed", str(caught.exception))


class WindowsBufferAclTestCase(_StateTestCase):
    """Sessions run on Windows (psmux, row 9), where a mode means nothing: the session buffer gets the
    job log's treatment, a private ACL, and a buffer that cannot be made private is refused before
    tmux is told to append to it. The rule runs on every OS through the patched seam."""

    def test_windows_refuses_a_buffer_it_cannot_make_private(self):
        with mock.patch.object(sessions.os, "name", "nt"), \
                mock.patch.object(sessions.proc, "restrict_windows_acl", return_value=False):
            with self.assertRaises(sessions.SessionError) as caught:
                sessions._reset_stream("winbuf")
        self.assertIn("private", str(caught.exception))

    def test_windows_protects_the_buffer_it_creates(self):
        seen = []
        with mock.patch.object(sessions.os, "name", "nt"), \
                mock.patch.object(sessions.proc, "restrict_windows_acl",
                                  side_effect=lambda p: seen.append(p) or True):
            path = sessions._reset_stream("winbuf")
        self.assertEqual([path], seen, "the buffer itself is restricted, once")

    def test_windows_refuses_a_record_it_cannot_make_private_and_leaves_nothing(self):
        # the record carries the command argv (it can hold a token), like a job's spec
        rec = {"name": "winrec", "command": ["agent", "--token", "x"]}
        with mock.patch.object(sessions.os, "name", "nt"), \
                mock.patch.object(sessions.proc, "restrict_windows_acl", return_value=False):
            with self.assertRaises(OSError):
                sessions._write_record(rec)
        parent = os.path.dirname(sessions.record_path("winrec"))
        self.assertFalse(os.path.exists(sessions.record_path("winrec")))
        self.assertEqual([], [f for f in os.listdir(parent) if f.startswith(".session-")],
                         "no temp file is left behind")

    def test_windows_restricts_the_record_before_it_is_written(self):
        seen = []

        def restrict(p):
            seen.append((p, os.path.getsize(p)))     # the file is still EMPTY when restricted
            return True
        with mock.patch.object(sessions.os, "name", "nt"), \
                mock.patch.object(sessions.proc, "restrict_windows_acl", side_effect=restrict):
            path = sessions._write_record({"name": "winrec", "command": ["agent"]})
        self.assertEqual(1, len(seen))
        self.assertEqual(0, seen[0][1], "restricted before the command is written into it")
        self.assertTrue(os.path.exists(path))


def tearDownModule():
    """No private tmux server outlives this module (tests/_tmux_private.py, check_module)."""
    _tmux_private.check_module(__name__)
