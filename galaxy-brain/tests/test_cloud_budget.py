"""The spend guards (galaxybrain/cloud/budget.py) against the in-memory fake: the cap and the TTL refuse BEFORE the provider is called, a reaped machine
stops costing, the kill switch destroys only what the fleet owns, and the ledger survives a round trip."""
import unittest

from galaxybrain.cloud.budget import Budget, Governor, Ledger, reservation
from galaxybrain.cloud.fake import FakeProvider
from galaxybrain.cloud.provider import EXPIRES_LABEL, OWNER_LABEL, RUNNING, CapExceeded, NotOwned, ProviderError, Spec

HOUR = 3600


class Clock(object):
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


TYPES = ("t.tiny", "t.small", "nope")      # "nope" is allowed here so the PROVIDER's unknown-size refusal can be tested


def spec(size="t.small", ttl=HOUR, **kw):
    return Spec(size, "r1", "img", ttl, labels=kw.get("labels") or {"role": "testbox"})


class GovernorCase(unittest.TestCase):

    def setUp(self):
        self.clock = Clock()
        self.p = FakeProvider(clock=self.clock)
        self.gov = Governor(self.p, Budget(cap_usd=0.10, max_ttl_s=4 * HOUR, max_instances=3, allowed_types=TYPES), self.clock)

    def test_a_create_reserves_price_times_ttl(self):
        self.assertAlmostEqual(0.02, reservation(0.02, HOUR))
        iid = self.gov.create(spec())
        self.assertAlmostEqual(0.02, self.gov.committed_usd())
        self.assertTrue(self.p.list({OWNER_LABEL: "fleet-a"})[0].id == iid)

    def test_the_cap_refuses_before_the_provider_create_is_ever_called(self):
        for _ in range(3):
            self.gov.create(spec(ttl=2 * HOUR))              # 3 x $0.04 = $0.12 > $0.10 on the third
            if len(self.gov.ledger.live) == 2:
                break
        creates = self.p.count("create")
        with self.assertRaises(CapExceeded) as ctx:
            self.gov.create(spec(ttl=2 * HOUR))
        self.assertEqual(creates, self.p.count("create"), "a refused create must not reach the provider")
        self.assertIn("cap", str(ctx.exception))

    def test_exactly_the_cap_is_allowed_one_cent_over_is_not(self):
        g = Governor(FakeProvider(clock=self.clock), Budget(0.04, 4 * HOUR, 5, TYPES), self.clock)
        g.create(spec(ttl=2 * HOUR))                        # $0.04: exactly the cap
        with self.assertRaises(CapExceeded):
            g.create(spec(size="t.tiny", ttl=HOUR))         # +$0.01

    def test_ttl_over_the_ceiling_is_refused_without_a_provider_call(self):
        with self.assertRaises(CapExceeded):
            self.gov.create(spec(ttl=5 * HOUR))
        self.assertEqual(0, self.p.count("create"))

    def test_the_instance_limit(self):
        for _ in range(3):
            self.gov.create(spec(size="t.tiny", ttl=600))
        with self.assertRaises(CapExceeded):
            self.gov.create(spec(size="t.tiny", ttl=600))
        self.assertEqual(3, self.p.count("create"))

    def test_an_unknown_size_is_a_provider_error_and_reserves_nothing(self):
        with self.assertRaises(ProviderError):
            self.gov.create(spec(size="nope"))
        self.assertEqual(0.0, self.gov.committed_usd())
        self.assertEqual(0, self.p.count("create"))

    def test_reap_destroys_an_expired_machine_and_settles_what_it_cost(self):
        iid = self.gov.create(spec(ttl=HOUR))
        self.clock.t += HOUR - 1
        self.assertEqual([], self.gov.reap())
        self.clock.t += 1
        self.assertEqual([iid], self.gov.reap())
        self.assertEqual([], self.p.list({OWNER_LABEL: "fleet-a"}))
        self.assertAlmostEqual(0.02, self.gov.ledger.spent_usd)
        self.assertAlmostEqual(0.02, self.gov.committed_usd(), msg="spent money still counts against the cap")

    def test_a_rolling_window_forgets_spend_older_than_the_window_and_only_that(self):
        g = Governor(self.p, Budget(0.03, 4 * HOUR, 3, TYPES), self.clock, window_s=2 * HOUR)
        g.create(spec(ttl=HOUR))                              # t.small $0.02/h
        self.clock.t += HOUR
        g.reap()
        self.assertAlmostEqual(0.02, g.committed_usd())
        with self.assertRaises(CapExceeded):
            g.create(spec(ttl=HOUR))                          # 0.02 spent + 0.02 reserved > 0.03 inside the window
        self.clock.t += 2 * HOUR                              # the spend is now older than the window
        self.assertAlmostEqual(0.0, g.committed_usd())
        g.create(spec(ttl=HOUR))
        self.assertAlmostEqual(0.04, g.ledger.spent_usd + 0.02, msg="the lifetime total is still kept")
        back = Ledger.from_dict(g.ledger.to_dict())
        self.assertEqual(g.ledger.spent_log, back.spent_log)

    def test_the_governor_refuses_to_destroy_an_id_that_is_not_ours_before_the_provider_is_asked_to(self):
        theirs = self.p.add_foreign()
        mine = self.gov.create(spec())
        before = len(self.p.calls)
        with self.assertRaises(NotOwned):
            self.gov.destroy(theirs)
        self.assertEqual([], [c for c in self.p.calls[before:] if c[0] == "destroy"])
        self.assertEqual(RUNNING, self.p.status(theirs))
        self.gov.destroy(mine)
        self.gov.destroy(mine)                                # idempotent for what was ours
        self.gov.destroy("i-never-existed")                   # gone and unknown: nothing to refuse, nothing to destroy

    def image(self, p):
        iid = p.create(Spec("t.tiny", "r1", "img", 3600, labels={"gb": "testbox"}))
        p.stop(iid)
        aid = p.create_image(iid, "gb-testbox-x", {"gb": "testbox"})
        p.destroy(iid)                                                  # the build machine is gone; the image remains
        return aid

    def test_the_cap_counts_a_month_of_snapshot_storage_for_every_image(self):
        p = FakeProvider(clock=self.clock, owner=("gb", "testbox"), image_usd=0.40)
        g = Governor(p, Budget(0.80, 4 * HOUR, 5, TYPES), self.clock)
        self.assertAlmostEqual(0.0, g.committed_usd(owned=[], now=0, images=[]))
        self.image(p)
        self.image(p)
        self.assertAlmostEqual(0.80, g.committed_usd(owned=[], now=0, images=g._images()), msg="two images, a month each")
        with self.assertRaises(CapExceeded):
            g.create(spec(size="t.tiny", ttl=HOUR))                  # 0.80 of storage + 0.01 of machine is over the 0.80 cap
        g2 = Governor(p, Budget(0.85, 4 * HOUR, 5, TYPES), self.clock)
        g2.create(spec(size="t.tiny", ttl=HOUR))                   # 0.80 + 0.01 <= 0.85: allowed

    def test_the_image_about_to_be_made_is_reserved_before_the_build_machine_exists(self):
        p = FakeProvider(clock=self.clock, owner=("gb", "testbox"), image_usd=0.40)
        g = Governor(p, Budget(0.40, 4 * HOUR, 5, TYPES), self.clock)
        with self.assertRaises(CapExceeded):
            g.create(spec(size="t.tiny", ttl=HOUR), extra_usd=p.image_month_usd())     # 0.01 + 0.40 > 0.40
        self.assertEqual(0, p.count("create"))
        g.create(spec(size="t.tiny", ttl=HOUR))                                       # without the image, it fits

    def test_a_provider_that_cannot_make_images_adds_no_storage_term_and_one_that_can_but_fails_to_list_is_not_ignored(self):
        class NoImages(FakeProvider):
            supports_images = False
        p = NoImages(clock=self.clock)
        self.assertEqual([], Governor(p, Budget(1.0, HOUR, 1, TYPES), self.clock)._images())
        q = FakeProvider(clock=self.clock, image_usd=0.4)
        q.list_images = lambda labels: (_ for _ in ()).throw(ProviderError("denied"))
        with self.assertRaises(ProviderError):
            Governor(q, Budget(1.0, HOUR, 1, TYPES), self.clock)._images()

    def test_destroy_reap_and_kill_each_revoke_a_machine_before_it_is_destroyed_and_never_let_a_failed_revoke_keep_it_alive(self):
        order = []
        p = FakeProvider(clock=self.clock)
        real = p.destroy
        p.destroy = lambda iid: (order.append(("destroy", iid)), real(iid))[1]

        def revoker(iid):
            order.append(("revoke", iid))
            if iid == bad[0]:
                return ["the tunnel did not close"]
            return []
        bad = [None]
        g = Governor(p, Budget(5.0, 4 * HOUR, 5, TYPES), self.clock, revoker=revoker)
        a = g.create(spec(size="t.tiny", ttl=600))
        b = g.create(spec(size="t.tiny", ttl=7200))
        c = g.create(spec(size="t.tiny", ttl=7200))
        g.destroy(a)                                                  # destroy
        self.clock.t += 601
        d = g.create(spec(size="t.tiny", ttl=600))
        self.clock.t += 601
        bad[0] = d
        self.assertEqual([d], g.reap())                               # reap: revoker reports a problem, the machine is destroyed anyway
        self.assertEqual(["%s: the tunnel did not close" % d], g.problems)
        self.assertEqual([], [i for i in p.list({"galaxy-brain-fleet": "fleet-a"}) if i.id == d])
        g.kill_all()                                                  # kill
        for kind, iid in [(k, i) for k, i in order if k == "destroy"]:
            self.assertLess(order.index(("revoke", iid)), order.index(("destroy", iid)), "revoke first: %s" % iid)
        self.assertEqual({a, b, c, d}, {i for k, i in order if k == "revoke"})

    def test_a_revoker_that_raises_is_a_problem_not_a_survivor(self):
        p = FakeProvider(clock=self.clock)
        g = Governor(p, Budget(5.0, 4 * HOUR, 5, TYPES), self.clock, revoker=lambda iid: 1 / 0)
        iid = g.create(spec(size="t.tiny", ttl=600))
        g.destroy(iid)
        self.assertEqual([], p.list({"galaxy-brain-fleet": "fleet-a"}))
        self.assertTrue(g.problems and "ZeroDivisionError" in g.problems[0])

    def test_a_forgotten_machine_is_reaped_by_the_next_create(self):
        self.gov.create(spec(size="t.tiny", ttl=600))
        self.clock.t += 601
        self.gov.create(spec(size="t.tiny", ttl=600))
        self.assertEqual(1, len(self.gov.ledger.live))
        self.assertEqual(1, len(self.p.list({OWNER_LABEL: "fleet-a"})))

    def test_destroying_early_costs_only_the_time_it_ran(self):
        iid = self.gov.create(spec(ttl=HOUR))
        self.clock.t += 1800
        self.gov.destroy(iid)
        self.assertAlmostEqual(0.01, self.gov.ledger.spent_usd)
        self.gov.destroy(iid)                                # idempotent, and it does not double-count
        self.assertAlmostEqual(0.01, self.gov.ledger.spent_usd)

    def test_the_cap_is_cumulative_across_machines_that_ended(self):
        for _ in range(5):
            iid = self.gov.create(spec(ttl=HOUR))            # $0.02 each
            self.gov.destroy(iid)                            # ran 0 s here: costs nothing
        self.assertAlmostEqual(0.0, self.gov.ledger.spent_usd)
        for _ in range(5):
            iid = self.gov.create(spec(ttl=HOUR))
            self.clock.t += HOUR
            self.gov.reap()
        with self.assertRaises(CapExceeded):                 # 5 x $0.02 = $0.10 spent: nothing left
            self.gov.create(spec(size="t.tiny", ttl=600))

    def test_the_kill_switch_destroys_what_the_provider_says_the_fleet_owns_and_nothing_else(self):
        self.gov.create(spec())
        self.gov.create(spec())
        foreign = self.p.add_foreign()
        other = self.p.add_foreign(labels={OWNER_LABEL: "fleet-b"})
        self.gov.ledger.live.clear()                         # the ledger is lost; the provider still knows
        self.assertEqual([], self.gov.kill_all())
        self.assertEqual([], self.p.list({OWNER_LABEL: "fleet-a"}))
        self.assertEqual("running", self.p.status(foreign))
        self.assertEqual("running", self.p.status(other))
        with self.assertRaises(CapExceeded):
            self.gov.create(spec())
        self.gov.reset_kill()
        self.gov.create(spec(size="t.tiny", ttl=600))

    def test_the_ledger_round_trips(self):
        self.gov.create(spec())
        back = Ledger.from_dict(self.gov.ledger.to_dict())
        self.assertEqual(self.gov.ledger.live, back.live)
        g2 = Governor(self.p, self.gov.budget, self.clock, ledger=back)
        self.assertAlmostEqual(self.gov.committed_usd(), g2.committed_usd())

    def test_a_type_off_the_allowed_list_is_refused_with_zero_create_calls(self):
        g = Governor(self.p, Budget(1.0, 4 * HOUR, 5, ("t.tiny",)), self.clock)
        before = len(self.p.calls)
        with self.assertRaises(CapExceeded):
            g.create(spec(size="t.small"))
        self.assertEqual([], [c for c in self.p.calls[before:] if c[0] == "create"])
        g.create(spec(size="t.tiny"))

    def test_budget_refuses_an_unbounded_or_nonsense_limit(self):
        for args in ((0, HOUR, 1), (-1, HOUR, 1), (True, HOUR, 1), (1, 0, 1), (1, HOUR, 0), (1, 1.5, 1), (None, 1, 1)):
            with self.assertRaises(ValueError, msg=repr(args)):
                Budget(*(args + (TYPES,)))
        for bad in ((), [], None, "t.small", [""], [3]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                Budget(1, HOUR, 1, bad)

    def test_every_create_is_stamped_with_the_owner_tag_and_an_expiry_deadline(self):
        self.gov.create(spec(ttl=HOUR))
        inst = self.p.list({})[0]
        self.assertEqual("fleet-a", inst.labels[OWNER_LABEL])
        self.assertEqual(str(int(self.clock.t + HOUR)), inst.labels[EXPIRES_LABEL])

    def test_the_cap_also_counts_machines_the_provider_lists_that_the_ledger_forgot(self):
        self.gov.create(spec(ttl=2 * HOUR))                  # $0.04
        self.gov.create(spec(ttl=2 * HOUR))                  # $0.08
        self.gov.ledger.live.clear()                         # the ledger is lost; the machines are still running and still billing
        with self.assertRaises(CapExceeded):
            self.gov.create(spec(ttl=2 * HOUR))              # +$0.04 > $0.10: only because the listing is counted
        self.assertEqual(2, self.p.count("create"))

    def test_the_instance_limit_also_counts_listed_machines(self):
        for _ in range(3):
            self.gov.create(spec(size="t.tiny", ttl=600))
        self.gov.ledger.live.clear()
        with self.assertRaises(CapExceeded):
            self.gov.create(spec(size="t.tiny", ttl=600))
        self.assertEqual(3, self.p.count("create"))

    def test_a_listed_machine_with_no_expiry_tag_is_counted_at_the_worst_case_ttl_ceiling(self):
        self.p.add_foreign(labels={OWNER_LABEL: "fleet-a"}, size="t.large")        # ours by tag, no gb-expires: $0.10/h x 4 h = $0.40
        with self.assertRaises(CapExceeded):
            self.gov.create(spec(size="t.tiny", ttl=600))

    def test_reap_destroys_a_listed_machine_whose_expiry_has_passed_even_without_a_ledger_entry(self):
        iid = self.gov.create(spec(ttl=HOUR))
        self.gov.ledger.live.clear()
        self.clock.t += HOUR + 1
        self.assertEqual([iid], self.gov.reap())
        self.assertEqual([], self.p.list({OWNER_LABEL: "fleet-a"}))

    def test_a_ledger_machine_the_provider_no_longer_lists_is_settled(self):
        iid = self.gov.create(spec(ttl=HOUR))
        self.clock.t += 1800
        self.p.destroy(iid)                                  # it died on its own (the self-destruct)
        self.gov.create(spec(size="t.tiny", ttl=600))
        self.assertNotIn(iid, self.gov.ledger.live)
        self.assertAlmostEqual(0.01, self.gov.ledger.spent_usd)

    def test_destroying_a_machine_the_fleet_does_not_own_is_refused_and_settles_nothing(self):
        foreign = self.p.add_foreign()
        with self.assertRaises(NotOwned):
            self.gov.destroy(foreign)
        self.assertEqual("running", self.p.status(foreign))
        self.assertEqual(0.0, self.gov.ledger.spent_usd)

    def test_the_governor_adds_the_owner_label_to_every_create(self):
        self.gov.create(spec())
        self.assertTrue(all(i.labels.get(OWNER_LABEL) == "fleet-a" for i in self.p.list({})))


if __name__ == "__main__":
    unittest.main()
