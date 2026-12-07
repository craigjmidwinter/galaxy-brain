"""The AWS adapter (galaxybrain/cloud/aws.py) through an in-memory `aws ec2` (tests/fake_aws.py): the shared conformance tests, the commands it builds, and the
SENTINEL-SECRET test: a recognisable secret planted in every credential variable must reach the CLI's environment and nothing else.

NO TEST IN THIS FILE CAN MAKE A REAL CALL: the provider is given only the in-memory runner, the module under test imports no subprocess or socket (checked below), and
`PATH` is not consulted for an `aws` binary.
"""
import contextlib
import io
import json
import logging
import os
import re
import unittest

from galaxybrain.cloud import aws
from galaxybrain.cloud.budget import Budget, Governor
from galaxybrain.cloud.provider import GONE, OWNER_LABEL, ProviderError, NotOwned, Spec

try:                                           # `tests.test_cloud_aws`, or `discover -s tests` where the package is not known
    from .fake_aws import FakeAws
    from .test_cloud_conformance import ImageConformance, JoinInfoConformance, MachineOpsConformance, ProviderConformance
except ImportError:                            # pragma: no cover - the discover layout
    from fake_aws import FakeAws
    from test_cloud_conformance import ImageConformance, JoinInfoConformance, MachineOpsConformance, ProviderConformance

REGION = "us-east-1"
SENTINELS = {
    "AWS_ACCESS_KEY_ID": "AKIASENTINEL0000TEST",
    "AWS_SECRET_ACCESS_KEY": "sentinel/SECRET+value/9f8e7d6c5b4a39281706f5e4d3c2b1a0",
    "AWS_SESSION_TOKEN": "FwoGZXIvYXdzSENTINELsessionTOKENvalue//////////wEaDM",
}


def spec(**kw):
    base = dict(size="t3.micro", region=REGION, image="ami-0123456789abcdef0", ttl_s=3600, labels={"role": "testbox"})
    base.update(kw)
    return Spec(**base)


class AwsConformance(ProviderConformance, ImageConformance, MachineOpsConformance, JoinInfoConformance, unittest.TestCase):
    SIZE = "t3.micro"
    REGION = REGION
    IMAGE = "ami-0123456789abcdef0"

    def setUp(self):
        self.runner = FakeAws()
        self.provider = aws.AwsCliProvider(self.runner, [REGION], (OWNER_LABEL, self.FLEET))

    def _plant(self, iid, tags):
        self.runner.instances[iid] = {"State": {"Name": "running"}, "Tags": tags, "InstanceType": "t3.micro", "region": REGION, "InstanceId": iid}
        return "%s:%s" % (REGION, iid)

    def foreign(self):
        return self._plant("i-0000000000000dead", [{"Key": "Name", "Value": "someone-elses"}])

    def stop(self, iid):
        self.runner.instances[iid.split(":", 1)[1]]["State"] = {"Name": "stopped"}

    def set_rules(self, iid, rules):
        perms = []
        for proto, a, b, src in rules:
            perm = {"IpProtocol": proto, "FromPort": a, "ToPort": b, "IpRanges": [], "Ipv6Ranges": [], "UserIdGroupPairs": []}
            if src.startswith("sg:"):
                perm["UserIdGroupPairs"].append({"GroupId": src[3:]})
            elif ":" in src:
                perm["Ipv6Ranges"].append({"CidrIpv6": src})
            else:
                perm["IpRanges"].append({"CidrIp": src})
            perms.append(perm)
        self.runner.groups["sg-00000001"] = perms

    def set_host_keys(self, iid, keys):
        self.runner.consoles[iid.split(":", 1)[1]] = "boot...\n-----BEGIN SSH HOST KEY KEYS-----\n" + "\n".join(k + " root@box" for k in keys) + "\n-----END SSH HOST KEY KEYS-----\n"

    def set_console(self, iid, text):
        self.runner.consoles[iid.split(":", 1)[1]] = text

    def foreign_image(self):
        self.runner.images["ami-0000000000000dead"] = {"ImageId": "ami-0000000000000dead", "State": "available", "Tags": [{"Key": "Name", "Value": "x"}], "Public": False,
                                                       "CreationDate": "2026-01-01T00:00:00.000Z", "region": REGION,
                                                       "BlockDeviceMappings": [{"Ebs": {"SnapshotId": "snap-0000000000000dead"}}]}
        self.runner.snapshots["snap-0000000000000dead"] = {"SnapshotId": "snap-0000000000000dead", "Tags": [], "region": REGION}
        return "%s:ami-0000000000000dead" % REGION

    def snapshot_count(self):
        return len(self.runner.snapshots)

    def other_fleet(self):
        return self._plant("i-0000000000000beef", [{"Key": OWNER_LABEL, "Value": "fleet-b"}, {"Key": "role", "Value": "testbox"}])


class AwsCommands(unittest.TestCase):

    def setUp(self):
        self.runner = FakeAws()
        self.p = aws.AwsCliProvider(self.runner, [REGION], (OWNER_LABEL, "fleet-a"))

    def test_create_builds_the_documented_run_instances_command(self):
        self.p.create(spec(user_data="#cloud-config\n").with_owner("fleet-a"))
        argv = self.runner.calls[0][0]
        self.assertEqual(["aws", "ec2", "run-instances"], argv[:3])
        for flag, value in (("--image-id", "ami-0123456789abcdef0"), ("--instance-type", "t3.micro"), ("--count", "1"),
                            ("--instance-initiated-shutdown-behavior", "terminate"), ("--metadata-options", "HttpTokens=required,HttpEndpoint=enabled"),
                            ("--region", REGION), ("--output", "json"), ("--user-data", "#cloud-config\n")):
            self.assertEqual(value, argv[argv.index(flag) + 1], flag)
        tags = json.loads(argv[argv.index("--tag-specifications") + 1])[0]["Tags"]
        self.assertIn({"Key": OWNER_LABEL, "Value": "fleet-a"}, tags)
        self.assertIn("--no-cli-pager", argv)

    def test_a_machine_that_terminates_when_it_shuts_down_and_requires_imdsv2(self):
        self.p.create(spec().with_owner("fleet-a"))
        argv = " ".join(self.runner.calls[0][0])
        self.assertIn("--instance-initiated-shutdown-behavior terminate", argv)
        self.assertIn("HttpTokens=required", argv)

    def test_an_unknown_size_is_refused_before_any_call(self):
        with self.assertRaises(ProviderError):
            self.p.create(spec(size="p4d.24xlarge").with_owner("fleet-a"))
        self.assertEqual([], self.runner.calls)

    def test_no_ownership_label_is_refused_before_any_call(self):
        with self.assertRaises(ProviderError):
            self.p.create(spec())
        self.assertEqual([], self.runner.calls)

    def test_price_is_the_static_table_and_makes_no_call(self):
        self.assertEqual(aws.PRICES["t3.micro"], self.p.price(spec()))
        self.assertEqual([], self.runner.calls)

    def test_list_filters_on_the_tags_and_on_live_states_per_region(self):
        self.p.list({OWNER_LABEL: "fleet-a"})
        argv = self.runner.calls[0][0]
        self.assertIn("Name=tag:%s,Values=fleet-a" % OWNER_LABEL, argv)
        self.assertTrue(any(a.startswith("Name=instance-state-name,Values=") and "terminated" not in a for a in argv))

    def test_destroy_treats_not_found_as_success_but_other_errors_raise(self):
        iid = self.p.create(spec().with_owner("fleet-a"))
        self.p.destroy(iid)
        self.p.destroy(iid)                                          # the CLI says InvalidInstanceID.NotFound: success
        self.runner.fail["terminate-instances"] = "UnauthorizedOperation"
        other = self.p.create(spec().with_owner("fleet-a"))
        with self.assertRaises(ProviderError) as ctx:
            self.p.destroy(other)
        self.assertIn("UnauthorizedOperation", str(ctx.exception))

    def test_destroy_describes_first_and_never_terminates_a_machine_without_the_ownership_tag(self):
        theirs = "%s:i-0000000000000dead" % REGION
        self.runner.instances["i-0000000000000dead"] = {"State": {"Name": "running"}, "Tags": [{"Key": "Name", "Value": "x"}], "InstanceType": "t3.micro", "region": REGION, "InstanceId": "i-0000000000000dead"}
        with self.assertRaises(NotOwned):
            self.p.destroy(theirs)
        self.assertNotIn("terminate-instances", " ".join(" ".join(a[0]) for a in self.runner.calls))
        self.assertIn("describe-instances", " ".join(" ".join(a[0]) for a in self.runner.calls))
        mine = self.p.create(spec().with_owner("fleet-a"))
        self.runner.calls[:] = []
        self.p.destroy(mine)
        order = [c for c in (" ".join(a[0]) for a in self.runner.calls)]
        self.assertLess(next(i for i, c in enumerate(order) if "describe-instances" in c),
                        next(i for i, c in enumerate(order) if "terminate-instances" in c))

    def test_an_id_from_another_region_or_a_malformed_one_is_never_sent_to_the_cli(self):
        before = len(self.runner.calls)
        self.p.destroy("eu-west-1:i-0123456789abcdef0")
        self.p.destroy("not an id; rm -rf")
        self.assertEqual("gone", self.p.status("us-east-1:$(whoami)"))
        self.assertEqual(before, len(self.runner.calls))

    def test_an_id_or_label_with_a_trailing_newline_is_refused(self):
        before = len(self.runner.calls)
        self.p.destroy("us-east-1:i-0123456789abcdef0\n")
        self.assertEqual(GONE, self.p.status("us-east-1:i-0123456789abcdef0\n"))
        self.assertEqual(before, len(self.runner.calls))
        with self.assertRaises(ValueError):
            Spec("t3.micro", REGION, "ami-1", 60, labels={"k": "v\n"})
        with self.assertRaises(ValueError):
            spec().with_owner("fleet\n")

    def test_a_runner_that_raises_becomes_a_provider_error(self):
        def boom(argv, env):
            raise OSError("no such file: aws")
        with self.assertRaises(ProviderError):
            aws.AwsCliProvider(boom, [REGION], (OWNER_LABEL, "fleet-a")).list({OWNER_LABEL: "fleet-a"})

    def test_a_reply_that_is_not_json_or_has_no_id_is_a_provider_error(self):
        for out in ("<html>", "{}", json.dumps({"Instances": [{"InstanceId": "not-an-id"}]})):
            p = aws.AwsCliProvider(lambda argv, env, out=out: (0, out, ""), [REGION], (OWNER_LABEL, "fleet-a"))
            with self.assertRaises(ProviderError, msg=out):
                p.create(spec().with_owner("fleet-a"))

    def test_it_needs_a_runner_and_a_region(self):
        with self.assertRaises(TypeError):
            aws.AwsCliProvider(None, [REGION], (OWNER_LABEL, "fleet-a"))
        with self.assertRaises(ValueError):
            aws.AwsCliProvider(FakeAws(), [], (OWNER_LABEL, "fleet-a"))

    def test_governed_by_the_cap_a_refused_create_never_reaches_the_cli(self):
        clock = lambda: 0.0                                          # noqa: E731
        gov = Governor(self.p, Budget(cap_usd=0.01, max_ttl_s=7200, max_instances=2, allowed_types=("t3.micro", "t3.small")), clock)
        with self.assertRaises(Exception):
            gov.create(spec(size="t3.large", ttl_s=3600))            # $0.0832 > $0.01
        self.assertEqual([], [c for c in self.runner.calls if c[0][2] == "run-instances"])

    def test_the_module_cannot_start_a_process_or_open_a_socket(self):
        src = open(aws.__file__, encoding="utf-8").read()
        for banned in ("import subprocess", "import socket", "import boto", "from subprocess", "os.system", "os.popen", "urllib", "http.client"):
            self.assertNotIn(banned, src, banned)


class IngressFailsClosed(unittest.TestCase):
    """D3: `ingress` returning [] means "nothing open". It must therefore never return [] because it COULD NOT READ the groups."""

    def setUp(self):
        self.runner = FakeAws()
        self.p = aws.AwsCliProvider(self.runner, [REGION], (OWNER_LABEL, "fleet-a"))
        self.iid = self.p.create(spec().with_owner("fleet-a"))
        self.raw = self.iid.split(":", 1)[1]

    def test_a_group_with_no_rules_is_nothing_open_but_a_group_that_cannot_be_read_is_an_error(self):
        self.assertEqual([], self.p.ingress(self.iid))                      # read, and empty: genuinely nothing open

    def test_no_security_group_on_the_machine_is_an_error_not_an_empty_list(self):
        self.runner.instances[self.raw]["SecurityGroups"] = []
        with self.assertRaises(aws.ProviderError):
            self.p.ingress(self.iid)

    def test_a_group_id_the_adapter_does_not_recognise_is_an_error(self):
        self.runner.instances[self.raw]["SecurityGroups"] = [{"GroupId": "sg-00000001"}, {"GroupId": "weird; id"}]
        with self.assertRaises(aws.ProviderError):
            self.p.ingress(self.iid)

    def test_describe_security_groups_failing_is_an_error(self):
        self.runner.fail["describe-security-groups"] = "UnauthorizedOperation"
        with self.assertRaises(aws.ProviderError):
            self.p.ingress(self.iid)

    def test_an_answer_that_leaves_a_group_out_is_an_error(self):
        self.runner.instances[self.raw]["SecurityGroups"] = [{"GroupId": "sg-00000001"}, {"GroupId": "sg-00000002"}]
        self.runner.drop_groups = {"sg-00000002"}
        with self.assertRaises(aws.ProviderError):
            self.p.ingress(self.iid)


class SentinelSecrets(unittest.TestCase):
    """Plant a recognisable secret in every credential variable. It must reach the CLI's `env` (or the CLI could not authenticate) and appear NOWHERE ELSE:
    not in argv, not in an exception, not in a repr, not in a log line, not in captured output, not in the ledger or a spec's dict."""

    def setUp(self):
        self.env = dict(SENTINELS, PATH="/usr/bin", HOME="/h", NOT_PASSED="sentinel-not-an-aws-name-should-not-be-forwarded")
        self.log = io.StringIO()
        self.handler = logging.StreamHandler(self.log)
        logging.getLogger().addHandler(self.handler)
        self.addCleanup(logging.getLogger().removeHandler, self.handler)

    def runner(self, **kw):
        return FakeAws(**kw)

    def everything_visible(self, runner, extra):
        argv = " ".join(a for call in runner.calls for a in call[0])
        return argv + "\n" + "\n".join(extra) + "\n" + self.log.getvalue()

    def assertClean(self, text, where=""):
        for name, secret in SENTINELS.items():
            self.assertNotIn(secret, text, "%s leaked %s" % (where, name))
        self.assertNotIn("AKIASENTINEL", text, where)

    def test_the_credentials_reach_the_cli_environment_and_only_the_allowed_names_do(self):
        r = self.runner()
        p = aws.AwsCliProvider(r, [REGION], (OWNER_LABEL, "fleet-a"), env=self.env)
        p.create(spec().with_owner("fleet-a"))
        env = r.calls[0][1]
        for name, secret in SENTINELS.items():
            self.assertEqual(secret, env[name], "the CLI needs %s to authenticate" % name)
        self.assertNotIn("NOT_PASSED", env, "a variable not on the allow list must not be forwarded")

    def test_no_credential_is_ever_in_an_argv_a_repr_or_a_log_on_the_happy_path(self):
        r = self.runner()
        p = aws.AwsCliProvider(r, [REGION], (OWNER_LABEL, "fleet-a"), env=self.env)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            iid = p.create(spec(user_data="#cloud-config\n").with_owner("fleet-a"))
            p.list({OWNER_LABEL: "fleet-a"})
            p.status(iid)
            p.destroy(iid)
        sp = spec().with_owner("fleet-a")
        gov = Governor(p, Budget(1.0, 7200, 2, ("t3.micro", "t3.small")), lambda: 0.0)
        gov.create(spec())
        visible = self.everything_visible(r, [repr(p), str(p), repr(sp.as_dict()), json.dumps(gov.ledger.to_dict()), out.getvalue(), err.getvalue()])
        self.assertClean(visible, "happy path")

    def test_a_cli_that_echoes_its_environment_into_its_errors_is_scrubbed_everywhere(self):
        calls = (
            lambda p: p.create(spec().with_owner("fleet-a")),
            lambda p: p.list({OWNER_LABEL: "fleet-a"}),
            lambda p: p.status("us-east-1:i-0123456789abcdef0"),
            lambda p: p.destroy("us-east-1:i-0123456789abcdef0"),
        )
        for sub in ("run-instances", "describe-instances", "terminate-instances"):
            for call in calls:
                r = self.runner(echo_env=True, fail={sub: "AuthFailure"})
                p = aws.AwsCliProvider(r, [REGION], (OWNER_LABEL, "fleet-a"), env=self.env)
                texts = []
                try:
                    call(p)
                except ProviderError as exc:
                    texts += [str(exc), repr(exc), repr(exc.args)]
                visible = self.everything_visible(r, texts + [repr(p)])
                self.assertClean(visible, "%s" % sub)

    def test_a_runner_exception_that_quotes_a_secret_is_scrubbed(self):
        def leaky(argv, env):
            raise RuntimeError("connection failed with key %s and secret %s" % (SENTINELS["AWS_ACCESS_KEY_ID"], SENTINELS["AWS_SECRET_ACCESS_KEY"]))
        p = aws.AwsCliProvider(leaky, [REGION], (OWNER_LABEL, "fleet-a"), env=self.env)
        with self.assertRaises(ProviderError) as ctx:
            p.create(spec().with_owner("fleet-a"))
        self.assertClean(str(ctx.exception) + repr(ctx.exception), "runner exception")

    def test_anything_shaped_like_an_access_key_id_is_scrubbed_even_if_it_is_not_ours(self):
        out = aws.scrub("denied for AKIAABCDEFGHIJKLMNOP and ASIAZYXWVUTSRQPONMLK")
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", out)
        self.assertNotIn("ASIAZYXWVUTSRQPONMLK", out)

    def test_scrub_removes_a_secret_value_wherever_it_sits_and_never_raises(self):
        env = {"AWS_SECRET_ACCESS_KEY": "s3cr3t-value"}
        self.assertEqual("x [AWS_SECRET_ACCESS_KEY] y [AWS_SECRET_ACCESS_KEY]", aws.scrub("x s3cr3t-value y s3cr3t-value", env))
        self.assertIsInstance(aws.scrub(None, env), str)
        self.assertLessEqual(len(aws.scrub("a" * 5000)), 300)

    def test_the_sentinel_check_can_fail(self):
        """The control: a provider that DOES leak is caught by assertClean, so a green run above means something."""
        r = self.runner()
        r.calls.append((["aws", "ec2", "run-instances", "--user-data", SENTINELS["AWS_SECRET_ACCESS_KEY"]], {}))   # what a leaking provider would send
        with self.assertRaises(AssertionError):
            self.assertClean(self.everything_visible(r, []), "control")


if __name__ == "__main__":
    unittest.main()
