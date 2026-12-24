"""The S2 rulesets: what `verify` accepts, what it reports, and the two CLI verbs."""
from __future__ import annotations

import json
import os
import shlex
import unittest

from galaxybrain import keyscli, rulesets
from tests.test_keyscli import Case

NAMES = ["gb-lane-main", "gb-lane-branches", "gb-lane-tags", "gb-lane-history",
         "gb-lane-workflows"]
SAFE = {"enabled": True, "default_workflow_permissions": "read",
        "can_approve_pull_request_reviews": False, "self_hosted_runners": 0}


def returned():
    """`desired()` as the API gives it back: ids, source, links, and null push conditions."""
    out = []
    for i, doc in enumerate(rulesets.desired()):
        doc.update(id=i + 1, node_id="RRS_%d" % i, source="org/repo", source_type="Repository",
                   created_at="2026-12-22T00:00:00Z", _links={},
                   current_user_can_bypass="never")
        doc.setdefault("conditions", None)
        out.append(doc)
    return out


def named(docs, name):
    return [d for d in docs if d["name"] == name][0]


def other(**kw):
    doc = {"name": "house rules", "target": "branch", "enforcement": "active",
           "bypass_actors": [], "rules": []}
    doc.update(kw)
    return doc


DEPLOY_KEY = {"actor_id": None, "actor_type": "DeployKey", "bypass_mode": "always"}
ADMIN = {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}


class Desired(unittest.TestCase):
    def test_shape(self):
        docs = rulesets.desired()
        self.assertEqual(NAMES, [d["name"] for d in docs])
        for doc in docs:
            self.assertEqual(("active", []), (doc["enforcement"], doc["bypass_actors"]))
        self.assertEqual(["branch", "branch", "tag", "branch", "push"],
                         [d["target"] for d in docs])
        self.assertNotIn("conditions", docs[4])
        self.assertEqual({"restricted_file_paths": [".github/**"]},
                         docs[4]["rules"][0]["parameters"])

    def test_fresh_every_call(self):
        rulesets.desired()[0]["bypass_actors"].append(ADMIN)
        self.assertEqual([], rulesets.desired()[0]["bypass_actors"])


class Verify(unittest.TestCase):
    def test_as_returned_passes(self):
        self.assertEqual([], rulesets.verify(returned()))
        self.assertEqual([], rulesets.verify(returned(), dict(SAFE)))
        self.assertEqual([], rulesets.verify(returned() + [other()], dict(SAFE)))

    def test_order_of_lists_does_not_matter(self):
        docs = returned()
        named(docs, "gb-lane-branches")["conditions"]["ref_name"]["exclude"].reverse()
        docs.reverse()
        self.assertEqual([], rulesets.verify(docs, dict(SAFE)))

    def one(self, problem, name, change):
        docs = returned()
        change(named(docs, name))
        self.assertEqual(["%s: %s" % (problem, name)], rulesets.verify(docs, dict(SAFE)))

    def test_mutations(self):
        for name in NAMES:
            self.one(rulesets.BYPASS, name, lambda d: d["bypass_actors"].append(ADMIN))
            self.one(rulesets.NOT_ACTIVE, name, lambda d: d.update(enforcement="evaluate"))
            self.one(rulesets.BYPASS_UNREADABLE, name, lambda d: d.pop("bypass_actors"))
            self.one(rulesets.WRONG_TARGET, name, lambda d: d.update(target="other"))
        for doc in rulesets.desired():
            for rule in doc["rules"]:
                kind = rule["type"]
                self.one(rulesets.RULE_MISSING % kind, doc["name"],
                         lambda d: d.update(rules=[r for r in d["rules"] if r["type"] != kind]))

    def test_include_exclude_and_paths(self):
        for name in NAMES[:4]:
            self.one(rulesets.WRONG_INCLUDE, name,
                     lambda d: d["conditions"]["ref_name"]["include"].append("refs/heads/x"))
            self.one(rulesets.WRONG_EXCLUDE, name,
                     lambda d: d["conditions"]["ref_name"]["exclude"].append("refs/heads/main"))
        self.one(rulesets.WRONG_PATHS, "gb-lane-workflows",
                 lambda d: d["rules"][0]["parameters"].update(restricted_file_paths=["docs/**"]))

    def test_deploy_key_bypass_on_any_ruleset(self):
        docs = returned() + [other(bypass_actors=[DEPLOY_KEY], enforcement="disabled")]
        self.assertEqual(["%s: house rules" % rulesets.DEPLOY_KEY_BYPASS],
                         rulesets.verify(docs, dict(SAFE)))
        self.assertEqual([], rulesets.verify(returned() + [other(bypass_actors=[ADMIN])]))

    def test_each_actions_problem(self):
        for field, value, code in (
                ("default_workflow_permissions", "write", "actions-write-token"),
                ("can_approve_pull_request_reviews", True, "actions-can-approve-prs"),
                ("self_hosted_runners", 2, "self-hosted-runner-present")):
            self.assertEqual([code], rulesets.verify(returned(), dict(SAFE, **{field: value})))
        self.assertEqual(3, len(rulesets.verify(returned(), {})))

    def test_missing(self):
        for name in NAMES:
            docs = [d for d in returned() if d["name"] != name]
            want = ["%s: %s" % (rulesets.MISSING, name)]
            self.assertEqual(want, rulesets.verify(docs, dict(SAFE)))
            self.assertEqual(want, rulesets.verify(docs))
            off = dict(SAFE, enabled=False)
            self.assertEqual([] if name == "gb-lane-workflows" else want,
                             rulesets.verify(docs, off))

    def test_names_are_made_printable(self):
        docs = returned() + [other(name="a\x1b[2J", bypass_actors=[DEPLOY_KEY])]
        self.assertEqual(["%s: a?[2J" % rulesets.DEPLOY_KEY_BYPASS], rulesets.verify(docs))


class SettingsDoor:
    def __init__(self, docs, actions, rcs=None):
        self.answers = {"rulesets": docs, "actions": actions}
        self.rcs = rcs or {}
        self.calls = []

    def __call__(self, argv, stdin_bytes):
        self.calls.append(list(argv))
        rc = self.rcs.get(argv[0], 0)
        return rc, b"" if rc else json.dumps(self.answers[argv[0]]).encode()


class Cli(Case):
    UNVERIFIED = "S2 UNVERIFIED (actions settings not read)"

    def check(self, door, *extra):
        return self.gb("ruleset-check", "org/repo", *extra, door=door)

    def test_plan(self):
        code, text = self.gb("ruleset-plan", "org/repo")
        self.assertEqual(0, code, text)
        commands = [line for line in text.splitlines() if line.startswith("gh ")]
        self.assertEqual(
            [shlex.split("gh api -X POST repos/org/repo/rulesets --input %s.json" % n)
             for n in NAMES], [shlex.split(c) for c in commands])
        docs, decoder = [], json.JSONDecoder()
        for chunk in text.split(".json\n{")[1:]:
            docs.append(decoder.raw_decode("{" + chunk)[0])
        self.assertEqual(rulesets.desired(), docs)
        self.assertEqual([], self.door.calls)
        self.assertEqual([], self.bus_lines())

    def test_bad_repo(self):
        for repo in ("repo", "o/r;rm", "o/r/x", "o/r\n"):
            self.assertEqual(2, self.gb("ruleset-plan", repo)[0])
            self.assertEqual(2, self.gb("ruleset-check", repo)[0])
        self.assertEqual([], self.door.calls)

    def test_pass(self):
        door = SettingsDoor(returned(), SAFE)
        self.assertEqual((0, "S2 PASS org/repo\n"), self.check(door))
        self.assertEqual([["rulesets", "org/repo"], ["actions", "org/repo"]], door.calls)

    def test_problems(self):
        door = SettingsDoor(returned()[1:], dict(SAFE, self_hosted_runners=1))
        code, text = self.check(door)
        self.assertEqual(1, code)
        self.assertEqual(["%s: gb-lane-main" % rulesets.MISSING, "self-hosted-runner-present"],
                         text.splitlines())

    def test_actions_not_read_is_never_a_pass(self):
        for door in (SettingsDoor(returned(), SAFE, {"actions": 2}),
                     SettingsDoor(returned(), {}),
                     SettingsDoor(returned(), dict(SAFE, self_hosted_runners=None))):
            code, text = self.check(door)
            self.assertEqual(1, code)
            self.assertIn(self.UNVERIFIED, text)
            self.assertNotIn("S2 PASS", text)

    def test_rulesets_not_read(self):
        for rcs, docs, why in (({"rulesets": 6}, [], "rate limit"),
                               ({"rulesets": 5}, [], "door exit 5"),
                               ({}, {"message": "no"}, "unreadable")):
            code, text = self.check(SettingsDoor(docs, SAFE, rcs))
            self.assertEqual(1, code)
            self.assertIn(why, text)
            self.assertNotIn("S2 PASS", text)

    def test_no_door(self):
        with open(os.path.join(self.tmp, keyscli.DOOR_FILE), "w") as f:
            json.dump({"argv": [os.path.join(self.tmp, "absent")]}, f)
        os.chmod(os.path.join(self.tmp, keyscli.DOOR_FILE), 0o600)
        code, text = self.gb("ruleset-check", "org/repo", door=None)
        self.assertEqual(2, code)
        self.assertIn(keyscli.NOT_INSTALLED, text)

    def put(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else json.dumps(data).encode())
        return path

    def test_from_files(self):
        docs, actions = self.put("r.json", returned()), self.put("a.json", SAFE)
        self.assertEqual((0, "S2 PASS org/repo\n"),
                         self.check(None, "--from-files", docs, actions))
        worse = self.put("w.json", dict(SAFE, default_workflow_permissions="write"))
        self.assertEqual((1, "actions-write-token\n"),
                         self.check(None, "--from-files", docs, worse))

    def test_from_files_strict(self):
        docs, actions = self.put("r.json", returned()), self.put("a.json", SAFE)
        absent = os.path.join(self.tmp, "none.json")
        for bad_docs in (absent, self.put("1", b"["), self.put("2", {}), self.put("3", [1]),
                         self.put("4", b"\xff"), self.put("5", b"[" * 100000),
                         self.put("6", b'[{"name": "a", "name": "b"}]')):
            self.assertEqual(2, self.check(None, "--from-files", bad_docs, actions)[0])
        for bad_actions in (absent, self.put("7", []), self.put("8", {}),
                            self.put("9", dict(SAFE, enabled="no")),
                            self.put("10", dict(SAFE, self_hosted_runners=False))):
            code, text = self.check(None, "--from-files", docs, bad_actions)
            self.assertEqual(2, code)
            self.assertNotIn("S2", text)


if __name__ == "__main__":
    unittest.main()
