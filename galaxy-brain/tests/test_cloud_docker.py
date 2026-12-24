"""The docker provider (galaxybrain/cloud/docker.py) through an in-memory docker CLI (tests/fake_docker.py): the shared conformance tests with two documented overrides,
the exact `docker run` a lane gets, refusals before any call, ownership by label on every destructive call, destroy by full id, only "No such container" reads as gone,
`list` re-checking labels, lane labels, the runner's allowlist (`runner.docker_runner`), and that docker stays OFF unless cloud.json names it.

NO TEST IN THIS FILE CAN RUN DOCKER. Every provider is given the in-memory runner and the shim's ABSOLUTE path as its docker binary (the fake refuses any other argv[0]);
PATH starts with that shim and a tripwire `docker`/`dockerd` that fail the test if anything runs them; DOCKER_HOST points at a socket that cannot exist. The module
under test imports no process, socket or HTTP module (checked below), and the runner's own tests replace subprocess.run.
"""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from galaxybrain.cloud import cli, config, docker as dk, runner
from galaxybrain.cloud.budget import Budget, Governor
from galaxybrain.cloud.provider import GONE, OWNER_LABEL, RUNNING, NotOwned, ProviderError, Spec

try:                                           # run as `tests.test_cloud_docker` or by `discover -s tests`, where the package is not known
    from .fake_docker import DEAD_DOCKER_HOST, FakeDocker, docker_guard
    from .test_cloud_conformance import MachineOpsConformance, ProviderConformance
except ImportError:                            # pragma: no cover - the discover layout
    from fake_docker import DEAD_DOCKER_HOST, FakeDocker, docker_guard
    from test_cloud_conformance import MachineOpsConformance, ProviderConformance

HOST = "lanehost"
IMAGE = "gb-runner:" + "ab" * 20


def spec(**kw):
    base = dict(size="lane.small", region=HOST, image=IMAGE, ttl_s=3600, labels={"role": "testbox"})
    base.update(kw)
    return Spec(**base)


class Guarded(object):
    """setUp for every docker test: the guard, the fake, and a provider that can reach nothing else."""

    def make(self, check=runner.check_docker_argv, **kw):
        self.shim = docker_guard(self)
        self.runner = FakeDocker(self.shim, check=check)
        self.image_id = self.runner.add_image(IMAGE)
        return dk.DockerProvider(self.runner, [HOST], (OWNER_LABEL, "fleet-a"), env={"DOCKER_HOST": DEAD_DOCKER_HOST},
                                 docker=self.shim, clock=lambda: 1000.0, **kw)


class DockerConformance(Guarded, ProviderConformance, MachineOpsConformance, unittest.TestCase):
    """Everything an adapter promises, with two DOCUMENTED overrides (the mixin is not loosened): a lane costs nothing beyond its host, so its price is 0.0 rather
    than > 0; and a lane has no console, so console_output refuses."""
    SIZE = "lane.small"
    REGION = HOST
    IMAGE = IMAGE

    def setUp(self):
        self.provider = self.make()
        self.provider.owner = (OWNER_LABEL, self.FLEET)

    def foreign(self):
        return self.runner.plant({"web": "prod"})

    def other_fleet(self):
        return self.runner.plant({OWNER_LABEL: "fleet-b", "role": "testbox"})

    def set_console(self, iid, text):
        pass

    def test_price_is_a_static_lookup_and_refuses_an_unknown_size(self):
        """Overridden: a lane is priced at 0.0 (the host is what costs), so the cap counts it but never refuses it on price."""
        for size in ("lane.small", "lane.medium"):
            self.assertEqual(0.0, self.provider.price(self.spec(size=size)))
        with self.assertRaises(ProviderError):
            self.provider.price(self.spec(size="no-such-size"))
        self.assertEqual([], self.runner.calls)

    def test_the_console_is_readable_for_an_owned_machine_only_and_is_bounded(self):
        """Overridden: a lane has no console; the provider says so rather than pretend, and makes no images."""
        iid = self.provider.create(self.spec().with_owner(self.FLEET))
        with self.assertRaises(ProviderError) as ctx:
            self.provider.console_output(iid)
        self.assertIn("no console", str(ctx.exception))
        self.assertFalse(dk.DockerProvider.supports_images)
        with self.assertRaises(ProviderError):
            self.provider.create_image(iid, "x", {OWNER_LABEL: self.FLEET})


class TheLaneRunCommand(Guarded, unittest.TestCase):

    def setUp(self):
        self.p = self.make()

    def run_argv(self, size="lane.small"):
        self.p.create(spec(size=size, labels={"role": "testbox", "gb-expires": "5000"}).with_owner("fleet-a"))
        runs = [c[0] for c in self.runner.calls if c[0][1] == "run"]
        self.assertEqual(1, len(runs))
        return runs[0]

    def test_a_lane_gets_exactly_the_isolation_flags(self):
        argv = self.run_argv()
        name = argv[argv.index("--name") + 1]
        self.assertRegex(name, r"\Agb-lane-[0-9a-f]{10}\Z")
        expected = [self.shim, "run", "-d", "--name", name, "--pull", "never",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=256m",
                    "--cpus", "0.5", "--memory", "1g", "--memory-swap", "1g", "--pids-limit", "256",
                    "--user", "10001:10001", "--network", "none",
                    "--mount", "type=volume,target=/work", "--workdir", "/work",
                    "--label", "%s=fleet-a" % OWNER_LABEL, "--label", "gb-expires=5000", "--label", "gb-lane-size=lane.small", "--label", "role=testbox",
                    self.image_id, "5000"]
        self.assertEqual(expected, argv)

    def test_a_lane_has_no_network_and_publishes_no_port(self):
        argv = self.run_argv()
        self.assertEqual(["none"], [argv[i + 1] for i, a in enumerate(argv) if a == "--network"])
        for banned in ("-p", "--publish", "-P", "--publish-all", "--net"):
            self.assertNotIn(banned, argv, banned)
        self.assertFalse([a for a in argv if a.startswith(("-p", "--publish", "--network=", "--net="))])
        self.assertFalse(hasattr(dk, "LANE_PORT"), "no lane kind publishes a port")

    def test_the_lane_starts_from_the_image_id_the_tag_resolved_to_never_the_tag(self):
        argv = self.run_argv()
        self.assertRegex(self.image_id, r"\Asha256:[0-9a-f]{64}\Z")
        self.assertEqual(self.image_id, argv[-2])
        self.assertNotIn(IMAGE, argv)
        calls = [c[0] for c in self.runner.calls]
        self.assertEqual([self.shim, "inspect", "--type", "image", IMAGE], calls[0], "the tag is resolved first, by a call the runner allows")
        self.assertEqual("run", calls[1][1])
        runner.check_docker_argv(calls[0])

    def test_run_argv_refuses_a_tag(self):
        for bad in (IMAGE, "sha256:" + "a" * 63, "sha256:" + "A" * 64, "a" * 64, "", None):
            with self.assertRaises(ValueError, msg=bad):
                dk.run_argv("docker", "gb-lane-0123456789", "lane.small", bad, {}, 5000)

    def test_the_medium_size_gets_its_own_limits(self):
        argv = self.run_argv("lane.medium")
        pairs = dict(zip(argv, argv[1:]))
        self.assertEqual(("1", "2g", "2g", "512"), (pairs["--cpus"], pairs["--memory"], pairs["--memory-swap"], pairs["--pids-limit"]))

    def test_a_lane_never_gets_env_a_bind_mount_a_socket_privileges_or_a_host_namespace(self):
        argv = self.run_argv()
        joined = " ".join(argv)
        for banned in ("-e", "--env", "--env-file", "-v", "--volume", "--volumes-from", "--privileged", "--cap-add", "-P", "--publish-all", "--pid", "--ipc",
                       "--uts", "--userns", "--device", "--net", "-u", "-p", "--publish"):
            self.assertNotIn(banned, argv, banned)
        self.assertEqual(1, argv.count("--network"))
        self.assertNotIn("docker.sock", joined)
        self.assertNotIn("bind", joined)
        self.assertNotIn("source=", joined)
        self.assertEqual(1, argv.count("--mount"))

    def test_the_cli_gets_only_the_docker_names_and_the_repr_shows_none(self):
        p = dk.DockerProvider(self.runner, [HOST], ("gb", "x"), docker=self.shim,
                              env={"DOCKER_HOST": DEAD_DOCKER_HOST, "PATH": "/usr/bin", "ANTHROPIC_API_KEY": "sentinel-key", "AWS_SECRET_ACCESS_KEY": "s"})
        self.assertEqual({"DOCKER_HOST": DEAD_DOCKER_HOST, "PATH": "/usr/bin"}, p._env)
        self.assertNotIn("sentinel-key", repr(p))
        self.assertNotIn(DEAD_DOCKER_HOST, repr(p))

    def test_the_lane_is_handed_its_deadline_and_a_direct_create_uses_now_plus_ttl(self):
        self.p.create(spec(ttl_s=600).with_owner("fleet-a"))
        self.assertEqual("1600", self.runner.calls[-1][0][-1])


class RefusedBeforeAnyCall(Guarded, unittest.TestCase):

    def assertNoCall(self, p, s, needle):
        with self.assertRaises(ProviderError) as ctx:
            p.create(s)
        self.assertIn(needle, str(ctx.exception))
        self.assertEqual([], self.runner.calls)

    def test_user_data_is_refused_before_any_call(self):
        p = self.make()
        for text in ("#cloud-config\n", " ", "x"):
            self.assertNoCall(p, spec(user_data=text).with_owner("fleet-a"), "user-data")

    def test_an_image_that_is_not_gb_runner_at_a_commit_is_refused(self):
        p = self.make()
        for bad in ("gb-runner:latest", "ubuntu:24.04", "gb-runner:" + "A" * 40, "gb-runner:" + "a" * 39, "sha256:" + "a" * 64, "other/gb-runner:" + "a" * 40,
                    "gb-runner:" + "a" * 40 + "@sha256:" + "b" * 64):
            self.assertNoCall(p, spec(image=bad).with_owner("fleet-a"), "gb-runner:<40 hex")

    def test_an_image_that_does_not_resolve_to_a_checked_id_is_refused_and_no_lane_runs(self):
        """The tag must resolve to sha256:<64 hex> carrying org.galaxybrain.gb-sha = the tag's commit; otherwise create refuses after the inspect, before any run."""
        sha = IMAGE.split(":", 1)[1]
        cases = (dict(image_id="sha256:" + "a" * 63), dict(image_id="sha256:" + "A" * 64), dict(image_id="a" * 64), dict(image_id="sha512:" + "a" * 64),
                 dict(image_id="gb-runner:" + sha), dict(labels={}), dict(labels={"org.galaxybrain.gb-sha": "b" * 40}),
                 dict(labels={"org.galaxybrain.gb-sha": sha.upper()}))
        for kw in cases:
            p = self.make()
            self.runner.images.clear()
            self.runner.add_image(IMAGE, **kw)
            with self.assertRaises(ProviderError, msg=kw):
                p.create(spec().with_owner("fleet-a"))
            self.assertEqual(["inspect"], [c[0][1] for c in self.runner.calls], kw)
        p = self.make()
        self.runner.images.clear()
        with self.assertRaises(ProviderError) as ctx:                   # no such image on the host
            p.create(spec().with_owner("fleet-a"))
        self.assertIn("No such image", str(ctx.exception))
        self.assertEqual(["inspect"], [c[0][1] for c in self.runner.calls])
        for out in ("not json", "[]", "{}", json.dumps([{"Id": "sha256:" + "a" * 64}] * 2), json.dumps(["x"]), json.dumps([{"Id": 7}])):
            p = self.make()
            p._runner = lambda argv, env, out=out: (0, out, "")
            with self.assertRaises(ProviderError, msg=out):
                p.create(spec().with_owner("fleet-a"))

    def test_a_wrong_host_an_unknown_size_and_no_owner_are_refused(self):
        p = self.make()
        self.assertNoCall(p, spec(region="otherhost").with_owner("fleet-a"), "otherhost")
        self.assertNoCall(p, spec(size="lane.huge").with_owner("fleet-a"), "no lane size")
        self.assertNoCall(p, spec(), "ownership label")
        self.assertNoCall(p, spec().with_owner("fleet-b"), "ownership label")

    def test_the_constructor_refuses_what_it_cannot_drive(self):
        shim = docker_guard(self)
        fake = FakeDocker(shim)
        for bad in ("", "sh", "/bin/sh", "/tmp/dockerd", None):
            with self.assertRaises(ValueError, msg=bad):
                dk.DockerProvider(fake, [HOST], ("gb", "x"), docker=bad)
        for regions in ([], ["Lane Host"], ["a,b"], [""]):
            with self.assertRaises(ValueError, msg=regions):
                dk.DockerProvider(fake, regions, ("gb", "x"), docker=shim)
        with self.assertRaises(TypeError):
            dk.DockerProvider(None, [HOST], ("gb", "x"), docker=shim)
        self.assertEqual([], fake.calls)


class OwnershipAndTeardown(Guarded, unittest.TestCase):

    def setUp(self):
        self.p = self.make()

    def verbs(self, verb):
        return [c[0] for c in self.runner.calls if c[0][1] == verb]

    def test_destroy_inspects_checks_the_label_then_removes_by_full_id(self):
        iid = self.p.create(spec().with_owner("fleet-a"))
        name = self.runner.containers[iid]["Name"]
        self.runner.calls[:] = []
        self.p.destroy(name)                                  # a name or short id resolves to the FULL id before rm
        self.assertEqual([[self.shim, "inspect", "--type", "container", name], [self.shim, "rm", "-f", "-v", iid]], [c[0] for c in self.runner.calls])
        self.assertEqual(GONE, self.p.status(iid))

    def test_nothing_is_ever_removed_or_stopped_by_filter(self):
        self.p.destroy(self.p.create(spec().with_owner("fleet-a")))
        self.p.stop(self.p.create(spec().with_owner("fleet-a")))
        self.assertTrue(self.verbs("rm") and self.verbs("stop"))
        for argv in self.verbs("rm") + self.verbs("stop"):
            self.assertNotIn("--filter", argv)
            self.assertRegex(argv[-1], r"\A[0-9a-f]{64}\Z")

    def test_only_no_such_container_reads_as_gone(self):
        iid = self.p.create(spec().with_owner("fleet-a"))
        for err in ("Error response from daemon: Cannot connect to the Docker daemon", "permission denied", "error: 404 %s" % iid, "not found"):
            self.runner.fail = {"inspect": err}
            with self.assertRaises(ProviderError, msg=err):
                self.p.status(iid)
            with self.assertRaises(ProviderError, msg=err):
                self.p.destroy(iid)
        self.runner.fail = {}
        self.assertEqual(RUNNING, self.p.status(iid))
        self.runner.fail = {"rm": "Error response from daemon: removal of container is already in progress"}
        with self.assertRaises(ProviderError):
            self.p.destroy(iid)
        self.runner.fail = {"inspect": "Error: No such object: %s" % iid}
        self.assertEqual(GONE, self.p.status(iid))
        self.p.destroy(iid)
        self.runner.fail = {}
        self.assertEqual(RUNNING, self.p.status(iid), "the gone reads above removed nothing")

    def test_a_container_gone_between_inspect_and_rm_is_success(self):
        iid = self.p.create(spec().with_owner("fleet-a"))
        self.runner.fail = {"rm": "Error response from daemon: No such container: %s" % iid}
        self.p.destroy(iid)

    def test_a_foreign_container_is_never_stopped_or_removed(self):
        for labels in ({"app": "db"}, {OWNER_LABEL: "fleet-b"}, {OWNER_LABEL: ""}):
            theirs = self.runner.plant(labels)
            for call in (self.p.destroy, self.p.stop):
                with self.assertRaises(NotOwned):
                    call(theirs)
            self.assertEqual("running", self.runner.containers[theirs]["Status"])
        self.assertEqual([], self.verbs("rm") + self.verbs("stop"))

    def test_list_rechecks_the_labels_the_filter_claimed(self):
        mine = self.p.create(spec().with_owner("fleet-a"))
        liar = self.runner.plant({"role": "testbox"})          # a CLI whose filter returned a container without the owner label
        other = self.runner.plant({OWNER_LABEL: "fleet-a", "role": "other"})
        real = self.runner.__call__

        def lying_ps(argv, env):
            rc, out, err = real(argv, env)
            if argv[1] == "ps":
                c = self.runner.containers[liar]
                out += json.dumps({"ID": liar, "State": "running", "Labels": ",".join("%s=%s" % kv for kv in c["Labels"].items())}) + "\n"
                out += json.dumps({"ID": "short", "State": "running", "Labels": "%s=fleet-a,role=testbox" % OWNER_LABEL}) + "\n"
            return rc, out, err
        self.p._runner = lying_ps
        got = self.p.list({OWNER_LABEL: "fleet-a", "role": "testbox"})
        self.assertEqual([mine], [i.id for i in got])
        self.assertEqual("lane.small", got[0].size)
        self.assertEqual(HOST, got[0].region)
        self.assertEqual(sorted([mine, other]), sorted(i.id for i in self.p.list({OWNER_LABEL: "fleet-a"})))
        ps = [c[0] for c in self.runner.calls if c[0][1] == "ps"][-1]
        self.assertEqual("label=%s=fleet-a" % OWNER_LABEL, ps[ps.index("--filter") + 1])

    def test_a_malformed_id_is_never_sent_to_the_cli(self):
        for bad in ("not an id; rm -rf", "$(whoami)", "abc", "", "../x", "--all", "gb-lane-xyz", "-f"):
            self.p.destroy(bad)
            self.p.stop(bad)
            self.assertEqual(GONE, self.p.status(bad))
            self.assertEqual("gone", self.p.raw_state(bad))
        self.assertEqual([], self.runner.calls)

    def test_a_runner_that_raises_or_says_nonsense_is_a_provider_error(self):
        def boom(argv, env):
            raise OSError("no docker")
        self.p._runner = boom
        with self.assertRaises(ProviderError):
            self.p.list({OWNER_LABEL: "fleet-a"})
        real = self.runner
        for out in ("", "not-an-id", "abc123\n"):
            self.p._runner = lambda argv, env, out=out: (0, out, "") if argv[1] == "run" else real(argv, env)
            with self.assertRaises(ProviderError, msg=out) as ctx:
                self.p.create(spec().with_owner("fleet-a"))
            self.assertIn("docker run returned no full container id", str(ctx.exception))
        self.p._runner = lambda argv, env: (0, "not json\n", "")
        with self.assertRaises(ProviderError):
            self.p.list({OWNER_LABEL: "fleet-a"})

    def test_stop_then_raw_state_and_an_exited_lane_is_not_stopped_again(self):
        iid = self.p.create(spec().with_owner("fleet-a"))
        self.p.stop(iid)
        self.assertEqual("stopped", self.p.raw_state(iid))
        self.p.stop(iid)
        self.assertEqual(1, len(self.verbs("stop")))

    def test_governed_reap_ends_a_lane_at_its_ttl(self):
        clock = [1000.0]
        gov = Governor(self.p, Budget(cap_usd=0.01, max_ttl_s=7200, max_instances=6, allowed_types=("lane.small",)), lambda: clock[0])
        iid = gov.create(spec(ttl_s=600))
        self.assertEqual(RUNNING, self.p.status(iid))
        run = self.verbs("run")[0]
        self.assertEqual("gb-expires=1600", [run[i + 1] for i, a in enumerate(run) if a == "--label" and run[i + 1].startswith("gb-expires=")][0])
        clock[0] += 601
        gov.reap()
        self.assertEqual(GONE, self.p.status(iid))


class TheModuleCannotStartAnything(unittest.TestCase):

    def test_the_module_cannot_start_a_process_or_open_a_socket(self):
        with open(dk.__file__, encoding="utf-8") as f:
            src = f.read()
        for banned in ("import subprocess", "from subprocess", "import socket", "from socket", "os.system", "os.popen", "os.exec", "os.spawn", "urllib",
                       "http.client", "import requests", "import asyncio", "import multiprocessing", "import pty"):
            self.assertNotIn(banned, src, banned)

    def test_the_word_is_lane_container_and_only_the_negative_wording_of_sandbox(self):
        with open(dk.__file__, encoding="utf-8") as f:
            text = f.read().lower()
        self.assertNotIn("sandbox", text.replace("not a sandbox against hostile code", ""))


class LaneLabels(unittest.TestCase):

    def test_lane_labels_are_the_inventory_format(self):
        from galaxybrain import labels
        self.assertEqual("isolation=container,lane=docker,parent=lanehost", dk.lane_labels("lanehost"))
        self.assertEqual({"lane": "docker", "isolation": "container", "parent": "lanehost"}, labels.parse_labels(dk.lane_labels("lanehost")))
        for bad in ("", "Lane Host", "a,b=c", "x=y", None, 7):
            with self.assertRaises(ValueError, msg=bad):
                dk.lane_labels(bad)


class DockerRunnerAllowlist(unittest.TestCase):
    """The one module that starts a process. subprocess.run is replaced in every test here, so no docker is ever run."""

    def setUp(self):
        docker_guard(self)

    IMAGE_ID = "sha256:" + "c" * 64

    def good(self):
        return dk.run_argv("docker", "gb-lane-0123456789", "lane.small", self.IMAGE_ID, {"gb": "x"}, 5000)

    def test_the_provider_s_own_run_passes_and_runs_with_no_shell_no_stdin_and_a_timeout(self):
        seen = {}

        def fake_run(argv, **kw):
            seen.update(argv=argv, **kw)
            return mock.Mock(returncode=0, stdout=b"x", stderr=b"")
        with mock.patch.object(runner.subprocess, "run", fake_run):
            self.assertEqual((0, "x", ""), runner.docker_runner(self.good(), {"DOCKER_HOST": DEAD_DOCKER_HOST}))
        self.assertEqual(self.good(), seen["argv"])
        self.assertNotIn("shell", seen)
        self.assertEqual(runner.subprocess.DEVNULL, seen["stdin"])
        self.assertEqual(runner.TIMEOUT_S, seen["timeout"])
        self.assertEqual({"DOCKER_HOST": DEAD_DOCKER_HOST}, seen["env"])

    def refused(self, argv):
        def must_not_run(argv, **kw):
            raise AssertionError("a refused argv reached subprocess: %r" % (argv,))
        with mock.patch.object(runner.subprocess, "run", must_not_run):
            with self.assertRaises(ValueError, msg=argv):
                runner.docker_runner(argv, {})

    def test_only_the_allowed_verbs_run(self):
        for bad in ([], ["docker"], ["docker", "exec", "x", "sh"], ["docker", "build", "."], ["docker", "pull", "ubuntu"], ["docker", "login"],
                    ["docker", "cp", "a", "b"], ["docker", "system", "prune"], ["docker", "volume", "rm", "x"], ["docker", "-H", "tcp://x", "ps"],
                    ["sh", "-c", "docker ps"], ["dockerd"], ["podman", "ps"], ["/usr/bin/dockerd", "run"]):
            self.refused(bad)
        for verb in dk_verbs():
            self.assertIn(verb, runner.DOCKER_VERBS)

    def test_every_floor_breaking_flag_is_refused_on_run(self):
        good = self.good()
        image_at = good.index(self.IMAGE_ID)
        for extra in (["--privileged"], ["-e", "K=V"], ["-eK=V"], ["--env", "K=V"], ["--env=K=V"], ["--env-file", "f"], ["-v", "/:/host"],
                      ["--volume", "/x:/y"], ["--volume=/x:/y"], ["--volumes-from", "other"], ["--cap-add", "SYS_ADMIN"], ["--cap-add=ALL"],
                      ["--device", "/dev/kvm"], ["-P"], ["--publish-all"], ["-p", "8080:80"], ["-p", "0.0.0.0::8787"], ["--publish", "1:1"],
                      ["--network", "host"], ["--network=host"], ["--net", "host"], ["--network", "container:x"], ["--pid", "host"], ["--pid=host"],
                      ["--ipc", "host"], ["--uts", "host"], ["--userns", "host"], ["--cgroupns", "host"], ["-u", "0"], ["--user", "root"],
                      ["--user=0:0"], ["--security-opt", "seccomp=unconfined"], ["--security-opt=apparmor=unconfined"],
                      ["--mount", "type=bind,source=/,target=/host"], ["--mount", "type=volume,source=named,target=/x"], ["--mount", "src=/x,target=/y"],
                      ["--mount=type=bind,src=/,dst=/h"], ["--group-add", "docker"], ["--runtime", "runc"], ["--add-host", "x:1.2.3.4"],
                      ["-H", "unix:///var/run/docker.sock"]):
            self.refused(good[:image_at] + extra + good[image_at:])

    def test_a_docker_socket_is_refused_anywhere(self):
        self.refused(["docker", "ps", "--filter", "volume=/var/run/docker.sock"])
        argv = self.good()
        argv[argv.index("--mount") + 1] = "type=volume,target=/var/run/docker.sock"
        self.refused(argv)

    def test_the_read_verbs_pass(self):
        for argv in (["docker", "ps", "-a", "--no-trunc", "--filter", "label=gb=x", "--format", "{{json .}}"], ["docker", "inspect", "--type", "container", "a" * 64],
                     ["docker", "inspect", "--type", "image", IMAGE],
                     ["docker", "rm", "-f", "-v", "a" * 64], ["docker", "stop", "-t", "10", "a" * 64], ["docker", "version"]):
            runner.check_docker_argv(argv)


def dk_verbs():
    """Every verb the provider's own code sends, read from its source: each must be one the runner allows."""
    import re
    with open(dk.__file__, encoding="utf-8") as f:
        src = f.read()
    return set(re.findall(r'self\._run\(\["([a-z]+)"', src)) | {"run"}


SHA = "a" * 40
DOCKER_CFG = {"provider": "docker", "region": HOST, "image": "gb-runner:" + SHA, "owner_tag": "gb=lanes",
              "repo_url": "https://example.test/org/galaxy-brain.git", "ref": SHA, "cap_usd": 0.01, "window_hours": 24, "max_instances": 6,
              "max_ttl_hours": 2, "allowed_types": ["lane.small", "lane.medium"]}


class DefaultOff(unittest.TestCase):

    def setUp(self):
        self.shim = docker_guard(self)
        self.dir = tempfile.mkdtemp(prefix="gb-docker-off-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def write(self, cfg):
        p = os.path.join(self.dir, config.CONFIG)
        with open(p, "w") as f:
            json.dump(cfg, f)
        os.chmod(p, 0o600)

    def cli(self, *argv, factory=None):
        out, err = [], []
        rc = cli.main(list(argv), state=self.dir, env={"DOCKER_HOST": DEAD_DOCKER_HOST, "PATH": os.environ["PATH"]}, provider_factory=factory,
                      clock=lambda: 1000.0, out=out.append, err=err.append, sleep=lambda s: None)
        return rc, "\n".join(out), "\n".join(err)

    def test_docker_is_default_off_nothing_docker_runs_unless_cloud_json_names_docker(self):
        """No cloud.json, or one naming another provider or a broken docker block: every verb exits before a docker runner is chosen or called."""
        def tripped(*a, **k):
            raise AssertionError("a docker call was made while docker is off")
        with mock.patch.object(runner, "docker_runner", tripped), mock.patch.object(runner.subprocess, "run", tripped):
            for verb in (["list"], ["reap"], ["kill", "--yes"], ["destroy", "a" * 64], ["create", "--type", "lane.small", "--ttl-hours", "1", "--yes"]):
                self.assertEqual(2, self.cli(*verb)[0], verb)                         # no cloud.json at all
            for broken in (dict(DOCKER_CFG, image="gb-runner:latest"), dict(DOCKER_CFG, image="gb-runner:" + "b" * 40),
                           {k: v for k, v in DOCKER_CFG.items() if k != "region"}, dict(DOCKER_CFG, region="Lane_Host"), dict(DOCKER_CFG, provider="aws")):
                self.write(broken)
                self.assertEqual(2, self.cli("list")[0], broken)

    def test_no_real_docker_is_ever_invoked(self):
        """The whole lane lifecycle through `gb cloud`, with the tripwire `docker`/`dockerd` on PATH and a dead DOCKER_HOST: only the in-memory fake answers, and
        the guard's cleanup fails this test if any docker program ran."""
        fake = FakeDocker(self.shim, check=runner.check_docker_argv)
        image_id = fake.add_image(DOCKER_CFG["image"])
        self.write(DOCKER_CFG)

        def factory(cfg, env):
            self.assertEqual(DEAD_DOCKER_HOST, env["DOCKER_HOST"])
            return dk.DockerProvider(fake, [cfg["region"]], config.owner_of(cfg), env=env, docker=self.shim, clock=lambda: 1000.0)
        rc, out, err = self.cli("create", "--type", "lane.small", "--ttl-hours", "1", "--yes", factory=factory)
        self.assertEqual(0, rc, err)
        self.assertIn("lane container on lanehost", out)
        self.assertNotIn("gb admit", out)
        rc, out, _ = self.cli("list", "--json", factory=factory)
        rows = json.loads(out)
        self.assertEqual(1, len(rows))
        self.assertEqual(0, self.cli("destroy", rows[0]["id"], factory=factory)[0])
        self.assertEqual(0, self.cli("kill", "--yes", factory=factory)[0])
        self.assertTrue(fake.calls)
        self.assertEqual([image_id], [argv[-2] for argv, _ in fake.calls if argv[1] == "run"])
        self.assertTrue(all(argv[0] == self.shim for argv, _ in fake.calls))
        self.assertTrue(all(env.get("DOCKER_HOST") == DEAD_DOCKER_HOST for _, env in fake.calls))
        self.assertTrue(os.environ["PATH"].startswith(os.path.dirname(self.shim) + os.pathsep))
        self.assertFalse(os.path.exists(self.docker_marker))

    def test_the_tripwire_itself_fires(self):
        """Prove the guard can see a run: a tripwire run directly writes the marker (then the marker is cleared so this test itself passes)."""
        trip = os.path.join(os.path.dirname(os.path.dirname(self.shim)), "tripwire", "docker")
        rc = runner.subprocess.run([trip, "ps"], stdout=runner.subprocess.DEVNULL, stderr=runner.subprocess.DEVNULL, timeout=30).returncode
        self.assertEqual(98, rc)
        self.assertTrue(os.path.exists(self.docker_marker))
        os.unlink(self.docker_marker)

    def test_join_is_refused_for_a_lane(self):
        self.write(DOCKER_CFG)
        rc, _, err = self.cli("create", "--type", "lane.small", "--ttl-hours", "1", "--yes", "--join", "--name", "x",
                              factory=lambda cfg, env: self.fail("no provider is built for a refused --join"))
        self.assertEqual(2, rc)
        self.assertIn("not a node", err)


if __name__ == "__main__":
    unittest.main()
