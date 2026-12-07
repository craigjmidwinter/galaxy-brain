"""The AWS adapter: EC2 through the `aws` command line, driven ONLY through a runner the caller injects.

NOTHING IN THIS MODULE CAN MAKE A REAL CALL. It imports no subprocess, no socket and no SDK; every `aws` invocation goes through `runner(argv, env) -> (rc, stdout, stderr)`
which the caller supplies. The tests give it an in-memory EC2 (`tests/fake_aws.py`); the real command runner is a different module (`gb cloud`, part c) that
exists only behind the default-off switch. A test asserts the absence of the imports so this stays true.

THE CREDENTIAL RULES (the sentinel-secret test, `tests/test_cloud_aws.py`, plants a recognisable secret in every credential variable and proves each of these):
  * a credential reaches the runner ONLY in `env`, never in argv (an argv is visible to every process on the box and lands in logs and error messages);
  * only the names in `ENV_PASS` are passed on, so a caller's whole environment is not handed to the CLI;
  * every message this module raises or returns is scrubbed: the VALUE of each credential variable, and anything shaped like an access key id, is replaced before text leaves;
  * `repr`/`str` of the provider, a spec and the ledger never contain a credential: the provider holds none (it holds the env mapping the caller gave it, which `__repr__` does not print);
  * the user-data a spec carries is text the CALLER wrote and goes into argv as given: it must never carry a secret, and `Spec.as_dict` reports only its length.

OWNERSHIP: every instance is tagged `galaxy-brain-fleet=<fleet>` (the interface's ownership label); `list` filters on the tag, so nothing else in the account is listed
or destroyed. `price` is a static table (dollars per hour, on-demand Linux, refreshed by hand, an ESTIMATE used only for the cost cap), never a pricing API call.

Stdlib only; Python 3.8.
"""
from __future__ import annotations

import json
import re

from .provider import GONE, PENDING, RUNNING, Image, Instance, NotOwned, Provider, ProviderError

#: Environment variable NAMES passed on to the CLI. Credentials are among them; the values never appear anywhere but the runner's `env`.
ENV_PASS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_DEFAULT_REGION", "AWS_REGION",
            "AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE", "PATH", "HOME")
#: The ones whose VALUES are secrets and are scrubbed from every message.
SECRET_ENV = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")

#: Dollars per hour, on-demand Linux. An estimate for the cost cap, refreshed by hand; unknown sizes are refused.
PRICES = {"t3.nano": 0.0052, "t3.micro": 0.0104, "t3.small": 0.0208, "t3.medium": 0.0416, "t3.large": 0.0832}

_KEY_ID = re.compile(r"\b(?:AKIA|ASIA|AIDA|AROA)[A-Z0-9]{12,20}\b")
_MAX_MSG = 300
_NOT_FOUND = ("InvalidInstanceID.NotFound", "InvalidInstanceID.Malformed")
_ID_RE = re.compile(r"\Ai-[0-9a-f]{8,17}\Z")
_AMI_RE = re.compile(r"\Aami-[0-9a-f]{8,17}\Z")
_SNAP_RE = re.compile(r"\Asnap-[0-9a-f]{8,17}\Z")
_IMG_NAME = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9()./_-]{2,127}\Z")
_LABEL = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/=+@-]{0,127}\Z")
#: Dollars per GB-month for a standard EBS snapshot, and the size of a testbox image. An image costs this EVERY month it exists, whether or not anything is running.
SNAPSHOT_USD_PER_GB_MONTH = 0.05
IMAGE_GB = 8
_HOST_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9.-]{0,252}\Z")
_SG_RE = re.compile(r"\Asg-[0-9a-f]{8,17}\Z")
_HOSTKEY_RE = re.compile(r"\A(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) ([A-Za-z0-9+/]{20,}={0,2})(?: .*)?\Z")
_LIVE_FILTER = "pending,running,stopping,stopped"


def _epoch(stamp):
    """Seconds since the epoch for an ISO-8601 UTC stamp like 2026-11-30T12:00:00.000Z; 0.0 for anything else (an image with no usable date sorts oldest, so it is the first removed)."""
    import datetime
    try:
        return datetime.datetime.strptime(str(stamp)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()
    except ValueError:
        return 0.0


def scrub(text, env=None):
    """`text` with each secret variable's value and anything shaped like an access key id replaced, truncated. Never raises."""
    text = text if isinstance(text, str) else repr(text)
    for name in SECRET_ENV:
        value = (env or {}).get(name)
        if value:
            text = text.replace(value, "[%s]" % name)
    text = _KEY_ID.sub("[access-key-id]", text)
    return text[:_MAX_MSG]


class AwsCliProvider(Provider):
    name = "aws"
    supports_images = True

    def image_month_usd(self):
        return self.image_monthly_usd(1)

    def __init__(self, runner, regions, owner, env=None, aws="aws"):
        if not callable(runner):
            raise TypeError("a runner is required: this adapter never starts a process itself")
        if not (isinstance(owner, (tuple, list)) and len(owner) == 2 and all(isinstance(x, str) and x for x in owner)):
            raise ValueError("owner is the (key, value) tag every machine carries, e.g. (\"gb\", \"testbox\")")
        self.owner = (owner[0], owner[1])
        if not regions:
            raise ValueError("at least one region is required (list() looks only in the regions it is given)")
        self._runner = runner
        self._regions = tuple(regions)
        self._env = {k: v for k, v in dict(env or {}).items() if k in ENV_PASS and isinstance(v, str)}
        self._aws = aws

    def __repr__(self):
        return "<AwsCliProvider regions=%s>" % (",".join(self._regions),)        # never the environment

    # -- plumbing -------------------------------------------------------------------------------------------------
    def _run(self, args, region):
        argv = [self._aws, "ec2"] + list(args) + ["--region", region, "--output", "json", "--no-cli-pager"]
        try:
            rc, out, err = self._runner(argv, dict(self._env))
        except ProviderError:
            raise
        except Exception as exc:                                        # a runner that blew up: say what, scrubbed
            raise ProviderError("aws runner failed: %s" % scrub("%s: %s" % (type(exc).__name__, exc), self._env))
        return rc, out or "", err or ""

    def _fail(self, what, rc, err):
        return ProviderError("aws %s failed (exit %s): %s" % (what, rc, scrub(err.strip(), self._env)))

    @staticmethod
    def _json(out, what):
        try:
            return json.loads(out)
        except ValueError:
            raise ProviderError("aws %s returned text that is not JSON" % what)

    # -- the interface --------------------------------------------------------------------------------------------
    def price(self, spec):
        if spec.size not in PRICES:
            raise ProviderError("no price for size %r in the static table (%s)" % (spec.size, ", ".join(sorted(PRICES))))
        return PRICES[spec.size]

    def create(self, spec):
        if spec.labels.get(self.owner[0]) != self.owner[1]:
            raise ProviderError("refusing to create a machine that does not carry this provider's ownership tag %s=%s" % self.owner)
        self.price(spec)                                                # an unknown size is refused before any call
        tags = [{"Key": k, "Value": v} for k, v in sorted(spec.labels.items())]
        args = ["run-instances", "--image-id", spec.image, "--instance-type", spec.size, "--count", "1",
                "--instance-initiated-shutdown-behavior", "terminate",
                "--metadata-options", "HttpTokens=required,HttpEndpoint=enabled",
                "--tag-specifications", json.dumps([{"ResourceType": "instance", "Tags": tags}], separators=(",", ":"))]
        if spec.user_data:
            args += ["--user-data", spec.user_data]
        rc, out, err = self._run(args, spec.region)
        if rc != 0:
            raise self._fail("run-instances", rc, err)
        data = self._json(out, "run-instances")
        try:
            iid = data["Instances"][0]["InstanceId"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError("aws run-instances returned no instance id")
        if not _ID_RE.match(str(iid)):
            raise ProviderError("aws run-instances returned an id that is not an instance id")
        return "%s:%s" % (spec.region, iid)

    def _split(self, instance_id):
        region, _, iid = str(instance_id).partition(":")
        if region not in self._regions or not _ID_RE.match(iid):
            return None, None
        return region, iid

    def destroy(self, instance_id):
        region, iid = self._split(instance_id)
        if region is None:
            return                                                       # not one of ours to know: gone is success
        # OWNERSHIP FIRST: describe the machine and read its tags; terminate only one that carries this provider's tag. A stale or wrong id must never delete something else in
        # the account. (The operator's IAM policy, conditioned on the same tag, is the hard stop; this check is the one that explains itself.)
        rc, out, err = self._run(["describe-instances", "--instance-ids", iid], region)
        if rc != 0:
            if any(code in err for code in _NOT_FOUND):
                return
            raise self._fail("describe-instances", rc, err)
        tags = {}
        found = False
        for res in self._json(out, "describe-instances").get("Reservations", []):
            for inst in res.get("Instances", []):
                if (inst.get("State") or {}).get("Name") == "terminated":
                    continue
                found = True
                tags = {t.get("Key"): t.get("Value") for t in inst.get("Tags", [])}
        if not found:
            return
        if tags.get(self.owner[0]) != self.owner[1]:
            raise NotOwned("%s does not carry the ownership tag %s=%s: not terminated" % ((instance_id,) + self.owner))
        rc, out, err = self._run(["terminate-instances", "--instance-ids", iid], region)
        if rc != 0:
            if any(code in err for code in _NOT_FOUND):
                return
            raise self._fail("terminate-instances", rc, err)

    def status(self, instance_id):
        region, iid = self._split(instance_id)
        if region is None:
            return GONE
        rc, out, err = self._run(["describe-instances", "--instance-ids", iid], region)
        if rc != 0:
            if any(code in err for code in _NOT_FOUND):
                return GONE
            raise self._fail("describe-instances", rc, err)
        for res in self._json(out, "describe-instances").get("Reservations", []):
            for inst in res.get("Instances", []):
                state = (inst.get("State") or {}).get("Name", "")
                if state == "pending":
                    return PENDING
                if state in ("running", "stopping", "stopped"):
                    return RUNNING
        return GONE

    def list(self, labels):
        found = []
        for region in self._regions:
            args = ["describe-instances", "--filters", "Name=instance-state-name,Values=%s" % _LIVE_FILTER]
            args += ["Name=tag:%s,Values=%s" % (k, v) for k, v in sorted(labels.items())]
            rc, out, err = self._run(args, region)
            if rc != 0:
                raise self._fail("describe-instances", rc, err)
            for res in self._json(out, "describe-instances").get("Reservations", []):
                for inst in res.get("Instances", []):
                    tags = {t.get("Key"): t.get("Value") for t in inst.get("Tags", [])}
                    if not all(tags.get(k) == v for k, v in labels.items()):
                        continue                                        # a filter is the CLI's word; the tags are the proof
                    state = (inst.get("State") or {}).get("Name", "")
                    found.append(Instance("%s:%s" % (region, inst.get("InstanceId")), PENDING if state == "pending" else RUNNING,
                                          tags, inst.get("InstanceType", ""), region, 0.0))
        return found

    # -- images -----------------------------------------------------------------------------------------------------
    @staticmethod
    def image_monthly_usd(images=1):
        """What `images` testbox images cost per month in snapshot storage (about $0.40 each): a recurring cost, unlike an instance-hour."""
        return images * IMAGE_GB * SNAPSHOT_USD_PER_GB_MONTH

    def _tags_of(self, raw):
        return {t.get("Key"): t.get("Value") for t in (raw or [])}

    def _split_ami(self, image_id):
        region, _, aid = str(image_id).partition(":")
        if region not in self._regions or not _AMI_RE.match(aid):
            return None, None
        return region, aid

    def create_image(self, instance_id, name, labels):
        region, iid = self._split(instance_id)
        if region is None:
            raise ProviderError("%r is not a machine id this provider knows" % (instance_id,))
        if not isinstance(name, str) or not _IMG_NAME.match(name):
            raise ProviderError("an image name is 3-128 plain characters, got %r" % (name,))
        if labels.get(self.owner[0]) != self.owner[1]:
            raise ProviderError("an image must carry this provider's ownership tag %s=%s" % self.owner)
        for k, v in labels.items():
            if not (isinstance(k, str) and isinstance(v, str) and _LABEL.match(k) and _LABEL.match(v)):
                raise ProviderError("image label %r=%r is not a plain tag" % (k, v))
        rc, out, err = self._run(["describe-instances", "--instance-ids", iid], region)
        if rc != 0:
            raise self._fail("describe-instances", rc, err)
        found = [i for res in self._json(out, "describe-instances").get("Reservations", []) for i in res.get("Instances", [])]
        if not found:
            raise ProviderError("%s is not a machine" % instance_id)
        inst = found[0]
        if self._tags_of(inst.get("Tags")).get(self.owner[0]) != self.owner[1]:
            raise NotOwned("%s does not carry the ownership tag %s=%s: no image made" % ((instance_id,) + self.owner))
        if (inst.get("State") or {}).get("Name") != "stopped":
            raise ProviderError("%s is not stopped: an image of a running machine is not made (it would reboot it and capture a half-scrubbed disk)" % instance_id)
        tags = [{"Key": k, "Value": v} for k, v in sorted(labels.items())]
        # No sharing argument of any kind: an image is private to the account unless someone ELSE changes it, and nothing here ever does.
        spec = [{"ResourceType": "image", "Tags": tags}, {"ResourceType": "snapshot", "Tags": tags}]
        rc, out, err = self._run(["create-image", "--instance-id", iid, "--name", name, "--tag-specifications", json.dumps(spec, separators=(",", ":"))], region)
        if rc != 0:
            raise self._fail("create-image", rc, err)
        aid = str(self._json(out, "create-image").get("ImageId", ""))
        if not _AMI_RE.match(aid):
            raise ProviderError("aws create-image returned an id that is not an image id")
        return "%s:%s" % (region, aid)

    def _shared(self, region, aid):
        """True when the image's launch permissions name anyone: another account or `all`. `Public` alone does not show an account share, so ask."""
        rc, out, err = self._run(["describe-image-attribute", "--image-id", aid, "--attribute", "launchPermission"], region)
        if rc != 0:
            raise self._fail("describe-image-attribute", rc, err)             # fail closed: an image whose sharing is unknown is not used
        return bool(self._json(out, "describe-image-attribute").get("LaunchPermissions"))

    def _images_from(self, region, data, check_shared=True):
        for img in data.get("Images", []):
            tags = self._tags_of(img.get("Tags"))
            snaps = tuple(str(b["Ebs"]["SnapshotId"]) for b in img.get("BlockDeviceMappings", []) if isinstance(b.get("Ebs"), dict) and b["Ebs"].get("SnapshotId"))
            yield Image("%s:%s" % (region, img.get("ImageId")), str(img.get("State", "")), tags, snaps, _epoch(img.get("CreationDate")),
                        bool(img.get("Public")) or (check_shared and _AMI_RE.match(str(img.get("ImageId"))) is not None and self._shared(region, img["ImageId"])))

    def list_images(self, labels):
        if not labels:
            raise ProviderError("list_images needs at least the ownership label")
        found = []
        for region in self._regions:
            args = ["describe-images", "--owners", "self"] + ["--filters"] + ["Name=tag:%s,Values=%s" % (k, v) for k, v in sorted(labels.items())]
            rc, out, err = self._run(args, region)
            if rc != 0:
                raise self._fail("describe-images", rc, err)
            for img in self._images_from(region, self._json(out, "describe-images")):
                if all(img.labels.get(k) == v for k, v in labels.items()):
                    found.append(img)
        return found

    def deregister_image(self, image_id):
        region, aid = self._split_ami(image_id)
        if region is None:
            return
        rc, out, err = self._run(["describe-images", "--owners", "self", "--image-ids", aid], region)
        if rc != 0:
            if "InvalidAMIID" in err:
                return
            raise self._fail("describe-images", rc, err)
        imgs = list(self._images_from(region, self._json(out, "describe-images"), check_shared=False))
        if not imgs:
            return
        img = imgs[0]
        if img.labels.get(self.owner[0]) != self.owner[1]:
            raise NotOwned("%s does not carry the ownership tag %s=%s: not removed" % ((image_id,) + self.owner))
        rc, out, err = self._run(["deregister-image", "--image-id", aid], region)
        if rc != 0 and "InvalidAMIID" not in err:
            raise self._fail("deregister-image", rc, err)
        for sid in img.snapshots:
            if not _SNAP_RE.match(sid):
                continue
            rc, out, err = self._run(["describe-snapshots", "--owner-ids", "self", "--snapshot-ids", sid], region)
            if rc != 0:
                if "InvalidSnapshot" in err:
                    continue
                raise self._fail("describe-snapshots", rc, err)
            snaps = self._json(out, "describe-snapshots").get("Snapshots", [])
            if not snaps or self._tags_of(snaps[0].get("Tags")).get(self.owner[0]) != self.owner[1]:
                continue                                                  # an untagged snapshot is not ours to delete
            rc, out, err = self._run(["delete-snapshot", "--snapshot-id", sid], region)
            if rc != 0 and "InvalidSnapshot" not in err:
                raise self._fail("delete-snapshot", rc, err)

    # -- what an image build needs of a machine ----------------------------------------------------------------------
    def _describe_owned(self, instance_id, what):
        """(region, iid, instance dict or None). None when the machine does not exist. NotOwned when it exists without this provider's tag."""
        region, iid = self._split(instance_id)
        if region is None:
            return None, None, None
        rc, out, err = self._run(["describe-instances", "--instance-ids", iid], region)
        if rc != 0:
            if any(code in err for code in _NOT_FOUND):
                return region, iid, None
            raise self._fail("describe-instances", rc, err)
        found = [i for res in self._json(out, "describe-instances").get("Reservations", []) for i in res.get("Instances", [])
                 if (i.get("State") or {}).get("Name") != "terminated"]
        if not found:
            return region, iid, None
        if self._tags_of(found[0].get("Tags")).get(self.owner[0]) != self.owner[1]:
            raise NotOwned("%s does not carry the ownership tag %s=%s: %s refused" % ((instance_id,) + self.owner + (what,)))
        return region, iid, found[0]

    def stop(self, instance_id):
        region, iid, inst = self._describe_owned(instance_id, "stop")
        if inst is None or (inst.get("State") or {}).get("Name") in ("stopped", "stopping"):
            return
        rc, out, err = self._run(["stop-instances", "--instance-ids", iid], region)
        if rc != 0 and not any(code in err for code in _NOT_FOUND):
            raise self._fail("stop-instances", rc, err)

    def raw_state(self, instance_id):
        region, iid = self._split(instance_id)
        if region is None:
            return "gone"
        rc, out, err = self._run(["describe-instances", "--instance-ids", iid], region)
        if rc != 0:
            if any(code in err for code in _NOT_FOUND):
                return "gone"
            raise self._fail("describe-instances", rc, err)
        for res in self._json(out, "describe-instances").get("Reservations", []):
            for inst in res.get("Instances", []):
                return str((inst.get("State") or {}).get("Name") or "gone")
        return "gone"

    def console_output(self, instance_id):
        region, iid, inst = self._describe_owned(instance_id, "console read")
        if inst is None:
            return ""
        rc, out, err = self._run(["get-console-output", "--instance-id", iid, "--latest"], region)
        if rc != 0:
            raise self._fail("get-console-output", rc, err)
        return str(self._json(out, "get-console-output").get("Output") or "")[-65536:]

    # -- what a join needs to know ------------------------------------------------------------------------------------
    def address(self, instance_id):
        region, iid, inst = self._describe_owned(instance_id, "address read")
        if inst is None:
            return ""
        for key in ("PublicDnsName", "PublicIpAddress", "PrivateIpAddress"):
            value = str(inst.get(key) or "")
            if _HOST_RE.match(value):
                return value
        return ""

    def ingress(self, instance_id):
        region, iid, inst = self._describe_owned(instance_id, "firewall read")
        if inst is None:
            return []
        groups = [str(g.get("GroupId")) for g in inst.get("SecurityGroups", []) if _SG_RE.match(str(g.get("GroupId")))]
        if not groups or len(groups) != len(inst.get("SecurityGroups", [])):
            # FAIL CLOSED: a machine always has a group, so none (or one we cannot name) means we cannot say what is open, and "no rules" would read as "nothing open".
            raise ProviderError("%s: its security groups cannot be read (none, or an id this adapter does not recognise)" % instance_id)
        rc, out, err = self._run(["describe-security-groups", "--group-ids"] + groups, region)
        if rc != 0:
            raise self._fail("describe-security-groups", rc, err)       # fail closed: a join is refused when the rules cannot be read
        found = self._json(out, "describe-security-groups").get("SecurityGroups", [])
        if sorted(str(g.get("GroupId")) for g in found) != sorted(groups):
            raise ProviderError("%s: describe-security-groups did not return every group asked for: the rules are not fully known" % instance_id)
        rules = []
        for grp in found:
            for perm in grp.get("IpPermissions", []):
                base = {"group": str(grp.get("GroupId")), "proto": str(perm.get("IpProtocol")), "from": perm.get("FromPort", -1), "to": perm.get("ToPort", -1)}
                sources = ([r.get("CidrIp") for r in perm.get("IpRanges", [])] + [r.get("CidrIpv6") for r in perm.get("Ipv6Ranges", [])]
                           + ["sg:%s" % p.get("GroupId") for p in perm.get("UserIdGroupPairs", [])] + ["pl:%s" % p.get("PrefixListId") for p in perm.get("PrefixListIds", [])])
                for source in sources:
                    rules.append(dict(base, source=str(source)))
                if not sources:
                    rules.append(dict(base, source="unknown"))             # a rule we cannot attribute to a source counts as open
        return rules

    def host_keys(self, instance_id):
        text = self.console_output(instance_id)
        keys, inside = [], False
        for line in text.splitlines():
            line = line.strip()
            if "BEGIN SSH HOST KEY KEYS" in line:
                inside = True
            elif "END SSH HOST KEY KEYS" in line:
                inside = False
            elif inside:
                m = _HOSTKEY_RE.match(line)
                if m:
                    keys.append("%s %s" % (m.group(1), m.group(2)))
        return keys
