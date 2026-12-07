"""The DigitalOcean adapter: droplets through the `doctl` command line, driven ONLY through a runner the caller injects.

NOTHING IN THIS MODULE CAN MAKE A REAL CALL. It imports no subprocess, no socket, no HTTP client and no SDK; every `doctl` invocation goes through
`runner(argv, env) -> (rc, stdout, stderr)` which the caller supplies. The tests give it an in-memory DigitalOcean (`tests/fake_do.py`); the one module that starts a process
is `runner.py`, reached only behind the operator's default-off switch. A test asserts the absence of the imports, as the AWS adapter's does.

THE CREDENTIAL RULES (the sentinel-secret test, `tests/test_cloud_digitalocean.py`, plants a recognisable token in the credential variable and proves each of these):
  * the API token reaches the runner ONLY in `env["DIGITALOCEAN_ACCESS_TOKEN"]` (doctl reads it from there), never in argv: doctl also has `--access-token`, and this adapter never
    builds it, because an argv is visible to every process on the box and lands in logs and error messages;
  * only the names in `ENV_PASS` are passed on, so a caller's whole environment is not handed to the CLI;
  * every message this module raises or returns is scrubbed: the token's VALUE, and anything shaped like a DigitalOcean token (`dop_v1_`, `doo_v1_`, `dor_v1_` and 64 hex), is replaced;
  * `repr`/`str` of the provider, a spec and the ledger never contain it: the provider holds the env mapping the caller gave it, which `__repr__` does not print;
  * the user-data a spec carries is text the CALLER wrote and goes into argv as given: it must never carry a secret (`cloudinit.check` refuses text that looks like one), and
    `Spec.as_dict` reports only its length.

OWNERSHIP BY TAG ON EVERY DESTRUCTIVE CALL. A DigitalOcean tag is one string, so the interface's `key=value` label is stored as the tag `key:value` (a droplet tag may hold letters,
digits, `:`, `-` and `_`, so a label with a `.` is refused here, before any call). `list` filters on the ownership tag and then re-checks every label locally; `destroy` and `stop`
FIRST `droplet get` the machine, read its tags, and only a droplet carrying this provider's tag is acted on, by its numeric id. No call here ever deletes BY TAG (`--tag-name` on a
delete would remove every droplet that wears it, including ones this check never looked at).

WHAT DIGITALOCEAN CANNOT DO, said plainly because the AWS adapter can: a droplet that is shut down from the inside is POWERED OFF, NOT DELETED, and DigitalOcean bills a powered-off
droplet until it is destroyed. AWS's "terminate on shutdown" has no equivalent here, and a machine cannot be given a delete credential (the box would hold the account token). So
the cloud-init self-destruct (`cloudinit._arm`, the same absolute-deadline `shutdown -h` as on AWS) stops the machine at its deadline but only the controller's reap, which finds a
droplet by its `gb-expires` tag and calls `destroy`, ends the billing. docs/CLOUD.md says this next to the cost cap. There is also no API to read a droplet's console, so
`console_output` refuses and `supports_images` is False: the image-build readiness handshake (a marker on the console) is AWS-only for now.

`price` is a static table (dollars per hour, an ESTIMATE used only for the cost cap), never a pricing call. Stdlib only; Python 3.8.
"""
from __future__ import annotations

import json
import re
import uuid

from .provider import GONE, PENDING, RUNNING, Instance, NotOwned, Provider, ProviderError

#: Environment variable NAMES passed on to doctl. The token's value never appears anywhere but the runner's `env`.
ENV_PASS = ("DIGITALOCEAN_ACCESS_TOKEN", "DOCTL_CONFIG", "XDG_CONFIG_HOME", "PATH", "HOME")
#: The ones whose VALUES are secrets and are scrubbed from every message.
SECRET_ENV = ("DIGITALOCEAN_ACCESS_TOKEN",)

#: Dollars per hour, a basic shared-CPU droplet. An estimate for the cost cap, refreshed by hand; unknown sizes are refused.
PRICES = {"s-1vcpu-512mb-10gb": 0.00595, "s-1vcpu-1gb": 0.00893, "s-1vcpu-2gb": 0.01786, "s-2vcpu-2gb": 0.02679, "s-2vcpu-4gb": 0.03571}

_TOKEN = re.compile(r"\bdo[por]_v1_[0-9a-f]{16,64}\b|\bBearer\s+[A-Za-z0-9._~+/=-]{16,}")
_MAX_MSG = 300
_ID_RE = re.compile(r"\A[0-9]{1,15}\Z")
_REGION_RE = re.compile(r"\A[a-z]{3}[0-9]\Z")
_IMAGE_RE = re.compile(r"\A(?:[0-9]{1,15}|[a-z0-9][a-z0-9-]{1,62})\Z")        # a numeric image id or a distribution slug such as ubuntu-24-04-x64
_TAG_PART = re.compile(r"\A[A-Za-z0-9_-]*\Z")
#: doctl's error for a missing droplet is `Error: GET https://api.digitalocean.com/v2/droplets/<id>: 404 The resource you were accessing could not be found.` The STATUS is what says gone: it
#: follows the URL's colon and a space. A bare "404" or "not found" anywhere in the text would also match a droplet id that contains 404 (14041234) on a 401, 429 or 5xx, and `destroy`
#: would then report success for a machine that is still running and billing.
_NOT_FOUND = re.compile(r"/v2/\S*:\s+404\b")


def scrub(text, env=None):
    """`text` with the token's value and anything shaped like a DigitalOcean token replaced, truncated. Never raises."""
    text = text if isinstance(text, str) else repr(text)
    for name in SECRET_ENV:
        value = (env or {}).get(name)
        if value:
            text = text.replace(value, "[%s]" % name)
    text = _TOKEN.sub("[do-token]", text)
    return text[:_MAX_MSG]


def _tag(key, value):
    if not (_TAG_PART.match(key) and _TAG_PART.match(value)):
        raise ProviderError("a DigitalOcean tag holds only letters, digits, - and _ (the label %r=%r has another character)" % (key, value))
    return "%s:%s" % (key, value)


def _labels(tags):
    """The `key:value` tags of a droplet as a label dict (a tag with no colon is not one of ours and is ignored)."""
    out = {}
    for t in tags or []:
        k, sep, v = str(t).partition(":")
        if sep:
            out[k] = v
    return out


class DoctlProvider(Provider):
    name = "digitalocean"
    supports_images = False

    def __init__(self, runner, regions, owner, env=None, doctl="doctl"):
        if not callable(runner):
            raise TypeError("a runner is required: this adapter never starts a process itself")
        if not (isinstance(owner, (tuple, list)) and len(owner) == 2 and all(isinstance(x, str) and x for x in owner)):
            raise ValueError("owner is the (key, value) tag every machine carries, e.g. (\"gb\", \"testbox\")")
        self.owner = (owner[0], owner[1])
        _tag(*self.owner)                                                # refuse an owner DigitalOcean cannot store
        if not regions or not all(isinstance(r, str) and _REGION_RE.match(r) for r in regions):
            raise ValueError("at least one region slug such as nyc3 is required (list() looks only in the regions it is given)")
        self._runner = runner
        self._regions = tuple(regions)
        self._env = {k: v for k, v in dict(env or {}).items() if k in ENV_PASS and isinstance(v, str)}
        self._doctl = doctl

    def __repr__(self):
        return "<DoctlProvider regions=%s>" % (",".join(self._regions),)           # never the environment

    # -- plumbing -------------------------------------------------------------------------------------------------
    def _run(self, args):
        argv = [self._doctl, "compute"] + list(args) + ["--output", "json"]
        try:
            rc, out, err = self._runner(argv, dict(self._env))
        except ProviderError:
            raise
        except Exception as exc:                                        # a runner that blew up: say what, scrubbed
            raise ProviderError("doctl runner failed: %s" % scrub("%s: %s" % (type(exc).__name__, exc), self._env))
        return rc, out or "", err or ""

    def _fail(self, what, rc, err):
        return ProviderError("doctl %s failed (exit %s): %s" % (what, rc, scrub(err.strip(), self._env)))

    @staticmethod
    def _json(out, what):
        try:
            return json.loads(out)
        except ValueError:
            raise ProviderError("doctl %s returned text that is not JSON" % what)

    @staticmethod
    def _droplets(data):
        """doctl prints a JSON array of droplets (one for `get`/`create`); tolerate a bare object."""
        if isinstance(data, dict):
            data = [data]
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []

    @staticmethod
    def _missing(err):
        return _NOT_FOUND.search(err) is not None

    def _own_tag(self):
        return _tag(*self.owner)

    def _clean_id(self, instance_id):
        iid = str(instance_id)
        return iid if _ID_RE.match(iid) else None

    # -- the interface --------------------------------------------------------------------------------------------
    def price(self, spec):
        if spec.size not in PRICES:
            raise ProviderError("no price for size %r in the static table (%s)" % (spec.size, ", ".join(sorted(PRICES))))
        return PRICES[spec.size]

    def create(self, spec):
        if spec.labels.get(self.owner[0]) != self.owner[1]:
            raise ProviderError("refusing to create a machine that does not carry this provider's ownership tag %s=%s" % self.owner)
        self.price(spec)                                                # an unknown size is refused before any call
        if spec.region not in self._regions:
            raise ProviderError("region %r is not one this provider was given (%s)" % (spec.region, ", ".join(self._regions)))
        if not _IMAGE_RE.match(spec.image):
            raise ProviderError("image %r is neither a numeric image id nor a plain slug" % (spec.image,))
        tags = ",".join(_tag(k, v) for k, v in sorted(spec.labels.items()))
        args = ["droplet", "create", "gb-%s" % uuid.uuid4().hex[:10], "--region", spec.region, "--size", spec.size, "--image", spec.image,
                "--tag-names", tags]
        if spec.user_data:
            args += ["--user-data", spec.user_data]
        rc, out, err = self._run(args)
        if rc != 0:
            raise self._fail("droplet create", rc, err)
        found = self._droplets(self._json(out, "droplet create"))
        iid = str(found[0].get("id", "")) if found else ""
        if not _ID_RE.match(iid):
            raise ProviderError("doctl droplet create returned no droplet id")
        return iid

    def _get(self, iid):
        """The droplet dict, or None when it does not exist."""
        rc, out, err = self._run(["droplet", "get", iid])
        if rc != 0:
            if self._missing(err):
                return None
            raise self._fail("droplet get", rc, err)
        found = self._droplets(self._json(out, "droplet get"))
        return found[0] if found else None

    def _owned(self, instance_id, what):
        """(id, droplet or None): None when the machine does not exist, NotOwned when it exists without this provider's tag. The ONE gate every destructive call passes."""
        iid = self._clean_id(instance_id)
        if iid is None:
            return None, None
        d = self._get(iid)
        if d is None:
            return iid, None
        if _labels(d.get("tags")).get(self.owner[0]) != self.owner[1]:
            raise NotOwned("%s does not carry the ownership tag %s=%s: %s refused" % ((instance_id,) + self.owner + (what,)))
        return iid, d

    def destroy(self, instance_id):
        iid, d = self._owned(instance_id, "destroy")
        if d is None:
            return                                                       # not one of ours to know: gone is success
        rc, out, err = self._run(["droplet", "delete", iid, "--force"])  # BY ID, after the tag check; never --tag-name
        if rc != 0 and not self._missing(err):
            raise self._fail("droplet delete", rc, err)

    def status(self, instance_id):
        iid = self._clean_id(instance_id)
        if iid is None:
            return GONE
        d = self._get(iid)
        if d is None:
            return GONE
        return PENDING if d.get("status") == "new" else RUNNING

    def list(self, labels):
        rc, out, err = self._run(["droplet", "list", "--tag-name", self._own_tag()])
        if rc != 0:
            raise self._fail("droplet list", rc, err)
        found = []
        for d in self._droplets(self._json(out, "droplet list")):
            tags = _labels(d.get("tags"))
            if not all(tags.get(k) == v for k, v in labels.items()):
                continue                                                # a filter is the CLI's word; the tags are the proof
            region = str((d.get("region") or {}).get("slug", ""))
            if region not in self._regions or d.get("status") == "archive":
                continue
            found.append(Instance(str(d.get("id")), PENDING if d.get("status") == "new" else RUNNING, tags, str(d.get("size_slug", "")), region, 0.0))
        return found

    # -- what an image build needs of a machine (the parts DigitalOcean can do) ----------------------------------------
    def stop(self, instance_id):
        iid, d = self._owned(instance_id, "stop")
        if d is None or d.get("status") == "off":
            return
        # No --wait: doctl would block for as long as the shutdown takes, and the runner's own limit is 120 s (a timeout would read as a failed stop of a machine that IS stopping).
        # `stop` returns once the shutdown is REQUESTED; a caller that needs it finished polls `raw_state` for "stopped".
        rc, out, err = self._run(["droplet-action", "shutdown", iid])
        if rc != 0 and not self._missing(err):
            raise self._fail("droplet-action shutdown", rc, err)

    def raw_state(self, instance_id):
        iid = self._clean_id(instance_id)
        if iid is None:
            return "gone"
        d = self._get(iid)
        if d is None:
            return "gone"
        return {"new": "pending", "active": "running", "off": "stopped", "archive": "terminated"}.get(str(d.get("status")), str(d.get("status") or "gone"))

    def console_output(self, instance_id):
        raise ProviderError("DigitalOcean has no API to read a droplet's console: the image-build handshake (a marker on the console) is AWS-only")
