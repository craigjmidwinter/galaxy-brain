"""Durability of the append-only bus (a maintainer's ruling 2026-08-21, readiness gaps #3/#4).

The bus is multi-writer in fact — measured on the live file: cockpitd, five `runner/*`, the
Claude Code hooks, and Galaxy Brain's own daemon all append to one `~/.cockpit/events.jsonl`. So
`bus.append` cannot assume it is the only writer. These tests pin the properties the ruling made
release gates:

  * a record over `MAX_RECORD_BYTES` is REPLACED with a small `bus-record-oversize` notice, never
    written torn, and `append` still reports success;
  * concurrent appenders (threads here; the OS lock covers processes too) never interleave — every
    line is a whole, parseable JSON object;
  * a bounded read returns at most ~`max_bytes` per call, always makes progress on a well-formed
    bus, and lets a caller detect "more remains" — so a consumer need never parse the whole file;
  * reads stop at the committed EOF;
  * a failed append is soft (returns False), never fatal.

Isolation per CONTRACT §0.2: `FABRIC_BUS` is redirected into a `mkdtemp()` in `setUp` and restored
in `tearDown`; every test asserts the bus resolved inside the tmpdir before writing, so a bug here
can never touch the operator's live `~/.cockpit` bus.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import galaxybrain
from galaxybrain import bus


# Counts the lock timeouts behind append's soft failures. The concurrency tests allow an append
# to fail ONLY by a lock timeout (a reviewer's R1 on 5151a65): any other False, such as a write
# silently dropped, is a failure of the test.
LOCK_TIMEOUT_COUNTER = r"""
import contextlib, sys
from galaxybrain import bus
_real_lock, TIMEOUTS = bus.bus_lock, []

@contextlib.contextmanager
def _counting_lock(*a, **k):
    cm = _real_lock(*a, **k)
    try:
        v = cm.__enter__()
    except bus.BusLockTimeout:
        TIMEOUTS.append(1)
        raise
    try:
        yield v
    except BaseException:
        if not cm.__exit__(*sys.exc_info()):
            raise
    else:
        cm.__exit__(None, None, None)

bus.bus_lock = _counting_lock
"""


class BusDurabilityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-busdur-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved = {k: os.environ.get(k) for k in ("GB_BUS", "FABRIC_BUS", "GB_STATE", "FABRIC_STATE")}
        self.addCleanup(self._restore)
        # Every state and bus variable points INTO the tmpdir; none is popped. Popping GB_STATE and
        # FABRIC_STATE made state_home() fall back to the live ~/.fabric (katra 2026-10-29).
        os.environ["GB_STATE"] = os.path.join(self.tmp, "state")
        os.environ["FABRIC_STATE"] = os.path.join(self.tmp, "state")
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        self.assertTrue(bus.bus_path().startswith(self.tmp),
                        "bus resolved OUTSIDE the tmpdir (%s)" % bus.bus_path())
        self.assertTrue(galaxybrain.state_home().startswith(self.tmp),
                        "state_home resolved OUTSIDE the tmpdir (%s)" % galaxybrain.state_home())

    def _restore(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _records(self):
        text, _ = bus.read_from(0)
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def test_normal_event_round_trips(self):
        self.assertTrue(bus.append({"state": "ok", "source": "t", "msg": "hi"}))
        recs = self._records()
        self.assertEqual(1, len(recs))
        self.assertEqual("ok", recs[0]["state"])

    def test_oversize_record_becomes_a_bounded_notice(self):
        big = {"state": "big", "source": "t", "msg": "x" * bus.MAX_RECORD_BYTES}
        self.assertTrue(bus.append(big))  # success reported...
        recs = self._records()
        self.assertEqual(1, len(recs))
        self.assertEqual("bus-record-oversize", recs[0]["state"])  # ...but a NOTICE was written
        self.assertEqual("t", recs[0]["source"])                   # attribution preserved
        self.assertIn("big", recs[0]["msg"])                       # original state named
        with open(bus.bus_path(), "rb") as handle:
            raw = handle.read()
        self.assertLess(len(raw), bus.MAX_RECORD_BYTES)            # the oversize payload is gone

    def test_unencodable_event_is_soft_failure(self):
        self.assertFalse(bus.append({"bad": object()}))
        self.assertEqual([], self._records())

    def test_concurrent_appenders_never_interleave(self):
        # Every line on the bus is one SUCCESSFUL append, whole. A lock timeout is append's
        # documented soft failure (it returns False and writes nothing), and on a loaded disk it
        # happens: measured 2026-11-16 on fleet-node at load 14, fsync p50 352 ms and max 2.9 s
        # put 42 of 960 waiters past the 10 s lock. Those lines were never written, and append
        # said so. Lost means a True with no line, so the count compares lines to Trues, and
        # every False must be one of those lock timeouts (a reviewer's R1).
        counter = {}
        exec(LOCK_TIMEOUT_COUNTER, counter)
        self.addCleanup(setattr, bus, "bus_lock", counter["_real_lock"])
        ok = []
        def worker(n):
            for i in range(120):
                if bus.append({"state": "w%d" % n, "i": i, "source": "t", "pad": "y" * 300}):
                    ok.append(1)
        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        text, _ = bus.read_from(0)
        lines = [line for line in text.splitlines() if line.strip()]
        self.assertGreater(len(ok), 0)
        self.assertEqual(8 * 120 - len(ok), len(counter["TIMEOUTS"]),
                         "an append failed for a reason other than a lock timeout")
        self.assertEqual(len(ok), len(lines))
        for line in lines:
            json.loads(line)  # a torn line would raise here

    def test_bounded_read_makes_progress_and_reports_more(self):
        for i in range(60):
            bus.append({"state": "e%d" % i, "source": "t"})
        total = bus.committed_size()
        offset, chunks, seen = 0, 0, 0
        while True:
            text, new_offset = bus.read_from(offset, max_bytes=1)  # clamped up to MIN_READ_BYTES
            more = new_offset < total
            if new_offset == offset:
                break
            seen += len([line for line in text.splitlines() if line.strip()])
            offset = new_offset
            chunks += 1
            self.assertEqual(more, offset < total)
            self.assertLess(chunks, 500, "bounded read stalled / looped")
        self.assertEqual(60, seen)

    def test_concurrent_external_processes_never_interleave(self):
        # The MIXED-HARNESS parity case (a maintainer, 2026-08-21): a Codex session emitter is a
        # short-lived EXTERNAL process, so a burst of session-start events is many independent
        # processes appending at once. This exercises the cross-process flock/msvcrt lock, which
        # the in-process (threading.Lock) test above does not.
        child = ("import sys; sys.path.insert(0, %r)\n" % REPO_ROOT) + LOCK_TIMEOUT_COUNTER + (
            "ok = sum(bool(bus.append({'state': 'sess-start', 'emitter': sys.argv[1], 'i': i,\n"
            "    'source': 'codex/' + sys.argv[1], 'pad': 'z' * 500})) for i in range(25))\n"
            "print(ok, len(TIMEOUTS))\n")
        env = dict(os.environ)
        env["GB_BUS"] = bus.bus_path()
        env["FABRIC_BUS"] = bus.bus_path()
        procs = [subprocess.Popen([sys.executable, "-c", child, "p%d" % n], env=env,
                                  stdout=subprocess.PIPE, universal_newlines=True)
                 for n in range(6)]
        outs = [p.communicate()[0] for p in procs]
        rcs = [p.returncode for p in procs]
        self.assertTrue(all(rc == 0 for rc in rcs), rcs)
        counts = [tuple(int(x) for x in o.split()) for o in outs]
        written = sum(c[0] for c in counts)   # appends that returned True (see above)
        timeouts = sum(c[1] for c in counts)
        self.assertEqual(6 * 25 - written, timeouts,
                         "an append failed for a reason other than a lock timeout")
        with open(bus.bus_path(), encoding="utf-8") as f:
            lines = [line for line in f if line.strip()]
        self.assertGreater(written, 0)
        self.assertEqual(written, len(lines))
        for line in lines:
            json.loads(line)  # a torn line from an unlocked interleave would raise

    def test_read_stops_at_committed_eof(self):
        bus.append({"state": "a", "source": "t"})
        text, off = bus.read_from(0)
        self.assertEqual(off, bus.committed_size())
        # a torn trailing line (a peer mid-append) is not surfaced
        with open(bus.bus_path(), "ab") as f:
            f.write(b'{"state": "half"')  # no newline
        text2, off2 = bus.read_from(off)
        self.assertEqual("", text2)
        self.assertEqual(off, off2)


class CustomStateDirIsolatesItsBusTest(unittest.TestCase):
    """A NON-DEFAULT state dir keeps its bus inside itself. Fixed 97bb0e1, untested until now.

    This is the guarantee that makes `GB_STATE` a real sandbox, and it is the one whose
    failure cannot be undone: `bus_path()` used to fall back to the live `~/.cockpit` bus
    whenever that directory existed, even with `GB_STATE` pointed elsewhere for isolation.
    That wrote 9 phantom `runner/*` events into the maintainer's real bus on 2026-08-21, and
    the bus is append-only, so they are still there.

    97bb0e1 fixed it and changed `galaxybrain/bus.py` alone — no test came with it, so for
    four days the property was held by code and a comment. Every other test in this suite
    redirects `FABRIC_BUS` explicitly, which means none of them would notice the fallback
    coming back: they never exercise the resolution path that broke. This does.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-busisolation-")
        self.keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS", "CC_COCKPIT_STATE")
        self._saved = dict((k, os.environ.get(k)) for k in self.keys)

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _resolve(self, state_dir, cockpit_dir):
        """bus_path() with a custom state dir, NO explicit bus, and a cockpit that exists."""
        for key in ("GB_BUS", "FABRIC_BUS"):
            os.environ.pop(key, None)
        for key in ("GB_STATE", "FABRIC_STATE"):
            os.environ[key] = state_dir
        os.environ["CC_COCKPIT_STATE"] = cockpit_dir
        return bus.bus_path()

    def test_a_custom_state_dir_does_not_fall_back_to_an_existing_cockpit(self):
        state = os.path.join(self.tmp, "state")
        cockpit = os.path.join(self.tmp, "cockpit")
        os.makedirs(state)
        os.makedirs(cockpit)
        # The cockpit is real and has a real bus file — the exact condition that triggered it.
        with open(os.path.join(cockpit, "events.jsonl"), "w", encoding="utf-8") as handle:
            handle.write('{"state": "pre-existing", "source": "not-us"}\n')

        resolved = self._resolve(state, cockpit)
        self.assertTrue(resolved.startswith(state),
                        "bus escaped the custom state dir to %s" % resolved)
        self.assertNotIn("cockpit", resolved)

    def test_appending_under_a_custom_state_dir_leaves_the_cockpit_byte_identical(self):
        """The property that actually matters: not just where it points, but what it touches."""
        state = os.path.join(self.tmp, "state2")
        cockpit = os.path.join(self.tmp, "cockpit2")
        os.makedirs(state)
        os.makedirs(cockpit)
        cockpit_bus = os.path.join(cockpit, "events.jsonl")
        original = '{"state": "runner-online", "source": "runner/real"}\n'
        with open(cockpit_bus, "w", encoding="utf-8") as handle:
            handle.write(original)

        self._resolve(state, cockpit)
        for i in range(5):
            bus.append({"state": "session-started", "source": "test/%d" % i})

        with open(cockpit_bus, encoding="utf-8") as handle:
            self.assertEqual(original, handle.read(),
                             "an append under a custom state dir reached the cockpit bus")
        with open(bus.bus_path(), encoding="utf-8") as handle:
            self.assertEqual(5, len([ln for ln in handle if ln.strip()]))

    def test_the_default_state_dir_still_defers_to_the_cockpit(self):
        """The other half of the ruling: the conductor sets the DEFAULT and wants the shared bus.

        Asserted so a future 'fix' cannot isolate everything and quietly cut the conductor off
        from the cockpit's shared bus, which is the behaviour 97bb0e1 deliberately preserved.
        """
        from galaxybrain import DEFAULT_STATE

        cockpit = os.path.join(self.tmp, "cockpit3")
        os.makedirs(cockpit)
        with open(os.path.join(cockpit, "events.jsonl"), "w", encoding="utf-8") as handle:
            handle.write("")
        resolved = self._resolve(os.path.expanduser(DEFAULT_STATE), cockpit)
        self.assertEqual(os.path.join(cockpit, "events.jsonl"), resolved,
                         "the default state dir must still use the cockpit's shared bus")


class BusPathFixedForAProcessTest(unittest.TestCase):
    """Windows rows 10/15 (brainstem's design): bus_path() reads whether the cockpit exists once
    per environment, so a process never moves bus mid-life; a changed environment re-resolves;
    a fresh process sees the cockpit."""

    KEYS = ("GB_BUS", "FABRIC_BUS", "GB_STATE", "FABRIC_STATE", "CC_COCKPIT_STATE", "HOME",
            "USERPROFILE")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-buspath-")
        self._saved = dict((k, os.environ.get(k)) for k in self.KEYS)
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(self.home, ".fabric"))
        for key in ("GB_BUS", "FABRIC_BUS", "GB_STATE", "FABRIC_STATE", "CC_COCKPIT_STATE"):
            os.environ.pop(key, None)
        os.environ["HOME"] = os.environ["USERPROFILE"] = self.home   # the DEFAULT state dir

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_cockpit_that_appears_later_does_not_move_this_process(self):
        first = bus.bus_path()
        self.assertEqual(os.path.join(self.home, ".fabric", "events.jsonl"), first)
        os.makedirs(os.path.join(self.home, ".cockpit"))            # a brainstem tool made it
        self.assertEqual(first, bus.bus_path(), "the bus moved mid-life")

    def test_a_changed_environment_gives_its_own_path(self):
        bus.bus_path()
        explicit = os.path.join(self.tmp, "explicit.jsonl")
        os.environ["GB_BUS"] = explicit
        self.assertEqual(os.path.abspath(explicit), bus.bus_path())
        os.environ.pop("GB_BUS")
        self.assertEqual(os.path.join(self.home, ".fabric", "events.jsonl"), bus.bus_path())

    def test_a_fresh_process_sees_the_cockpit(self):
        bus.bus_path()
        os.makedirs(os.path.join(self.home, ".cockpit"))
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = subprocess.run([sys.executable, "-c", "from galaxybrain import bus; print(bus.bus_path())"],
                             capture_output=True, text=True, encoding="utf-8", cwd=here,
                             env=dict(os.environ, PYTHONPATH=here), timeout=60)
        self.assertEqual(0, out.returncode, out.stderr)
        self.assertEqual(os.path.join(os.path.abspath(os.path.join(self.home, ".cockpit")),
                                      "events.jsonl"), out.stdout.strip())


class BusGenerationTest(unittest.TestCase):
    """The bus generation: an identity for the FILE, not for its contents or its size.

    It exists because `federation`'s two rotation signals are both size arguments — the far
    end states a lower offset, or the origin is smaller than last time — and a bus that is
    deleted, recreated and regrown past its old size between two polls trips neither. Those
    new lines then lose to `origin_offset <= last` and are skipped as duplicates, so the
    origin's whole future disappears without a single event saying so.

    These pin the properties `federation` will rely on, so the wire half can be built against
    a foundation that is already asserted rather than assumed.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-generation-")
        self.keys = ("GB_STATE", "FABRIC_STATE", "GB_BUS", "FABRIC_BUS")
        self._saved = dict((k, os.environ.get(k)) for k in self.keys)
        for key in ("GB_STATE", "FABRIC_STATE"):
            os.environ[key] = self.tmp
        for key in ("GB_BUS", "FABRIC_BUS"):
            os.environ[key] = os.path.join(self.tmp, "events.jsonl")
        self.assertTrue(bus.bus_path().startswith(self.tmp))

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_bus_that_does_not_exist_has_no_generation_when_not_minting(self):
        self.assertEqual("", bus.read_generation(mint_if_absent=False))

    def test_creating_the_bus_mints_one_and_appending_does_not_change_it(self):
        bus.append({"state": "runner-online", "source": "t"})
        first = bus.read_generation()
        self.assertTrue(first, "no generation was minted when the bus was created")
        self.assertEqual(32, len(first), "expected %d hex bytes" % bus.GENERATION_BYTES)
        for _ in range(5):
            bus.append({"state": "runner-online", "source": "t"})
        self.assertEqual(first, bus.read_generation(),
                         "the generation moved while merely appending — it identifies the "
                         "FILE, and a mirror would read that as a rotation that never happened")

    def test_recreating_the_bus_mints_a_different_one(self):
        """The case the size checks cannot see, in the shape that actually loses data."""
        bus.append({"state": "runner-online", "source": "t"})
        before = bus.read_generation()
        size_before = bus.committed_size()

        os.remove(bus.bus_path())
        # Regrow PAST the old size, which is what defeats `observed < prior_size`.
        for i in range(20):
            bus.append({"state": "runner-online", "source": "t", "msg": "x" * 50})
        self.assertGreater(bus.committed_size(), size_before,
                           "this test is only meaningful if the new file is BIGGER")

        after = bus.read_generation()
        self.assertTrue(after)
        self.assertNotEqual(before, after,
                            "a recreated bus kept its generation: the one signal that "
                            "survives a regrow-past-old-size rotation just went silent")

    def test_truncating_in_place_keeps_the_generation_because_size_already_catches_it(self):
        """The two mechanisms are complementary, and this pins the division of labour.

        A truncate leaves the same file, so the generation is unchanged — correct, and not a
        gap: `observed < prior_size` sees it. The generation exists for the case where the
        file is *replaced*, which is exactly when a size comparison has nothing to say.
        """
        for _ in range(5):
            bus.append({"state": "runner-online", "source": "t", "msg": "y" * 50})
        before = bus.read_generation()
        with open(bus.bus_path(), "w", encoding="utf-8") as handle:
            handle.write("")
        self.assertEqual(0, bus.committed_size())
        self.assertEqual(before, bus.read_generation())

    def test_an_existing_bus_with_no_sidecar_mints_one_on_read(self):
        """The upgrade path: a bus older than this field gets a generation from now on."""
        bus.append({"state": "runner-online", "source": "t"})
        os.remove(bus.generation_path())
        self.assertEqual("", bus.read_generation(mint_if_absent=False))
        minted = bus.read_generation()
        self.assertTrue(minted, "an existing bus never acquired a generation")
        self.assertEqual(minted, bus.read_generation(), "minting was not idempotent")

    def test_the_sidecar_is_private_and_beside_the_bus(self):
        bus.append({"state": "runner-online", "source": "t"})
        path = bus.generation_path()
        self.assertEqual(bus.bus_path() + ".generation", path)
        if os.name != "nt":
            self.assertEqual(0o600, os.stat(path).st_mode & 0o777)

    def test_the_generation_never_lands_in_the_bus_itself(self):
        """It is a sidecar precisely so byte 0 does not move for existing cursors."""
        bus.append({"state": "runner-online", "source": "t"})
        with open(bus.bus_path(), encoding="utf-8") as handle:
            lines = [ln for ln in handle if ln.strip()]
        self.assertEqual(1, len(lines), "something other than the event was written to the bus")
        self.assertNotIn("generation", lines[0])


class BusCapacityPolicyTest(unittest.TestCase):
    """The published capacity policy: thresholds, boundaries, and the action they name.

    The bus is append-only and rotation is FORBIDDEN by design, so it grows forever and
    nothing in this repo will ever shrink it. That makes a threshold-with-an-action the only
    honest thing to publish — a growth number alone is an observation, and a threshold alone
    is a worry. These pin the boundaries exactly, because an off-by-one at a threshold is the
    kind of bug that only shows up on the day it matters.
    """

    def test_the_boundaries_are_inclusive_at_the_line(self):
        self.assertEqual(bus.CAPACITY_OK, bus.capacity_status(0)[0])
        self.assertEqual(bus.CAPACITY_OK, bus.capacity_status(bus.BUS_WARN_BYTES - 1)[0])
        self.assertEqual(bus.CAPACITY_WARN, bus.capacity_status(bus.BUS_WARN_BYTES)[0])
        self.assertEqual(bus.CAPACITY_WARN, bus.capacity_status(bus.BUS_HARD_BYTES - 1)[0])
        self.assertEqual(bus.CAPACITY_HARD, bus.capacity_status(bus.BUS_HARD_BYTES)[0])

    def test_the_hard_message_names_the_procedure_not_just_the_problem(self):
        _status, message = bus.capacity_status(bus.BUS_HARD_BYTES)
        self.assertIn("docs/TASKS.md", message)
        self.assertIn("generation", message,
                      "the hard-line action is the sealed archive, and the generation is what "
                      "makes that archive visible to a mirror instead of silent")

    def test_a_size_below_a_line_never_renders_as_that_line(self):
        """Floored, not rounded — the display bug this caught during development.

        `human_bytes` rounded, so one byte under the warn line printed "1024.0 MiB" and one
        byte under the hard line printed "4.0 GiB ... hard line at 4.0 GiB". A capacity report
        whose own numbers read as self-contradictory is worse than no report.
        """
        self.assertIn("1023.9 MiB", bus.capacity_status(bus.BUS_WARN_BYTES - 1)[1])
        self.assertIn("3.9 GiB", bus.capacity_status(bus.BUS_HARD_BYTES - 1)[1])

    def test_a_nonsense_size_is_treated_as_empty_rather_than_raising(self):
        """Same posture as the rest of this module: a report never becomes the incident."""
        for junk in (None, "", "big", object()):
            status, _message = bus.capacity_status(junk)
            self.assertEqual(bus.CAPACITY_OK, status)

    def test_human_bytes_covers_each_unit(self):
        self.assertEqual("0 B", bus.human_bytes(0))
        self.assertEqual("512 B", bus.human_bytes(512))
        self.assertEqual("1.0 KiB", bus.human_bytes(1024))
        self.assertEqual("1.0 MiB", bus.human_bytes(1024 ** 2))
        self.assertEqual("2.0 GiB", bus.human_bytes(2 * 1024 ** 3))
        self.assertEqual("0 B", bus.human_bytes("not a number"))


if __name__ == "__main__":
    unittest.main()
