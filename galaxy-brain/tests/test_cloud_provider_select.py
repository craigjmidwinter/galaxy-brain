"""cloud.json's `provider` selects the adapter (galaxybrain/cloud/config.py PROVIDERS, cli.py PROVIDER_CLASSES): each provider has its own required fields and formats and none has a
default; `gb cloud price|create|list|destroy|reap|kill|reset` work against each provider's in-memory CLI (tests/fake_aws.py, tests/fake_do.py); a provider that cannot make images says
so before any call.

NO TEST HERE CAN MAKE A REAL CALL: the CLI is given a factory that returns the adapter wired to an in-memory fake.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

from galaxybrain.cloud import cli, config
from galaxybrain.cloud.aws import AwsCliProvider
from galaxybrain.cloud.digitalocean import DoctlProvider

try:
    from .fake_aws import FakeAws
    from .fake_do import FakeDo
except ImportError:                            # pragma: no cover - `discover -s tests`, where the package is not known
    from fake_aws import FakeAws
    from fake_do import FakeDo

SHA = "a" * 40
COMMON = {"owner_tag": "gb=testbox", "repo_url": "https://example.test/org/galaxy-brain.git", "ref": SHA,
          "cap_usd": 0.05, "window_hours": 24, "max_instances": 2, "max_ttl_hours": 2}
AWS = dict(COMMON, provider="aws", region="us-east-1", image="ami-0123456789abcdef0", allowed_types=["t3.micro", "t3.small"])
DO = dict(COMMON, provider="digitalocean", region="nyc3", image="ubuntu-24-04-x64", user="ubuntu", allowed_types=["s-1vcpu-1gb", "s-1vcpu-2gb"])
TYPE = {"aws": "t3.micro", "digitalocean": "s-1vcpu-1gb"}
CFG = {"aws": AWS, "digitalocean": DO}
TOKEN = "dop_v1_" + "5e17ae" * 10 + "abcd"


class Rig(object):
    def __init__(self, test, provider, cfg=None, env=None, echo=False):
        self.provider = provider
        self.dir = tempfile.mkdtemp(prefix="gb-cloud-select-")
        test.addCleanup(shutil.rmtree, self.dir, True)
        self.clock = [1000.0]
        self.fake = FakeAws(echo_env=echo) if provider == "aws" else FakeDo(echo_env=echo)
        self.factory_calls = 0
        self.env = dict(env or {})
        self.install_sh = os.path.join(self.dir, "install.sh")
        with open(self.install_sh, "wb") as f:
            f.write(b"#!/bin/sh\necho install\n")
        if cfg is not False:
            p = os.path.join(self.dir, config.CONFIG)
            with open(p, "w") as f:
                f.write(json.dumps(CFG[provider] if cfg is None else cfg))
            os.chmod(p, 0o600)

    def factory(self, cfg, env):
        self.factory_calls += 1
        cls = AwsCliProvider if cfg["provider"] == "aws" else DoctlProvider
        return cls(self.fake, [cfg["region"]], config.owner_of(cfg), env=env)

    def run(self, *argv):
        out, err = [], []
        rc = cli.main(list(argv), state=self.dir, env=self.env, provider_factory=self.factory, clock=lambda: self.clock[0],
                      out=out.append, err=err.append, sleep=lambda s: None, install_sh=self.install_sh)
        return rc, "\n".join(out), "\n".join(err)

    def up(self):
        return self.run("create", "--type", TYPE[self.provider], "--ttl-hours", "1", "--yes")


class TheTableMatchesTheBuilder(unittest.TestCase):

    def test_every_provider_cloud_json_accepts_has_a_class_and_the_other_way_round(self):
        self.assertEqual(sorted(config.PROVIDERS), sorted(cli.PROVIDER_CLASSES))
        for name, cls in cli.PROVIDER_CLASSES.items():
            self.assertEqual(name, cls.name)

    def test_the_default_factory_builds_the_right_adapter_with_the_right_runner(self):
        from galaxybrain.cloud import runner
        a = cli._default_provider(AWS, {})
        d = cli._default_provider(DO, {"DIGITALOCEAN_ACCESS_TOKEN": TOKEN})
        self.assertIsInstance(a, AwsCliProvider)
        self.assertIsInstance(d, DoctlProvider)
        self.assertIs(runner.aws_runner, a._runner)
        self.assertIs(runner.doctl_runner, d._runner)
        self.assertEqual(TOKEN, d._env["DIGITALOCEAN_ACCESS_TOKEN"])


class Validation(unittest.TestCase):

    def refused(self, cfg, *needles):
        r = Rig(self, "aws", cfg=cfg)
        rc, _, err = r.run("list")
        self.assertEqual(2, rc, cfg)
        for n in needles:
            self.assertIn(n, err)
        self.assertEqual(0, r.factory_calls)
        return err

    def test_the_provider_is_required_and_must_be_one_this_build_has(self):
        self.refused({k: v for k, v in AWS.items() if k != "provider"}, "'provider'", "aws", "digitalocean")
        for bad in ("gcp", "AWS", "", 7, None, ["aws"]):
            self.refused(dict(AWS, provider=bad), "provider must be one of")

    def test_each_provider_needs_every_one_of_its_fields_and_the_refusal_names_the_field_and_the_provider(self):
        for provider in ("aws", "digitalocean"):
            for key in config.required_for(provider):
                err = self.refused({k: v for k, v in CFG[provider].items() if k != key}, repr(key))
                if key != "provider":
                    self.assertIn(provider, err)

    def test_digitalocean_needs_a_user_and_aws_does_not(self):
        self.assertIn("user", config.required_for("digitalocean"))
        self.assertNotIn("user", config.required_for("aws"))
        self.assertEqual(0, Rig(self, "aws").run("list")[0])

    def test_a_region_and_an_image_are_the_providers_own_words(self):
        self.refused(dict(DO, region="us-east-1"), "region for provider digitalocean", "nyc3")
        self.refused(dict(AWS, region="nyc3"), "region for provider aws", "us-east-1")
        self.refused(dict(DO, image="ami-0123456789abcdef0 "), "image for provider digitalocean")
        self.refused(dict(DO, image="Ubuntu 24"), "image for provider digitalocean")
        self.refused(dict(AWS, image="ubuntu-24-04-x64"), "image for provider aws")

    def test_digitalocean_cannot_store_a_dot_in_the_owner_tag_and_aws_can(self):
        self.refused(dict(DO, owner_tag="gb.x=testbox"), "owner_tag for provider digitalocean")
        self.refused(dict(DO, owner_tag="gb=test.box"), "owner_tag for provider digitalocean")
        self.assertEqual(0, Rig(self, "aws", cfg=dict(AWS, owner_tag="gb.x=test.box")).run("list")[0])

    def test_a_user_must_be_a_plain_account_name(self):
        for bad in ("root; rm -rf /", "Ubuntu", "", "a b", 5):
            self.refused(dict(DO, user=bad), "user must be a plain account name")

    def test_an_unknown_key_is_still_refused_for_every_provider(self):
        for provider in CFG:
            self.refused(dict(CFG[provider], zone="a"), "unknown keys")


class EachProviderThroughItsOwnFake(unittest.TestCase):

    def each(self):
        for provider in ("aws", "digitalocean"):
            yield provider, Rig(self, provider)

    def test_price_reports_the_numbers_and_calls_nothing(self):
        for provider, r in self.each():
            rc, out, _ = r.run("price", "--type", TYPE[provider], "--ttl-hours", "1", "--json")
            self.assertEqual(0, rc, provider)
            info = json.loads(out)
            self.assertGreater(info["price_per_hour_usd"], 0)
            self.assertEqual(0.05, info["cap_usd"])
            self.assertEqual([], r.fake.calls, provider)
            self.assertEqual(0, r.factory_calls, provider)

    def test_a_type_of_the_other_provider_is_refused_before_any_call(self):
        for provider, r in self.each():
            other = TYPE["digitalocean" if provider == "aws" else "aws"]
            rc, _, err = r.run("price", "--type", other, "--ttl-hours", "1")
            self.assertEqual(1, rc, provider)
            self.assertIn("allowed_types", err)
            self.assertEqual([], r.fake.calls)

    def test_create_without_yes_calls_nothing_and_with_yes_makes_one_owned_machine(self):
        for provider, r in self.each():
            self.assertEqual(2, r.run("create", "--type", TYPE[provider], "--ttl-hours", "1")[0], provider)
            self.assertEqual([], r.fake.calls)
            rc, out, err = r.up()
            self.assertEqual(0, rc, (provider, err))
            self.assertIn("started", out)
            rc, out, _ = r.run("list", "--json")
            rows = json.loads(out)
            self.assertEqual(1, len(rows), provider)
            self.assertEqual(TYPE[provider], rows[0]["size"])
            self.assertTrue(rows[0]["expires"].isdigit(), "the gb-expires label rides the create call: %r" % rows[0])
            self.assertTrue(os.path.exists(os.path.join(r.dir, config.LEDGER)))

    def test_the_user_data_carries_the_absolute_deadline_first_and_no_secret(self):
        for provider, r in self.each():
            r.env = {"DIGITALOCEAN_ACCESS_TOKEN": TOKEN, "AWS_SECRET_ACCESS_KEY": "sentinel/SECRET+value"}
            r.up()
            sent = [a for call in r.fake.calls for a in call[0] if a.startswith("#cloud-config")]
            self.assertEqual(1, len(sent), provider)
            self.assertIn("D=%d" % (1000 + 3600), sent[0])
            self.assertLess(sent[0].index("bootcmd"), sent[0].index("runcmd"))
            self.assertNotIn(TOKEN, sent[0])
            self.assertNotIn("sentinel", sent[0])

    def test_the_cap_and_the_count_refuse_with_zero_create_calls(self):
        for provider, r in self.each():
            self.assertEqual(0, r.up()[0])
            self.assertEqual(0, r.up()[0])
            rc, _, err = r.up()                                    # max_instances 2
            self.assertEqual(1, rc, provider)
            self.assertEqual(2, len([c for c in r.fake.calls if "create" in c[0][2:4] or c[0][2] == "run-instances"]), provider)

    def test_destroy_reap_and_kill_work_and_destroy_refuses_a_foreign_machine(self):
        for provider, r in self.each():
            r.up()
            iid = json.loads(r.run("list", "--json")[1])[0]["id"]
            self.assertEqual(0, r.run("destroy", iid)[0], provider)
            self.assertEqual([], json.loads(r.run("list", "--json")[1]))
            r.up()
            r.clock[0] += 3 * 3600
            self.assertEqual(0, r.run("reap")[0], provider)
            self.assertEqual([], json.loads(r.run("list", "--json")[1]))
            r.clock[0] = 1000.0
            r.up()
            self.assertEqual(2, r.run("kill")[0])
            self.assertEqual(0, r.run("kill", "--yes")[0], provider)
            self.assertEqual([], json.loads(r.run("list", "--json")[1]))
            self.assertEqual(1, r.up()[0], "new creates are refused after the kill switch")
            self.assertEqual(0, r.run("reset")[0])
            self.assertEqual(0, r.up()[0], provider)

    def test_destroy_never_touches_a_machine_without_the_owner_tag(self):
        r = Rig(self, "digitalocean")
        theirs = r.fake.plant(["web"])
        rc, _, err = r.run("destroy", theirs)
        self.assertEqual(1, rc)
        self.assertEqual("active", r.fake.droplets[int(theirs)]["status"])
        self.assertNotIn("droplet delete", " ".join(" ".join(c[0]) for c in r.fake.calls))


class ImagesAreAnAwsThing(unittest.TestCase):

    def test_a_provider_without_images_refuses_the_image_verbs_before_any_call(self):
        r = Rig(self, "digitalocean", cfg=dict(DO, claude_code_version="2.1.0"))
        for argv in (("images",), ("build-image", "--type", "s-1vcpu-1gb", "--ttl-hours", "1", "--yes")):
            rc, _, err = r.run(*argv)
            self.assertEqual(2, rc, argv)
            self.assertIn("digitalocean", err)
            self.assertIn("nothing was called", err)
        self.assertEqual([], r.fake.calls)

    def test_create_on_digitalocean_says_it_used_cloud_init_and_never_asks_for_images(self):
        r = Rig(self, "digitalocean")
        rc, out, err = r.up()
        self.assertEqual(0, rc, err)
        self.assertIn("provider digitalocean has no testbox images", out)
        self.assertNotIn("images", " ".join(" ".join(c[0]) for c in r.fake.calls))

    def test_aws_still_has_its_images(self):
        r = Rig(self, "aws")
        self.assertEqual(0, r.run("images")[0])


class NoTokenInAnyOutput(unittest.TestCase):

    def test_a_digitalocean_cli_that_echoes_its_environment_leaks_nothing_through_gb_cloud(self):
        r = Rig(self, "digitalocean", env={"DIGITALOCEAN_ACCESS_TOKEN": TOKEN, "PATH": "/usr/bin"}, echo=True)
        r.fake.fail = {"droplet create": "Error: POST https://api.digitalocean.com/v2/droplets: 401 Unable to authenticate you"}
        rc, out, err = r.up()
        self.assertEqual(1, rc)
        raw = r.fake(["doctl", "compute", "droplet", "create", "x", "--output", "json"], r.env)[2]
        self.assertIn(TOKEN, raw, "the fake CLI did not echo the token, so this proves nothing")
        with open(os.path.join(r.dir, config.LEDGER)) as f:
            ledger = f.read()
        shown = out + err + ledger + " ".join(a for c in r.fake.calls for a in c[0])
        self.assertNotIn(TOKEN, shown)
        self.assertNotIn("dop_v1_5e17ae", shown)


if __name__ == "__main__":
    unittest.main()
