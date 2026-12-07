"""The provider interface's conformance tests: every adapter runs THESE, the fake today and each real adapter (through a fake command runner) later.

A subclass supplies `make()` -> (provider, helpers); the mixin holds the behaviour the interface promises: create returns an id and the machine is owned;
`list` returns only what carries the labels asked for; destroy is idempotent and a missing machine is success; status of an unknown id is gone; price is a static
lookup and refuses an unknown size; the spec refuses what it must (no ttl, a bad label).
"""
import unittest

from galaxybrain.cloud import fake
from galaxybrain.cloud.provider import GONE, OWNER_LABEL, RUNNING, Instance, NotOwned, ProviderError, Spec


def spec(**kw):
    base = dict(size="t.tiny", region="r1", image="img-1", ttl_s=3600, labels={"role": "testbox"})
    base.update(kw)
    return Spec(**base)


class ProviderConformance(object):
    """Mixin: needs `self.provider`, `self.foreign()` (a machine with no ownership tag) and `self.other_fleet()` (one tagged for ANOTHER fleet); both return an id in the provider's own form."""

    FLEET = "fleet-a"
    SIZE = "t.tiny"          # an adapter's own cheapest size
    REGION = "r1"            # and a region it accepts
    IMAGE = "img-1"

    def spec(self, **kw):
        kw.setdefault("size", self.SIZE)
        kw.setdefault("region", self.REGION)
        kw.setdefault("image", self.IMAGE)
        return spec(**kw)

    def test_create_returns_an_id_and_the_machine_is_listed_with_the_owner_label(self):
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        listed = self.provider.list({OWNER_LABEL: self.FLEET})
        self.assertEqual([iid], [i.id for i in listed])
        self.assertTrue(listed[0].owned_by(self.FLEET))
        self.assertEqual(RUNNING, self.provider.status(iid))

    def test_list_returns_only_what_carries_every_label_asked_for(self):
        a = self.provider.create(self.spec(labels={"role": "testbox"}).with_owner(self.FLEET))
        self.provider.create(self.spec(labels={"role": "other"}).with_owner(self.FLEET))
        self.other_fleet()
        self.foreign()
        got = self.provider.list({OWNER_LABEL: self.FLEET, "role": "testbox"})
        self.assertEqual([a], [i.id for i in got])
        self.assertEqual(2, len(self.provider.list({OWNER_LABEL: self.FLEET})), "the foreign machine and fleet-b's are never in this fleet's list")

    def test_destroy_is_idempotent_and_a_missing_machine_is_success(self):
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        self.provider.destroy(iid)
        self.assertEqual(GONE, self.provider.status(iid))
        self.provider.destroy(iid)                       # again: no error
        self.provider.destroy("never-existed")           # unknown: no error
        self.assertEqual([], self.provider.list({OWNER_LABEL: self.FLEET}))

    def test_destroy_refuses_a_machine_that_does_not_carry_the_ownership_tag_and_leaves_it_running(self):
        """The adapter must never terminate something else in the account, however the id got here (a typo, a stale ledger, a hostile argument)."""
        foreign = self.foreign()
        with self.assertRaises(NotOwned):
            self.provider.destroy(foreign)
        self.assertEqual(RUNNING, self.provider.status(foreign), "the machine must still be running")
        other_fleet = self.other_fleet()
        with self.assertRaises(NotOwned):
            self.provider.destroy(other_fleet)
        self.assertEqual(RUNNING, self.provider.status(other_fleet))

    def test_status_of_an_unknown_id_is_gone(self):
        self.assertEqual(GONE, self.provider.status("nope"))

    def test_price_is_a_static_lookup_and_refuses_an_unknown_size(self):
        self.assertGreater(self.provider.price(self.spec()), 0)
        with self.assertRaises(ProviderError):
            self.provider.price(self.spec(size="no-such-size"))

    def test_create_refuses_a_spec_without_the_ownership_label(self):
        with self.assertRaises(ProviderError):
            self.provider.create(self.spec())                 # no .with_owner()

    def test_create_with_an_unknown_size_creates_nothing(self):
        with self.assertRaises(ProviderError):
            self.provider.create(self.spec(size="no-such-size").with_owner(self.FLEET))
        self.assertEqual([], self.provider.list({OWNER_LABEL: self.FLEET}))


class SpecRules(unittest.TestCase):

    def test_ttl_is_mandatory_and_positive(self):
        for bad in (None, 0, -5, True, 1.5, "3600"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                Spec("t.tiny", "r", "i", bad)
        with self.assertRaises(TypeError):
            Spec("t.tiny", "r", "i")                     # no default

    def test_labels_are_plain_names(self):
        for k, v in (("a b", "x"), ("k", "a;b"), ("", "x"), ("k", "x" * 64)):
            with self.assertRaises(ValueError, msg=repr((k, v))):
                Spec("t.tiny", "r", "i", 60, labels={k: v})

    def test_with_owner_adds_the_label_and_refuses_another_fleet(self):
        s = spec().with_owner("fleet-a")
        self.assertEqual("fleet-a", s.labels[OWNER_LABEL])
        self.assertEqual("fleet-a", s.with_owner("fleet-a").labels[OWNER_LABEL])
        with self.assertRaises(ValueError):
            s.with_owner("fleet-b")
        with self.assertRaises(ValueError):
            spec().with_owner("bad fleet!")

    def test_as_dict_never_carries_the_user_data_text(self):
        d = spec(user_data="SECRET-LOOKING-TEXT").as_dict()
        self.assertNotIn("SECRET-LOOKING-TEXT", repr(d))
        self.assertEqual(len("SECRET-LOOKING-TEXT"), d["user_data_bytes"])


IMG_LABELS = {"gb-commit": "a" * 40, "gb-install-sha": "b" * 64}


class ImageConformance(object):
    """Mixin: needs `self.provider`, `self.spec()`, `self.foreign()`, plus `self.stop(id)`, `self.foreign_image()` (an image with no ownership tag whose snapshot has none
    either) and `self.snapshot_count()`. Run by every adapter that can make images."""

    def labels(self):
        return dict(IMG_LABELS, **{OWNER_LABEL: self.FLEET})

    def stopped_machine(self):
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        self.stop(iid)
        return iid

    def test_an_image_of_a_running_machine_is_refused_and_nothing_is_made(self):
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        with self.assertRaises(ProviderError):
            self.provider.create_image(iid, "gb-testbox-1", self.labels())
        self.assertEqual([], self.provider.list_images({OWNER_LABEL: self.FLEET}))

    def test_an_image_of_a_stopped_owned_machine_is_listed_with_its_tags_and_is_not_public(self):
        aid = self.provider.create_image(self.stopped_machine(), "gb-testbox-1", self.labels())
        got = self.provider.list_images({OWNER_LABEL: self.FLEET})
        self.assertEqual([aid], [i.id for i in got])
        self.assertEqual(IMG_LABELS["gb-install-sha"], got[0].labels["gb-install-sha"])
        self.assertFalse(got[0].public)
        self.assertEqual(1, self.snapshot_count())

    def test_an_image_of_a_machine_without_the_ownership_tag_is_refused(self):
        theirs = self.foreign()
        self.stop(theirs)
        with self.assertRaises(NotOwned):
            self.provider.create_image(theirs, "gb-testbox-1", self.labels())
        self.assertEqual(0, self.snapshot_count())

    def test_an_image_must_carry_the_ownership_tag(self):
        with self.assertRaises(ProviderError):
            self.provider.create_image(self.stopped_machine(), "gb-testbox-1", dict(IMG_LABELS))

    def test_list_images_never_returns_a_foreign_image(self):
        mine = self.provider.create_image(self.stopped_machine(), "gb-testbox-1", self.labels())
        self.foreign_image()
        self.assertEqual([mine], [i.id for i in self.provider.list_images({OWNER_LABEL: self.FLEET})])

    def test_deregister_removes_the_image_and_its_tagged_snapshots_and_is_idempotent(self):
        aid = self.provider.create_image(self.stopped_machine(), "gb-testbox-1", self.labels())
        self.provider.deregister_image(aid)
        self.assertEqual([], self.provider.list_images({OWNER_LABEL: self.FLEET}))
        self.assertEqual(0, self.snapshot_count())
        self.provider.deregister_image(aid)

    def test_deregister_refuses_an_image_without_the_tag_and_leaves_it_and_its_snapshot(self):
        theirs = self.foreign_image()
        before = self.snapshot_count()
        with self.assertRaises(NotOwned):
            self.provider.deregister_image(theirs)
        self.assertEqual(before, self.snapshot_count())


class MachineOpsConformance(object):
    """Mixin: needs `self.provider`, `self.spec()`, `self.foreign()` and `self.set_console(id, text)`. Run by every adapter."""

    def test_stop_stops_an_owned_machine_and_raw_state_says_so(self):
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        self.assertEqual("running", self.provider.raw_state(iid))
        self.provider.stop(iid)
        self.assertEqual("stopped", self.provider.raw_state(iid))
        self.provider.stop(iid)                                           # idempotent

    def test_stop_refuses_a_machine_without_the_ownership_tag_and_it_keeps_running(self):
        theirs = self.foreign()
        with self.assertRaises(NotOwned):
            self.provider.stop(theirs)
        self.assertEqual("running", self.provider.raw_state(theirs))

    def test_raw_state_of_an_unknown_machine_is_gone(self):
        self.assertEqual("gone", self.provider.raw_state("nope"))

    def test_the_console_is_readable_for_an_owned_machine_only_and_is_bounded(self):
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        self.set_console(iid, "x" * 100000 + "GB-IMAGE-READY")
        out = self.provider.console_output(iid)
        self.assertTrue(out.endswith("GB-IMAGE-READY"))
        self.assertLessEqual(len(out), 65536)
        with self.assertRaises(NotOwned):
            self.provider.console_output(self.foreign())


class JoinInfoConformance(object):
    """Mixin: needs `self.provider`, `self.spec()`, `self.foreign()`, `self.set_rules(id, [(proto, from, to, source)])` and `self.set_host_keys(id, [key lines])`. Run by every
    adapter that can be joined: what `create --join` reads before it admits anything."""

    def test_the_address_is_there_for_a_running_owned_machine_and_refused_for_a_foreign_one(self):
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        self.assertTrue(self.provider.address(iid))
        with self.assertRaises(NotOwned):
            self.provider.address(self.foreign())

    def test_ingress_reports_every_rule_with_its_source_and_a_foreign_machines_are_refused(self):
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        self.assertEqual([], self.provider.ingress(iid))
        self.set_rules(iid, [("tcp", 22, 22, "0.0.0.0/0"), ("tcp", 8000, 8100, "sg:sg-00000009"), ("-1", -1, -1, "::/0")])
        got = sorted((r["proto"], r["from"], r["to"], r["source"]) for r in self.provider.ingress(iid))
        self.assertEqual(sorted([("tcp", 22, 22, "0.0.0.0/0"), ("tcp", 8000, 8100, "sg:sg-00000009"), ("-1", -1, -1, "::/0")]), got)
        with self.assertRaises(NotOwned):
            self.provider.ingress(self.foreign())

    def test_host_keys_are_the_keys_the_machine_printed_and_none_before_it_has(self):
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        self.assertEqual([], self.provider.host_keys(iid))
        key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
        self.set_host_keys(iid, [key])
        self.assertEqual([key], self.provider.host_keys(iid))
        with self.assertRaises(NotOwned):
            self.provider.host_keys(self.foreign())


class FakeConformance(ProviderConformance, ImageConformance, MachineOpsConformance, JoinInfoConformance, unittest.TestCase):

    def setUp(self):
        self.provider = fake.FakeProvider(owner=(OWNER_LABEL, self.FLEET))

    def foreign(self):
        return self.provider.add_foreign()

    def other_fleet(self):
        return self.provider.add_foreign(labels={OWNER_LABEL: "fleet-b", "role": "testbox"})

    def stop(self, iid):
        self.provider._stopped.add(iid)          # a test helper that bypasses the ownership check, to set up a stopped FOREIGN machine

    def set_console(self, iid, text):
        self.provider.consoles[iid] = text

    def set_rules(self, iid, rules):
        self.provider.rules[iid] = [{"group": "sg-fake", "proto": p, "from": a, "to": b, "source": src} for p, a, b, src in rules]

    def set_host_keys(self, iid, keys):
        self.provider.keys[iid] = list(keys)

    def foreign_image(self):
        return self.provider.add_foreign_image()

    def snapshot_count(self):
        return len(self.provider._snaps)


class FakeBoots(unittest.TestCase):

    def test_pending_until_the_boot_calls_have_passed(self):
        p = fake.FakeProvider(boot_calls=2)
        iid = p.create(spec().with_owner("fleet-a"))
        self.assertEqual("pending", p.status(iid))
        self.assertEqual("running", p.status(iid))

    def test_a_failing_create_leaves_nothing_behind(self):
        p = fake.FakeProvider()
        p.fail_create = True
        with self.assertRaises(ProviderError):
            p.create(spec().with_owner("fleet-a"))
        self.assertEqual([], p.list({OWNER_LABEL: "fleet-a"}))


if __name__ == "__main__":
    unittest.main()
