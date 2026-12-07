"""`gb cloud` (galaxybrain/cloud/cli.py), its files (config.py) and the cloud-init it renders (cloudinit.py): DEFAULT OFF, no provider call without the switch, the
budget and --yes, the ledger persisted between invocations, no credential in any output, and the one module that starts a process reached only after every check passed.

NO TEST HERE CAN MAKE A REAL CALL: the CLI is given a provider factory that returns the adapter wired to tests/fake_aws.py.
"""
import io
import json
import os
import stat
import sys
import tempfile
import unittest

from galaxybrain.cloud import cli, cloudinit, config
from galaxybrain.cloud.aws import AwsCliProvider

try:
    from .fake_aws import FakeAws
    from .test_cloud_aws import SENTINELS
    from . import test_cloud_join as _tj
except ImportError:                            # pragma: no cover - `discover -s tests`, where the package is not known
    from fake_aws import FakeAws
    from test_cloud_aws import SENTINELS
    import test_cloud_join as _tj

SHA = "a" * 40
CFG = {"provider": "aws", "owner_tag": "gb=testbox", "region": "us-east-1", "image": "ami-0123456789abcdef0",
       "repo_url": "https://example.test/org/galaxy-brain.git", "ref": SHA,
       "cap_usd": 0.05, "window_hours": 24, "max_instances": 2, "max_ttl_hours": 2, "allowed_types": ["t3.micro", "t3.small"]}
UP = ("create", "--type", "t3.micro", "--ttl-hours", "1", "--yes")


class Rig(object):
    def __init__(self, test, cfg=None, env=None, echo=False, **over):
        self.dir = tempfile.mkdtemp(prefix="gb-cloud-test-")
        test.addCleanup(self._rm)
        self.clock = [1000.0]
        self.runner = FakeAws(echo_env=echo)
        self.factory_calls = 0
        self.env = dict(env or {})
        self.install_sh = os.path.join(self.dir, "install.sh")
        with open(self.install_sh, "wb") as f:
            f.write(b"#!/bin/sh\necho install\n")
        self.console = ""
        if cfg is not False:
            self.write(config.CONFIG, json.dumps(dict(CFG, **over) if cfg is None else cfg))

    def _rm(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, name, text, mode=0o600):
        p = os.path.join(self.dir, name)
        if os.path.lexists(p):
            os.unlink(p)
        with open(p, "w") as f:
            f.write(text)
        os.chmod(p, mode)
        return p

    def factory(self, cfg, env):
        self.factory_calls += 1
        return AwsCliProvider(self.runner, [cfg["region"]], config.owner_of(cfg), env=env)

    def run(self, *argv):
        out, err = [], []
        rc = cli.main(list(argv), state=self.dir, env=self.env, provider_factory=self.factory, clock=lambda: self.clock[0],
                      out=out.append, err=err.append, sleep=self.sleep, install_sh=self.install_sh)
        return rc, "\n".join(out), "\n".join(err)

    def sleep(self, secs):
        """What time passing does to a build machine: it prints its READY line (a real one reports the sha of the install.sh it ran)."""
        self.clock[0] += secs
        for iid in list(self.runner.instances):
            self.runner.consoles[iid] = self.console

    def cli_calls(self, sub):
        return [c for c in self.runner.calls if c[0][2] == sub]


class DefaultOff(unittest.TestCase):

    def test_every_subcommand_refuses_without_cloud_json_and_calls_nothing(self):
        r = Rig(self, cfg=False)
        for argv in (("price", "--type", "t3.micro", "--ttl-hours", "1"), UP, ("list",), ("images",), ("build-image", "--type", "t3.micro", "--ttl-hours", "1", "--yes"), ("destroy", "us-east-1:i-0123456789abcdef0"), ("reap",), ("kill", "--yes"), ("reset",)):
            rc, out, err = r.run(*argv)
            self.assertEqual(2, rc, argv)
            self.assertIn(config.CONFIG, err)
            self.assertIn("nothing was called", err)
        self.assertEqual(0, r.factory_calls)
        self.assertEqual([], r.runner.calls)

    def test_the_process_starting_module_is_not_imported_when_it_refuses(self):
        sys.modules.pop("galaxybrain.cloud.runner", None)
        Rig(self, cfg=False).run("list")
        Rig(self).run("price", "--type", "t3.micro", "--ttl-hours", "1")
        self.assertNotIn("galaxybrain.cloud.runner", sys.modules)

    def test_only_runner_py_imports_subprocess_in_the_cloud_package(self):
        pkg = os.path.dirname(cli.__file__)
        for name in sorted(os.listdir(pkg)):
            if name.endswith(".py"):
                text = open(os.path.join(pkg, name), encoding="utf-8").read()
                self.assertEqual(name == "runner.py", "import subprocess" in text, name)

    def test_a_missing_field_is_a_refusal_that_names_it_and_there_are_no_built_in_values(self):
        for key in config.required_for("aws"):
            r = Rig(self, cfg={k: v for k, v in CFG.items() if k != key})
            rc, _, err = r.run("list")
            self.assertEqual(2, rc, key)
            self.assertIn(repr(key), err)
            self.assertEqual(0, r.factory_calls)

    def test_an_unsafe_cloud_json_is_refused(self):
        r = Rig(self)
        os.chmod(os.path.join(r.dir, config.CONFIG), 0o666)
        rc, _, err = r.run("list")
        self.assertEqual(2, rc)
        self.assertIn("writable by group or other", err)
        r = Rig(self)
        os.unlink(os.path.join(r.dir, config.CONFIG))
        os.symlink(r.write("real", json.dumps(CFG)), os.path.join(r.dir, config.CONFIG))
        self.assertEqual(2, r.run("list")[0])
        self.assertEqual(0, r.factory_calls)

    def test_malformed_values_are_refused(self):
        for over in ({"provider": "gcp"}, {"extra": 1}, {"region": "x"}, {"cap_usd": 0}, {"window_hours": 0}, {"max_ttl_hours": True}, {"max_instances": 0},
                     {"allowed_types": []}, {"allowed_types": "t3.micro"}, {"owner_tag": "gb"}, {"owner_tag": "gb=a\n"}):
            self.assertEqual(2, Rig(self, **over).run("list")[0], over)


class CreateListDestroy(unittest.TestCase):

    def test_create_without_yes_calls_nothing(self):
        r = Rig(self)
        rc, out, err = r.run("create", "--type", "t3.micro", "--ttl-hours", "1")
        self.assertEqual(2, rc)
        self.assertIn("--yes", err)
        self.assertEqual((0, []), (r.factory_calls, r.runner.calls))

    def test_type_and_ttl_have_no_default(self):
        r = Rig(self)
        for argv in (("create", "--yes"), ("create", "--type", "t3.micro", "--yes"), ("price", "--ttl-hours", "1")):
            with self.assertRaises(SystemExit):
                r.run(*argv)
        self.assertEqual([], r.runner.calls)

    def test_create_makes_one_owned_machine_with_the_ttl_first_in_the_user_data_and_saves_the_ledger(self):
        r = Rig(self)
        rc, out, err = r.run("create", "--type", "t3.small", "--ttl-hours", "0.5", "--yes")
        self.assertEqual(0, rc, err)
        iid = out.split()[1]
        run = r.cli_calls("run-instances")
        self.assertEqual(1, len(run))
        argv = run[0][0]
        self.assertEqual("t3.small", argv[argv.index("--instance-type") + 1])
        ud = argv[argv.index("--user-data") + 1]
        self.assertIn(SHA, ud)
        self.assertIn("D=%d;" % (1000 + 1800), ud)
        self.assertLess(ud.index("bootcmd:"), ud.index("runcmd:"), "armed in bootcmd, which runs before any package module or runcmd")
        self.assertLess(ud.index("shutdown -h"), ud.index("runcmd:"))
        self.assertNotIn("package_update", ud)
        self.assertNotIn("packages:", ud)
        self.assertLess(ud.index("shutdown -h"), ud.index("git clone"))
        self.assertNotIn("password", ud.lower())
        path = os.path.join(r.dir, config.LEDGER)
        self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode))
        self.assertIn(iid, json.load(open(path))["live"])
        joined = " ".join(argv)
        self.assertIn('{"Key":"gb","Value":"testbox"}', joined, "the owner tag comes from cloud.json")
        self.assertIn('"Key":"gb-expires"', joined, "the expiry is stamped in the same --tag-specifications")

    def test_a_type_off_allowed_types_a_ttl_over_the_ceiling_and_the_count_are_each_refused_with_zero_create_calls(self):
        r = Rig(self)
        for argv in (("create", "--type", "p4d.24xlarge", "--ttl-hours", "1", "--yes"), ("create", "--type", "t3.micro", "--ttl-hours", "3", "--yes")):
            self.assertEqual(1, r.run(*argv)[0], argv)
        self.assertEqual(0, r.run(*UP)[0])
        self.assertEqual(0, r.run(*UP)[0])
        rc, _, err = r.run(*UP)
        self.assertEqual(1, rc)
        self.assertEqual(2, len(r.cli_calls("run-instances")))

    def test_the_count_comes_from_the_providers_listing_even_when_the_ledger_is_lost(self):
        r = Rig(self, max_instances=1)
        self.assertEqual(0, r.run(*UP)[0])
        os.unlink(os.path.join(r.dir, config.LEDGER))
        self.assertEqual(1, r.run(*UP)[0])
        self.assertEqual(1, len(r.cli_calls("run-instances")))

    def test_the_cap_refuses_before_the_cli_is_called_and_exits_1(self):
        r = Rig(self, cap_usd=0.005)
        rc, out, err = r.run(*UP)
        self.assertEqual(1, rc)
        self.assertIn("cap", err)
        self.assertEqual([], r.cli_calls("run-instances"))

    def test_the_window_lets_old_spend_age_out(self):
        r = Rig(self, cap_usd=0.0105, window_hours=2)
        self.assertEqual(0, r.run(*UP)[0])
        r.clock[0] += 3601
        self.assertEqual(0, r.run("reap")[0])
        self.assertEqual(1, r.run(*UP)[0], "inside the window the spend still counts")
        r.clock[0] += 3 * 3600
        self.assertEqual(0, r.run(*UP)[0], "outside it the spend has aged out")

    def test_price_reports_the_numbers_calls_nothing_and_create_matches_them(self):
        r = Rig(self)
        rc, out, _ = r.run("price", "--type", "t3.micro", "--ttl-hours", "1", "--json")
        info = json.loads(out)
        self.assertEqual(0, rc)
        self.assertAlmostEqual(0.0104, info["reserves_usd"], places=4)
        self.assertEqual(0.05, info["cap_usd"])
        self.assertEqual([], r.runner.calls)
        self.assertEqual(1, r.run("price", "--type", "nope", "--ttl-hours", "1")[0])

    def test_list_shows_what_the_provider_says_carries_the_tag_and_not_a_foreign_machine(self):
        r = Rig(self)
        iid = r.run(*UP)[1].split()[1]
        foreign = "i-0000000000000dead"
        r.runner.instances[foreign] = {"State": {"Name": "running"}, "Tags": [{"Key": "Name", "Value": "x"}], "InstanceType": "t3.micro",
                                       "region": "us-east-1", "InstanceId": foreign}
        rc, out, _ = r.run("list", "--json")
        self.assertEqual([iid], [m["id"] for m in json.loads(out)])

    def test_destroy_refuses_a_machine_without_the_tag_and_terminates_nothing(self):
        r = Rig(self)
        foreign = "i-0000000000000dead"
        r.runner.instances[foreign] = {"State": {"Name": "running"}, "Tags": [{"Key": "Name", "Value": "x"}], "InstanceType": "t3.micro",
                                       "region": "us-east-1", "InstanceId": foreign}
        rc, _, err = r.run("destroy", "us-east-1:" + foreign)
        self.assertEqual(1, rc)
        self.assertEqual([], r.cli_calls("terminate-instances"))
        self.assertEqual("running", r.runner.instances[foreign]["State"]["Name"])

    def test_destroy_reap_and_the_ttl(self):
        r = Rig(self)
        a = r.run("create", "--type", "t3.micro", "--ttl-hours", "0.25", "--yes")[1].split()[1]
        b = r.run(*UP)[1].split()[1]
        r.clock[0] += 901
        rc, out, _ = r.run("reap")
        self.assertEqual(0, rc)
        self.assertIn(a, out)
        self.assertNotIn(b, out)
        self.assertEqual(0, r.run("destroy", b)[0])
        self.assertEqual({}, json.load(open(os.path.join(r.dir, config.LEDGER)))["live"])

    def test_kill_needs_yes_then_destroys_what_the_provider_lists_and_blocks_new_creates_until_reset(self):
        r = Rig(self)
        r.run(*UP)
        r.run(*UP)
        foreign = "i-0000000000000dead"
        r.runner.instances[foreign] = {"State": {"Name": "running"}, "Tags": [{"Key": "Name", "Value": "x"}], "InstanceType": "t3.micro",
                                       "region": "us-east-1", "InstanceId": foreign}
        self.assertEqual(2, r.run("kill")[0])
        self.assertEqual([], r.cli_calls("terminate-instances"))
        rc, out, _ = r.run("kill", "--yes")
        self.assertEqual(0, rc)
        self.assertEqual("running", r.runner.instances[foreign]["State"]["Name"], "a machine the fleet does not own is never touched")
        rc, _, err = r.run(*UP)
        self.assertEqual(1, rc)
        self.assertIn("kill switch", err)
        self.assertEqual(0, r.run("reset")[0])
        self.assertEqual(0, r.run(*UP)[0])


class Images(unittest.TestCase):

    def ready(self, r, install=None):
        from galaxybrain.cloud import images
        r.console = None            # set per build below: the READY line carries the nonce, which is random, so the sleep hook reads it from the user-data
        sha = install or images.install_sha(r.install_sh)
        import re

        def sleep(secs, r=r, sha=sha):
            r.clock[0] += secs
            for iid, inst in r.runner.instances.items():
                m = re.search(r"GB-IMAGE-READY ([0-9a-f]{32}) ", r.userdata.get(iid, ""))
                if m:
                    r.runner.consoles[iid] = "GB-IMAGE-READY %s %s" % (m.group(1), sha)
        r.sleep = sleep
        r.userdata = {}
        real = r.runner.__call__

        def spy(argv, env, real=real):
            out = real(argv, env)
            if argv[2] == "run-instances":
                iid = json.loads(out[1])["Instances"][0]["InstanceId"]
                r.userdata[iid] = argv[argv.index("--user-data") + 1]
            return out
        r.runner_call = spy
        r.factory = lambda cfg, env: (setattr(r, "factory_calls", r.factory_calls + 1), AwsCliProvider(spy, [cfg["region"]], config.owner_of(cfg), env=env))[1]

    BUILD = ("build-image", "--type", "t3.micro", "--ttl-hours", "1", "--yes")

    def test_build_image_needs_claude_code_version_and_yes_and_calls_nothing_without_them(self):
        r = Rig(self)
        rc, _, err = r.run(*self.BUILD)
        self.assertEqual(2, rc)
        self.assertIn("claude_code_version", err)
        r = Rig(self, claude_code_version="1.2.3", cap_usd=5)
        rc, _, err = r.run("build-image", "--type", "t3.micro", "--ttl-hours", "1")
        self.assertEqual(2, rc)
        self.assertIn("--yes", err)
        self.assertIn("0.40", err, "the recurring cost is said before it is incurred")
        self.assertEqual((0, []), (r.factory_calls, r.runner.calls))

    def test_build_image_makes_one_private_tagged_image_destroys_the_build_machine_and_says_what_it_costs(self):
        r = Rig(self, claude_code_version="1.2.3", cap_usd=5)
        self.ready(r)
        rc, out, err = r.run(*self.BUILD)
        self.assertEqual(0, rc, err)
        self.assertIn("0.40", out)
        self.assertEqual(1, len(r.cli_calls("create-image")))
        self.assertEqual([], [c for c in r.runner.calls if "modify-image-attribute" in " ".join(c[0])])
        self.assertEqual("terminated", list(r.runner.instances.values())[0]["State"]["Name"])
        rc, out, _ = r.run("images", "--json")
        rows = json.loads(out)
        self.assertEqual(1, len(rows))
        self.assertTrue(rows[0]["matches_today"])

    def test_a_failing_check_makes_no_image_and_exits_1(self):
        r = Rig(self, claude_code_version="1.2.3", cap_usd=5)
        self.ready(r)
        r.sleep = lambda secs, r=r: [r.runner.consoles.__setitem__(i, "GB-IMAGE-FAILED " + __import__("re").search(r"GB-IMAGE-READY ([0-9a-f]{32}) ", r.userdata.get(i, "")).group(1))
                                     for i in r.runner.instances if r.userdata.get(i)]
        rc, out, err = r.run(*self.BUILD)
        self.assertEqual(1, rc)
        self.assertEqual([], r.cli_calls("create-image"))
        self.assertEqual("terminated", list(r.runner.instances.values())[0]["State"]["Name"])

    def test_the_cap_counts_snapshot_storage_so_a_small_cap_refuses_a_build_and_a_second_machine_alongside_images(self):
        r = Rig(self, claude_code_version="1.2.3", cap_usd=0.5)
        self.ready(r)
        self.assertEqual(0, r.run(*self.BUILD)[0])                   # 0.0104 + a month of storage (0.40) fits under 0.5
        r.runner.calls[:] = []
        rc, out, err = r.run(*self.BUILD)                              # a second image would be 0.40 more
        self.assertEqual(1, rc)
        self.assertIn("cap", err)
        self.assertEqual([], r.cli_calls("run-instances"), "refused before any machine was started")
        rc, out, err = r.run(*UP)
        self.assertEqual(0, rc, "an ordinary machine still fits: 0.40 of storage + 0.0104")

    def test_create_launches_from_the_matching_image_and_says_so(self):
        r = Rig(self, claude_code_version="1.2.3", cap_usd=5)
        self.ready(r)
        self.assertEqual(0, r.run(*self.BUILD)[0])
        r.runner.calls[:] = []
        rc, out, err = r.run(*UP)
        self.assertEqual(0, rc, err)
        self.assertIn("from testbox image", out)
        run = r.cli_calls("run-instances")[0][0]
        self.assertTrue(run[run.index("--image-id") + 1].startswith("ami-0000"), run)
        ud = run[run.index("--user-data") + 1]
        self.assertRegex(ud, r"D=\d+;")
        self.assertNotIn("git clone", ud, "an image already holds Galaxy Brain")
        self.assertNotIn("install.sh", ud)

    def test_create_says_when_the_image_is_from_an_older_ref_than_the_pinned_one(self):
        r = Rig(self, claude_code_version="1.2.3", cap_usd=5)
        self.ready(r)
        self.assertEqual(0, r.run(*self.BUILD)[0])
        rc, out, _ = r.run(*UP)
        self.assertNotIn("NOT today's pinned ref", out)
        for img in r.runner.images.values():
            img["Tags"] = [t if t["Key"] != "gb-commit" else {"Key": "gb-commit", "Value": "9" * 40} for t in img["Tags"]]
        rc, out, _ = r.run(*UP)
        self.assertEqual(0, rc)
        self.assertIn("NOT today's pinned ref", out)
        self.assertIn("build-image", out)

    def test_create_falls_back_to_cloud_init_and_says_so_when_no_image_matches_todays_install_sh(self):
        r = Rig(self, claude_code_version="1.2.3", cap_usd=5)
        self.ready(r, install="e" * 64)                      # the image was built with a DIFFERENT install.sh
        self.assertEqual(0, r.run(*self.BUILD)[0])
        r.runner.calls[:] = []
        rc, out, err = r.run(*UP)
        self.assertEqual(0, rc, err)
        self.assertIn("by cloud-init", out)
        self.assertIn("no testbox image matches", out)
        run = r.cli_calls("run-instances")[0][0]
        self.assertEqual("ami-0123456789abcdef0", run[run.index("--image-id") + 1])
        self.assertIn("git clone", run[run.index("--user-data") + 1])

    def test_create_falls_back_when_there_is_no_image_at_all_or_install_sh_is_missing(self):
        r = Rig(self)
        rc, out, _ = r.run(*UP)
        self.assertIn("by cloud-init", out)
        os.unlink(r.install_sh)
        rc, out, _ = r.run(*UP)
        self.assertIn("install.sh was not found", out)

    def test_a_public_image_makes_create_refuse_rather_than_use_it(self):
        r = Rig(self, claude_code_version="1.2.3", cap_usd=5)
        self.ready(r)
        self.assertEqual(0, r.run(*self.BUILD)[0])
        for img in r.runner.images.values():
            img["Public"] = True
        r.runner.calls[:] = []
        rc, out, err = r.run(*UP)
        self.assertEqual(1, rc)
        self.assertIn("PUBLIC", err)
        self.assertEqual([], r.cli_calls("run-instances"), "nothing was started from, or alongside, a public image")


class Joined(unittest.TestCase):
    """`create --join` and the revoke-first destroy, reap and kill: the conductor side is the real transport code in the rig's state home; the machine is the scripted FakeBox from
    tests/test_cloud_join.py; the cloud is FakeAws. Nothing starts a process."""

    JOIN = {"enabled": True, "ssh_user": "ubuntu", "ssh_key": "/keys/operator", "gb_port": 8765, "local_port": 18765}
    CREATE = ("create", "--type", "t3.micro", "--ttl-hours", "1", "--yes", "--join", "--name", "box-1")

    def rig(self, join=True, box=None, **over):
        import galaxybrain
        tj = _tj
        r = Rig(self, cap_usd=5, **dict(({"join": join if isinstance(join, dict) else dict(self.JOIN)} if join else {}), **over))
        saved = galaxybrain.redirect_state(r.dir)
        self.addCleanup(galaxybrain.restore_env, saved)
        r.order, r.ssh_made, r.tj, r.wrap = [], [], tj, None
        r.box = box or tj.FakeBox()
        real_down = r.box.tunnel_down
        r.box.tunnel_down = lambda *a, **k: (r.order.append("tunnel_down"), real_down(*a, **k))[1]
        r.conductor = tj.join.Conductor("conductor-1", tj.OWN_FP)

        def spy(argv, env):
            if argv[2] == "terminate-instances":
                r.order.append("terminate")
            out = (r.wrap or r.runner)(argv, env)
            if argv[2] == "run-instances":                 # a machine has printed its host keys by the time anyone looks
                iid = json.loads(out[1])["Instances"][0]["InstanceId"]
                r.runner.consoles[iid] = "-----BEGIN SSH HOST KEY KEYS-----\n%s root@box\n-----END SSH HOST KEY KEYS-----\n" % tj.KEY
            return out
        r.factory = lambda cfg, env: (setattr(r, "factory_calls", r.factory_calls + 1), AwsCliProvider(spy, [cfg["region"]], config.owner_of(cfg), env=env))[1]
        return r

    def go(self, r, *argv):
        out, err = [], []
        rc = cli.main(list(argv), state=r.dir, env=r.env, provider_factory=r.factory, clock=lambda: r.clock[0], out=out.append, err=err.append,
                      sleep=lambda secs: r.clock.__setitem__(0, r.clock[0] + secs), install_sh=r.install_sh,
                      ssh_factory=lambda jcfg: (r.ssh_made.append(jcfg), r.box)[1], conductor=r.conductor)
        return rc, "\n".join(out), "\n".join(err)

    def state(self, r):
        from galaxybrain import labels as labels_mod, transport
        fp = r.tj.BOX_FP
        return {"admitted": fp in transport.read_admitted(), "tokens": [e for e in transport.read_peer_tokens()[0] if e["fingerprint"] == fp],
                "runners": fp in labels_mod.read_inventory(), "cred": os.path.exists(transport.peer_creds_path(fp)),
                "records": cli.join_mod.Store(r.dir).all(), "tunnels": dict(r.box.tunnels)}

    def clean(self, r):
        st = self.state(r)
        return not st["admitted"] and not st["tokens"] and not st["runners"] and not st["cred"] and not st["records"] and not st["tunnels"]

    def test_join_is_refused_without_the_join_object_a_name_or_yes_and_calls_nothing(self):
        r = self.rig(join=False)
        rc, _, err = self.go(r, *self.CREATE)
        self.assertEqual(2, rc)
        self.assertIn("join", err)
        r = self.rig()
        rc, _, err = self.go(r, "create", "--type", "t3.micro", "--ttl-hours", "1", "--yes", "--join")
        self.assertEqual(2, rc)
        self.assertIn("--name", err)
        rc, _, err = self.go(r, "create", "--type", "t3.micro", "--ttl-hours", "1", "--join", "--name", "box-1")
        self.assertEqual(2, rc)
        self.assertEqual([], r.cli_calls("run-instances"))
        r = self.rig(join={"enabled": False, "ssh_user": "ubuntu", "ssh_key": "/k", "gb_port": 1, "local_port": 2})
        self.assertEqual(2, self.go(r, *self.CREATE)[0])
        r = self.rig(join={"enabled": True, "ssh_user": "ubuntu"})
        self.assertEqual(2, self.go(r, *self.CREATE)[0])
        self.assertEqual(0, len(r.runner.calls))

    def test_create_join_starts_the_machine_named_for_the_fleet_admits_it_and_tunnels(self):
        r = self.rig()
        rc, out, err = self.go(r, *self.CREATE)
        self.assertEqual(0, rc, err)
        run = r.cli_calls("run-instances")[0][0]
        self.assertIn('{"Key":"Name","Value":"box-1"}', " ".join(run), "its cloud name is its fleet name")
        st = self.state(r)
        self.assertTrue(st["admitted"] and st["runners"] and st["cred"] and len(st["tokens"]) == 1 and len(st["tunnels"]) == 1)
        from galaxybrain import transport
        self.assertEqual("box-1", transport.read_admitted()[r.tj.BOX_FP])
        self.assertIn("joined it to this fleet as box-1", out)

    def test_a_group_with_the_gb_port_open_is_refused_and_the_machine_is_destroyed_with_nothing_admitted(self):
        r = self.rig()
        r.runner.groups["sg-00000001"] = [{"IpProtocol": "tcp", "FromPort": 8765, "ToPort": 8765, "IpRanges": [{"CidrIp": "0.0.0.0/0"}], "Ipv6Ranges": [], "UserIdGroupPairs": []}]
        rc, out, err = self.go(r, *self.CREATE)
        self.assertEqual(1, rc)
        self.assertIn("no gb port may be open", err)
        self.assertEqual([], r.box.calls, "no ssh at all")
        self.assertTrue(self.clean(r))
        self.assertEqual("terminated", list(r.runner.instances.values())[0]["State"]["Name"])

    def test_a_join_that_fails_half_way_is_rolled_back_and_the_machine_destroyed(self):
        tj = _tj
        for fail in ("gb admit", "gb peer-token create", "gb peer-token accept", "tunnel"):
            r = self.rig(box=tj.FakeBox(fail=fail))
            rc, out, err = self.go(r, *self.CREATE)
            self.assertEqual(1, rc, fail)
            self.assertIn("rolled back", err)
            self.assertTrue(self.clean(r), "%s: %r" % (fail, self.state(r)))
            self.assertEqual("terminated", list(r.runner.instances.values())[0]["State"]["Name"], fail)

    def test_join_then_destroy_reap_or_kill_leaves_no_runners_line_no_credential_and_no_tunnel_and_revokes_first(self):
        for verb in ("destroy", "reap", "kill"):
            r = self.rig()
            rc, out, err = self.go(r, *self.CREATE)
            self.assertEqual(0, rc, err)
            iid = list(json.load(open(os.path.join(r.dir, config.LEDGER)))["live"])[0]
            if verb == "destroy":
                rc, out, err = self.go(r, "destroy", iid)
            elif verb == "reap":
                r.clock[0] += 3601
                rc, out, err = self.go(r, "reap")
            else:
                rc, out, err = self.go(r, "kill", "--yes")
            self.assertEqual(0, rc, "%s: %s" % (verb, err))
            self.assertTrue(self.clean(r), "%s: %r" % (verb, self.state(r)))
            self.assertLess(r.order.index("tunnel_down"), r.order.index("terminate"), "%s: revoke first" % verb)

    def test_a_revoke_that_cannot_finish_still_destroys_the_machine_keeps_the_record_and_a_later_reap_finishes_it(self):
        r = self.rig()
        self.assertEqual(0, self.go(r, *self.CREATE)[0])
        iid = list(json.load(open(os.path.join(r.dir, config.LEDGER)))["live"])[0]
        real = r.conductor.revoke
        r.conductor.revoke = lambda fp, name: (_ for _ in ()).throw(OSError("disk"))
        rc, out, err = self.go(r, "destroy", iid)
        self.assertEqual(1, rc)
        self.assertIn("NOT fully revoked", err)
        self.assertEqual("terminated", list(r.runner.instances.values())[0]["State"]["Name"], "the machine is destroyed regardless")
        self.assertIn(iid, cli.join_mod.Store(r.dir).all(), "the record stays")
        r.conductor.revoke = real
        rc, out, err = self.go(r, "reap")
        self.assertEqual(0, rc, err)
        self.assertTrue(self.clean(r), self.state(r))

    def test_a_joined_machine_that_ended_by_itself_is_still_revoked_by_destroy(self):
        r = self.go_joined()
        iid = list(json.load(open(os.path.join(r.dir, config.LEDGER)))["live"])[0]
        for inst in r.runner.instances.values():
            inst["State"] = {"Name": "terminated"}                   # its own TTL self-destruct fired
        os.unlink(os.path.join(r.dir, config.LEDGER))                # and this machine's ledger has forgotten it
        rc, out, err = self.go(r, "destroy", iid)
        self.assertEqual(0, rc, err)
        self.assertTrue(self.clean(r), self.state(r))

    def go_joined(self):
        r = self.rig()
        self.assertEqual(0, self.go(r, *self.CREATE)[0])
        return r

    def test_a_provider_error_during_the_join_still_destroys_the_machine(self):
        """D2: address, host_keys and ingress run before any rollback exists; their errors are not JoinFailed, and used to leave the box billing."""
        for name in ("describe-instances", "describe-security-groups", "get-console-output"):
            r = self.rig()
            real, fired = r.runner, []

            def once(argv, env, name=name, real=real, fired=fired):
                hit = argv[2] == name and (name != "describe-instances" or "--instance-ids" in argv)
                if hit and not fired:
                    fired.append(1)                                  # ONE failure: the destroy that follows must still be able to reach the cloud
                    return 254, "", "An error occurred (UnauthorizedOperation) when calling the %s operation" % name
                return real(argv, env)
            r.wrap = once
            rc, out, err = self.go(r, *self.CREATE)
            self.assertEqual(1, rc, "%s: %s" % (name, err))
            self.assertEqual("terminated", list(r.runner.instances.values())[0]["State"]["Name"], "%s: the machine was destroyed" % name)
            self.assertTrue(self.clean(r), name)

    def test_a_conductor_that_cannot_be_built_stops_the_create_before_any_machine_exists(self):
        r = self.rig()
        r.conductor = None
        saved = cli.join_mod.local_conductor
        cli.join_mod.local_conductor = lambda: (_ for _ in ()).throw(OSError("no identity"))
        try:
            rc, out, err = self.go(r, *self.CREATE)
        finally:
            cli.join_mod.local_conductor = saved
        self.assertEqual(2, rc)
        self.assertEqual([], r.cli_calls("run-instances"), "nothing was created")

    def test_an_interrupt_during_the_join_destroys_the_machine_and_still_propagates(self):
        r = self.rig()
        real = r.box.exec
        r.box.exec = lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.go(r, *self.CREATE)
        self.assertEqual("terminated", list(r.runner.instances.values())[0]["State"]["Name"])

    def test_a_state_directory_open_to_others_refuses_the_join_before_anything_is_called(self):
        r = self.rig()
        os.chmod(r.dir, 0o755)
        rc, out, err = self.go(r, *self.CREATE)
        self.assertEqual(2, rc)
        self.assertIn("group or other", err)
        self.assertEqual([], r.runner.calls)

    def test_a_clone_that_reports_a_known_fingerprint_is_refused_destroyed_and_the_real_node_survives(self):
        from galaxybrain import labels as labels_mod, transport
        r = self.rig()
        transport.admit(r.tj.BOX_FP, "real-node")
        transport.add_inventory_line(r.tj.BOX_FP, "real-node", "os=linux", labels_mod.inventory_path())
        digest = transport.create_peer_cred(r.tj.BOX_FP)
        rc, out, err = self.go(r, *self.CREATE)
        self.assertEqual(1, rc)
        self.assertIn("already knows", err)
        self.assertEqual("terminated", list(r.runner.instances.values())[0]["State"]["Name"])
        self.assertEqual("real-node", transport.read_admitted()[r.tj.BOX_FP], "the real node is still admitted, under its own name")
        self.assertIn(r.tj.BOX_FP, labels_mod.read_inventory())
        self.assertTrue(os.path.exists(transport.peer_creds_path(r.tj.BOX_FP)))
        self.assertEqual({}, cli.join_mod.Store(r.dir).all())

    def test_a_ledger_write_that_fails_after_the_machine_exists_destroys_it(self):
        """(4) save_ledger used to sit between create and the try: a disk error there left the machine billing."""
        for joined in (False, True):
            r = self.rig(join=joined)
            real = config.save_ledger
            calls = []

            def failing(state, ledger, real=real, calls=calls):
                calls.append(1)
                if len(calls) == 1:
                    raise OSError("disk full")
                return real(state, ledger)
            config.save_ledger = failing
            try:
                argv = self.CREATE if joined else ("create", "--type", "t3.micro", "--ttl-hours", "1", "--yes")
                rc, out, err = self.go(r, *argv)
            finally:
                config.save_ledger = real
            self.assertEqual(1, rc, err)
            self.assertEqual("terminated", list(r.runner.instances.values())[0]["State"]["Name"], "joined=%s: the machine was destroyed" % joined)
            self.assertIn("was destroyed", err)

    def test_the_failure_message_says_one_true_thing_about_the_machine(self):
        """(5) it printed 'was NOT destroyed' and then 'was destroyed'."""
        tj = _tj
        r = self.rig(box=tj.FakeBox(fail="gb admit"))
        rc, out, err = self.go(r, *self.CREATE)
        self.assertEqual(1, rc)
        self.assertIn("was destroyed", err)
        self.assertNotIn("NOT destroyed", err)
        r = self.rig(box=tj.FakeBox(fail="gb admit"))
        r.runner.fail["terminate-instances"] = "UnauthorizedOperation"
        rc, out, err = self.go(r, *self.CREATE)
        self.assertEqual(1, rc)
        self.assertIn("was NOT destroyed", err)
        self.assertNotIn("was destroyed", err.replace("was NOT destroyed", ""))
        self.assertIn("gb cloud destroy", err)

    def test_with_no_join_record_no_ssh_is_built_and_the_ssh_module_is_not_imported(self):
        r = self.rig(join=False)
        self.assertEqual(0, self.go(r, "create", "--type", "t3.micro", "--ttl-hours", "1", "--yes")[0])
        iid = list(json.load(open(os.path.join(r.dir, config.LEDGER)))["live"])[0]
        self.assertEqual(0, self.go(r, "destroy", iid)[0])
        self.assertEqual([], r.ssh_made)


class NoCredentialInAnyOutput(unittest.TestCase):

    def test_with_sentinel_credentials_and_a_cli_that_echoes_its_environment(self):
        env = dict(SENTINELS, PATH="/usr/bin")
        r = Rig(self, env=env, echo=True)
        seen = []
        for argv in (("list",), ("price", "--type", "t3.micro", "--ttl-hours", "1"), UP, ("reap",), ("kill", "--yes"), ("reset",)):
            rc, out, err = r.run(*argv)
            seen += [out, err]
        r.runner.fail["run-instances"] = "AuthFailure"
        rc, out, err = r.run("reset")[0], "", ""
        rc, out, err = r.run(*UP)
        seen += [out, err]
        argvs = " ".join(a for c in r.runner.calls for a in c[0])
        visible = "\n".join(seen) + argvs + open(os.path.join(r.dir, config.LEDGER)).read()
        for name, secret in SENTINELS.items():
            self.assertNotIn(secret, visible, name)


class CloudInit(unittest.TestCase):

    def test_renders_a_pinned_unattended_bootstrap_with_a_self_destruct(self):
        t = cloudinit.render(CFG["repo_url"], SHA, 1800000090)
        self.assertTrue(t.startswith("#cloud-config\n"))
        self.assertIn("D=1800000090;", t)
        self.assertIn("git checkout --quiet " + SHA, t)
        self.assertIn("sh install.sh", t)
        self.assertNotIn("gb admit ", t.split("\n", 2)[2])           # it never admits: the only mention is the header comment

    def test_every_value_is_validated_so_none_can_carry_a_command(self):
        bad = [dict(repo_url="http://x.test/a/b"), dict(repo_url="https://x.test/a/b;rm -rf /"), dict(repo_url="https://x.test/a b"),
               dict(ref="main"), dict(ref=SHA[:-1]), dict(ref=SHA + "\n"), dict(deadline=0), dict(deadline=True), dict(user="root; id"),
               dict(install_args="$(id)"), dict(install_args="a\nb"), dict(install_args="`x`")]
        for kw in bad:
            args = dict(repo_url=CFG["repo_url"], ref=SHA, deadline=1800000060)
            args.update(kw)
            with self.assertRaises(cloudinit.CloudInitError, msg=repr(kw)):
                cloudinit.render(**args)

    def test_text_that_looks_like_a_secret_or_is_too_big_is_refused(self):
        for text in ("x AKIAABCDEFGHIJKLMNOP y", "aws_secret_access_key = abc", "password: hunter2", "-----BEGIN RSA PRIVATE KEY-----", "api_key=1"):
            with self.assertRaises(cloudinit.CloudInitError, msg=text):
                cloudinit.check(text)
        with self.assertRaises(cloudinit.CloudInitError):
            cloudinit.check("a" * (cloudinit.MAX_BYTES + 1))
        self.assertEqual("fine", cloudinit.check("fine"))


if __name__ == "__main__":
    unittest.main()
