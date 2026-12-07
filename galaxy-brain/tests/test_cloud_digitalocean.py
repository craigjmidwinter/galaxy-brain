"""The DigitalOcean adapter (galaxybrain/cloud/digitalocean.py) through an in-memory `doctl` (tests/fake_do.py): the shared conformance tests the fake and AWS pass, the commands it
builds, ownership by tag on every destructive call, and the SENTINEL-SECRET test: a recognisable token planted in the credential variable must reach the CLI's environment and
nothing else.

NO TEST IN THIS FILE CAN MAKE A REAL CALL: the provider is given only the in-memory runner, the module under test imports no subprocess, socket or HTTP client (checked below), and
`PATH` is not consulted for a `doctl` binary.
"""
import contextlib
import io
import json
import logging
import unittest

from galaxybrain.cloud import cloudinit, digitalocean as do
from galaxybrain.cloud.budget import Budget, Governor
from galaxybrain.cloud.provider import GONE, OWNER_LABEL, NotOwned, ProviderError, Spec

try:                                           # run as `tests.test_cloud_digitalocean` or by `discover -s tests`, where the package is not known
    from .fake_do import FakeDo
    from .test_cloud_conformance import MachineOpsConformance, ProviderConformance
except ImportError:                            # pragma: no cover - the discover layout
    from fake_do import FakeDo
    from test_cloud_conformance import MachineOpsConformance, ProviderConformance

REGION = "nyc3"
TOKEN = "dop_v1_" + "5e17ae" * 10 + "abcd"            # shaped like a real DigitalOcean token, and recognisable
OWN = "%s:fleet-a" % OWNER_LABEL


def spec(**kw):
    base = dict(size="s-1vcpu-1gb", region=REGION, image="ubuntu-24-04-x64", ttl_s=3600, labels={"role": "testbox"})
    base.update(kw)
    return Spec(**base)


class DoConformance(ProviderConformance, MachineOpsConformance, unittest.TestCase):
    """Everything an adapter promises, minus the images and the console, which DigitalOcean cannot give (see the module docstring)."""
    SIZE = "s-1vcpu-1gb"
    REGION = REGION
    IMAGE = "ubuntu-24-04-x64"

    def setUp(self):
        self.runner = FakeDo()
        self.provider = do.DoctlProvider(self.runner, [REGION], (OWNER_LABEL, self.FLEET))

    def foreign(self):
        return self.runner.plant(["web", "prod"])

    def other_fleet(self):
        return self.runner.plant(["%s:fleet-b" % OWNER_LABEL, "role:testbox"])

    def set_console(self, iid, text):
        pass

    def test_the_console_is_readable_for_an_owned_machine_only_and_is_bounded(self):
        """DigitalOcean has no console API: the adapter says so rather than pretend (an image build is AWS-only)."""
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        with self.assertRaises(ProviderError) as ctx:
            self.provider.console_output(iid)
        self.assertIn("no API", str(ctx.exception))
        self.assertFalse(do.DoctlProvider.supports_images)
        with self.assertRaises(ProviderError):
            self.provider.create_image(iid, "gb-testbox-1", {OWNER_LABEL: self.FLEET})


class DoCommands(unittest.TestCase):

    def setUp(self):
        self.runner = FakeDo()
        self.p = do.DoctlProvider(self.runner, [REGION], (OWNER_LABEL, "fleet-a"))

    def argvs(self):
        return [" ".join(a[0]) for a in self.runner.calls]

    def test_create_builds_the_documented_droplet_create_command(self):
        self.p.create(spec(user_data="#cloud-config\n").with_owner("fleet-a"))
        argv = self.runner.calls[0][0]
        self.assertEqual(["doctl", "compute", "droplet", "create"], argv[:4])
        self.assertTrue(argv[4].startswith("gb-"))
        for flag, value in (("--region", REGION), ("--size", "s-1vcpu-1gb"), ("--image", "ubuntu-24-04-x64"), ("--user-data", "#cloud-config\n"), ("--output", "json")):
            self.assertEqual(value, argv[argv.index(flag) + 1], flag)
        self.assertIn(OWN, argv[argv.index("--tag-names") + 1].split(","))
        self.assertIn("role:testbox", argv[argv.index("--tag-names") + 1].split(","))

    def test_a_new_droplet_is_pending_until_doctl_says_active(self):
        r = FakeDo(boot_gets=1)
        p = do.DoctlProvider(r, [REGION], (OWNER_LABEL, "fleet-a"))
        iid = p.create(spec().with_owner("fleet-a"))
        self.assertEqual("pending", p.status(iid))
        self.assertEqual("running", p.status(iid))
        self.assertEqual("running", p.raw_state(iid))

    def test_a_powered_off_droplet_is_stopped_and_still_listed_because_it_is_still_billed(self):
        iid = self.p.create(spec().with_owner("fleet-a"))
        self.p.stop(iid)
        self.assertEqual("stopped", self.p.raw_state(iid))
        self.assertEqual([iid], [i.id for i in self.p.list({OWNER_LABEL: "fleet-a"})])

    def test_an_unknown_size_region_or_image_is_refused_before_any_call(self):
        for bad in (spec(size="c-960"), spec(region="mars1"), spec(image="a b; rm -rf /")):
            with self.assertRaises(ProviderError):
                self.p.create(bad.with_owner("fleet-a"))
        self.assertEqual([], self.runner.calls)

    def test_a_label_digitalocean_cannot_store_is_refused_before_any_call(self):
        with self.assertRaises(ProviderError):
            self.p.create(spec(labels={"role": "a.b"}).with_owner("fleet-a"))
        self.assertEqual([], self.runner.calls)

    def test_no_ownership_label_is_refused_before_any_call(self):
        with self.assertRaises(ProviderError):
            self.p.create(spec())
        self.assertEqual([], self.runner.calls)

    def test_price_is_the_static_table_and_makes_no_call(self):
        self.assertEqual(do.PRICES["s-1vcpu-1gb"], self.p.price(spec()))
        self.assertEqual([], self.runner.calls)

    def test_list_filters_on_the_ownership_tag_and_rechecks_every_label_and_the_region(self):
        self.p.create(spec().with_owner("fleet-a"))
        self.runner.plant([OWN, "role:other"])
        self.runner.plant([OWN, "role:testbox"], region="ams3")
        got = self.p.list({OWNER_LABEL: "fleet-a", "role": "testbox"})
        self.assertEqual(1, len(got))
        argv = self.runner.calls[-1][0]
        self.assertEqual(OWN, argv[argv.index("--tag-name") + 1])

    def test_destroy_gets_first_then_deletes_by_id_and_never_by_tag(self):
        mine = self.p.create(spec().with_owner("fleet-a"))
        self.runner.calls[:] = []
        self.p.destroy(mine)
        order = self.argvs()
        self.assertLess(next(i for i, c in enumerate(order) if "droplet get" in c), next(i for i, c in enumerate(order) if "droplet delete" in c))
        delete = [a[0] for a in self.runner.calls if a[0][3] == "delete"][0]
        self.assertEqual(["doctl", "compute", "droplet", "delete", mine, "--force", "--output", "json"], delete)

    def test_destroy_never_deletes_a_droplet_without_the_ownership_tag(self):
        theirs = self.runner.plant(["web"])
        with self.assertRaises(NotOwned):
            self.p.destroy(theirs)
        self.assertNotIn("droplet delete", " ".join(self.argvs()))
        self.assertEqual("active", self.runner.droplets[int(theirs)]["status"])

    def test_stop_also_passes_the_ownership_gate_first(self):
        theirs = self.runner.plant(["web"])
        with self.assertRaises(NotOwned):
            self.p.stop(theirs)
        self.assertNotIn("droplet-action", " ".join(self.argvs()))

    def test_destroy_treats_a_404_as_success_but_other_errors_raise(self):
        mine = self.p.create(spec().with_owner("fleet-a"))
        self.p.destroy(mine)
        self.p.destroy(mine)
        other = self.p.create(spec().with_owner("fleet-a"))
        self.runner.fail["droplet delete"] = "401 Unable to authenticate you"
        with self.assertRaises(ProviderError) as ctx:
            self.p.destroy(other)
        self.assertIn("401", str(ctx.exception))

    def test_only_a_real_404_status_reads_as_gone_never_a_404_inside_the_droplet_id(self):
        """The droplet id 14041234 contains 404. With a bare substring match a 401, 429 or 5xx on it read as GONE: destroy reported success while the machine kept billing."""
        r = FakeDo(first_id=14041233)
        p = do.DoctlProvider(r, [REGION], (OWNER_LABEL, "fleet-a"))
        iid = p.create(spec().with_owner("fleet-a"))
        self.assertEqual("14041234", iid)
        url = "https://api.digitalocean.com/v2/droplets/%s" % iid
        for code, text in (("500", "Server Error"), ("429", "Too Many Requests"), ("401", "Unable to authenticate you"), ("503", "Service Unavailable")):
            for sub in ("droplet get", "droplet delete"):
                r.fail = {sub: "Error: %s %s: %s %s" % ("GET" if sub == "droplet get" else "DELETE", url, code, text)}
                with self.assertRaises(ProviderError, msg="%s %s" % (sub, code)):
                    p.destroy(iid)
                if sub == "droplet get":
                    with self.assertRaises(ProviderError, msg="status %s" % code):
                        p.status(iid)
                    with self.assertRaises(ProviderError, msg="raw_state %s" % code):
                        p.raw_state(iid)
        r.fail = {}
        self.assertEqual("active", r.droplets[int(iid)]["status"], "the machine was never deleted by those failures")
        p.destroy(iid)
        self.assertEqual("archive", r.droplets[int(iid)]["status"])
        # and a droplet whose id is exactly 404, deleted, is a real 404 on the next get: gone
        r2 = FakeDo(first_id=403)
        p2 = do.DoctlProvider(r2, [REGION], (OWNER_LABEL, "fleet-a"))
        i404 = p2.create(spec().with_owner("fleet-a"))
        self.assertEqual("404", i404)
        p2.destroy(i404)
        self.assertEqual(GONE, p2.status(i404))
        p2.destroy(i404)

    def test_stop_does_not_wait_because_the_runner_gives_up_at_120_seconds(self):
        from galaxybrain.cloud import runner as real_runner
        iid = self.p.create(spec().with_owner("fleet-a"))
        self.p.stop(iid)
        shutdown = [a[0] for a in self.runner.calls if a[0][2] == "droplet-action"][0]
        self.assertNotIn("--wait", shutdown)
        self.assertEqual(["doctl", "compute", "droplet-action", "shutdown", iid, "--output", "json"], shutdown)
        self.assertEqual(120, real_runner.TIMEOUT_S)

    def test_a_malformed_id_is_never_sent_to_the_cli(self):
        before = len(self.runner.calls)
        for bad in ("not an id; rm -rf", "123\n", "$(whoami)", "12345678901234567", ""):
            self.p.destroy(bad)
            self.assertEqual(GONE, self.p.status(bad))
        self.assertEqual(before, len(self.runner.calls))

    def test_a_runner_that_raises_becomes_a_provider_error(self):
        def boom(argv, env):
            raise OSError("no such file: doctl")
        with self.assertRaises(ProviderError):
            do.DoctlProvider(boom, [REGION], (OWNER_LABEL, "fleet-a")).list({OWNER_LABEL: "fleet-a"})

    def test_a_reply_that_is_not_json_or_has_no_id_is_a_provider_error(self):
        for out in ("<html>", "[]", "{}", json.dumps([{"id": "not-an-id"}])):
            p = do.DoctlProvider(lambda argv, env, out=out: (0, out, ""), [REGION], (OWNER_LABEL, "fleet-a"))
            with self.assertRaises(ProviderError, msg=out):
                p.create(spec().with_owner("fleet-a"))

    def test_it_needs_a_runner_and_a_region_and_an_owner_digitalocean_can_store(self):
        with self.assertRaises(TypeError):
            do.DoctlProvider(None, [REGION], (OWNER_LABEL, "fleet-a"))
        with self.assertRaises(ValueError):
            do.DoctlProvider(FakeDo(), [], (OWNER_LABEL, "fleet-a"))
        with self.assertRaises(ValueError):
            do.DoctlProvider(FakeDo(), ["us-east-1"], (OWNER_LABEL, "fleet-a"))
        with self.assertRaises(ProviderError):
            do.DoctlProvider(FakeDo(), [REGION], ("gb.x", "testbox"))

    def test_governed_by_the_cap_a_refused_create_never_reaches_the_cli(self):
        gov = Governor(self.p, Budget(cap_usd=0.001, max_ttl_s=7200, max_instances=2, allowed_types=("s-1vcpu-1gb", "s-2vcpu-4gb")), lambda: 0.0)
        with self.assertRaises(Exception):
            gov.create(spec(size="s-2vcpu-4gb", ttl_s=3600))          # $0.0357 > $0.001
        self.assertEqual([], [c for c in self.runner.calls if c[0][3] == "create"])

    def test_the_deadline_self_destruct_is_the_shared_absolute_one_and_passes_through_untouched(self):
        ud = cloudinit.render_launch(2000000000)
        self.assertIn("D=2000000000", ud)
        self.p.create(spec(user_data=ud).with_owner("fleet-a"))
        argv = self.runner.calls[0][0]
        self.assertEqual(ud, argv[argv.index("--user-data") + 1])
        self.assertIn("shutdown -h", ud)

    def test_the_module_cannot_start_a_process_or_open_a_socket(self):
        with open(do.__file__, encoding="utf-8") as f:
            src = f.read()
        for banned in ("import subprocess", "import socket", "from subprocess", "os.system", "os.popen", "urllib", "http.client", "import requests"):
            self.assertNotIn(banned, src, banned)


class SentinelSecrets(unittest.TestCase):
    """Plant a recognisable token. It must reach the CLI's `env` (or doctl could not authenticate) and appear NOWHERE ELSE: not in argv, not in an exception, not in a repr, not in a log
    line, not in captured output, not in the ledger or a spec's dict, and never as `--access-token`."""

    def setUp(self):
        self.env = {"DIGITALOCEAN_ACCESS_TOKEN": TOKEN, "PATH": "/usr/bin", "HOME": "/h", "NOT_PASSED": "sentinel-not-a-do-name-should-not-be-forwarded"}
        self.log = io.StringIO()
        self.handler = logging.StreamHandler(self.log)
        logging.getLogger().addHandler(self.handler)
        self.addCleanup(logging.getLogger().removeHandler, self.handler)

    def visible(self, runner, extra):
        return " ".join(a for call in runner.calls for a in call[0]) + "\n" + "\n".join(extra) + "\n" + self.log.getvalue()

    def assertClean(self, text, where=""):
        self.assertNotIn(TOKEN, text, "%s leaked the token" % where)
        self.assertNotIn("dop_v1_5e17ae", text, where)

    def test_the_token_reaches_the_cli_environment_and_only_the_allowed_names_do(self):
        r = FakeDo()
        do.DoctlProvider(r, [REGION], (OWNER_LABEL, "fleet-a"), env=self.env).create(spec().with_owner("fleet-a"))
        env = r.calls[0][1]
        self.assertEqual(TOKEN, env["DIGITALOCEAN_ACCESS_TOKEN"], "doctl needs it to authenticate")
        self.assertNotIn("NOT_PASSED", env)
        self.assertNotIn("--access-token", r.calls[0][0])

    def test_no_token_is_ever_in_an_argv_a_repr_or_a_log_on_the_happy_path(self):
        r = FakeDo()
        p = do.DoctlProvider(r, [REGION], (OWNER_LABEL, "fleet-a"), env=self.env)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            iid = p.create(spec(user_data="#cloud-config\n").with_owner("fleet-a"))
            p.list({OWNER_LABEL: "fleet-a"})
            p.status(iid)
            p.stop(iid)
            p.destroy(iid)
        gov = Governor(p, Budget(1.0, 7200, 2, ("s-1vcpu-1gb",)), lambda: 0.0)
        gov.create(spec())
        self.assertClean(self.visible(r, [repr(p), str(p), repr(spec().with_owner("fleet-a").as_dict()), json.dumps(gov.ledger.to_dict()), out.getvalue(), err.getvalue()]), "happy path")

    def test_a_cli_that_echoes_its_environment_into_its_errors_is_scrubbed_everywhere(self):
        """Every case must RAISE (a run that raised nothing proves nothing) and the CLI's raw text must HAVE held the token (or there was nothing to scrub)."""
        def owned(r, p):
            return p.create(spec().with_owner("fleet-a"))
        cases = (                                                 # (the failing subcommand, the call that must reach it)
            ("droplet create", lambda r, p: p.create(spec().with_owner("fleet-a"))),
            ("droplet list", lambda r, p: p.list({OWNER_LABEL: "fleet-a"})),
            ("droplet get", lambda r, p: p.status(r.plant([OWN]))),
            ("droplet get", lambda r, p: p.destroy(r.plant([OWN]))),
            ("droplet get", lambda r, p: p.stop(r.plant([OWN]))),
            ("droplet delete", lambda r, p: p.destroy(r.plant([OWN]))),
            ("droplet-action shutdown", lambda r, p: p.stop(r.plant([OWN]))),
        )
        for sub, call in cases:
            r = FakeDo(echo_env=True, fail={sub: "Error: GET https://api.digitalocean.com/v2/droplets/1: 401 Unable to authenticate you"})
            p = do.DoctlProvider(r, [REGION], (OWNER_LABEL, "fleet-a"), env=self.env)
            with self.assertRaises(ProviderError, msg=sub) as ctx:
                call(r, p)
            raw = "".join(r(argv, self.env)[2] for argv in ([["doctl", "compute"] + sub.split() + ["1", "--output", "json"]]))
            self.assertIn(TOKEN, raw, "%s: the fake CLI did not echo the token, so this case proves nothing" % sub)
            texts = [str(ctx.exception), repr(ctx.exception), repr(ctx.exception.args)]
            self.assertClean(self.visible(r, texts + [repr(p)]), sub)

    def test_a_runner_exception_that_quotes_the_token_is_scrubbed(self):
        def leaky(argv, env):
            raise RuntimeError("connection failed with token %s" % TOKEN)
        p = do.DoctlProvider(leaky, [REGION], (OWNER_LABEL, "fleet-a"), env=self.env)
        with self.assertRaises(ProviderError) as ctx:
            p.create(spec().with_owner("fleet-a"))
        self.assertClean(str(ctx.exception) + repr(ctx.exception), "runner exception")

    def test_anything_shaped_like_a_digitalocean_token_or_a_bearer_header_is_scrubbed_even_if_it_is_not_ours(self):
        other = "doo_v1_" + "ab" * 32
        out = do.scrub("denied for %s and Authorization: Bearer abcdef0123456789abcdef0123" % other)
        self.assertNotIn(other, out)
        self.assertNotIn("abcdef0123456789abcdef0123", out)

    def test_scrub_removes_a_secret_value_wherever_it_sits_and_never_raises(self):
        env = {"DIGITALOCEAN_ACCESS_TOKEN": "s3cr3t-value"}
        self.assertEqual("x [DIGITALOCEAN_ACCESS_TOKEN] y [DIGITALOCEAN_ACCESS_TOKEN]", do.scrub("x s3cr3t-value y s3cr3t-value", env))
        self.assertIsInstance(do.scrub(None, env), str)
        self.assertLessEqual(len(do.scrub("a" * 5000)), 300)

    def test_the_sentinel_check_can_fail(self):
        """The control: a provider that DOES leak is caught by assertClean, so a green run above means something."""
        r = FakeDo()
        r.calls.append((["doctl", "compute", "droplet", "create", "x", "--access-token", TOKEN], {}))
        with self.assertRaises(AssertionError):
            self.assertClean(self.visible(r, []), "control")

    def test_the_fake_itself_refuses_a_token_in_argv(self):
        with self.assertRaises(AssertionError):
            FakeDo()(["doctl", "compute", "droplet", "list", "--access-token", TOKEN, "--output", "json"], {})


class DoctlRunner(unittest.TestCase):
    """The one module that starts a process. subprocess is replaced here, so no `doctl` is ever run."""

    def test_only_doctl_compute_commands_run_and_never_one_that_names_the_token(self):
        from galaxybrain.cloud import runner
        for bad in ([], ["aws", "ec2"], ["doctl"], ["doctl", "auth", "init"], ["sh", "-c", "doctl compute x"]):
            with self.assertRaises(ValueError, msg=bad):
                runner.doctl_runner(bad, {})
        for bad in (["doctl", "compute", "droplet", "list", "--access-token", TOKEN], ["doctl", "compute", "droplet", "list", "-t", TOKEN],
                    ["doctl", "compute", "droplet", "list", "--access-token=" + TOKEN]):
            with self.assertRaises(ValueError, msg=bad):
                runner.doctl_runner(bad, {})

    def test_it_runs_with_no_shell_no_stdin_a_timeout_and_the_given_env(self):
        from unittest import mock
        from galaxybrain.cloud import runner
        seen = {}

        def fake_run(argv, **kw):
            seen.update(argv=argv, **kw)
            return mock.Mock(returncode=0, stdout=b"[]", stderr=b"")
        with mock.patch.object(runner.subprocess, "run", fake_run):
            rc, out, err = runner.doctl_runner(["doctl", "compute", "droplet", "list", "--output", "json"], {"DIGITALOCEAN_ACCESS_TOKEN": TOKEN})
        self.assertEqual((0, "[]", ""), (rc, out, err))
        self.assertEqual({"DIGITALOCEAN_ACCESS_TOKEN": TOKEN}, seen["env"])
        self.assertNotIn("shell", seen)
        self.assertEqual(runner.subprocess.DEVNULL, seen["stdin"])
        self.assertEqual(runner.TIMEOUT_S, seen["timeout"])

    def test_a_missing_binary_or_a_timeout_is_a_result_not_a_crash(self):
        from unittest import mock
        from galaxybrain.cloud import runner

        def missing(argv, **kw):
            raise FileNotFoundError(2, "No such file or directory")

        def slow(argv, **kw):
            raise runner.subprocess.TimeoutExpired(argv, 1)
        argv = ["doctl", "compute", "droplet", "list"]
        with mock.patch.object(runner.subprocess, "run", missing):
            self.assertEqual(127, runner.doctl_runner(argv, {})[0])
        with mock.patch.object(runner.subprocess, "run", slow):
            self.assertEqual(124, runner.doctl_runner(argv, {})[0])
        with mock.patch.object(runner.subprocess, "run", missing):             # the aws runner shares the same start and keeps working
            self.assertEqual(127, runner.aws_runner(["aws", "ec2", "x"], {})[0])


if __name__ == "__main__":
    unittest.main()
