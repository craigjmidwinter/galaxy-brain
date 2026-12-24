"""Every `__repr__` in the package: it must answer, and it must stay selective.

Five `__repr__` methods — `dispatch.Request`, `dispatch.SessionRequest`,
`federation.MirrorResult`, `api.Route`, `spec.JobSpec` — were never entered by the suite.
That is unsurprising: nothing calls `repr()` on them except a human at a debugger or a log
line, which is exactly why they are worth a guard rather than exactly why they are not.

TWO PROPERTIES, and the second is the one that motivated this file.

**They must not raise.** A `__repr__` is called when something has already gone wrong. One
that throws replaces the answer you were looking for with a second exception, and it does it
on a half-built object — which is the state an object is usually in when you reach for
`repr()`.

**They must stay SELECTIVE.** Each of these names three or four fields by hand. The tempting
"improvement" is `"%s(%r)" % (type(self).__name__, self.__dict__)`, which is shorter, never
needs updating, and would dump every field the object carries. Today none of these objects
holds a secret — `needs` carries credential NAMES by CONTRACT §0 rule 5, never values — so
that change would look harmless and pass every existing test. It would also mean the next
field anybody adds is published into every log line that reprs the object, with no decision
having been made about it.

So the canary below plants a distinctive value in a field the repr does NOT name, and fails if
it appears. That does not test today's fields; it tests that the repr is still a chosen list.
"""
from __future__ import annotations

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from galaxybrain import actions_runners, api, dispatch, federation, spec  # noqa: E402
from galaxybrain.cloud import aws, digitalocean, docker  # noqa: E402

CANARY = "CANARY-a-value-no-repr-should-print"


def subjects():
    """`(label, object, unnamed_field)` — the field is one the repr must not print."""
    return [
        # a minted runner code or a token: the repr must never show it, and `_value` is the field it holds
        ("actions_runners.Secret", actions_runners.Secret(CANARY), "_value"),
        ("dispatch.Request",
         dispatch.Request(repo="/srv/git/x.git", ref="0" * 40, prompt="hi",
                          artifact="out/a.md", needs=[CANARY]),
         "needs"),
        ("dispatch.SessionRequest",
         dispatch.SessionRequest(name="s", command=["sh", "-c", "true"], cwd=CANARY),
         "cwd"),
        ("federation.MirrorResult",
         federation.MirrorResult(peer="p", offset=10, mirrored=2), None),
        ("api.Route",
         api.Route("/api/health", "health", CANARY), "note"),
        ("spec.JobSpec",
         spec.JobSpec(job_id="20260825-000000-aaaaaa", repo="/srv/git/x.git",
                      ref="0" * 40, prompt=CANARY), "prompt"),
        # a cloud provider holds the credential environment the caller gave it; its repr must name only the regions (test_cloud_aws's sentinel test
        # plants a real-looking secret and searches every repr for it)
        ("aws.AwsCliProvider",
         aws.AwsCliProvider(lambda argv, env: (0, "", ""), ["us-east-1"], ("gb", "t"), env={"AWS_SECRET_ACCESS_KEY": CANARY}), None),
        ("digitalocean.DoctlProvider",
         digitalocean.DoctlProvider(lambda argv, env: (0, "", ""), ["nyc3"], ("gb", "t"), env={"DIGITALOCEAN_ACCESS_TOKEN": CANARY}), None),
        ("docker.DockerProvider",
         docker.DockerProvider(lambda argv, env: (0, "", ""), ["lanehost"], ("gb", "t"), env={"DOCKER_HOST": CANARY}), None),
    ]


class ReprDisciplineTest(unittest.TestCase):

    def test_every_repr_answers_instead_of_raising(self):
        for label, obj, _field in subjects():
            try:
                text = repr(obj)
            except Exception as exc:                      # noqa: BLE001
                self.fail("%s.__repr__ raised %s: %s" % (label, type(exc).__name__, exc))
            self.assertTrue(text, "%s.__repr__ returned nothing" % label)
            self.assertIn(type(obj).__name__, text,
                          "%s.__repr__ does not name its own type, so a log line cannot say "
                          "what it is looking at" % label)

    def test_no_repr_dumps_a_field_it_does_not_name(self):
        """The canary. Catches a rewrite to `self.__dict__` or `vars(self)`."""
        for label, obj, field in subjects():
            if field is None:
                continue
            self.assertEqual(CANARY, getattr(obj, field) if not isinstance(
                getattr(obj, field), list) else getattr(obj, field)[0],
                "the test fixture is wrong: %s.%s did not take the canary" % (label, field))
            self.assertNotIn(CANARY, repr(obj),
                             "%s.__repr__ printed `%s`, a field it does not name. If that was "
                             "deliberate, name it explicitly in the format string; if it came "
                             "from switching to __dict__/vars(), that publishes every future "
                             "field into every log line that reprs this object" % (label, field))

    def test_a_half_built_object_still_reprs(self):
        """`repr()` gets called on objects mid-construction, which is when attributes are
        missing. A raise here costs a debugging session, not a test run."""
        for label, obj, _field in subjects():
            broken = object.__new__(type(obj))            # no __init__: no attributes at all
            try:
                text = repr(broken)
            except AttributeError:
                continue      # an honest AttributeError is acceptable and informative
            except Exception as exc:                      # noqa: BLE001
                self.fail("%s.__repr__ on an empty instance raised %s, which is neither the "
                          "value nor a clear AttributeError: %s"
                          % (label, type(exc).__name__, exc))
            else:
                self.assertTrue(text)

    def test_the_package_has_no_repr_this_file_has_missed(self):
        """A guard over a hand-listed set rots when a sixth class grows a `__repr__`.

        Counted from source rather than from this file's list, so adding one here is what
        makes this test pass again — which is the point.
        """
        import re
        found = []
        for root, dirs, files in os.walk(os.path.join(REPO_ROOT, "galaxybrain")):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in sorted(files):
                if not name.endswith(".py"):
                    continue
                path = os.path.join(root, name)
                with open(path, encoding="utf-8") as handle:
                    body = handle.read()
                for _m in re.finditer(r"^    def __repr__\(self\)", body, re.M):
                    found.append(os.path.relpath(path, REPO_ROOT))
        self.assertEqual(len(subjects()), len(found),
                         "galaxybrain defines %d __repr__ methods and this file covers %d. "
                         "Found in: %s" % (len(found), len(subjects()), sorted(set(found))))


if __name__ == "__main__":
    unittest.main()
