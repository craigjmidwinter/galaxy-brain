"""galaxybrain/cloud/images.py and the image half of the AWS adapter: never public, at most two kept, the newest image with today's install sha is the one launched from,
only what carries the owner tag is ever removed. NO real call: the adapter runs against tests/fake_aws.py.
"""
import hashlib
import os
import tempfile
import unittest

from galaxybrain.cloud import aws, images
from galaxybrain.cloud.fake import FakeProvider
from galaxybrain.cloud.provider import Spec

try:
    from .fake_aws import FakeAws
except ImportError:                            # pragma: no cover - `discover -s tests`, where the package is not known
    from fake_aws import FakeAws

REGION = "us-east-1"
OWNER = ("gb", "testbox")
SHA = "a" * 40


class Clock(object):
    t = 0.0

    def __call__(self):
        self.t += 1.0
        return self.t


def labels(install="b" * 64, commit=SHA):
    return images.labels_for(OWNER, commit, install)


class Rigs(object):
    """`make()` builds (provider, stop, foreign_image, snapshots) for one implementation."""


def fake_rig():
    p = FakeProvider(clock=Clock(), owner=OWNER)

    def build(install="b" * 64):
        iid = p.create(Spec("t.tiny", "r", "img", 3600, labels={OWNER[0]: OWNER[1]}))
        p.stop(iid)
        return p.create_image(iid, "gb-testbox-x", labels(install))
    return p, build, p.add_foreign_image, lambda: len(p._snaps)


def aws_rig():
    r = FakeAws()
    p = aws.AwsCliProvider(r, [REGION], OWNER)
    n = [0]

    def build(install="b" * 64):
        n[0] += 1
        iid = "i-%017x" % (900 + n[0])
        r.instances[iid] = {"State": {"Name": "stopped"}, "Tags": [{"Key": "gb", "Value": "testbox"}], "InstanceType": "t3.micro", "region": REGION, "InstanceId": iid}
        return p.create_image("%s:%s" % (REGION, iid), "gb-testbox-x", labels(install))

    def foreign():
        r.images["ami-0000000000000dead"] = {"ImageId": "ami-0000000000000dead", "State": "available", "Tags": [], "Public": False, "region": REGION,
                                             "CreationDate": "2026-01-01T00:00:00.000Z", "BlockDeviceMappings": [{"Ebs": {"SnapshotId": "snap-0000000000000dead"}}]}
        r.snapshots["snap-0000000000000dead"] = {"SnapshotId": "snap-0000000000000dead", "Tags": [], "region": REGION}
        return "%s:ami-0000000000000dead" % REGION
    p.runner = r
    return p, build, foreign, lambda: len(r.snapshots)


class Behaviour(object):
    rig = None

    def setUp(self):
        self.p, self.build, self.foreign_image, self.snaps = self.rig()

    def test_at_most_two_are_kept_and_the_third_removes_the_oldest_and_its_snapshot(self):
        a, b, c = self.build(), self.build(), self.build()
        self.assertEqual([a], images.retain(self.p))
        self.assertEqual({b, c}, {i.id for i in self.p.list_images({OWNER[0]: OWNER[1]})})
        self.assertEqual(2, self.snaps())
        self.assertEqual([], images.retain(self.p), "retain is idempotent")

    def test_retain_never_names_a_foreign_image_and_leaves_it_and_its_snapshot(self):
        foreign = self.foreign_image()
        for _ in range(3):
            self.build()
        removed = images.retain(self.p)
        self.assertNotIn(foreign, removed)
        self.assertEqual(3, self.snaps(), "two kept + the foreign snapshot")

    def test_usable_is_the_newest_image_whose_install_sha_matches_else_none(self):
        self.build("1" * 64)                                            # an older image with the same install sha
        new, other = self.build("1" * 64), self.build("2" * 64)
        self.assertEqual(new, images.usable(self.p, "1" * 64).id)
        self.assertEqual(other, images.usable(self.p, "2" * 64).id)
        self.assertIsNone(images.usable(self.p, "3" * 64))

    def test_a_public_image_is_refused_loudly_and_never_used_or_counted(self):
        self.build()
        self.make_public()
        with self.assertRaises(images.ImagePublic):
            images.usable(self.p, "b" * 64)
        with self.assertRaises(images.ImagePublic):
            images.retain(self.p)


class FakeImages(Behaviour, unittest.TestCase):
    rig = staticmethod(fake_rig)

    def make_public(self):
        for img in self.p._images.values():
            img.public = True


class AwsImages(Behaviour, unittest.TestCase):
    rig = staticmethod(aws_rig)

    def make_public(self):
        for img in self.p.runner.images.values():
            img["Public"] = True

    def argvs(self):
        return [" ".join(c[0]) for c in self.p.runner.calls]

    def test_the_image_and_its_snapshots_are_tagged_in_the_create_call_itself(self):
        self.build()
        call = [c for c in self.argvs() if "create-image" in c][0]
        self.assertIn('"ResourceType":"image"', call)
        self.assertIn('"ResourceType":"snapshot"', call)
        self.assertEqual(2, call.count('"gb-install-sha"'))

    def test_nothing_ever_makes_an_image_public(self):
        for _ in range(3):
            self.build()
        images.retain(self.p)
        images.usable(self.p, "b" * 64)
        text = "\n".join(self.argvs())
        for needle in ("modify-image-attribute", "modify-snapshot-attribute", "--launch-permission", "Group=all", "reset-image-attribute"):
            self.assertNotIn(needle, text)
        with open(aws.__file__, encoding="utf-8") as f:
            src = f.read()
        for needle in ("modify-image-attribute", "modify-snapshot-attribute", "launch-permission", "Group=all"):
            self.assertTrue(needle not in src, "the adapter source names %s: it must have no way to make anything public" % needle)

    def test_an_image_shared_with_another_account_is_refused_like_a_public_one(self):
        self.build()
        for img in self.p.runner.images.values():
            img["LaunchPermissions"] = [{"UserId": "123456789012"}]
        with self.assertRaises(images.ImagePublic):
            images.usable(self.p, "b" * 64)

    def test_an_image_whose_sharing_cannot_be_read_is_not_used(self):
        self.build()
        self.p.runner.fail["describe-image-attribute"] = "UnauthorizedOperation"
        with self.assertRaises(aws.ProviderError):
            images.usable(self.p, "b" * 64)

    def test_deregister_does_not_need_to_read_sharing(self):
        aid = self.build()
        self.p.runner.fail["describe-image-attribute"] = "UnauthorizedOperation"
        self.p.deregister_image(aid)

    def test_a_listing_only_ever_asks_for_this_accounts_own_images(self):
        self.build()
        images.usable(self.p, "b" * 64)
        for c in self.argvs():
            if "describe-images" in c:
                self.assertIn("--owners self", c)

    def test_an_untagged_snapshot_behind_an_owned_image_is_not_deleted(self):
        aid = self.build()
        sid = list(self.p.runner.snapshots)[0]
        self.p.runner.snapshots[sid]["Tags"] = []
        self.p.deregister_image(aid)
        self.assertIn(sid, self.p.runner.snapshots)
        self.assertEqual([], [c for c in self.argvs() if "delete-snapshot" in c])

    def test_creating_an_image_of_a_running_machine_makes_no_create_image_call(self):
        iid = "i-%017x" % 777
        self.p.runner.instances[iid] = {"State": {"Name": "running"}, "Tags": [{"Key": "gb", "Value": "testbox"}], "InstanceType": "t3.micro", "region": REGION, "InstanceId": iid}
        with self.assertRaises(aws.ProviderError):
            self.p.create_image("%s:%s" % (REGION, iid), "gb-testbox-x", labels())
        self.assertEqual([], [c for c in self.argvs() if "create-image" in c])

    def test_an_image_name_or_id_that_is_not_plain_is_refused_before_any_call(self):
        iid = "%s:i-%017x" % (REGION, 1)
        for name in ("x", "bad name", "ok-name\n", "a;b"):
            with self.assertRaises(aws.ProviderError):
                self.p.create_image(iid, name, labels())
        self.p.deregister_image("%s:ami-nope" % REGION)
        self.assertEqual([], self.p.runner.calls)

    def test_the_snapshot_storage_line_is_about_forty_cents_a_month_per_image(self):
        self.assertAlmostEqual(0.40, aws.AwsCliProvider.image_monthly_usd(1))
        self.assertAlmostEqual(0.80, aws.AwsCliProvider.image_monthly_usd(2))


class Labels(unittest.TestCase):

    def test_labels_need_a_full_commit_and_a_sha256(self):
        for commit, inst in (("main", "b" * 64), (SHA[:-1], "b" * 64), (SHA, "b" * 63), (SHA + "\n", "b" * 64), (SHA, "B" * 64)):
            with self.assertRaises(ValueError):
                images.labels_for(OWNER, commit, inst)
        got = images.labels_for(OWNER, SHA, "b" * 64)
        self.assertEqual({"gb": "testbox", "gb-commit": SHA, "gb-install-sha": "b" * 64}, got)

    def test_install_sha_is_the_sha256_of_the_file_bytes(self):
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"#!/bin/sh\necho hi\n")
        self.addCleanup(os.unlink, f.name)
        self.assertEqual(hashlib.sha256(b"#!/bin/sh\necho hi\n").hexdigest(), images.install_sha(f.name))

    def test_aws_dates_sort_newest_first_and_an_undated_image_sorts_oldest(self):
        self.assertGreater(aws._epoch("2026-11-30T12:00:01.000Z"), aws._epoch("2026-11-30T12:00:00.000Z"))
        self.assertEqual(0.0, aws._epoch(None))


if __name__ == "__main__":
    unittest.main()
