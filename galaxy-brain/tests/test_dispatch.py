"""Tests for galaxybrain.dispatch and bin/gb — the request -> placed-job transition.

Every test sets `FABRIC_STATE` **and** `FABRIC_BUS` into a fresh `mkdtemp` (CONTRACT §0.2) and
then *asserts* that `bus.bus_path()` really is inside that directory before doing anything
else. That assertion is not ceremony: this module's whole job is appending to a bus, the
default resolution order lands on `~/.cockpit/events.jsonl` when a cockpit exists (bus.py),
and alice's cockpit is live on this machine. A `gb post` that reached it would write fake
jobs into his real history, which is unfixable — the bus is append-only.

`FABRIC_AGENT_CREDENTIALS` is also redirected, because `dispatch.local_agent_auth_check` is
the default auth gate and a test that read a developer's real `~/.claude/.credentials.json` is
one edit away from a test that writes it (creds.py says the same thing about itself).
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import stat
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

from galaxybrain import bus, creds, dispatch, events, ids, jobbodies, labels, spec as spec_mod, transport

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SHA = "4f2c1d8a9b3e5f7061c2d4e6f8a0b2c4d6e8f012"
FP_RELAY = "SHA256:AAAAHOSTXAAAAAAAAHOSTXAAAAAAAAHOSTXAAAAA"
FP_MAC = "SHA256:BBBBMACBBBBMACBBBBMACBBBBMACBBBBMACBBBBM"

#: The measured failure this module exists to convert into a refusal (PROPOSALS §2.1):
#: relay's Claude OAuth refresh token expired 2026-08-09. Epoch MILLISECONDS, which is how
#: the real file stores it.
EXPIRED_REFRESH_MS = 1786264770702
EXPIRED_DAY = "2026-08-09"


def linux_inventory():
    return {FP_RELAY: {"name": "relay", "labels": {"os": "linux"}}}


def two_machine_inventory():
    return {
        FP_RELAY: {"name": "relay", "labels": {"os": "linux"}},
        FP_MAC: {"name": "mac", "labels": {"os": "linux", "premiere": "true"}},
    }


def ok_auth(timeout_s, target):
    """An injected auth gate that approves — what wave 2 supplies from `/api/health`."""
    return True, "test: refresh token good until 2027-01-01"


class DispatchTestCase(unittest.TestCase):
    """Shared isolation. Nothing in this file may touch a path outside `self.tmp`."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-dispatch-")
        # BOTH spellings of the state/bus pair, newest first. `GB_*` takes precedence over
        # `FABRIC_*` everywhere it is read, so setting only the legacy names left this whole
        # module's isolation at the mercy of whatever a developer had exported — and README
        # tells the reader to export `GB_STATE`/`GB_BUS`. Setting both is what makes the
        # guard below a guarantee rather than a hope.
        self.keys = ("GB_STATE", "GB_BUS", "FABRIC_STATE", "FABRIC_BUS",
                     "FABRIC_AGENT_CREDENTIALS",
                     "CLAUDE_CONFIG_DIR", "CC_COCKPIT_STATE", "FABRIC_TMUX_SOCKET", "GB_TMUX_SOCKET",
                     "GB_CONDUCTOR", "FABRIC_CONDUCTOR")
        self._saved = {k: os.environ.get(k) for k in self.keys}
        for key in ("GB_STATE", "FABRIC_STATE"):
            os.environ[key] = self.tmp
        for key in ("GB_BUS", "FABRIC_BUS"):
            os.environ[key] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "credentials.json")
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("CC_COCKPIT_STATE", None)
        # Cleared so this machine is the conductor (no conductor.json under self.tmp): a runner refuses to dispatch (F7).
        os.environ.pop("GB_CONDUCTOR", None)
        os.environ.pop("FABRIC_CONDUCTOR", None)
        # Cleared so `attach` prints CONTRACT §11's bare literal: with a tmux socket label set,
        # `sessions.attach_hint` correctly adds `-L <label>` and this file asserts the exact
        # string.
        os.environ.pop("GB_TMUX_SOCKET", None)
        os.environ.pop("FABRIC_TMUX_SOCKET", None)
        # The guard that matters. If this ever fails, stop and fix it before anything else.
        self.assertTrue(bus.bus_path().startswith(self.tmp),
                        "bus resolved OUTSIDE the tmpdir (%s): a test would append to alice's "
                        "live cockpit" % bus.bus_path())

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ----- helpers ----------------------------------------------------------

    def bus_events(self):
        """Every event on the temp bus, parsed, in order."""
        text, _offset = bus.read_from(0)
        out = []
        for raw in text.splitlines():
            parsed = bus.parse(raw)
            if parsed:
                out.append(parsed)
        return out

    def states(self):
        return [ev.get("state") for ev in self.bus_events()]

    def write_credentials(self, refresh_ms, access_ms=None):
        """Plant a credentials file shaped like the measured one. Timestamps in MILLISECONDS."""
        path = os.environ["FABRIC_AGENT_CREDENTIALS"]
        record = {"claudeAiOauth": {
            "accessToken": "not-a-real-token",
            "refreshToken": "not-a-real-token",
            "expiresAt": access_ms if access_ms is not None else refresh_ms,
            "refreshTokenExpiresAt": refresh_ms,
            "subscriptionType": "max",
        }}
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        return path

    def write_runners(self, text):
        path = os.path.join(self.tmp, "runners")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def request(self, **over):
        fields = {
            "repo": os.path.join(self.tmp, "disposable.git"),
            "ref": SHA,
            "prompt": "run the dual cross-check and write the report",
            "selectors": {"os": "linux"},
            "artifact": "reports/cross-check.md",
            "timeout_s": 600,
        }
        fields.update(over)
        return dispatch.Request(**fields)


# ----- D-20: the absence of a runner is an event ----------------------------


class TestUnassigned(DispatchTestCase):

    def test_empty_inventory_emits_exactly_one_job_unassigned(self):
        """No runner at all: recorded, never silently dropped, never executed (D-20)."""
        result = dispatch.place(self.request(), inventory={}, auth_check=ok_auth)
        self.assertEqual("unassigned", result["outcome"])
        self.assertEqual(["job-unassigned"], self.states())
        self.assertNotIn("job-queued", self.states())
        self.assertEqual(1, len([s for s in self.states() if s == "job-unassigned"]))
        self.assertIn("inventory is empty", result["reason"])
        self.assertIn(labels.inventory_path(), result["reason"])

    def test_unknown_node_says_no_runner_named_x(self):
        result = dispatch.place(self.request(selectors={"node": "nope"}),
                                inventory=linux_inventory(), auth_check=ok_auth)
        self.assertEqual("unassigned", result["outcome"])
        self.assertEqual("no runner named nope", result["reason"])
        self.assertEqual({"node": "nope"}, self.bus_events()[0]["job"]["selectors"])

    def test_node_by_name_places_on_exactly_that_runner(self):
        result = dispatch.place(self.request(selectors={"node": "relay"}),
                                inventory=linux_inventory(), auth_check=ok_auth)
        self.assertNotEqual("unassigned", result["outcome"], result)
        self.assertEqual("relay", result["assignee"]["name"])

    def test_host_selector_does_not_match_a_name(self):
        result = dispatch.place(self.request(selectors={"host": "relay"}),
                                inventory=linux_inventory(), auth_check=ok_auth)
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("no runner satisfies host=relay", result["reason"])

    def test_unassigned_event_is_well_formed_and_names_the_job(self):
        result = dispatch.place(self.request(), inventory={}, auth_check=ok_auth)
        ev = self.bus_events()[0]
        self.assertEqual([], events.validate(ev))
        self.assertEqual("job/%s" % result["job_id"], ev["session"])
        self.assertEqual("conductor", ev["source"])
        self.assertEqual("", ev["cwd"], "no worktree exists and none will (D-14)")
        self.assertEqual(result["job_id"], ev["job"]["job_id"])

    def test_unassignable_selectors_name_the_selector_and_the_fleet(self):
        """The case T6.2's negative half exercises: a selector nobody satisfies."""
        result = dispatch.place(self.request(selectors={"os": "windows"}),
                                inventory=linux_inventory(), auth_check=ok_auth)
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("no runner satisfies os=windows", result["reason"])
        payload = self.bus_events()[0]["job"]
        self.assertEqual({"os": "windows"}, payload["selectors"])
        self.assertEqual(0, payload["eligible"])
        self.assertEqual(["relay"], payload["considered"])
        self.assertNotIn("assignee", payload,
                         "nobody was chosen, so naming an assignee would be a lie")

    def test_no_job_queued_ever_accompanies_an_unassigned_request(self):
        dispatch.place(self.request(selectors={"gpu": "true"}),
                       inventory=linux_inventory(), auth_check=ok_auth)
        self.assertEqual(["job-unassigned"], self.states())

    def test_an_inventory_entry_that_cannot_be_bound_is_unplaceable_not_invalid(self):
        """A nameless inventory entry makes that MACHINE unplaceable, not the request wrong."""
        result = dispatch.place(self.request(selectors={}),
                                inventory={FP_RELAY: {"name": "", "labels": {}}},
                                auth_check=ok_auth)
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("cannot be bound into a spec", result["reason"])
        self.assertEqual(["job-unassigned"], self.states())


# ----- the happy path: a spec on the wire -----------------------------------


class TestQueued(DispatchTestCase):

    def test_eligible_request_queues_a_spec_that_reparses(self):
        """The payload must survive `spec.parse` — parse refuses unknown keys, so verbatim."""
        result = dispatch.place(self.request(), inventory=linux_inventory(),
                                auth_check=ok_auth)
        self.assertEqual("queued", result["outcome"])
        self.assertEqual(["job-queued"], self.states())
        payload = self.bus_events()[0]["job"]
        parsed = spec_mod.parse(payload)
        self.assertEqual(result["job_id"], parsed.job_id)
        self.assertEqual("conductor", parsed.requester)
        self.assertEqual({"name": "relay", "fingerprint": FP_RELAY}, parsed.assignee)

    def test_ref_on_the_wire_is_the_40_hex_sha_given(self):
        """D-18 compares the checked-out commit to this field; it must be that sha, lowercase."""
        result = dispatch.place(self.request(ref=SHA.upper()), inventory=linux_inventory(),
                                auth_check=ok_auth)
        payload = self.bus_events()[0]["job"]
        self.assertEqual(SHA, payload["ref"])
        self.assertEqual(SHA, result["spec"]["ref"])
        self.assertTrue(spec_mod.SHA_LOWER_RE.match(payload["ref"]))

    def test_queued_event_is_well_formed(self):
        dispatch.place(self.request(), inventory=linux_inventory(), auth_check=ok_auth)
        ev = self.bus_events()[0]
        self.assertEqual([], events.validate(ev))
        self.assertEqual("conductor", ev["source"])
        self.assertIn("relay", ev["msg"])

    def test_spec_hash_comes_from_to_dict(self):
        """CONTRACT §16.5: the canonical hash input is `JobSpec.to_dict()`, nothing else."""
        result = dispatch.place(self.request(), inventory=linux_inventory(),
                                auth_check=ok_auth)
        self.assertEqual(ids.spec_sha256(result["spec"]), result["spec_sha256"])
        self.assertEqual(spec_mod.parse(result["spec"]).sha256(), result["spec_sha256"])

    def test_placement_is_deterministic_by_name(self):
        """`eligible[0]` sorted by name, so a human can predict placement from the file."""
        result = dispatch.place(self.request(), inventory=two_machine_inventory(),
                                auth_check=ok_auth)
        self.assertEqual("mac", result["assignee"]["name"])
        self.assertEqual(2, result["eligible"])

    def test_inventory_defaults_to_the_authoritative_runners_file(self):
        """D-20: the `runners` file is the authority, not an argument a caller invents."""
        self.write_runners("# alice's fleet\n%s relay os=linux\n" % FP_RELAY)
        result = dispatch.place(self.request(), auth_check=ok_auth)
        self.assertEqual("queued", result["outcome"])
        self.assertEqual(FP_RELAY, result["assignee"]["fingerprint"])

    def test_post_is_the_same_path_as_place(self):
        result = dispatch.post(repo=os.path.join(self.tmp, "r.git"), ref=SHA, prompt="hi",
                               selectors={"os": "linux"}, artifact="out.txt", timeout_s=60,
                               inventory=linux_inventory(), auth_check=ok_auth)
        self.assertEqual("queued", result["outcome"])
        self.assertTrue(ids.is_job_id(result["job_id"]))


# ----- the argv cap: a large COMMAND argv moves off the bus -------------------


class TestArgvCap(DispatchTestCase):
    """DESIGN-job-queued-argv-cap-2026-11-27, with security review R2/R4 and review C1/C2/C4/C5."""

    BIG = ["bash", "-lc", "echo " + "z" * 6000]

    def command_request(self, argv, **over):
        fields = {"prompt": "", "command": list(argv)}
        fields.update(over)
        return self.request(**fields)

    def health(self, name, **fab):
        payload = {"jobs_running": 0}
        payload.update(fab)
        self.assertTrue(bus.append(events.fabric_event(
            "runner-health", name, payload, "healthy", "runner/%s" % name)))

    def queued(self):
        found = [ev for ev in self.bus_events() if ev.get("state") == "job-queued"]
        self.assertEqual(1, len(found))
        return found[0]

    def test_an_argv_under_the_threshold_is_verbatim(self):
        argv = ["npm", "test"]
        result = dispatch.place(self.command_request(argv), inventory=linux_inventory(),
                                job_bodies=True)
        payload = self.queued()["job"]
        self.assertEqual(argv, payload["command"])
        self.assertNotIn("command_ref", payload)
        self.assertIsNone(result["command_ref"])
        self.assertFalse(os.path.exists(jobbodies.bodies_dir()), "nothing stored for a short argv")

    def test_an_argv_over_the_threshold_rides_as_command_ref(self):
        result = dispatch.place(self.command_request(self.BIG), inventory=linux_inventory(),
                                job_bodies=True)
        self.assertEqual("queued", result["outcome"])
        ev = self.queued()
        payload = ev["job"]
        self.assertNotIn("command", payload)
        ref = payload["command_ref"]
        body = spec_mod.command_body(self.BIG)
        self.assertEqual(hashlib.sha256(body).hexdigest(), ref["sha256"])
        self.assertEqual(len(body), ref["bytes"])
        self.assertLessEqual(len(ref["head"].encode("utf-8")), spec_mod.COMMAND_REF_HEAD_MAX)
        self.assertEqual(body[:spec_mod.COMMAND_REF_HEAD_MAX].decode("ascii"), ref["head"])
        self.assertEqual(body, jobbodies.read_body(ref["sha256"]))
        self.assertEqual(ref, spec_mod.split_queued(payload))
        self.assertLess(len(json.dumps(ev)), 2048, "the big argv is not on the line")
        self.assertIn("%d bytes" % len(body), ev["msg"])
        if os.name != "nt":
            self.assertEqual(0o600, stat.S_IMODE(os.stat(jobbodies.body_path(ref["sha256"]))
                                                 .st_mode))
            self.assertEqual(0o700, stat.S_IMODE(os.stat(jobbodies.bodies_dir()).st_mode))

    def test_the_body_and_its_ref_are_written_before_the_append(self):
        seen = []
        real = bus.append

        def watching(ev):
            if ev.get("state") == "job-queued":
                ref = ev["job"]["command_ref"]
                seen.append((os.path.exists(jobbodies.body_path(ref["sha256"])),
                             len(jobbodies.refs_for(ref["sha256"]))))
            return real(ev)
        with mock.patch.object(dispatch.bus, "append", watching):
            dispatch.place(self.command_request(self.BIG), inventory=linux_inventory(),
                           job_bodies=True)
        self.assertEqual([(True, 1)], seen)

    def test_a_failed_body_write_appends_nothing(self):
        def broken(_raw):
            raise jobbodies.BodyStoreError("disk full")
        with mock.patch.object(dispatch.jobbodies, "write_body", broken):
            result = dispatch.place(self.command_request(self.BIG),
                                    inventory=linux_inventory(), job_bodies=True)
        self.assertEqual("not-recorded", result["outcome"])
        self.assertFalse(result["appended"])
        self.assertIn("job body", result["reason"])
        self.assertEqual([], self.states())

    def test_a_failed_ref_write_appends_nothing(self):
        def broken(*_a):
            raise jobbodies.BodyStoreError("disk full")
        with mock.patch.object(dispatch.jobbodies, "write_ref", broken):
            result = dispatch.place(self.command_request(self.BIG),
                                    inventory=linux_inventory(), job_bodies=True)
        self.assertEqual("not-recorded", result["outcome"])
        self.assertEqual([], self.states())

    def test_an_untrusted_store_appends_nothing(self):
        """security review R4: a symlinked job-bodies directory is refused, and so is the job."""
        if os.name == "nt":
            self.skipTest("POSIX symlink")
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.mkdir(elsewhere, 0o700)
        os.symlink(elsewhere, jobbodies.bodies_dir())
        result = dispatch.place(self.command_request(self.BIG), inventory=linux_inventory(),
                                job_bodies=True)
        self.assertEqual("not-recorded", result["outcome"])
        self.assertEqual([], self.states())
        self.assertEqual([], os.listdir(elsewhere))

    def test_an_argv_over_the_1mib_cap_is_refused_at_the_door(self):
        """security review R2: a clear error, nothing appended, no body written — whatever the target."""
        huge = ["a" * (spec_mod.JOB_BODY_MAX_BYTES + 1)]
        for capable in (True, False):
            with self.assertRaises(dispatch.DispatchRefused) as caught:
                dispatch.place(self.command_request(huge), inventory=linux_inventory(),
                               job_bodies=capable)
            self.assertIn("1048576", str(caught.exception))
        self.assertEqual([], self.states())
        self.assertFalse(os.path.exists(jobbodies.bodies_dir()))

    def test_the_result_carries_the_full_spec_and_its_hash(self):
        """review C4: dispatch's hash is over the FULL spec; the bus payload's would differ."""
        result = dispatch.place(self.command_request(self.BIG), inventory=linux_inventory(),
                                job_bodies=True)
        self.assertEqual(self.BIG, result["spec"]["command"])
        self.assertEqual(spec_mod.parse(result["spec"]).sha256(), result["spec_sha256"])
        payload = self.queued()["job"]
        self.assertNotEqual(ids.spec_sha256(payload), result["spec_sha256"])
        rebuilt = spec_mod.rebuild_queued(
            payload, spec_mod.check_command_body(payload["command_ref"],
                                                 jobbodies.read_body(
                                                     payload["command_ref"]["sha256"])))
        self.assertEqual(result["spec_sha256"], spec_mod.parse(rebuilt).sha256())

    def test_an_assignee_without_job_bodies_gets_the_full_argv(self):
        dispatch.place(self.command_request(self.BIG), inventory=linux_inventory(),
                       job_bodies=False)
        self.assertEqual(self.BIG, self.queued()["job"]["command"])
        self.assertFalse(os.path.exists(jobbodies.bodies_dir()))

    def test_the_default_gate_reads_the_assignees_last_runner_health(self):
        self.health("relay", job_bodies=1)
        dispatch.place(self.command_request(self.BIG), inventory=linux_inventory())
        self.assertIn("command_ref", self.queued()["job"])

    def test_the_gate_keys_on_the_fingerprint_when_the_health_line_carries_one(self):
        """security review N8: a health line naming the assignee but carrying ANOTHER fingerprint is not
        the assignee's, so it cannot switch elision on; the matching fingerprint does."""
        fp = FP_RELAY
        self.health("relay", job_bodies=1, fingerprint=fp[::-1] if fp[::-1] != fp else "0" * len(fp))
        dispatch.place(self.command_request(self.BIG), inventory=linux_inventory())
        self.assertEqual(self.BIG, self.queued()["job"]["command"])

    def test_the_matching_fingerprint_turns_elision_on(self):
        fp = FP_RELAY
        self.health("relay", job_bodies=1, fingerprint=fp)
        dispatch.place(self.command_request(self.BIG), inventory=linux_inventory())
        self.assertIn("command_ref", self.queued()["job"])

    def test_no_health_or_no_field_or_another_runners_field_means_full_argv(self):
        self.health("mac", job_bodies=1)
        self.health("relay")
        dispatch.place(self.command_request(self.BIG), inventory=linux_inventory())
        self.assertEqual(self.BIG, self.queued()["job"]["command"])

    def test_a_runner_rolled_back_after_advertising_gets_the_full_argv(self):
        """The LAST health line decides: a newer line without the field withdraws it."""
        self.health("relay", job_bodies=1)
        self.health("relay")
        dispatch.place(self.command_request(self.BIG), inventory=linux_inventory())
        self.assertEqual(self.BIG, self.queued()["job"]["command"])

    def test_the_gate_is_decided_per_job_for_the_chosen_assignee(self):
        """review C5. Placement binds ONE assignee and only that fingerprint can claim
        (`Runner.for_me`), so the chosen machine's health is the one that decides: an old
        chosen runner is never sent a ref, whatever the other eligible machines advertise."""
        self.health("relay", job_bodies=1)          # new, but not chosen
        self.health("mac")                               # old, and chosen (sorted first)
        result = dispatch.place(self.command_request(self.BIG),
                                inventory=two_machine_inventory())
        self.assertEqual("mac", result["assignee"]["name"])
        self.assertEqual(self.BIG, self.queued()["job"]["command"])

    def test_the_gate_callable_is_asked_about_the_chosen_assignee(self):
        asked = []

        def gate(assignee):
            asked.append(assignee["name"])
            return True
        dispatch.place(self.command_request(self.BIG), inventory=two_machine_inventory(),
                       job_bodies=gate)
        self.assertEqual(["mac"], asked)

    def test_two_jobs_with_one_argv_share_one_body_and_each_has_a_ref(self):
        """review C2's premise: content addressing means sharing; each job records its ref."""
        a = dispatch.place(self.command_request(self.BIG), inventory=linux_inventory(),
                           job_bodies=True)
        b = dispatch.place(self.command_request(self.BIG), inventory=linux_inventory(),
                           job_bodies=True)
        digest = a["command_ref"]["sha256"]
        self.assertEqual(digest, b["command_ref"]["sha256"])
        self.assertEqual(sorted([a["job_id"], b["job_id"]]),
                         sorted(r["job_id"] for r in jobbodies.refs_for(digest)))

    def test_a_prompt_job_is_never_elided(self):
        dispatch.place(self.request(prompt="p" * 9000), inventory=linux_inventory(),
                       auth_check=ok_auth, job_bodies=True)
        payload = self.queued()["job"]
        self.assertEqual("p" * 9000, payload["prompt"])
        self.assertNotIn("command_ref", payload)


# ----- refusals that name their cause ---------------------------------------


class TestRefusals(DispatchTestCase):

    def test_missing_needs_credential_is_refused_naming_the_name(self):
        """The NAME is public by definition (creds.py) — the value never appears anywhere."""

        def needs_check(needs, target):
            return False, "ORCHARD_API_KEY", ""

        result = dispatch.place(self.request(needs=["ORCHARD_API_KEY"]),
                                inventory=linux_inventory(), auth_check=ok_auth,
                                needs_check=needs_check)
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("ORCHARD_API_KEY", result["reason"])
        self.assertIn("relay", result["reason"])
        self.assertEqual("ORCHARD_API_KEY", result["missing_credential"])
        self.assertEqual(["job-unassigned"], self.states())

    def test_needs_checker_receives_the_bound_specs_names(self):
        seen = []

        def needs_check(needs, target):
            seen.append((list(needs or []), dict(target or {})))
            return True, "", ""

        dispatch.place(self.request(needs=["A_KEY", "B_KEY"]), inventory=linux_inventory(),
                       auth_check=ok_auth, needs_check=needs_check)
        self.assertEqual([["A_KEY", "B_KEY"]], [pair[0] for pair in seen])
        self.assertEqual("relay", seen[0][1]["name"])

    def test_default_needs_check_defers_to_the_runner_with_a_note(self):
        """The conductor cannot know what a remote runner holds; the note says so."""
        result = dispatch.place(self.request(needs=["ORCHARD_API_KEY"]),
                                inventory=linux_inventory(), auth_check=ok_auth)
        self.assertEqual("queued", result["outcome"])
        self.assertIn("ORCHARD_API_KEY", result["note"])
        self.assertIn("before a worktree exists", result["note"])

    def test_injected_auth_gate_refusal_names_the_cause(self):
        def dead_auth(timeout_s, target):
            return False, "refresh token expired %s" % EXPIRED_DAY

        result = dispatch.place(self.request(), inventory=linux_inventory(),
                                auth_check=dead_auth)
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("agent auth refuses placement on relay", result["reason"])
        self.assertIn(EXPIRED_DAY, result["reason"])
        # the gate's own words (a target's /api/health strings, on that path) stay in the result
        # and the local payload; the msg crosses machines (federation.foreign_line): ids only
        self.assertEqual("job unassigned: agent auth refuses placement on relay (injected) [selectors os=linux]",
                         result["event"]["msg"])
        self.assertNotIn(EXPIRED_DAY, result["event"]["msg"])
        self.assertEqual("injected", result["auth_source"])
        self.assertEqual(["job-unassigned"], self.states())

    def test_expired_refresh_token_refuses_through_the_real_creds_gate(self):
        """The measured failure, end to end: the default gate reads the file and refuses.

        This is the whole point of the module: relay's refresh token expired 2026-08-09 and
        nothing knew. A refusal naming the date beats a job dying at 3am with an auth error.
        """
        self.write_credentials(EXPIRED_REFRESH_MS)
        result = dispatch.place(self.request(timeout_s=3600), inventory=linux_inventory())
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn(EXPIRED_DAY, result["reason"])
        self.assertEqual("local-credentials-file", result["auth_source"])
        self.assertEqual(["job-unassigned"], self.states())

    def test_auth_expiring_inside_timeout_s_is_refused_even_though_it_is_valid_now(self):
        """A job that would outlive its own auth is refused before it is placed."""
        now = int(time.time())
        self.write_credentials((now + 600) * 1000)          # valid now, dead in ten minutes
        result = dispatch.place(self.request(timeout_s=7200), inventory=linux_inventory())
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("inside this job's timeout_s=7200", result["reason"])
        self.assertEqual(["job-unassigned"], self.states())

    def test_auth_that_outlives_the_timeout_places_the_job(self):
        now = int(time.time())
        self.write_credentials((now + 86400 * 30) * 1000)
        result = dispatch.place(self.request(timeout_s=600), inventory=linux_inventory())
        self.assertEqual("queued", result["outcome"])
        self.assertIn("refresh token good until", result["auth"])

    def test_missing_credentials_file_refuses_and_names_the_human_action(self):
        result = dispatch.place(self.request(), inventory=linux_inventory())
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("run `claude` interactively", result["reason"])

    def test_a_broken_needs_checker_refuses_rather_than_raising(self):
        result = dispatch.place(self.request(), inventory=linux_inventory(),
                                auth_check=ok_auth, needs_check=lambda n, t: "nonsense")
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("needs checker returned str", result["reason"])


# ----- the target's own health payload is the evidence (CONTRACT §16.14) -----


def health_payload(state, **over):
    """A `/api/health`-shaped payload for relay, in the shape `api.health_payload` returns."""
    now = int(time.time())
    auth = {"present": state != creds.STATE_ABSENT,
            "expires_at": now + 3600, "refresh_expires_at": now + 86400 * 30,
            "subscription": "max", "state": state, "source": creds.SOURCE_FILE,
            "path": "/home/you/.claude/.credentials.json"}
    auth.update(over)
    return {"runner": "relay", "ok": True, "agent_auth": auth}


class TestTargetHealthAuthGate(DispatchTestCase):
    """§16.14: the conductor judges the RUNNER's auth, not its own credentials file.

    `local_agent_auth_check` can only ever describe the machine the conductor runs on, which is
    evidence about the wrong box for every remote placement. Passing `health=` makes the gate
    read the payload from the machine that will actually run the job — and the rule that judges
    it is `creds.auth_ok_from_health`, the same one preflight uses.
    """

    def test_a_healthy_target_payload_places_the_job_and_names_its_source(self):
        result = dispatch.place(self.request(timeout_s=600), inventory=linux_inventory(),
                                health=health_payload(creds.STATE_VERIFIED_OK))
        self.assertEqual("queued", result["outcome"])
        self.assertEqual("target-health", result["auth_source"])
        self.assertIn("refresh token good until", result["auth"])

    def test_an_expired_target_refuses_naming_the_measured_date(self):
        payload = health_payload(creds.STATE_VERIFIED_EXPIRED,
                                 refresh_expires_at=EXPIRED_REFRESH_MS // 1000,
                                 expires_at=EXPIRED_REFRESH_MS // 1000)
        result = dispatch.place(self.request(), inventory=linux_inventory(), health=payload)
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn(EXPIRED_DAY, result["reason"])
        self.assertIn("relay", result["reason"])
        self.assertEqual("target-health", result["auth_source"])
        self.assertEqual(["job-unassigned"], self.states())

    def test_an_unverifiable_target_is_PERMITTED_with_the_reason_recorded(self):
        """§16.13's ruling, at the placement gate.

        Refusing here would block every placement on the conductor's own darwin machine, and a
        check that tells alice to log in while he is logged in is a check that gets ignored. So
        the job places — and the reason is kept in the result rather than discarded, which is
        what "with the reason recorded" has to mean if it means anything.
        """
        result = dispatch.place(
            self.request(timeout_s=3600), inventory=linux_inventory(),
            health=health_payload(creds.STATE_UNVERIFIABLE, expires_at=None,
                                  refresh_expires_at=None,
                                  source=creds.SOURCE_KEYCHAIN))
        self.assertEqual("queued", result["outcome"])
        self.assertEqual("target-health", result["auth_source"])
        self.assertIn("UNVERIFIABLE", result["auth"])
        self.assertIn(creds.SOURCE_KEYCHAIN, result["auth"])
        self.assertEqual(["job-queued"], self.states())

    def test_an_absent_target_credential_refuses_with_the_login_action(self):
        result = dispatch.place(
            self.request(), inventory=linux_inventory(),
            health=health_payload(creds.STATE_ABSENT, expires_at=None,
                                  refresh_expires_at=None, source=creds.SOURCE_NONE))
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("run `claude` interactively", result["reason"])
        self.assertIn("/home/you/.claude/.credentials.json", result["reason"])

    def test_health_keyed_by_runner_name_is_accepted(self):
        result = dispatch.place(self.request(timeout_s=600), inventory=linux_inventory(),
                                health={"relay": health_payload(creds.STATE_VERIFIED_OK)})
        self.assertEqual("queued", result["outcome"])
        self.assertEqual("target-health", result["auth_source"])

    def test_a_callable_health_source_is_accepted(self):
        seen = []

        def fetch(target):
            seen.append(target["name"])
            return health_payload(creds.STATE_VERIFIED_OK)

        result = dispatch.place(self.request(timeout_s=600), inventory=linux_inventory(),
                                health=fetch)
        self.assertEqual("queued", result["outcome"])
        self.assertEqual(["relay"], seen)

    def test_no_health_for_the_chosen_machine_refuses_rather_than_approving(self):
        """The asymmetry §16.14 names: it may refuse what would have worked, never approve
        auth nobody measured."""
        result = dispatch.place(self.request(), inventory=linux_inventory(),
                                health={"some-other-box": health_payload("verified-ok")})
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("no /api/health payload for relay", result["reason"])

    def test_a_health_source_that_raises_is_a_refusal_not_a_traceback(self):
        def boom(target):
            raise RuntimeError("connection reset")

        result = dispatch.place(self.request(), inventory=linux_inventory(), health=boom)
        self.assertEqual("unassigned", result["outcome"])
        self.assertIn("unverified", result["reason"])

    def test_an_explicit_auth_check_wins_over_health(self):
        """The general form beats the sugar, and the result says which was used."""
        result = dispatch.place(self.request(timeout_s=600), inventory=linux_inventory(),
                                auth_check=ok_auth,
                                health=health_payload(creds.STATE_VERIFIED_EXPIRED))
        self.assertEqual("queued", result["outcome"])
        self.assertEqual("injected", result["auth_source"])

    def test_the_gate_is_the_same_rule_preflight_uses(self):
        """One pure function, three consumers — asserted, not asserted about."""
        payload = health_payload(creds.STATE_VERIFIED_EXPIRED,
                                 refresh_expires_at=EXPIRED_REFRESH_MS // 1000)
        check = dispatch.health_auth_check(payload)
        self.assertEqual(creds.auth_ok_from_health(payload, 600),
                         check(600, {"name": "relay"}))

    def test_no_token_from_a_health_payload_can_reach_the_bus(self):
        """A hostile or careless runner may put anything in its health JSON. We read keys.

        The bus is append-only and replayed forever, so this sweep covers the dispatch result,
        the emitted event, and the bytes actually written to the bus file.
        """
        sentinel = "sk-ant-oat01-HEALTHSENTINEL-DO-NOT-LEAK-9182"
        payload = health_payload(creds.STATE_UNVERIFIABLE, expires_at=None,
                                 refresh_expires_at=None, source=creds.SOURCE_KEYCHAIN)
        payload["agent_auth"]["accessToken"] = sentinel
        payload["agent_auth"]["refreshToken"] = sentinel
        payload["token"] = sentinel
        result = dispatch.place(self.request(timeout_s=600), inventory=linux_inventory(),
                                health=payload)
        self.assertEqual("queued", result["outcome"])
        bus_text, _offset = bus.read_from(0)
        for blob in (json.dumps(result, default=str), json.dumps(result["event"]), bus_text):
            self.assertNotIn(sentinel, blob)
            self.assertNotIn(sentinel[:16], blob)


# ----- requests that never become jobs --------------------------------------


class TestRequestValidation(DispatchTestCase):

    def test_a_branch_ref_is_refused_and_nothing_is_recorded(self):
        with self.assertRaises(dispatch.DispatchRefused) as caught:
            dispatch.place(self.request(ref="main"), inventory=linux_inventory(),
                           auth_check=ok_auth)
        self.assertTrue(any("40-hex" in p for p in caught.exception.problems))
        self.assertEqual([], self.states(), "a request that never became a job records nothing")

    def test_every_problem_is_reported_at_once(self):
        req = self.request(ref="main", artifact="/absolute/out.txt", timeout_s=0,
                           needs=["lowercase"], prompt="", prompt_file="")
        problems = dispatch.request_problems(req)
        joined = "\n".join(problems)
        self.assertIn("ref must be", joined)
        self.assertIn("artifact must be relative", joined)
        self.assertIn("timeout_s must be", joined)
        self.assertIn("needs[0]", joined)
        self.assertIn("exactly one of prompt / prompt_file", joined)
        self.assertGreaterEqual(len(problems), 5)

    def test_a_needs_value_is_never_echoed_back(self):
        """spec.py refuses to echo a bad `needs` entry; dispatch must not undo that."""
        secret = "sk-live-planted-secret-value"
        problems = dispatch.request_problems(self.request(needs=[secret]))
        self.assertTrue(problems)
        self.assertNotIn(secret, "\n".join(problems))

    def test_requester_is_a_wall(self):
        problems = dispatch.request_problems(self.request(requester="session/foo"))
        self.assertTrue(any("requester must be" in p for p in problems))

    def test_a_non_request_is_refused_by_name(self):
        problems = dispatch.request_problems({"repo": "x"})
        self.assertTrue(any("not a job request" in p for p in problems))
        with self.assertRaises(dispatch.DispatchRefused):
            dispatch.place({"repo": "x"}, inventory=linux_inventory())

    def test_omitted_containers_are_empty_not_invalid(self):
        """A request with no selectors, requires or needs is the normal case."""
        req = dispatch.Request(repo="/tmp/r.git", ref=SHA, prompt="hi", artifact="o.txt",
                               timeout_s=60)
        self.assertEqual([], dispatch.request_problems(req))
        self.assertEqual({}, req.selectors)
        self.assertEqual([], req.needs)

    def test_request_to_dict_carries_no_assignee(self):
        """A request is a different document from a spec (CONTRACT §16.6)."""
        self.assertNotIn("assignee", self.request().to_dict())
        self.assertIn("assignee", self.request().spec_dict({"name": "x", "fingerprint": "y"}))

    def test_the_placeholder_assignee_never_reaches_the_bus(self):
        dispatch.place(self.request(), inventory={}, auth_check=ok_auth)
        raw = json.dumps(self.bus_events())
        self.assertNotIn("unplaced", raw)


# ----- cancellation flows by pull -------------------------------------------


class TestCancel(DispatchTestCase):

    def test_cancel_records_a_request_and_reports_requested(self):
        job_id = ids.new_job_id()
        result = dispatch.cancel(job_id, reason="alice changed his mind")
        self.assertEqual("requested", result["outcome"])
        self.assertEqual(["job-cancel-requested"], self.states())
        self.assertEqual([], events.validate(self.bus_events()[0]))
        self.assertEqual(job_id, self.bus_events()[0]["job"]["job_id"])

    def test_cancel_never_claims_the_job_was_cancelled(self):
        """A verdict about a process on another machine is not ours to carry."""
        result = dispatch.cancel(ids.new_job_id())
        self.assertNotEqual("cancelled", result["outcome"])
        self.assertNotIn("job-cancelled", self.states())
        self.assertIn("next tail", result["event"]["msg"])
        self.assertIn("requested, not cancelled", result["note"])

    def test_cancel_refuses_a_non_job_id(self):
        for bad in ("", "../../etc/passwd", "not-a-job", None):
            with self.assertRaises(dispatch.DispatchRefused):
                dispatch.cancel(bad)
        self.assertEqual([], self.states())

    def test_cancel_reason_is_one_line(self):
        result = dispatch.cancel(ids.new_job_id(), reason="two\nlines\nhere")
        self.assertNotIn("\n", result["event"]["msg"])
        self.assertNotIn("\n", result["event"]["job"]["reason"])


# ----- bin/gb -----------------------------------------------------------


def load_cli():
    """Import `bin/gb` as a module. It has no `.py` suffix, so load it explicitly.

    `dont_write_bytecode` is forced for the load: `exec_module` would otherwise leave a `.pyc`
    in `bin/__pycache__`, which is a test writing outside its `mkdtemp` (CONTRACT §0.2) and an
    untracked artifact in alice's checkout.
    """
    path = os.path.join(REPO_ROOT, "bin", "gb")
    loader = SourceFileLoader("gb_cli_under_test", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


class NoInput(object):
    """A stdin that convicts anything which tries to read it."""

    def read(self, *a, **kw):
        raise AssertionError("the CLI read stdin")

    def readline(self, *a, **kw):
        raise AssertionError("the CLI read stdin")

    def isatty(self):
        raise AssertionError("the CLI consulted stdin")


class CliTestCase(DispatchTestCase):
    """The CLI, driven in-process so subprocess-spawning can be caught, not assumed absent."""

    def setUp(self):
        DispatchTestCase.setUp(self)
        self.cli = load_cli()
        self.write_credentials((int(time.time()) + 86400 * 30) * 1000)

    def run_cli(self, argv, stdin=None):
        """(exit_code, stdout, stderr) for one in-process CLI invocation."""
        saved = (sys.stdout, sys.stderr, sys.stdin)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        sys.stdin = stdin if stdin is not None else NoInput()
        try:
            code = self.cli.main(argv)
            return code, sys.stdout.getvalue(), sys.stderr.getvalue()
        finally:
            sys.stdout, sys.stderr, sys.stdin = saved


class TestCliAttach(CliTestCase):

    def test_attach_prints_the_command_and_spawns_nothing(self):
        """CONTRACT §7: human attach is alice's own hands. The fabric must not hold them."""
        blocked = []

        def convict(name):
            def boom(*args, **kwargs):
                blocked.append(name)
                raise AssertionError("gb attach called %s" % name)
            return boom

        patched = {}
        targets = [(subprocess, n) for n in ("Popen", "run", "call", "check_call",
                                             "check_output")]
        targets += [(os, n) for n in ("system", "execv", "execvp", "execve", "fork",
                                      "posix_spawn", "spawnv")]
        for module, name in targets:
            if hasattr(module, name):
                patched[(module, name)] = getattr(module, name)
                setattr(module, name, convict("%s.%s" % (module.__name__, name)))
        try:
            code, stdout, _stderr = self.run_cli(["attach", "relay", "chess"])
        finally:
            for (module, name), original in patched.items():
                setattr(module, name, original)

        self.assertEqual(0, code)
        self.assertEqual([], blocked)
        self.assertIn("ssh -t relay tmux attach -t chess", stdout)
        self.assertIn("does not attach for you", stdout)

    def test_the_cli_does_not_even_import_subprocess(self):
        """The cheapest possible proof that no command path exists to reach for."""
        self.assertFalse(hasattr(self.cli, "subprocess"))

    def test_attach_json_parses_and_says_it_did_not_execute(self):
        code, stdout, _ = self.run_cli(["attach", "relay", "chess", "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertEqual("ssh -t relay tmux attach -t chess", payload["command"])
        self.assertFalse(payload["executed"])

    def test_attach_follows_the_tmux_socket_label(self):
        """One definition of the hint: `sessions.attach_hint` owns the `-L <label>` case.

        A hint that sends alice to the default tmux server when the fabric's sessions live on a
        labelled one is a hint that does not work, which is worse than one four characters off
        CONTRACT §11's literal. Skipped on a jobs-only install where sessions.py is absent.
        """
        try:
            from galaxybrain import sessions          # noqa: F401
        except ImportError:
            self.skipTest("sessions.py absent (jobs-only shape)")
        os.environ["GB_TMUX_SOCKET"] = "fabric"
        os.environ["FABRIC_TMUX_SOCKET"] = "fabric"
        code, stdout, _ = self.run_cli(["attach", "relay", "chess"])
        self.assertEqual(0, code)
        self.assertIn("ssh -t relay tmux -L fabric attach -t chess", stdout)

    def test_attach_refuses_a_name_that_could_smuggle_a_command(self):
        # `-flag` is deliberately absent: argparse rejects it as an unknown option before any
        # of this code runs, which is a different (and also correct) refusal.
        for bad in ("relay; rm -rf /", "$(whoami)", "a b", "relay`id`", "../etc"):
            code, stdout, stderr = self.run_cli(["attach", bad, "chess"])
            self.assertEqual(1, code, bad)
            self.assertIn("not a safe name", stderr)
            self.assertEqual("", stdout)


class TestCliPostAndCancel(CliTestCase):

    def patch_health(self, result):
        """Make `transport.fetch_health` return `result` (a payload) or raise it (an exception).

        `cmd_post` now judges the TARGET runner's `/api/health` before placing (the bug the
        first proof surfaced: without it, placement judged the conductor's own auth and an
        unauthenticated runner sailed through). These CLI tests drive that fetch through a stub
        so a successful queue means "the runner's health was verified", not "nothing checked".
        """
        saved = transport.fetch_health
        def stub(peer, timeout_s=10):
            if isinstance(result, BaseException):
                raise result
            return result
        transport.fetch_health = stub
        self.addCleanup(lambda: setattr(transport, "fetch_health", saved))

    def test_post_json_parses_and_queues_on_the_temp_bus(self):
        # host= gives federation.inventory_peers an address; the stub supplies the health.
        self.write_runners("%s relay os=linux,host=127.0.0.1\n" % FP_RELAY)
        self.patch_health(health_payload(creds.STATE_VERIFIED_OK))
        code, stdout, _ = self.run_cli([
            "post", "--repo", "/tmp/r.git", "--ref", SHA, "--prompt", "do it",
            "--select", "os=linux", "--artifact", "out/report.md", "--timeout", "600",
            "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertEqual("queued", payload["outcome"])
        self.assertEqual("target-health", payload["auth_source"])
        self.assertTrue(payload["bus"].startswith(self.tmp), payload["bus"])
        self.assertEqual(["job-queued"], self.states())
        self.assertEqual([], events.validate(self.bus_events()[0]))

    def test_post_human_output_names_the_assignee(self):
        self.write_runners("%s relay os=linux,host=127.0.0.1\n" % FP_RELAY)
        self.patch_health(health_payload(creds.STATE_VERIFIED_OK))
        code, stdout, _ = self.run_cli([
            "post", "--repo", "/tmp/r.git", "--ref", SHA, "--prompt", "do it",
            "--select", "os=linux", "--artifact", "out/report.md"])
        self.assertEqual(0, code)
        self.assertIn("queued", stdout)
        self.assertIn("relay", stdout)

    def test_post_refuses_a_runner_whose_health_shows_no_agent_auth(self):
        """THE FIRST-PROOF BUG, fixed: a runner with no `claude` credential is refused at
        placement, with the reason naming the runner and the human action — not placed,
        claimed, and failed minutes later inside `claude`."""
        self.write_runners("%s relay os=linux,host=127.0.0.1\n" % FP_RELAY)
        self.patch_health(health_payload(creds.STATE_ABSENT, present=False,
                                         expires_at=None, refresh_expires_at=None))
        code, stdout, _ = self.run_cli([
            "post", "--repo", "/tmp/r.git", "--ref", SHA, "--prompt", "do it",
            "--select", "os=linux", "--artifact", "out/report.md"])
        self.assertEqual(1, code)
        self.assertIn("unassigned", stdout)
        self.assertIn("relay", stdout)
        self.assertIn("claude", stdout)
        self.assertEqual(["job-unassigned"], self.states())

    def test_post_refuses_when_the_target_health_is_unreachable(self):
        """Fail closed (CONTRACT §16.14): a runner whose health cannot be reached is not placed
        on — the gate may refuse a placement that would have worked, but never approves auth
        nobody measured."""
        self.write_runners("%s relay os=linux,host=127.0.0.1\n" % FP_RELAY)
        self.patch_health(transport.Unreachable("connection refused (test)"))
        code, stdout, _ = self.run_cli([
            "post", "--repo", "/tmp/r.git", "--ref", SHA, "--prompt", "do it",
            "--select", "os=linux", "--artifact", "out/report.md"])
        self.assertEqual(1, code)
        self.assertIn("unassigned", stdout)
        self.assertEqual(["job-unassigned"], self.states())

    def test_post_exits_non_zero_when_nothing_can_take_the_job(self):
        self.write_runners("%s relay os=linux\n" % FP_RELAY)
        code, stdout, _ = self.run_cli([
            "post", "--repo", "/tmp/r.git", "--ref", SHA, "--prompt", "do it",
            "--select", "os=windows", "--artifact", "out/report.md"])
        self.assertEqual(1, code, "an unassigned job is a failure to the caller")
        self.assertIn("unassigned", stdout)
        self.assertEqual(["job-unassigned"], self.states())

    def test_post_refuses_a_branch_ref_with_the_command_that_resolves_it(self):
        code, stdout, stderr = self.run_cli([
            "post", "--repo", "/tmp/r.git", "--ref", "main", "--prompt", "x",
            "--artifact", "o.md"])
        self.assertEqual(1, code)
        self.assertIn("git -C <repo> rev-parse main", stderr)
        self.assertEqual("", stdout)
        self.assertEqual([], self.states())

    def test_post_refuses_a_malformed_selector(self):
        code, _stdout, stderr = self.run_cli([
            "post", "--repo", "/tmp/r.git", "--ref", SHA, "--prompt", "x",
            "--select", "oslinux", "--artifact", "o.md"])
        self.assertEqual(1, code)
        self.assertIn("--select expects k=v", stderr)

    def test_post_lists_every_spec_problem(self):
        code, _stdout, stderr = self.run_cli([
            "post", "--repo", "", "--ref", SHA, "--artifact", "../escape.md"])
        self.assertEqual(1, code)
        self.assertIn("repo must be", stderr)
        self.assertIn("'..' component", stderr)

    def test_cancel_reports_requested(self):
        job_id = ids.new_job_id()
        code, stdout, _ = self.run_cli(["cancel", job_id, "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertEqual("requested", payload["outcome"])
        self.assertEqual(["job-cancel-requested"], self.states())


class TestCliReadCommands(CliTestCase):

    def test_runners_json_parses_and_reflects_the_file(self):
        self.write_runners("%s relay os=linux,docker=true\n" % FP_RELAY)
        code, stdout, _ = self.run_cli(["runners", "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertEqual("relay", payload["runners"][FP_RELAY]["name"])
        self.assertTrue(payload["path"].startswith(self.tmp))

    def test_runners_human_output_on_an_empty_fleet_says_what_to_do(self):
        code, stdout, _ = self.run_cli(["runners"])
        self.assertEqual(0, code)
        self.assertIn("no runners in", stdout)
        self.assertIn("D-20", stdout)

    def test_peers_json_parses(self):
        with open(os.path.join(self.tmp, "admitted-peers"), "w", encoding="utf-8") as handle:
            handle.write("%s relay\n" % FP_RELAY)
        code, stdout, _ = self.run_cli(["peers", "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertEqual({FP_RELAY: "relay"}, payload["peers"])

    def test_jobs_json_parses_when_there_are_none(self):
        code, stdout, _ = self.run_cli(["jobs", "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertEqual([], payload["jobs"])

    def test_job_and_logs_fail_cleanly_for_an_unknown_job(self):
        job_id = ids.new_job_id()
        code, _stdout, stderr = self.run_cli(["job", job_id])
        self.assertEqual(1, code)
        self.assertIn("no records for", stderr)
        code, _stdout, stderr = self.run_cli(["logs", job_id])
        self.assertEqual(1, code)
        self.assertIn("cannot read", stderr)

    def test_jobs_and_logs_read_real_records(self):
        """A claim + log written by hand stands in for a runner (whose code is not ours)."""
        from galaxybrain import claim as claim_mod
        job_id = ids.new_job_id()
        claim_mod.claim(job_id, {"job_id": job_id, "pid": 4242, "pid_start": "5518923",
                                 "started_at": 1786979563,
                                 "worktree": claim_mod.worktree_path(job_id),
                                 "assignee": {"name": "relay"},
                                 "spec_sha256": "deadbeef"})
        with open(claim_mod.log_path(job_id), "wb") as handle:
            handle.write(b"hello from the child\n")
        code, stdout, _ = self.run_cli(["jobs", "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertEqual(job_id, payload["jobs"][0]["job_id"])
        self.assertEqual("relay", payload["jobs"][0]["assignee"])
        code, stdout, _ = self.run_cli(["logs", job_id, "--from", "6", "--json"])
        self.assertEqual("from the child\n", json.loads(stdout)["text"])

    def test_jobs_say_absent_for_a_missing_log_never_zero(self):
        """katra 2026-09-28: a job with no log prints "absent", not 0, in text and JSON."""
        from galaxybrain import claim as claim_mod
        job_id = ids.new_job_id()
        claim_mod.claim(job_id, {"job_id": job_id, "pid": 4242, "pid_start": "5518923",
                                 "started_at": 1786979563,
                                 "worktree": claim_mod.worktree_path(job_id),
                                 "assignee": {"name": "relay"},
                                 "spec_sha256": "deadbeef"})
        code, stdout, _ = self.run_cli(["jobs", "--json"])
        row = json.loads(stdout)["jobs"][0]
        self.assertEqual(0, code)
        self.assertIsNone(row["log_bytes"])
        self.assertEqual("absent", row["log_state"])
        code, stdout, _ = self.run_cli(["jobs"])
        self.assertEqual(0, code)
        self.assertTrue(stdout.strip().splitlines()[-1].endswith("absent"), stdout)
        code, stdout, _ = self.run_cli(["job", job_id])
        self.assertIn("(absent)", stdout)
        # The control: once the log exists, even empty, it is a measured size.
        open(claim_mod.log_path(job_id), "wb").close()
        code, stdout, _ = self.run_cli(["job", job_id])
        self.assertIn("(0 bytes)", stdout)

    def test_identity_prints_a_fingerprint_and_never_the_token(self):
        code, stdout, _ = self.run_cli(["identity", "--json"])
        payload = json.loads(stdout)
        self.assertEqual(0, code)
        self.assertTrue(payload["fingerprint"].startswith("SHA256:"))
        self.assertTrue(payload["token_present"])
        self.assertEqual("windows-acl" if os.name == "nt" else "0600",
                         payload["token_mode"])
        from galaxybrain import transport
        token = transport.read_token()
        self.assertTrue(token)
        self.assertNotIn(token, stdout, "the CLI printed the bearer token")

    def test_admit_refuses_without_confirmation_in_a_non_interactive_shell(self):
        from galaxybrain import transport

        class NotATty(NoInput):
            def isatty(self):
                return False

        code, stdout, stderr = self.run_cli(
            ["admit", FP_RELAY, "relay"], stdin=NotATty())
        self.assertEqual(1, code)
        self.assertIn("refusing to admit without confirmation", stderr)
        self.assertIn(FP_RELAY, stdout, "the fingerprint must be shown before the gate")
        self.assertEqual({}, transport.read_admitted())

    def test_admit_with_yes_writes_the_line_and_records_it(self):
        code, stdout, _ = self.run_cli(["admit", FP_RELAY, "relay", "--yes"])
        from galaxybrain import transport
        self.assertEqual(0, code)
        self.assertEqual({FP_RELAY: "relay"}, transport.read_admitted())
        self.assertIn("admitted", stdout)
        self.assertEqual(["peer-admitted"], self.states())

    def test_remove_reports_when_there_was_nothing_to_remove(self):
        code, _stdout, stderr = self.run_cli(["remove", FP_MAC])
        self.assertEqual(1, code)
        self.assertIn("nothing changed", stderr)

    def test_sessions_is_honest_about_not_being_built(self):
        """A stub that printed "no sessions" would be indistinguishable from a broken one."""
        try:
            from galaxybrain import sessions          # noqa: F401
            built = True
        except ImportError:
            built = False
        code, _stdout, stderr = self.run_cli(["sessions"])
        if built:
            self.assertEqual(0, code)
        else:
            self.assertEqual(1, code)
            self.assertIn("wave 2", stderr)

    def test_selftest_passes_and_writes_nothing_into_this_state_dir(self):
        """README:305 calls this a "guaranteed local success". It has to be one.

        setUp exports `GB_STATE`/`GB_BUS` as well as the legacy pair, which is the shape a
        real reader's shell is in — README tells them to export exactly those. Measured
        2026-08-25: `cmd_selftest` redirected only `FABRIC_*`, the caller's `GB_*` won, and
        this command exited 1 on a clean sandbox with three FAILs while appending its three
        phantom job events to the caller's real bus. Both halves are asserted below.
        """
        self.assertEqual(self.tmp, os.environ["GB_STATE"],
                         "this test is only meaningful with GB_* in the environment")
        before = sorted(os.listdir(self.tmp))
        code, stdout, _ = self.run_cli(["selftest"])
        self.assertEqual(0, code, stdout)
        self.assertIn("selftest passed", stdout)
        self.assertEqual(before, sorted(os.listdir(self.tmp)),
                         "selftest must use its own mkdtemp, not the caller's state")
        self.assertEqual([], self.states(), "selftest must not append to this bus")

    def test_selftest_redirect_covers_every_spelling_of_the_state_variables(self):
        """The root cause, asserted directly so a half-redirect cannot come back.

        `redirect_state()` is the one place allowed to know this list. If a future edit sets
        one pair and not the other, the resolver's precedence silently re-opens the hole —
        and a diagnostic that writes into an append-only bus cannot be undone.
        """
        from galaxybrain import redirect_state, restore_env

        sandbox = os.path.join(self.tmp, "redirect-probe")
        saved = redirect_state(sandbox)
        try:
            for key in ("GB_STATE", "FABRIC_STATE"):
                self.assertEqual(sandbox, os.environ[key], key)
            for key in ("GB_BUS", "FABRIC_BUS"):
                self.assertEqual(os.path.join(sandbox, "events.jsonl"),
                                 os.environ[key], key)
            self.assertTrue(bus.bus_path().startswith(sandbox),
                            "the bus escaped the redirect: %s" % bus.bus_path())
        finally:
            restore_env(saved)
        self.assertEqual(self.tmp, os.environ["GB_STATE"], "restore_env did not put it back")
        self.assertTrue(bus.bus_path().startswith(self.tmp))


class TestCliIsThreeEightSafe(unittest.TestCase):
    """`bin/gb` has no `.py` suffix, so the compat guard's glob does not see it.

    Without this, the one file alice actually types is the one file nobody checks against
    python 3.8.10 (relay). Reuses the guard's own scanner so there is one definition of
    what is banned.
    """

    def test_bin_fabric_has_no_39_plus_constructs(self):
        from tests import test_py38_compat as guard
        path = os.path.join(REPO_ROOT, "bin", "gb")
        findings = guard.scan_source(guard.read_source(path), path)
        self.assertEqual([], findings, "\n".join(str(f) for f in findings))

    def test_bin_fabric_is_executable_with_a_shebang(self):
        path = os.path.join(REPO_ROOT, "bin", "gb")
        self.assertTrue(os.access(path, os.X_OK), "bin/gb must be executable")
        with open(path, "r", encoding="utf-8") as handle:
            self.assertEqual("#!/usr/bin/env python3", handle.readline().strip())


class TestCliThroughASymlink(unittest.TestCase):
    """The installed shape: `~/.local/bin/gb` is a SYMLINK to this file.

    W2-E found this against the real installer: `abspath` does not follow a symlink, so
    through the link the repo root resolves to `~/.local`, `import galaxybrain` fails, and the
    *installed* CLI is broken while the one in the checkout works perfectly — the worst
    possible split, because every local test passes. `realpath` fixes it and this test is what
    keeps it fixed.

    The symlink is created inside a `mkdtemp`, never in `~/.local/bin` (CONTRACT §0.2), and
    the CLI is run as a real subprocess because the bug is in module bootstrap and an
    in-process import would not exercise it.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gb-symlink-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_cli_runs_through_a_symlink_in_another_directory(self):
        link_dir = os.path.join(self.tmp, "bin")
        os.makedirs(link_dir)
        link = os.path.join(link_dir, "gb")
        try:
            os.symlink(os.path.join(REPO_ROOT, "bin", "gb"), link)
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows Developer Mode/symlink privilege is unavailable")
            raise
        env = dict(os.environ)
        env["GB_STATE"] = os.path.join(self.tmp, "state")
        env["FABRIC_STATE"] = os.path.join(self.tmp, "state")
        env["GB_BUS"] = os.path.join(self.tmp, "state", "events.jsonl")
        env["FABRIC_BUS"] = os.path.join(self.tmp, "state", "events.jsonl")
        env.pop("PYTHONPATH", None)          # no wrapper may be doing the work for us
        proc = subprocess.Popen([sys.executable, link, "runners", "--json"],
                                cwd=self.tmp, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = proc.communicate(timeout=60)
        self.assertEqual(0, proc.returncode,
                         "the CLI failed through a symlink: %s" % stderr.decode("utf-8",
                                                                               "replace"))
        payload = json.loads(stdout.decode("utf-8"))
        self.assertEqual({}, payload["runners"])
        self.assertTrue(payload["path"].startswith(os.path.join(self.tmp, "state")))


if __name__ == "__main__":
    unittest.main()
