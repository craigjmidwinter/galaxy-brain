"""galaxybrain/cloud/images.build: the controller of an image build, against the in-memory provider. No image unless THIS build's console line says the check passed; the build
machine is destroyed whatever happens; at most two images are kept; the image carries the install sha the machine reported.
"""
import unittest

from galaxybrain.cloud import cloudinit, images
from galaxybrain.cloud.budget import Budget, Governor
from galaxybrain.cloud.fake import FakeProvider
from galaxybrain.cloud.provider import CapExceeded, Image, ProviderError, Spec

OWNER = ("gb", "testbox")
SHA = "a" * 40
NONCE = "0123456789abcdef0123456789abcdef"
INSTALL = "c" * 64
URL = "https://example.test/org/galaxy-brain.git"


class Clock(object):
    t = 1000.0

    def __call__(self):
        return self.t


class Rig(object):
    def __init__(self, console=None, polls_before=1, stops=True, cap=5.0):
        self.clock = Clock()
        self.p = FakeProvider(clock=self.clock, owner=OWNER)
        self.gov = Governor(self.p, Budget(cap, 4 * 3600, 3, ("t.tiny",)), self.clock)
        self.console = console if console is not None else "GB-IMAGE-READY %s %s" % (NONCE, INSTALL)
        self.polls_before, self.sleeps, self.stops = polls_before, 0, stops
        self.spec = Spec("t.tiny", "r1", "img-1", 3600, labels={"role": "testbox"})

    def sleep(self, s):
        self.sleeps += 1
        self.clock.t += s
        for iid in list(self.p._items):
            if self.sleeps >= self.polls_before:
                self.p.consoles[iid] = self.console

    def run(self, nonce=NONCE, **kw):
        if not self.stops:
            self.p.stop = lambda iid: None
        return images.build(self.gov, self.spec, URL, SHA, "1.2.3", nonce, sleep=self.sleep, clock=self.clock, **kw)

    def machines(self):
        return self.p.list({OWNER[0]: OWNER[1]})


class Build(unittest.TestCase):

    def test_a_passed_check_stops_the_machine_makes_one_tagged_private_image_and_destroys_the_machine(self):
        r = Rig()
        aid = r.run()
        got = r.p.list_images({OWNER[0]: OWNER[1]})
        self.assertEqual([aid], [i.id for i in got])
        self.assertEqual({"gb": "testbox", "gb-commit": SHA, "gb-install-sha": INSTALL}, got[0].labels)
        self.assertFalse(got[0].public)
        self.assertEqual([], r.machines(), "the build machine is destroyed")
        names = [c[0] for c in r.p.calls]
        self.assertLess(names.index("stop"), names.index("create_image"))
        self.assertLess(names.index("create_image"), len(names) - names[::-1].index("destroy") - 1)

    def test_the_build_machine_is_started_through_the_governor_with_the_build_user_data_and_an_expiry(self):
        r = Rig()
        seen = []
        real = r.p.create
        r.p.create = lambda spec: (seen.append(spec), real(spec))[1]
        r.run()
        self.assertEqual(1, len(seen))
        self.assertEqual(cloudinit.render_build(URL, SHA, int(Clock.t) + 3600, NONCE, "1.2.3"), seen[0].user_data)
        self.assertIn("gb-expires", seen[0].labels)
        self.assertEqual("testbox", seen[0].labels["gb"])

    def test_a_failed_check_makes_no_image_and_destroys_the_machine(self):
        r = Rig(console="GB-IMAGE-FAILED %s" % NONCE)
        with self.assertRaises(images.BuildFailed) as ctx:
            r.run()
        self.assertIn("leftovers", str(ctx.exception))
        self.assertEqual(1, r.sleeps, "a reported failure ends the build at once; it does not wait out the timeout")
        self.assertEqual(0, r.p.count("create_image"))
        self.assertEqual(0, r.p.count("stop"))
        self.assertEqual([], r.machines())

    def test_a_marker_for_another_nonce_or_without_a_real_sha_is_not_a_pass(self):
        for console in ("GB-IMAGE-READY %s %s" % ("f" * 32, INSTALL), "GB-IMAGE-READY %s $SHA" % NONCE, "GB-IMAGE-READY %s %s" % (NONCE, "c" * 63),
                        "GB-IMAGE-READY %s %s" % (NONCE, "C" * 64), "READY"):
            r = Rig(console=console)
            with self.assertRaises(images.BuildFailed, msg=console):
                r.run(ready_timeout_s=60)
            self.assertEqual((0, []), (r.p.count("create_image"), r.machines()), console)

    def test_silence_times_out_with_no_image_and_a_destroyed_machine(self):
        r = Rig(console="")
        with self.assertRaises(images.BuildFailed):
            r.run(ready_timeout_s=50, poll_s=10)
        self.assertEqual((0, []), (r.p.count("create_image"), r.machines()))
        self.assertGreaterEqual(r.sleeps, 4)

    def test_a_machine_that_will_not_stop_makes_no_image(self):
        r = Rig(stops=False)
        with self.assertRaises(images.BuildFailed):
            r.run(stop_timeout_s=30)
        self.assertEqual((0, []), (r.p.count("create_image"), r.machines()))

    def test_it_waits_for_the_image_to_be_available_and_gives_up_if_it_never_is(self):
        for never in (False, True):
            r = Rig()
            real, polls = r.p.list_images, [0]

            def slow(labels, real=real, polls=polls, never=never):
                polls[0] += 1
                out = real(labels)
                if never or polls[0] < 4:
                    out = [Image(i.id, "pending", i.labels, i.snapshots, i.created_at) for i in out]       # copies: the fake's own records stay available
                return out
            r.p.list_images = slow
            if never:
                with self.assertRaises(images.BuildFailed):
                    r.run(image_timeout_s=30)
                self.assertEqual([], r.machines())
            else:
                aid = r.run()
                self.assertGreaterEqual(polls[0], 4)
                self.assertTrue(aid)

    def test_an_image_registered_before_the_build_failed_is_removed_with_its_snapshot(self):
        for how in ("timeout", "provider-error", "public", "interrupt"):
            r = Rig()
            real = r.p.list_images

            def listing(labels, real=real, how=how, r=r):
                if r.p.count("create_image") == 0:
                    return real(labels)                     # the Governor lists images before the machine is created; misbehave only after the image exists
                if how == "provider-error":
                    raise ProviderError("the listing failed")
                if how == "interrupt":
                    raise KeyboardInterrupt()
                out = real(labels)
                if how == "public":
                    out = [Image(i.id, i.state, i.labels, i.snapshots, i.created_at, True) for i in out]
                if how == "timeout":
                    out = [Image(i.id, "pending", i.labels, i.snapshots, i.created_at) for i in out]
                return out
            r.p.list_images = listing
            with self.assertRaises((ProviderError, KeyboardInterrupt), msg=how):
                r.run(image_timeout_s=30)
            self.assertEqual(1, r.p.count("create_image"), how)
            self.assertEqual([], list(r.p._images.values()), "the image is gone: %s" % how)
            self.assertEqual({}, r.p._snaps, "and its snapshot: %s" % how)
            self.assertEqual([], r.machines(), how)

    def test_if_the_image_cannot_be_removed_after_a_failed_build_the_error_says_so_and_names_it(self):
        r = Rig()
        real = r.p.list_images
        r.p.list_images = lambda labels: (_ for _ in ()).throw(ProviderError("the listing failed")) if r.p.count("create_image") else real(labels)
        r.p.deregister_image = lambda aid: (_ for _ in ()).throw(ProviderError("denied"))
        with self.assertRaises(images.BuildFailed) as ctx:
            r.run()
        self.assertIn("could not be removed", str(ctx.exception))
        self.assertIn("fake-img-", str(ctx.exception))
        self.assertEqual([], r.machines(), "the build machine is destroyed regardless")

    def test_the_cap_applies_to_the_build_machine_and_refuses_before_anything_is_created(self):
        r = Rig(cap=0.0001)
        with self.assertRaises(CapExceeded):
            r.run()
        self.assertEqual(0, r.p.count("create"))

    def test_three_builds_keep_two_and_the_oldest_goes(self):
        r = Rig()
        ids = []
        for n in range(3):
            r.clock.t += 100
            ids.append(r.run())
        left = {i.id for i in r.p.list_images({OWNER[0]: OWNER[1]})}
        self.assertEqual(set(ids[1:]), left)
        self.assertEqual(2, len(r.p._snaps))

    def test_the_image_carries_the_sha_the_machine_reported_not_one_the_controller_assumed(self):
        r = Rig(console="GB-IMAGE-READY %s %s" % (NONCE, "d" * 64))
        r.run()
        self.assertEqual("d" * 64, r.p.list_images({OWNER[0]: OWNER[1]})[0].labels["gb-install-sha"])
        self.assertIsNone(images.usable(r.p, INSTALL), "an image built with a different install.sh is not today's image")

    def test_a_bad_nonce_or_version_is_refused_before_any_machine_exists(self):
        r = Rig()
        with self.assertRaises(cloudinit.CloudInitError):
            r.run(nonce="short")
        self.assertEqual(0, r.p.count("create"))


if __name__ == "__main__":
    unittest.main()
