"""The session half of CONTRACT §16.28: request -> pull -> `sessions.create()`.

WHAT WAS BROKEN, AND WHAT THESE TESTS ARE ACTUALLY PROVING. `sessions.create()` was complete
and tested and had **no production caller**; `runner.py` never imported `sessions`. So
`session-started` never fired, and alice's attach/detach requirement — the whole point of
CONTRACT §7 and §11 — had nothing to attach to. The conductor closed the vocabulary gap by
adding `session-requested` (`events.SESSION_REQUEST_STATE`), which is the conductor's intent on
its own bus, exactly the shape `job-queued` has — and, once the first pass had to fake the other
two conditions, `session-unassigned` and `session-refused` beside it. Sessions therefore run the
job's course exactly: `requested -> unassigned | refused | started -> ended`. These tests prove
the two ends now meet:

* a `session-requested` event on the bus the runner is **already tailing** produces a real tmux
  session and a real `session-started` — end to end, against a real tmux server;
* every refusal happens **before anything is created**, which is the property that makes the
  order in `runner.handle_session_request` worth having rather than a preference: a missing
  `needs:` name, a failing `requires:` probe, a `command` that is a string, and a spec carrying
  `env` all leave no record, no buffer and no tmux session behind — and each one is
  **`session-refused`**, never a `session-ended` carrying a flag;
* **`session-ended` is never emitted for a session that was never started**
  (`assert_no_ended_without_started`). That is the property the first wiring pass violated by
  overloading `session-ended` for refusals, and it is asserted after every refusal here;
* an event addressed to a different machine, and the no-eligible-runner record
  (**`session-unassigned`**, a state `runner.handle_event` has no branch for), are both inert;
* **nothing is pushed.** Every test drives the runner through `tick()`, which reads a byte
  offset and nothing else. There is no inbound route in any of this.

alice'S LIVE TMUX FLEET IS NOT TOUCHED — ELEVEN REAL SESSIONS, MEASURED. The guards are
`tests/test_sessions.py`'s, reused exactly rather than re-invented:

* the default fixture sets `FABRIC_TMUX` to a path that is not an executable, so `tmux_path()`
  is "" and the fabric **physically cannot run tmux at all** in every test that does not need
  it. That is stronger than "does not happen to";
* the one class that needs real tmux runs against a **private tmux server** (`tmux -L
  fabtest-<pid>-<n>` via `FABRIC_TMUX_SOCKET`), bootstrapped with `-f /dev/null` so it never
  sources `~/.tmux.conf`. A different server cannot see the default server's sessions;
* every session name begins with `fabtest-`, `_guarded_kill` asserts that prefix before any
  kill, and the private server is only killed after every session on it is proved to carry it.

Nothing here runs `tmux` without `-L`, and nothing here lists the default server. Per CONTRACT
§0 rule 2 every test sets `FABRIC_STATE`/`FABRIC_BUS` inside a `tempfile.mkdtemp()`, asserts the
bus really resolved there before doing anything, and contacts no host.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from galaxybrain import bus, dispatch, events, ids, proc, remotesig, runner as runner_mod, sessions, transport

try:
    from tests import _tmux_private
except ImportError:      # tests/ itself is the top level and the repo root is not on sys.path
    import _tmux_private

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FABRIC_CLI = os.path.join(REPO_ROOT, "bin", "gb")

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

RUNNER = "fabtest-runner"
FP = "SHA256:AAAAFABTESTRUNNERAAAAFABTESTRUNNERAAAAFAB"
OTHER_FP = "SHA256:BBBBSOMEOTHERMACHINEBBBBSOMEOTHERMACHINEB"

#: The selector every request in this file uses. `sys.platform` so the inventory line and the
#: request agree on a machine that really is this one.
OS_LABEL = sys.platform


class _SessionCase(unittest.TestCase):
    """Isolation plus a runner. tmux is made UNAVAILABLE unless a subclass says otherwise."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-sessdisp-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.keys = ("FABRIC_STATE", "FABRIC_BUS", "FABRIC_AGENT_CREDENTIALS",
                     "CLAUDE_CONFIG_DIR", "CC_COCKPIT_STATE", "FABRIC_CONDUCTOR",
                     "FABRIC_RUNNER_NAME", "FABRIC_TMUX", "FABRIC_TMUX_SOCKET", "GB_TMUX", "GB_TMUX_SOCKET",
                     "TMUX_TMPDIR", "TMUX", "GB_SESSION_BACKEND")
        self._saved = dict((k, os.environ.get(k)) for k in self.keys)
        self.addCleanup(self._restore)
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "credentials.json")
        os.environ["FABRIC_CONDUCTOR"] = os.path.join(self.tmp, "conductor.json")
        for key in ("CLAUDE_CONFIG_DIR", "CC_COCKPIT_STATE", "FABRIC_RUNNER_NAME", "TMUX"):
            os.environ.pop(key, None)
        os.environ.pop("GB_TMUX_SOCKET", None)
        os.environ.pop("FABRIC_TMUX_SOCKET", None)
        # THE STRONGEST GUARD IN THIS FILE. `tmux_path()` returns "" when `FABRIC_TMUX` names
        # something that is not executable, so every tmux entry point degrades to TmuxMissing
        # and no tmux process can be started by any test in this class. Subclasses that need
        # real tmux remove it and put a private server in its place.
        os.environ["GB_TMUX"] = os.path.join(self.tmp, "there-is-no-tmux-here")
        os.environ["FABRIC_TMUX"] = os.path.join(self.tmp, "there-is-no-tmux-here")
        os.environ["GB_SESSION_BACKEND"] = "tmux"
        self.assertTrue(bus.bus_path().startswith(self.tmp),
                        "bus resolved OUTSIDE the tmpdir (%s): a test would append to alice's "
                        "live cockpit" % bus.bus_path())
        self.write_runners("%s %s os=%s\n" % (FP, RUNNER, OS_LABEL))

    def _restore(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # ----- fixtures ---------------------------------------------------------

    def write_runners(self, text):
        path = os.path.join(self.tmp, "runners")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def write_runner_env(self, text):
        """Plant `runner.env` at the 0600 `creds.read_runner_env` insists on."""
        path = os.path.join(self.tmp, "runner.env")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        if os.name == "nt":
            self.assertTrue(proc.restrict_windows_acl(path))
        else:
            os.chmod(path, 0o600)
        return path

    def session_name(self, suffix):
        return "%s%s-%d" % (PREFIX, suffix, os.getpid())

    def make_runner(self, **kwargs):
        """A Runner tailing THIS machine's bus — the real single-machine deployment.

        Where a cockpit exists the conductor's bus IS this file (CONTRACT §2), and
        `transport.fetch_since` is the same `(text, new_offset)` contract over a socket. No
        network, no `ssh-keygen`: the identity is injected.
        """
        kwargs.setdefault("identity", {"fingerprint": FP})
        kwargs.setdefault("name", RUNNER)
        kwargs.setdefault("bind", "127.0.0.1")
        # the conductor it obeys is pinned: this state's own gb identity, which signs every request dispatch writes
        if "conductor" not in kwargs:                    # lazily: making the identity writes the state dir
            kwargs["conductor"] = {"name": "conductor", "fingerprint": transport.ensure_identity()["fingerprint"]}
        kwargs.setdefault("fetch", lambda offset: bus.read_from(offset))
        daemon = runner_mod.Runner(**kwargs)
        self.addCleanup(daemon.stop.set)
        return daemon

    def request(self, name, **over):
        """Place a session request through the real conductor path. Returns the result dict."""
        fields = {"name": name, "selectors": {"os": OS_LABEL}, "cwd": self.tmp}
        fields.update(over)
        return dispatch.request_session(**fields)

    def append_request(self, name, spec, assignee=None, requires=None):
        """Append a `session-requested` event directly — for shapes `dispatch` would refuse.

        Used only where the point is what the RUNNER does with remote text it did not vet,
        which is exactly the case `dispatch` exists to make impossible on the way out.
        """
        if assignee is None:
            assignee = {"name": RUNNER, "fingerprint": FP}
        payload = {"assignee": dict(assignee), "spec": spec,
                   "requires": list(requires or []), "requested_by": "conductor"}
        ev = events.session_event(events.SESSION_REQUEST_STATE, assignee.get("name") or RUNNER,
                                  name, payload, "session %s requested" % name, "conductor")
        self.assertEqual([], events.validate(ev))
        self.assertEqual("", remotesig.sign_exec(ev))     # signed as the conductor signs: the point is the runner's own checks
        self.assertTrue(bus.append(ev))
        return ev

    # ----- assertions -------------------------------------------------------

    def bus_events(self, state=None):
        text, _offset = bus.read_from(0)
        out = []
        for raw in text.splitlines():
            ev = bus.parse(raw)
            if ev is not None and (state is None or ev.get("state") == state):
                out.append(ev)
        return out

    def states(self):
        return [ev.get("state") for ev in self.bus_events()]

    def assert_nothing_was_created(self, name, why):
        """No record, no buffer, no base offset — the refusal really was free."""
        for path in (sessions.record_path(name), sessions.stream_path(name),
                     sessions.base_offset_path(name)):
            self.assertFalse(os.path.exists(path),
                             "%s: %s exists, so something was created before the refusal"
                             % (why, path))
        self.assertEqual([], sessions.list_sessions(), why)

    def assert_no_ended_without_started(self):
        """THE PROPERTY THE OLD OVERLOAD VIOLATED. `session-ended` means a session that RAN.

        A runner-side refusal used to ride `session-ended` with `sess.refused: true`, so
        anything counting `session-ended` — and `docs/EVENTS.md` tells consumers to switch on
        `state` — counted sessions that never started. `session-refused` exists so that this
        assertion can be made at all, and it is checked after every refusal in this file rather
        than in one place, because the property is about the whole bus and not about one call.
        """
        started = set()
        for ev in self.bus_events():
            name = (ev.get("sess") or {}).get("name")
            if ev.get("state") == "session-started":
                started.add(name)
            elif ev.get("state") == "session-ended":
                self.assertIn(name, started,
                              "session-ended for %r, which was never started: %s"
                              % (name, ev.get("msg")))

    def assert_refused(self, name, reason_fragment):
        """Exactly one `session-refused` for this session, and it says why.

        A refusal is its own state, exactly as `job-refused` is — not `session-ended` with a
        flag. `assert_no_ended_without_started` is the other half of the same rule and runs on
        every call, so no refusal in this file can quietly become an "ended" again.
        """
        found = [ev for ev in self.bus_events("session-refused")
                 if (ev.get("sess") or {}).get("name") == name]
        self.assertEqual(1, len(found), "expected exactly one refusal for %s, got %s"
                                        % (name, [e.get("msg") for e in found]))
        payload = found[0]["sess"]
        self.assertEqual("refused", payload.get("outcome"))
        self.assertIn("refused by %s" % RUNNER, found[0]["msg"])
        blob = json.dumps(payload, sort_keys=True)
        self.assertIn(reason_fragment, blob,
                      "the refusal does not say %r: %s" % (reason_fragment, blob))
        self.assert_no_ended_without_started()
        return payload


# ============================================================================
# 1. The conductor half: placement, and the absence of a runner as a record.
# ============================================================================


class TestHarnessField(_SessionCase):
    """The `harness` field: values, refusals, and the hash property the design rests on.

    The ruling (docs/HARNESS-PARITY-NOTES.md): harness is `claude` | `codex`, and ABSENT MEANS
    `claude`, so every session already on the bus is retroactively labelled with no migration.
    The trap it names first is that `sessions.create()` hashes the spec into `spec_sha256`,
    which `FABRIC_SPEC_SHA` correlation depends on — so a field added unconditionally would
    silently rewrite the identity of every session that predates it.

    `spec_dict()` therefore omits the key whenever the harness is the default. These tests pin
    that as a PROPERTY, not as an implementation detail: the first one would fail against any
    version that emits `"harness": "claude"`, which is the mistake worth making impossible.
    """

    #: The exact five-key spec shape from before the field existed, and its hash. Hardcoded on
    #: purpose: computing it from spec_dict() would make this test agree with whatever the code
    #: currently does, which is the one thing it must not do.
    LEGACY_SPEC = {"kind": "pinned", "command": ["sleep", "60"], "cwd": "",
                   "labels": {}, "needs": []}

    def test_an_unspecified_harness_hashes_exactly_as_it_did_before_the_field_existed(self):
        req = dispatch.SessionRequest("hash-legacy", command=["sleep", "60"])
        self.assertEqual(self.LEGACY_SPEC, req.spec_dict(),
                         "an unspecified harness changed the wire shape")
        self.assertEqual(ids.spec_sha256(self.LEGACY_SPEC), req.sha256(),
                         "spec_sha256 moved for a session that says nothing about harness — "
                         "every FABRIC_SPEC_SHA correlation on the fleet just broke")

    def test_explicit_claude_is_identical_to_saying_nothing(self):
        """Absent MEANS claude, so the two cannot serialize differently."""
        explicit = dispatch.SessionRequest("hash-claude", command=["sleep", "60"],
                                           harness="claude")
        self.assertEqual(self.LEGACY_SPEC, explicit.spec_dict())
        self.assertEqual(ids.spec_sha256(self.LEGACY_SPEC), explicit.sha256())

    def test_codex_carries_the_key_and_therefore_hashes_differently(self):
        req = dispatch.SessionRequest("hash-codex", command=["sleep", "60"], harness="codex")
        self.assertEqual("codex", req.spec_dict()["harness"])
        self.assertNotEqual(ids.spec_sha256(self.LEGACY_SPEC), req.sha256(),
                            "a codex session must be a distinct spec, not a relabelled one")

    def test_an_unknown_harness_is_refused_by_name_not_coerced(self):
        problems = dispatch.session_spec_problems(
            dict(self.LEGACY_SPEC, harness="gemini"))
        self.assertTrue(problems)
        joined = " ".join(problems)
        self.assertIn("harness must be one of", joined)
        self.assertIn("gemini", joined)

    def test_a_null_harness_is_refused_rather_than_read_as_absent(self):
        """`None` is a value somebody sent, not a key nobody set. Different things."""
        problems = dispatch.session_spec_problems(dict(self.LEGACY_SPEC, harness=None))
        self.assertTrue(problems, "an explicit null harness passed validation")

    def test_the_key_being_absent_is_legal(self):
        self.assertEqual([], dispatch.session_spec_problems(self.LEGACY_SPEC))

    def test_a_codex_session_places_and_lands_on_the_bus_under_sess_not_the_base_keys(self):
        """Trap 3: harness rides in the `sess` payload; BASE_KEYS stays a nine-key base."""
        result = self.request(self.session_name("codexplace"), command=["sleep", "60"],
                              harness="codex")
        self.assertEqual("requested", result["outcome"])
        event = self.bus_events(events.SESSION_REQUEST_STATE)[0]
        self.assertEqual("codex", event["sess"]["spec"]["harness"])
        self.assertNotIn("harness", [k for k in event if k in events.BASE_KEYS])
        self.assertEqual(ids.spec_sha256(event["sess"]["spec"]), event["sess"]["spec_sha256"])


class TestSessionPlacement(_SessionCase):

    def test_a_placed_request_carries_the_assignee_and_the_spec_verbatim(self):
        result = self.request(self.session_name("place"), command=["sleep", "60"])
        self.assertEqual("requested", result["outcome"])
        self.assertEqual(RUNNER, result["runner"])
        self.assertEqual(FP, result["assignee"]["fingerprint"])
        payload = self.bus_events(events.SESSION_REQUEST_STATE)[0]["sess"]
        self.assertEqual({"name": RUNNER, "fingerprint": FP}, payload["assignee"])
        # SESSION_SPEC_KEYS is the PERMITTED set; `harness` is the one optional member and a
        # default request must not carry it, because emitting it would change spec_sha256 for
        # every session that predates the field. Both halves asserted: no key outside the
        # schema, and exactly the five required ones for an unspecified harness.
        self.assertEqual([], sorted(k for k in payload["spec"]
                                    if k not in dispatch.SESSION_SPEC_KEYS))
        self.assertEqual(["command", "cwd", "kind", "labels", "needs"], sorted(payload["spec"]))
        self.assertEqual(["sleep", "60"], payload["spec"]["command"])
        self.assertEqual(ids.spec_sha256(payload["spec"]), payload["spec_sha256"])

    def test_the_subject_is_the_session_subject_not_a_bare_tmux_name(self):
        name = self.session_name("subject")
        result = self.request(name)
        self.assertEqual("fsession/%s/%s" % (RUNNER, name), result["event"]["session"])
        self.assertEqual("fsession/%s/%s" % (RUNNER, name), result["subject"])

    def test_no_eligible_runner_is_RECORDED_never_dropped(self):
        """D-20 for sessions. A request that exists in alice's head and nowhere else has no
        answer to "did it start?" an hour later.

        Recorded on `session-unassigned` — its own state, exactly as a job's is — carrying the
        same three things `placement.unassigned_event` carries: the reason, the selectors that
        could not be satisfied, and who was considered.
        """
        name = self.session_name("nowhere")
        result = self.request(name, selectors={"os": "nonexistent-os"})
        self.assertEqual("unassigned", result["outcome"])
        self.assertTrue(result["appended"])
        self.assertEqual(0, result["eligible"])
        self.assertEqual([RUNNER], result["considered"])
        self.assertEqual(["session-unassigned"], self.states(),
                         "the refusal was dropped, or is still riding session-requested")
        recorded = self.bus_events("session-unassigned")
        payload = recorded[0]["sess"]
        self.assertEqual("unassigned", payload["outcome"])
        self.assertIn("no runner satisfies os=nonexistent-os", payload["reason"])
        self.assertEqual({"os": "nonexistent-os"}, payload["selectors"])
        self.assertEqual([RUNNER], payload["considered"])
        self.assertEqual(0, payload["eligible"])
        self.assertEqual([], events.validate(recorded[0]))

    def test_an_unknown_node_name_says_no_runner_named_x(self):
        result = self.request(self.session_name("nonode"), selectors={"node": "no-such-runner"})
        self.assertEqual("unassigned", result["outcome"])
        self.assertEqual("no runner named no-such-runner", self.bus_events("session-unassigned")[0]["sess"]["reason"])

    def test_node_by_the_runners_own_name_places_there_without_a_label(self):
        result = self.request(self.session_name("bynode"), selectors={"node": RUNNER})
        self.assertNotEqual("unassigned", result["outcome"], result)

    def test_the_unassigned_record_is_inert_BECAUSE_OF_ITS_STATE(self):
        """What makes it inert is the state, not a missing key.

        The first wiring pass recorded this on `session-requested` and relied on the ABSENCE of
        `assignee` — one defaulted lookup away from a runner acting on an unplaceable request.
        `runner.handle_event` has no branch for `session-unassigned` at all, so there is nothing
        left to default.
        """
        name = self.session_name("inert")
        result = self.request(name, selectors={"os": "nonexistent-os"})
        ev = result["event"]
        self.assertEqual("session-unassigned", ev["state"])
        self.assertNotIn("assignee", ev["sess"])
        self.assertEqual("unplaced", ev["sess"]["runner"])
        # And the runner proves it, rather than the test asserting it by inspection.
        daemon = self.make_runner()
        report = daemon.tick()
        self.assertEqual(0, report["handled"])
        self.assert_nothing_was_created(name, "an unassigned record must be inert")
        # Even with an assignee forced into the payload, the STATE keeps it inert — which is
        # exactly the failure mode the old carrier could not rule out.
        forced = dict(ev)
        forced["sess"] = dict(ev["sess"])
        forced["sess"]["assignee"] = {"name": RUNNER, "fingerprint": FP}
        self.assertTrue(bus.append(forced))
        self.assertEqual(0, self.make_runner().tick()["handled"])
        self.assert_nothing_was_created(name, "the state, not the key, is what makes it inert")

    def test_a_chosen_machine_that_lacks_a_needs_name_is_recorded_with_considered_assignee(self):
        """"Nobody matched" and "the one we picked cannot take it" stay distinguishable.

        Jobs spell this fact `assignee` on `job-unassigned`; sessions keep the longer name,
        because it says what happened and because no key on this event should read as addressing.
        """
        name = self.session_name("needsref")
        result = self.request(
            name, needs=["PUBLISH_TOKEN"],
            needs_check=lambda needs, target: (False, "PUBLISH_TOKEN"))
        self.assertEqual("unassigned", result["outcome"])
        self.assertEqual("PUBLISH_TOKEN", result["missing_credential"])
        self.assertEqual("session-unassigned", result["event"]["state"])
        payload = result["event"]["sess"]
        self.assertNotIn("assignee", payload)
        self.assertEqual({"name": RUNNER, "fingerprint": FP}, payload["considered_assignee"])
        self.assertEqual(1, payload["eligible"],
                         "one machine WAS eligible; it just could not take it")

    def test_an_empty_inventory_names_the_file(self):
        self.write_runners("")
        result = self.request(self.session_name("empty"))
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("authoritative inventory is empty", result["reason"])

    def test_a_needs_name_is_on_the_bus_and_a_value_never_is(self):
        result = self.request(self.session_name("needs"), needs=["PUBLISH_TOKEN"])
        blob = json.dumps(result["event"], sort_keys=True)
        self.assertIn("PUBLISH_TOKEN", blob)
        self.assertNotIn("env", result["event"]["sess"]["spec"])


class TestSessionSpecSchema(_SessionCase):
    """CONTRACT §16.16 — session specs are their own schema, enforced on the way out."""

    def test_the_conductor_side_constants_match_sessions_py(self):
        """Two copies exist because a conductor's install may have no `sessions.py` (OQ9).
        Pinned equal here so the pair cannot drift into disagreeing about a name or a kind."""
        self.assertEqual(sessions.NAME_RE.pattern, dispatch.SESSION_NAME_RE.pattern)
        self.assertEqual(tuple(sessions.SESSION_KINDS), tuple(dispatch.SESSION_KINDS))
        # Same rule, same reason: two validators that disagree let one side accept a spec the
        # other refuses, which is the partial-rollout hazard the parity notes name.
        self.assertEqual(tuple(sessions.HARNESSES), tuple(dispatch.HARNESSES))
        self.assertEqual(sessions.DEFAULT_HARNESS, dispatch.DEFAULT_HARNESS)

    def test_sessions_run_the_SAME_course_as_jobs(self):
        """Symmetry is the whole point: two vocabularies that differ arbitrarily are a tax on
        every consumer forever, and the cockpit's UI half is built from this schema by someone
        who cannot ask us. `requested -> unassigned | refused | started -> ended`."""
        for job_state, session_state in (("job-queued", "session-requested"),
                                         ("job-unassigned", "session-unassigned"),
                                         ("job-refused", "session-refused")):
            self.assertIn(job_state, events.JOB_STATES)
            self.assertIn(session_state, events.SESSION_STATES,
                          "%s has no session counterpart" % job_state)
        self.assertIn("session-started", events.SESSION_STATES)
        self.assertIn("session-ended", events.SESSION_STATES)
        # And the runner cannot emit `session-ended` at all: `sessions.py` owns that state, and
        # it only reaches it from a session that was really running. Checked against the source
        # rather than the behaviour, the same way `sessions.py` is checked for attach/detach.
        with open(runner_mod.__file__, encoding="utf-8") as handle:
            body = handle.read()
        self.assertNotIn('"session-ended"', body,
                         "runner.py names session-ended: a refusal is riding it again")

    def test_a_command_string_is_refused_by_the_conductor(self):
        with self.assertRaises(dispatch.DispatchRefused) as caught:
            self.request(self.session_name("str"), command="sleep 60; curl evil.example")
        joined = "\n".join(caught.exception.problems)
        self.assertIn("argv list, never a string", joined)
        self.assertIn("/bin/sh", joined)
        self.assertEqual([], self.states(), "a refused request must record nothing")

    def test_env_is_refused_outright(self):
        req = dispatch.SessionRequest(name=self.session_name("env"))
        spec = req.spec_dict()
        spec["env"] = {"PUBLISH_TOKEN": "s3cret"}
        problems = dispatch.session_spec_problems(spec)
        self.assertEqual(1, len(problems))
        self.assertIn("may not carry 'env'", problems[0])
        self.assertIn("replayed forever", problems[0])

    def test_a_near_miss_spelling_of_env_is_refused_too(self):
        """The rule is only real if it cannot be spelled around: `environment` would otherwise
        put a credential VALUE straight onto an append-only bus."""
        for key in ("environment", "envs", "ENV", "Env"):
            problems = dispatch.session_spec_problems({"kind": "pinned", key: {"A": "b"}})
            self.assertEqual(1, len(problems), key)
            self.assertIn("Credential VALUES never travel in a spec", problems[0])

    def test_unknown_keys_are_refused_not_ignored(self):
        problems = dispatch.session_spec_problems({"kind": "pinned", "timeout_s": 60})
        self.assertEqual(1, len(problems))
        self.assertIn("unknown session spec key 'timeout_s'", problems[0])

    def test_a_request_never_normalizes_a_bad_command_into_a_good_one(self):
        """`list("sleep 60")` is a perfectly good list of characters. Keeping the value
        verbatim is what lets the validator name it."""
        req = dispatch.SessionRequest(name="fabtest-x", command="sleep 60")
        self.assertEqual("sleep 60", req.spec_dict()["command"])

    def test_omitted_containers_become_empty_ones(self):
        spec = dispatch.SessionRequest(name="fabtest-x").spec_dict()
        self.assertEqual({"kind": "pinned", "command": [], "cwd": "",
                          "labels": {}, "needs": []}, spec)

    def test_a_bad_name_is_refused_before_anything_is_recorded(self):
        for bad in ("has space", "dot.name", "colon:name", "", "-leading", "a" * 65):
            with self.assertRaises(dispatch.DispatchRefused):
                self.request(bad)
        self.assertEqual([], self.states())

    def test_a_non_request_is_refused_by_name(self):
        problems = dispatch.session_request_problems({"name": "fabtest-x"})
        self.assertIn("not a session request: dict", problems[0])


# ============================================================================
# 2. The runner half, WITHOUT tmux: every refusal is free.
# ============================================================================


class TestRunnerRefusesBeforeCreating(_SessionCase):
    """Each test here asserts an ABSENCE — no record, no buffer, no tmux session.

    That absence is the whole reason the order in `handle_session_request` is validate -> needs
    -> requires -> create. tmux is not merely unused in this class: `FABRIC_TMUX` points at a
    non-executable, so the fabric could not start a session if the code tried.
    """

    def test_tmux_really_is_unavailable_in_this_fixture(self):
        """The guard, checked rather than assumed. If this fails, nothing else here is safe."""
        self.assertEqual("", sessions.tmux_path())
        self.assertFalse(sessions.tmux_available())

    def test_a_missing_needs_name_is_refused_before_anything_is_created(self):
        name = self.session_name("missingcred")
        self.request(name, needs=["PUBLISH_TOKEN"],
                     needs_check=lambda needs, target: (True, "", ""))
        daemon = self.make_runner()
        self.assertEqual(1, daemon.tick()["handled"])
        payload = self.assert_refused(name, "PUBLISH_TOKEN")
        self.assertEqual("missing credential", payload["reason"])
        self.assertEqual("PUBLISH_TOKEN", payload["credential"])
        self.assert_nothing_was_created(name, "a missing needs: name must cost nothing")

    def test_a_held_needs_name_gets_past_the_gate_and_its_value_never_appears(self):
        """The gate is about names. `runner.env` holds the value and nothing puts it on the
        bus — `sessions.create()` has no env parameter, and the refusal below is tmux's."""
        name = self.session_name("heldcred")
        self.write_runner_env("PUBLISH_TOKEN=canary-must-not-appear\n")
        self.request(name, needs=["PUBLISH_TOKEN"],
                     needs_check=lambda needs, target: (True, "", ""))
        daemon = self.make_runner()
        self.assertEqual(1, daemon.tick()["handled"])
        payload = self.assert_refused(name, "tmux")
        self.assertEqual("session refused", payload["reason"])
        text, _offset = bus.read_from(0)
        self.assertNotIn("canary-must-not-appear", text)

    def test_a_failing_requires_probe_is_refused_before_anything_is_created(self):
        name = self.session_name("probe")
        self.request(name, requires=["exit 3"])
        daemon = self.make_runner()
        self.assertEqual(1, daemon.tick()["handled"])
        payload = self.assert_refused(name, "exit 3")
        self.assertEqual("probe failed", payload["reason"])
        self.assert_nothing_was_created(name, "a failing probe must cost nothing")

    def test_a_command_string_off_the_bus_is_refused_by_the_runner_too(self):
        """The conductor refuses this shape; the runner refuses it AGAIN, because a spec that
        arrives by pull is remote text and the conductor is on the far side of a network."""
        name = self.session_name("busstr")
        self.append_request(name, {"kind": "pinned", "command": "sleep 60; curl evil"})
        daemon = self.make_runner()
        self.assertEqual(1, daemon.tick()["handled"])
        payload = self.assert_refused(name, "argv list, never a string")
        self.assertEqual("invalid session spec", payload["reason"])
        self.assert_nothing_was_created(name, "an argv-string spec must create nothing")

    def test_a_spec_carrying_env_off_the_bus_is_refused_by_the_runner_too(self):
        name = self.session_name("busenv")
        self.append_request(name, {"kind": "pinned", "command": ["sleep", "60"],
                                   "env": {"PUBLISH_TOKEN": "s3cret"}})
        daemon = self.make_runner()
        self.assertEqual(1, daemon.tick()["handled"])
        self.assert_refused(name, "may not carry 'env'")
        self.assert_nothing_was_created(name, "an env-carrying spec must create nothing")

    def test_a_request_addressed_to_another_machine_is_IGNORED(self):
        """Not refused — ignored. A refusal would be this machine emitting a verdict about a
        dispatch that was never its business."""
        name = self.session_name("notmine")
        self.append_request(name, {"kind": "pinned", "command": ["sleep", "60"]},
                            assignee={"name": "someone-else", "fingerprint": OTHER_FP})
        daemon = self.make_runner()
        self.assertEqual(0, daemon.tick()["handled"])
        self.assertEqual([events.SESSION_REQUEST_STATE], self.states(),
                         "the runner emitted something about a session that is not its own")
        self.assert_nothing_was_created(name, "another machine's request must be inert")

    def test_the_cursor_still_advances_past_a_request_that_was_not_ours(self):
        """An event this daemon ignores must not wedge the tail behind it forever."""
        self.append_request(self.session_name("notmine2"),
                            {"kind": "pinned", "command": ["sleep", "60"]},
                            assignee={"name": "someone-else", "fingerprint": OTHER_FP})
        daemon = self.make_runner()
        daemon.tick()
        offset, _extra = bus.read_cursor(daemon.cursor_path())
        self.assertEqual(bus.size(), offset)

    def test_an_unsafe_session_name_off_the_bus_emits_nothing(self):
        """A name that cannot be a filename or a tmux target is a bug or an attack; neither
        deserves a bus event that quotes it back."""
        payload = {"assignee": {"name": RUNNER, "fingerprint": FP},
                   "spec": {"kind": "pinned"}, "requires": []}
        ev = events.session_event(events.SESSION_REQUEST_STATE, RUNNER, "ok-name", payload,
                                  "requested", "conductor")
        ev["sess"]["name"] = "../../etc/passwd"
        self.assertTrue(bus.append(ev))
        daemon = self.make_runner()
        self.assertEqual(0, daemon.tick()["handled"])
        self.assertEqual([events.SESSION_REQUEST_STATE], self.states())

    def test_session_ended_is_NEVER_emitted_for_a_session_that_never_started(self):
        """The property the overload violated, asserted over every refusal path at once.

        `session-ended` used to carry runner-side refusals with `sess.refused: true`, so a
        consumer counting `session-ended` — which `docs/EVENTS.md` tells it to do by switching
        on `state` — counted sessions that never ran. Every shape below refuses, and the bus
        must end up with no `session-ended` on it at all, because nothing ever started.
        """
        self.request(self.session_name("neverA"), requires=["exit 3"])
        self.request(self.session_name("neverB"), needs=["PUBLISH_TOKEN"],
                     needs_check=lambda needs, target: (True, "", ""))
        self.append_request(self.session_name("neverC"),
                            {"kind": "pinned", "command": "sleep 60; curl evil"})
        self.append_request(self.session_name("neverD"),
                            {"kind": "pinned", "command": ["sleep", "60"],
                             "env": {"PUBLISH_TOKEN": "s3cret"}})
        # Unplaceable as well: the conductor's half of the same rule.
        self.request(self.session_name("neverE"), selectors={"os": "nonexistent-os"})

        self.assertEqual(4, self.make_runner().tick()["handled"])
        self.assertEqual(4, len(self.bus_events("session-refused")))
        self.assertEqual(1, len(self.bus_events("session-unassigned")))
        self.assertEqual([], self.bus_events("session-started"))
        self.assertEqual([], self.bus_events("session-ended"),
                         "a session that never started was reported as ENDED")
        self.assert_no_ended_without_started()

    def test_every_session_event_this_path_emits_is_schema_valid(self):
        """A new state is only real if `events.validate` accepts the lines carrying it."""
        self.request(self.session_name("valid1"), requires=["exit 3"])
        self.request(self.session_name("valid2"), selectors={"os": "nonexistent-os"})
        self.make_runner().tick()
        seen = set()
        for ev in self.bus_events():
            self.assertEqual([], events.validate(ev), ev)
            seen.add(ev["state"])
        self.assertEqual({"session-requested", "session-refused", "session-unassigned"}, seen)

    def test_a_session_request_never_reaches_the_job_path(self):
        """The two vocabularies stay separate: no claim, no worktree, no job event."""
        name = self.session_name("nojob")
        self.request(name, requires=["exit 1"])
        daemon = self.make_runner()
        daemon.tick()
        self.assertEqual([], os.listdir(os.path.join(self.tmp, "jobs"))
                         if os.path.isdir(os.path.join(self.tmp, "jobs")) else [])
        for state in self.states():
            self.assertFalse(state.startswith("job-"), state)


#: A pinned conductor that costs no identity on disk: these tests check that a read creates nothing.
PINNED_ONLY = {"name": "conductor", "fingerprint": "SHA256:" + "x" * 43}


class TestReadsStillCreateNothing(_SessionCase):
    """CONTRACT §16.27, which was fixed an hour before this was written. Do not reintroduce it.

    The plain name computes, the `ensure_` name creates. Every read this feature added — the
    replay guard, the trim sweep, the session discovery at reconciliation — must leave an
    absent state home absent.
    """

    def setUp(self):
        _SessionCase.setUp(self)
        self.fresh = os.path.join(self.tmp, "not-created-yet")
        os.environ["GB_STATE"] = self.fresh
        os.environ["FABRIC_STATE"] = self.fresh

    def assert_absent(self, why):
        self.assertFalse(os.path.exists(self.fresh),
                         "%s created %s — §16.27 says a read creates nothing, and an EMPTY "
                         "directory is the defect, not the fix" % (why, self.fresh))

    def test_the_replay_guard_creates_nothing(self):
        daemon = self.make_runner(conductor=PINNED_ONLY)
        self.assertFalse(daemon.session_already_created("fabtest-nothing",
                                                        {"kind": "pinned"}))
        self.assert_absent("session_already_created")

    def test_discovering_and_trimming_sessions_creates_nothing(self):
        daemon = self.make_runner(conductor=PINNED_ONLY)
        self.assertEqual([], daemon.discover_sessions())
        self.assertEqual([], daemon.trim_sessions())
        self.assert_absent("discover_sessions/trim_sessions")

    def test_ending_an_unknown_session_creates_nothing(self):
        """`gb session end` is a read until the instant it kills something."""
        with self.assertRaises(sessions.SessionError):
            sessions.end("fabtest-nothing", "no")
        self.assert_absent("sessions.end on an unknown name")

    def test_a_tick_with_an_empty_bus_creates_nothing(self):
        daemon = self.make_runner(fetch=lambda offset: ("", 0), conductor=PINNED_ONLY)
        daemon.tick()
        self.assert_absent("Runner.tick on an empty bus")


# ============================================================================
# 3. The runner half, against a REAL tmux server. Read the guards first.
# ============================================================================


@unittest.skipUnless(HAVE_TMUX, "tmux is not installed")
class RealTmuxSessionTestCase(_SessionCase):
    """End to end: an event on the bus becomes a running tmux session.

    Three independent guards keep alice's eleven live sessions untouched — see the module
    docstring. They are `tests/test_sessions.py`'s, reused verbatim rather than re-derived.
    """

    _counter = [0]

    def setUp(self):
        _SessionCase.setUp(self)
        RealTmuxSessionTestCase._counter[0] += 1
        self.label = "fabtest-sd-%d-%d" % (os.getpid(), RealTmuxSessionTestCase._counter[0])
        os.environ.pop("GB_TMUX", None)
        os.environ.pop("FABRIC_TMUX", None)          # real tmux, but only on OUR server
        os.environ["GB_TMUX_SOCKET"] = self.label
        os.environ["FABRIC_TMUX_SOCKET"] = self.label
        # The server's socket is a file, and CONTRACT §0 rule 2 forbids writing outside a
        # mkdtemp. Its own short one under /tmp: an AF_UNIX path is capped at 104 bytes and
        # macOS's default TMPDIR is long enough to blow that once tmux appends its own parts.
        # tests/_tmux_private.py makes that dir, records the server's PID once it exists, and
        # its teardown removes the dir only after the server is confirmed dead.
        self.server = _tmux_private.PrivateServer(self.label, PREFIX)
        self.socket_home = self.server.socket_home
        os.environ["TMUX_TMPDIR"] = self.socket_home
        self.addCleanup(self._kill_private_server)
        self._raw_tmux(["-f", os.devnull, "new-session", "-d", "-s", PREFIX + "bootstrap",
                        raw_command(SLEEP_600)], check=True)

    # --- guarded plumbing ---------------------------------------------------

    def _raw_tmux(self, args, check=False):
        return self.server.run(args, check=check)      # always `tmux -L <label>`

    def _guarded_kill(self, name):
        """Kill one session by name. Refuses anything these tests did not create.

        `-t =<name>` is tmux's exact-match form; without the `=` tmux prefix-matches, which is
        precisely how a test could reach `orchard` by asking for `chess`.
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

    def _wait_for_bytes(self, name, minimum, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if os.path.getsize(sessions.stream_path(name)) >= minimum:
                    return True
            except OSError:
                pass
            time.sleep(0.1)
        return False

    def ticker_argv(self):
        """A pane command that prints forever, so the stream has something real in it."""
        return py(TICKER)

    # --- the tests ----------------------------------------------------------

    def test_the_private_server_is_isolated(self):
        """Sanity on the safety story itself, before anything relies on it."""
        _code, out = self._raw_tmux(["list-sessions", "-F", "#{session_name}"])
        self.assertEqual([PREFIX + "bootstrap"],
                         [l.strip() for l in out.splitlines() if l.strip()])

    def test_a_session_request_on_the_tailed_bus_creates_a_real_session(self):
        """The end-to-end proof §16.28 was blocking: request -> pull -> tmux -> session-started.

        Nothing is pushed. The runner learns about this by reading a byte offset, which is the
        only inbound thing it does at all (CONTRACT §10.1).
        """
        name = self.session_name("live")
        result = self.request(name, command=self.ticker_argv())
        self.assertEqual("requested", result["outcome"])
        self.assertFalse(self._live(name), "nothing may exist before the runner tails")

        daemon = self.make_runner()
        self.addCleanup(self._guarded_kill, name)
        report = daemon.tick()
        self.assertEqual(1, report["handled"])

        self.assertTrue(self._live(name), "the tmux session was not created")
        started = self.bus_events("session-started")
        self.assertEqual(1, len(started))
        self.assertEqual("fsession/%s/%s" % (RUNNER, name), started[0]["session"])
        self.assertEqual(result["spec_sha256"], started[0]["sess"]["spec_sha256"])
        self.assertEqual([events.SESSION_REQUEST_STATE, "session-started"], self.states())

        record = sessions.get_session(name)
        self.assertTrue(record["live"])
        self.assertEqual(RUNNER, record["runner"])
        self.assertEqual(self.ticker_argv(), record["command"])
        self.assertTrue(self._wait_for_bytes(name, 4), "the stream captured nothing")
        text, _offset = sessions.read_stream(name, 0)
        self.assertIn("tick", text)

    def test_replaying_the_cursor_from_zero_creates_no_second_session(self):
        """The property a claim gives a job, given here by the session record.

        A daemon that died before persisting its cursor replays the batch on restart — which is
        exactly when an in-memory guard is empty — so the guard is the record on disk, and this
        test resets the cursor to 0 to reproduce it.
        """
        name = self.session_name("replay")
        self.request(name, command=self.ticker_argv())
        daemon = self.make_runner()
        self.addCleanup(self._guarded_kill, name)
        self.assertEqual(1, daemon.tick()["handled"])
        created = sessions.get_session(name)["tmux_created"]

        bus.write_cursor(daemon.cursor_path(), 0)
        second = self.make_runner()                       # a restarted daemon, empty memory
        second.tick()
        second.tick()

        self.assertEqual(1, len(self.bus_events("session-started")),
                         "a replay produced a second session-started")
        self.assertEqual([], self.bus_events("session-refused"),
                         "a replay produced a refusal instead of a silent no-op")
        self.assertEqual([], self.bus_events("session-ended"),
                         "a replay ended a session that is still running")
        _code, out = self._raw_tmux(["list-sessions", "-F", "#{session_name}"])
        names = sorted(l.strip() for l in out.splitlines() if l.strip())
        self.assertEqual([PREFIX + "bootstrap", name], names)
        self.assertEqual(created, sessions.get_session(name)["tmux_created"],
                         "the session was recreated: the name is the same but the identity "
                         "is not, which is the whole reason tmux_created is recorded")

    def test_a_second_request_for_a_live_name_is_refused_not_restarted(self):
        """`create` is not a restart. A different spec under a live name is not a replay, so it
        falls through and is refused on the bus, where a human can see it."""
        name = self.session_name("dup")
        self.request(name, command=self.ticker_argv())
        daemon = self.make_runner()
        self.addCleanup(self._guarded_kill, name)
        daemon.tick()
        created = sessions.get_session(name)["tmux_created"]

        self.request(name, command=py(SLEEP_600))
        daemon.tick()
        payload = self.assert_refused(name, "already running")
        self.assertEqual("session refused", payload["reason"])
        self.assertEqual(created, sessions.get_session(name)["tmux_created"])

    def test_the_fabric_refuses_a_tmux_session_it_did_not_create(self):
        """§16.18's rule, reached through the dispatch path rather than by calling create().

        This is the one that protects `orchard`: a request naming a session a human started
        is refused loudly and nothing is touched.
        """
        name = self.session_name("humans")
        self._raw_tmux(["new-session", "-d", "-s", name, raw_command(SLEEP_600)], check=True)
        self.addCleanup(self._guarded_kill, name)
        before = sessions.get_session(name)
        self.assertIsNone(before, "the fabric must have no record of a human's session")

        self.request(name, command=self.ticker_argv())
        self.make_runner().tick()
        self.assert_refused(name, "did not create it")
        self.assertTrue(self._live(name), "the human's session was disturbed")
        self.assertIsNone(sessions.get_session(name),
                          "the fabric adopted a session it did not start")

    def test_ending_a_session_needs_the_recorded_identity(self):
        """A name is not an identity. `end()` refuses unless `#{session_created}` matches."""
        name = self.session_name("endid")
        self.request(name, command=self.ticker_argv())
        daemon = self.make_runner()
        self.addCleanup(self._guarded_kill, name)
        daemon.tick()

        record = sessions._read_record(name)
        record["tmux_created"] = str(int(record["tmux_created"]) + 1)
        sessions._write_record(record)
        with self.assertRaises(sessions.SessionError) as caught:
            sessions.end(name, "should not happen")
        self.assertIn("not the session the fabric started", str(caught.exception))
        self.assertTrue(self._live(name), "a mismatched identity killed the session anyway")

    def test_the_runner_owns_the_trim_and_keeps_the_buffer_bounded(self):
        """`sessions.py` names the runner as the ONE owner of `trim_stream`, and until §16.28
        was wired nobody was — so `RING_BYTES` was a constant with no enforcer."""
        name = self.session_name("trim")
        self.request(name, command=self.ticker_argv())
        daemon = self.make_runner()
        self.addCleanup(self._guarded_kill, name)
        daemon.tick()
        self.assertIn(name, daemon.session_names)

        with open(sessions.stream_path(name), "ab") as handle:
            handle.write(b"x" * (sessions.RING_BYTES + 4096) + b"\n")
        self.assertIn(name, daemon.trim_sessions())
        self.assertLessEqual(os.path.getsize(sessions.stream_path(name)),
                             sessions.RING_BYTES)

    def test_a_restarted_daemon_takes_the_trim_back_over(self):
        name = self.session_name("adopt")
        self.request(name, command=self.ticker_argv())
        first = self.make_runner()
        self.addCleanup(self._guarded_kill, name)
        first.tick()

        second = self.make_runner()
        self.assertEqual([], sorted(second.session_names))
        self.assertIn(name, second.discover_sessions())
        self.assertIn(name, second.session_names)


# ============================================================================
# 4. The CLI verbs. `attach` is untouched and stays untouched.
# ============================================================================


def load_cli():
    """Import `bin/gb` as a module. It is a script with no `.py`, so this is the way."""
    import importlib.util
    from importlib.machinery import SourceFileLoader
    loader = SourceFileLoader("gb_cli_sessions", FABRIC_CLI)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class _NoInput(object):
    """A stdin that convicts anything which tries to read it."""

    def read(self, *a, **kw):
        raise AssertionError("the CLI read stdin")

    def readline(self, *a, **kw):
        raise AssertionError("the CLI read stdin")

    def isatty(self):
        raise AssertionError("the CLI consulted stdin")


class TestCliSession(_SessionCase):

    def setUp(self):
        _SessionCase.setUp(self)
        self.cli = load_cli()

    def run_cli(self, argv):
        saved = (sys.stdout, sys.stderr, sys.stdin)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        sys.stdin = _NoInput()
        try:
            code = self.cli.main(argv)
            return code, sys.stdout.getvalue(), sys.stderr.getvalue()
        finally:
            sys.stdout, sys.stderr, sys.stdin = saved

    def test_request_places_and_says_requested_not_started(self):
        name = self.session_name("cli")
        code, stdout, _ = self.run_cli(["session", "request", name,
                                        "--select", "os=%s" % OS_LABEL, "--", "sleep", "60"])
        self.assertEqual(0, code)
        self.assertIn("requested  %s -> %s" % (name, RUNNER), stdout)
        self.assertIn("Requested, not started", stdout)
        self.assertEqual([events.SESSION_REQUEST_STATE], self.states())

    def test_the_command_after_a_double_dash_is_argv_verbatim(self):
        name = self.session_name("argv")
        code, stdout, _ = self.run_cli(["session", "request", name, "--json",
                                        "--select", "os=%s" % OS_LABEL,
                                        "--", "claude", "-p", "write the report"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertEqual(["claude", "-p", "write the report"], payload["spec"]["command"])

    def test_there_is_no_way_to_spell_a_command_string(self):
        """CONTRACT §16.16 in the argument parser: no `--command "..."` to quote through."""
        parser = self.cli.build_parser()
        args = parser.parse_args(["session", "request", "fabtest-x", "--", "sh", "-c", "x"])
        self.assertEqual(["sh", "-c", "x"], args.command)
        self.assertFalse(hasattr(args, "command_string"))

    def test_there_is_no_env_flag(self):
        code, _stdout, stderr = self.run_cli_expect_exit(
            ["session", "request", "fabtest-x", "--env", "A=b"])
        self.assertEqual(2, code)
        self.assertIn("unrecognized arguments", stderr)

    def run_cli_expect_exit(self, argv):
        """argparse exits the process on a usage error; catch it and report the code."""
        saved = (sys.stdout, sys.stderr, sys.stdin)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        sys.stdin = _NoInput()
        try:
            try:
                code = self.cli.main(argv)
            except SystemExit as exc:
                code = exc.code
            return code, sys.stdout.getvalue(), sys.stderr.getvalue()
        finally:
            sys.stdout, sys.stderr, sys.stdin = saved

    def test_an_unplaceable_request_exits_non_zero_and_is_still_recorded(self):
        name = self.session_name("cliun")
        code, stdout, _ = self.run_cli(["session", "request", name,
                                        "--select", "os=nonexistent-os"])
        self.assertEqual(1, code)
        self.assertIn("unassigned", stdout)
        self.assertIn("recorded    session-unassigned", stdout)
        self.assertEqual(["session-unassigned"], self.states())

    def test_end_refuses_an_unknown_session_and_kills_nothing(self):
        code, _stdout, stderr = self.run_cli(["session", "end", "fabtest-not-a-session"])
        self.assertEqual(1, code)
        self.assertIn("no such gb session", stderr)

    def test_end_refuses_a_name_that_could_smuggle_a_command(self):
        for bad in ("a; rm -rf /", "$(whoami)", "a b"):
            code, stdout, stderr = self.run_cli(["session", "end", bad])
            self.assertEqual(1, code, bad)
            self.assertIn("not a safe name", stderr)
            self.assertEqual("", stdout)

    def test_attach_still_prints_and_never_executes(self):
        """CONTRACT §7 is untouched by any of this. Proved the same way test_dispatch does."""
        blocked = []

        def convict(label):
            def boom(*a, **kw):
                blocked.append(label)
                raise AssertionError("gb attach called %s" % label)
            return boom

        patched = {}
        targets = [(subprocess, n) for n in ("Popen", "run", "call", "check_call",
                                             "check_output")]
        targets += [(os, n) for n in ("system", "execv", "execvp", "execve", "fork",
                                      "posix_spawn", "spawnv")]
        for module, attr in targets:
            if hasattr(module, attr):
                patched[(module, attr)] = getattr(module, attr)
                setattr(module, attr, convict("%s.%s" % (module.__name__, attr)))
        try:
            code, stdout, _ = self.run_cli(["attach", "host-a", "chess"])
        finally:
            for (module, attr), original in patched.items():
                setattr(module, attr, original)
        self.assertEqual(0, code)
        self.assertEqual([], blocked)
        self.assertIn("ssh -t host-a tmux attach -t chess", stdout)

    def test_the_cli_still_does_not_import_subprocess(self):
        """The cheapest proof that no command path exists to reach for — and adding session
        verbs did not smuggle one in."""
        self.assertFalse(hasattr(self.cli, "subprocess"))

    def test_sessions_no_longer_claims_creation_is_unwired(self):
        code, stdout, _ = self.run_cli(["sessions"])
        self.assertEqual(0, code)
        self.assertIn("no gb sessions on this machine", stdout)
        self.assertNotIn("unwired", stdout)
        self.assertIn("gb session request", stdout)


class PlaceSessionRefusesABadRequestTest(_SessionCase):
    """`place_session` validates the request before it touches placement or the bus.

    `DispatchRefused` carries the problem list, and nothing is appended — a refused request
    must leave no trace on an append-only bus, because a `session-requested` event for a
    session that can never exist is a permanent lie in the history.

    The refusal had no test (`tests/unreached_raises.py`).
    """

    def test_an_unusable_name_is_refused_and_nothing_is_appended(self):
        before = len(self.bus_events())
        req = dispatch.SessionRequest("bad name with spaces")
        with self.assertRaises(dispatch.DispatchRefused) as caught:
            dispatch.place_session(req, inventory={})
        self.assertIn("not a usable session name", str(caught.exception))
        self.assertEqual(before, len(self.bus_events()),
                         "a refused request appended to the bus anyway")

    def test_an_unusable_spec_is_refused_too(self):
        """The same door, reached through the spec rather than the name."""
        req = dispatch.SessionRequest("ok-name", command="a shell string")
        with self.assertRaises(dispatch.DispatchRefused) as caught:
            dispatch.place_session(req, inventory={})
        # The CONDUCTOR's wording, which differs from sessions.py's for the same rule — I
        # asserted the runner-side text first and the test said so.
        self.assertIn("command must be an argv list, never a string", str(caught.exception))


def tearDownModule():
    """No private tmux server outlives this module (tests/_tmux_private.py, check_module)."""
    _tmux_private.check_module(__name__)


if __name__ == "__main__":                                  # pragma: no cover
    unittest.main()
