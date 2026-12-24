"""The docker adapter: lane containers on ONE host, through the local `docker` command line, driven ONLY through a runner the caller injects.

WHAT A LANE IS. A lane container limits what one lane can reach on its host; it is not a sandbox against hostile code (the kernel is shared). A lane is NOT a node:
it is never admitted, holds no fleet identity and no credential, and is started and ended by the host through this provider. So the owner label, the TTL label,
`max_instances`, the kill switch and the reaper all apply to it, at a price of 0.0 (the host is what costs).

DEFAULT OFF. Nothing here runs unless the operator's cloud.json names provider `docker` (galaxybrain/cloud/config.py); the real runner is `runner.docker_runner`,
imported by `gb cloud` only after every check has passed.

NOTHING IN THIS MODULE CAN START A PROCESS. It imports no process, socket or HTTP module; every `docker` invocation goes through `runner(argv, env) -> (rc, stdout,
stderr)` which the caller supplies. A test asserts the absence of those imports, as the AWS and DigitalOcean adapters' tests do.

THE ISOLATION FLAGS (`run_argv`; changing any of them, or the image's packages, is a security-boundary change and is reviewed before the first real build):
  * `--cap-drop ALL` with nothing added back; `--security-opt no-new-privileges`; a `--read-only` root with a size-capped `/tmp` tmpfs;
  * per-size `--cpus`, `--memory` (and the same `--memory-swap`, so no swap on top) and `--pids-limit`;
  * a non-root numeric `--user` (the image's own lane user);
  * ONE anonymous volume at `/work` (`--mount type=volume,target=/work`): no host path is mounted, and `rm -v` removes the volume with the container;
  * `--network none`: a command lane has no network at all (no LAN, no host port, no metadata service, no other lane), and publishes no port;
  * `--pull never`: a lane starts only from an image already on the host, never one fetched at start;
  * NEVER `-e`/`--env` (no variable reaches the lane), a bind mount, a docker socket, `--privileged`, `--cap-add`, `-p`, or the host's network or pid namespace.
    `runner.docker_runner` refuses most of those again; it is a deny-list today, and the exact-argv allowlist is a later, owed change.

THE IMAGE is named `gb-runner:<40 hex>`, the commit it was built from (cloud.json requires it to equal `ref`); any other name is refused before a call. That
NAME is never what a lane starts from, because a local tag can be re-pointed by anyone who can reach the daemon: `create` first resolves it with
`docker inspect --type image`, refuses unless the answer's Id is `sha256:<64 hex>` and its `org.galaxybrain.gb-sha` label is the tag's commit, and then
runs THAT Id.

OWNERSHIP BY LABEL ON EVERY DESTRUCTIVE CALL. `destroy` and `stop` FIRST `docker inspect` the container and act only on one carrying the owner label, by its FULL
id; nothing is ever removed by filter. "No such container" (or docker's "No such object") is the one answer that reads as gone. `list` asks docker for the owner
label and then re-checks every label itself. Stdlib only; Python 3.8.
"""
from __future__ import annotations

import json
import re
import time
import uuid

from .. import labels as _labels_mod
from .provider import GONE, PENDING, RUNNING, Instance, NotOwned, Provider, ProviderError

#: Environment variable NAMES passed on to the docker CLI on the HOST (a rootless daemon is found through DOCKER_HOST or XDG_RUNTIME_DIR). None reaches a lane.
ENV_PASS = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONFIG", "XDG_RUNTIME_DIR")

#: The lane sizes and their per-lane limits. A lane costs nothing beyond the host it runs on.
SIZES = {"lane.small": {"cpus": "0.5", "memory": "1g", "pids": "256"},
         "lane.medium": {"cpus": "1", "memory": "2g", "pids": "512"}}
PRICES = {name: 0.0 for name in SIZES}
#: The non-root uid:gid a lane runs as (the image's `lane` user, install/runner-image/Dockerfile).
LANE_USER = "10001:10001"
#: A command lane's network: none at all. No lane kind publishes a port.
LANE_NETWORK = "none"
#: The image label that names the commit an image was built from (install/runner-image/Dockerfile).
GB_SHA_LABEL = "org.galaxybrain.gb-sha"
#: Where the lane's one anonymous volume is mounted, and the /tmp tmpfs it gets in place of a writable root.
WORK = "/work"
TMPFS = "/tmp:rw,nosuid,nodev,noexec,size=256m"
#: The label that records a lane's size (written by `run_argv`, read back by `list`).
SIZE_LABEL = "gb-lane-size"

_IMAGE_RE = re.compile(r"\Agb-runner:([0-9a-f]{40})\Z")
_IMAGE_ID_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_HOST_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,62}\Z")
_ID_RE = re.compile(r"\A(?:[0-9a-f]{12,64}|gb-lane-[0-9a-f]{10})\Z")
_FULL_ID = re.compile(r"\A[0-9a-f]{64}\Z")
_MISSING = re.compile(r"No such (?:container|object):")
_MAX_MSG = 300


def lane_labels(parent):
    """The runner labels a docker host advertises for placement: `isolation=container,lane=docker,parent=<host>` (labels.format_labels, the inventory's format)."""
    if not isinstance(parent, str) or not _HOST_RE.match(parent):
        raise ValueError("the parent host is a plain host name, got %r" % (parent,))
    return _labels_mod.format_labels({"lane": "docker", "isolation": "container", "parent": parent})


def run_argv(docker, name, size, image_id, labels, expires):
    """The exact `docker run` a lane gets. Pure: builds a list, runs nothing. `image_id` is the resolved `sha256:<64 hex>`, never a tag. The lane's deadline is
    its one argument (the entrypoint exits at it)."""
    if not isinstance(image_id, str) or not _IMAGE_ID_RE.match(image_id):
        raise ValueError("a lane starts from an image ID, sha256:<64 hex>, never a tag: got %r" % (image_id,))
    caps = SIZES[size]
    argv = [docker, "run", "-d", "--name", name, "--pull", "never",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--read-only", "--tmpfs", TMPFS,
            "--cpus", caps["cpus"], "--memory", caps["memory"], "--memory-swap", caps["memory"], "--pids-limit", caps["pids"],
            "--user", LANE_USER, "--network", LANE_NETWORK,
            "--mount", "type=volume,target=%s" % WORK, "--workdir", WORK]
    for k, v in sorted(dict(labels, **{SIZE_LABEL: size}).items()):
        argv += ["--label", "%s=%s" % (k, v)]
    return argv + [image_id, str(int(expires))]


class DockerProvider(Provider):
    name = "docker"
    supports_images = False

    def __init__(self, runner, regions, owner, env=None, docker="docker", clock=None):
        if not callable(runner):
            raise TypeError("a runner is required: this adapter never starts a process itself")
        if not (isinstance(owner, (tuple, list)) and len(owner) == 2 and all(isinstance(x, str) and x for x in owner)):
            raise ValueError("owner is the (key, value) label every lane carries, e.g. (\"gb\", \"lanes\")")
        if not regions or not all(isinstance(r, str) and _HOST_RE.match(r) for r in regions):
            raise ValueError("the region is the host the lanes run on, a plain host name such as lanehost (regions[0] is that host)")
        if not isinstance(docker, str) or not docker or docker.replace("\\", "/").rsplit("/", 1)[-1] != "docker":
            raise ValueError("the docker binary is `docker` or a path to one named docker, got %r" % (docker,))
        self.owner = (owner[0], owner[1])
        self._runner = runner
        self._regions = tuple(regions)
        self._env = {k: v for k, v in dict(env or {}).items() if k in ENV_PASS and isinstance(v, str)}
        self._docker = docker
        self._clock = clock or time.time

    def __repr__(self):
        return "<DockerProvider host=%s>" % (self._regions[0],)                # never the environment

    # -- plumbing -------------------------------------------------------------------------------------------------
    def _run(self, args):
        argv = [self._docker] + list(args)
        try:
            rc, out, err = self._runner(argv, dict(self._env))
        except ProviderError:
            raise
        except Exception as exc:                                        # noqa: BLE001 - a runner that blew up: say what
            raise ProviderError("docker runner failed: %s" % ("%s: %s" % (type(exc).__name__, exc))[:_MAX_MSG])
        return rc, out or "", err or ""

    @staticmethod
    def _fail(what, rc, err):
        return ProviderError("docker %s failed (exit %s): %s" % (what, rc, err.strip()[:_MAX_MSG]))

    @staticmethod
    def _clean_id(instance_id):
        iid = str(instance_id)
        return iid if _ID_RE.match(iid) else None

    def _inspect(self, iid):
        """The container's inspect dict, or None when it does not exist. Only docker's "No such container/object" reads as gone; any other failure raises."""
        rc, out, err = self._run(["inspect", "--type", "container", iid])
        if rc != 0:
            if _MISSING.search(err):
                return None
            raise self._fail("inspect", rc, err)
        try:
            data = json.loads(out)
        except ValueError:
            raise ProviderError("docker inspect returned text that is not JSON")
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return data[0]
        raise ProviderError("docker inspect returned no container")

    def _image_id(self, image):
        """The ID the tag `image` (already matched against gb-runner:<40 hex>) names now, after checking it: `sha256:<64 hex>`, carrying the gb-sha label equal
        to the tag's commit. Anything else, including no such image, is a ProviderError and no lane is started."""
        rc, out, err = self._run(["inspect", "--type", "image", image])
        if rc != 0:
            raise self._fail("image inspect", rc, err)
        try:
            data = json.loads(out)
        except ValueError:
            raise ProviderError("docker image inspect returned text that is not JSON")
        if not (isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict)):
            raise ProviderError("docker image inspect did not return exactly one image for %s" % (image,))
        iid = data[0].get("Id")
        if not isinstance(iid, str) or not _IMAGE_ID_RE.match(iid):
            raise ProviderError("docker image inspect gave no image ID of the form sha256:<64 hex> for %s: refusing to start a lane" % (image,))
        sha = _IMAGE_RE.match(image).group(1)
        if self._labels_of(data[0]).get(GB_SHA_LABEL) != sha:
            raise ProviderError("image %s does not carry %s=%s: refusing to start a lane" % (image, GB_SHA_LABEL, sha))
        return iid

    @staticmethod
    def _labels_of(c):
        return dict(((c.get("Config") or {}).get("Labels")) or {})

    @staticmethod
    def _state(c):
        return str((c.get("State") or {}).get("Status", ""))

    def _owned(self, instance_id, what):
        """(full id, inspect dict) of a container carrying the owner label; (None, None) when it does not exist; NotOwned when it exists without the label.
        The ONE gate every destructive call passes."""
        iid = self._clean_id(instance_id)
        if iid is None:
            return None, None
        c = self._inspect(iid)
        if c is None:
            return None, None
        if self._labels_of(c).get(self.owner[0]) != self.owner[1]:
            raise NotOwned("%s does not carry the ownership label %s=%s: %s refused" % ((instance_id,) + self.owner + (what,)))
        full = str(c.get("Id", ""))
        if not _FULL_ID.match(full):
            raise ProviderError("docker inspect returned no full container id")
        return full, c

    # -- the interface --------------------------------------------------------------------------------------------
    def price(self, spec):
        if spec.size not in PRICES:
            raise ProviderError("no lane size %r (%s)" % (spec.size, ", ".join(sorted(PRICES))))
        return PRICES[spec.size]

    def create(self, spec):
        # every refusal comes BEFORE any docker call
        if spec.labels.get(self.owner[0]) != self.owner[1]:
            raise ProviderError("refusing to create a lane that does not carry this provider's ownership label %s=%s" % self.owner)
        if spec.user_data:
            raise ProviderError("a lane takes no user-data: nothing is handed to a lane at start")
        self.price(spec)
        if spec.region not in self._regions:
            raise ProviderError("host %r is not the one this provider drives (%s)" % (spec.region, ", ".join(self._regions)))
        if not _IMAGE_RE.match(spec.image):
            raise ProviderError("a lane image is gb-runner:<40 hex commit>, got %r" % (spec.image,))
        expires = spec.labels.get("gb-expires", "")                    # the Governor writes it; a direct caller gets now + ttl
        expires = int(expires) if expires.isdigit() else int(self._clock()) + spec.ttl_s
        image_id = self._image_id(spec.image)                          # the tag resolves to an ID here; the lane runs that ID, never the tag
        name = "gb-lane-%s" % uuid.uuid4().hex[:10]
        argv = run_argv(self._docker, name, spec.size, image_id, spec.labels, expires)
        rc, out, err = self._run(argv[1:])
        if rc != 0:
            raise self._fail("run", rc, err)
        iid = out.strip()
        if not _FULL_ID.match(iid):
            raise ProviderError("docker run returned no full container id")
        return iid

    def destroy(self, instance_id):
        full, c = self._owned(instance_id, "destroy")
        if c is None:
            return                                                       # gone is success
        rc, out, err = self._run(["rm", "-f", "-v", full])             # BY FULL ID, after the label check; never by filter
        if rc != 0 and not _MISSING.search(err):
            raise self._fail("rm", rc, err)

    def status(self, instance_id):
        iid = self._clean_id(instance_id)
        if iid is None:
            return GONE
        c = self._inspect(iid)
        if c is None:
            return GONE
        return PENDING if self._state(c) in ("created", "restarting") else RUNNING

    def list(self, labels):
        rc, out, err = self._run(["ps", "-a", "--no-trunc", "--filter", "label=%s=%s" % self.owner, "--format", "{{json .}}"])
        if rc != 0:
            raise self._fail("ps", rc, err)
        found = []
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                raise ProviderError("docker ps returned a line that is not JSON")
            if not isinstance(row, dict):
                continue
            got = {}
            for pair in str(row.get("Labels", "")).split(","):
                k, sep, v = pair.partition("=")
                if sep:
                    got[k] = v
            if got.get(self.owner[0]) != self.owner[1] or not all(got.get(k) == v for k, v in labels.items()):
                continue                                                # a filter is the CLI's word; the labels are the proof
            iid = str(row.get("ID", ""))
            if not _FULL_ID.match(iid):
                continue
            state = PENDING if row.get("State") in ("created", "restarting") else RUNNING
            found.append(Instance(iid, state, got, got.get(SIZE_LABEL, ""), self._regions[0], 0.0))
        return found

    # -- what a lane can do of the optional calls -------------------------------------------------------------------
    def stop(self, instance_id):
        full, c = self._owned(instance_id, "stop")
        if c is None or self._state(c) in ("exited", "dead"):
            return
        rc, out, err = self._run(["stop", "-t", "10", full])
        if rc != 0 and not _MISSING.search(err):
            raise self._fail("stop", rc, err)

    def raw_state(self, instance_id):
        iid = self._clean_id(instance_id)
        if iid is None:
            return "gone"
        c = self._inspect(iid)
        if c is None:
            return "gone"
        return {"created": "pending", "restarting": "pending", "running": "running", "paused": "running", "removing": "stopping",
                "exited": "stopped", "dead": "stopped"}.get(self._state(c), "stopped")

    def console_output(self, instance_id):
        raise ProviderError("a lane container has no console to read: lanes make no images")
