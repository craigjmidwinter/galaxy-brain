"""An in-memory stand-in for the `docker` command line, used as the RUNNER of DockerProvider in tests, and the guard that keeps every test away from a real docker.

FakeDocker speaks the part of the CLI the lane provider uses (`run`, `ps -a --no-trunc --filter label=k=v --format {{json .}}`, `inspect --type container`,
`inspect --type image`, `rm -f -v`, `stop -t`), prints what docker prints, and answers a missing container with docker's "No such container" text (and a missing
image with "No such image") and exit 1. It records every call (argv and env). Images are only those a test adds with `add_image` (a tag -> an ID and labels), and
`run` refuses anything but a known image ID, as a host with `--pull never` would.
`check` is a callable run on every argv before it is answered (the wiring tests pass `runner.check_docker_argv`, so the provider cannot build a command the real
runner would refuse).

THE GUARD (`docker_guard`), for every test that could reach a docker call:
  * a shim named `docker` in its own temp dir, FIRST on PATH, passed to the provider as its docker binary by absolute path; FakeDocker refuses any argv[0] that is
    not that path, so a provider built with a bare `docker` fails the test instead of finding something on PATH;
  * a TRIPWIRE dir second on PATH holding `docker` and `dockerd` scripts that write a marker and exit non-zero; the shim writes the marker too, because no test may
    run a docker program at all (FakeDocker is a Python object; nothing executes the shim). The guard's cleanup FAILS the test if the marker exists;
  * DOCKER_HOST set to a unix socket path that cannot exist, so even a real CLI reached by mistake could not talk to a real daemon.
"""
import hashlib
import json
import os
import shutil
import stat
import tempfile
from unittest import mock

DEAD_DOCKER_HOST = "unix:///nonexistent/gb-tests/no-docker-here.sock"


def _script(path, marker, rc):
    with open(path, "w") as f:
        f.write("#!/bin/sh\necho \"$0 $*\" >> '%s'\nexit %d\n" % (marker, rc))
    os.chmod(path, stat.S_IRWXU)


def docker_guard(test):
    """Install the guard for `test` (a TestCase) and return the absolute path of the docker shim to pass to the provider."""
    root = tempfile.mkdtemp(prefix="gb-docker-guard-")
    shim_dir, trip_dir = os.path.join(root, "fakebin"), os.path.join(root, "tripwire")
    os.mkdir(shim_dir)
    os.mkdir(trip_dir)
    marker = os.path.join(root, "A-DOCKER-PROGRAM-RAN")
    shim = os.path.join(shim_dir, "docker")
    _script(shim, marker, 97)
    for name in ("docker", "dockerd"):
        _script(os.path.join(trip_dir, name), marker, 98)
    patch = mock.patch.dict(os.environ, {"PATH": os.pathsep.join([shim_dir, trip_dir, os.environ.get("PATH", "")]), "DOCKER_HOST": DEAD_DOCKER_HOST})
    patch.start()

    def check():
        patch.stop()
        ran = os.path.exists(marker)
        text = ""
        if ran:
            with open(marker) as f:
                text = f.read()
        shutil.rmtree(root, True)
        if ran:
            test.fail("a docker program was invoked during the test: %s" % text.strip())
    test.addCleanup(check)
    test.docker_marker = marker
    return shim


class FakeDocker(object):

    def __init__(self, path, fail=None, check=None):
        if not os.path.isabs(path):
            raise ValueError("the fake answers only to the shim's absolute path")
        self.path = path
        self.calls = []                  # (argv, env)
        self.containers = {}             # full id -> {"Id", "Name", "Labels", "Status", "Image", "argv"}
        self.images = {}                 # tag -> {"Id": "sha256:<64 hex>", "Labels": {...}}
        self.fail = fail or {}           # verb -> stderr for exit 1
        self.check = check
        self._n = 0

    def _new_id(self):
        self._n += 1
        return hashlib.sha256(b"fake-container-%d" % self._n).hexdigest()

    def add_image(self, tag, gb_sha=None, image_id=None, labels=None):
        """An image on the fake host under `tag`, built (by its label) from `gb_sha`. Returns its ID."""
        iid = image_id or "sha256:" + hashlib.sha256(("fake-image-" + tag).encode()).hexdigest()
        lab = dict(labels) if labels is not None else {"org.galaxybrain.gb-sha": gb_sha or tag.rsplit(":", 1)[-1]}
        self.images[tag] = {"Id": iid, "Labels": lab}
        return iid

    def plant(self, labels, status="running"):
        """A container that did not come through the provider (a foreign one, or another fleet's). Returns its full id."""
        cid = self._new_id()
        self.containers[cid] = {"Id": cid, "Name": "planted-%d" % self._n, "Labels": dict(labels), "Status": status, "Image": "other:1", "argv": None}
        return cid

    def _find(self, ref):
        if ref in self.containers:
            return self.containers[ref]
        for c in self.containers.values():
            if c["Name"] == ref or (len(ref) >= 12 and c["Id"].startswith(ref)):
                return c
        return None

    @staticmethod
    def _missing(ref):
        return 1, "", "Error response from daemon: No such container: %s" % ref

    def __call__(self, argv, env):
        self.calls.append((list(argv), dict(env)))
        assert argv and argv[0] == self.path, "argv[0] must be the fake's absolute path, never a docker found on PATH: %r" % (argv[:1],)
        if self.check is not None:
            self.check(argv)
        verb = argv[1]
        if verb in self.fail:
            return 1, "", self.fail[verb]
        if verb == "run":
            if argv[-2] not in {i["Id"] for i in self.images.values()}:
                return 125, "", "Unable to find image '%s' locally" % argv[-2]
            name = argv[argv.index("--name") + 1]
            labels = {}
            for i, a in enumerate(argv):
                if a == "--label":
                    k, _, v = argv[i + 1].partition("=")
                    labels[k] = v
            cid = self._new_id()
            self.containers[cid] = {"Id": cid, "Name": name, "Labels": labels, "Status": "running", "Image": argv[-2], "argv": list(argv)}
            return 0, cid + "\n", ""
        if verb == "ps":
            flt = argv[argv.index("--filter") + 1]
            assert flt.startswith("label=") and "--no-trunc" in argv and "-a" in argv, argv
            k, _, v = flt[len("label="):].partition("=")
            lines = [json.dumps({"ID": c["Id"], "Names": c["Name"], "State": c["Status"], "Image": c["Image"],
                                 "Labels": ",".join("%s=%s" % kv for kv in sorted(c["Labels"].items()))})
                     for c in self.containers.values() if c["Labels"].get(k) == v]
            return 0, "\n".join(lines) + ("\n" if lines else ""), ""
        if verb == "version":
            return 0, "{}", ""
        ref = argv[-1]
        if verb == "inspect" and argv[2:4] == ["--type", "image"]:
            assert len(argv) == 5, argv
            img = self.images.get(ref)
            if img is None:
                return 1, "", "Error: No such image: %s" % ref
            return 0, json.dumps([{"Id": img["Id"], "RepoTags": [ref], "Config": {"Labels": dict(img["Labels"])}}]), ""
        c = self._find(ref)
        if verb == "inspect":
            assert argv[2:4] == ["--type", "container"], argv
            if c is None:
                return self._missing(ref)
            return 0, json.dumps([{"Id": c["Id"], "Name": "/" + c["Name"], "Config": {"Labels": dict(c["Labels"])}, "State": {"Status": c["Status"]}}]), ""
        if verb == "rm":
            assert argv[2:4] == ["-f", "-v"] and len(ref) == 64 and "--filter" not in argv, argv          # by FULL id, never by filter
            if c is None:
                return self._missing(ref)
            del self.containers[c["Id"]]
            return 0, c["Id"] + "\n", ""
        if verb == "stop":
            assert len(ref) == 64 and "--filter" not in argv, argv
            if c is None:
                return self._missing(ref)
            c["Status"] = "exited"
            return 0, c["Id"] + "\n", ""
        return 1, "", "unknown verb %s" % verb
