"""The provider interface every cloud adapter implements, and the plain data it speaks in.

One interface, five calls (katra epic `cloud-runners`, "The provider adapter interface"): `create`, `destroy`, `list`, `status`, `price`. Nothing outside
an adapter knows the provider. An adapter is judged by `tests/test_cloud_conformance.py`, which runs the SAME tests against the in-memory fake and (later) against
each adapter driven through a fake command runner, so the interface is proven with no account and no spend.

OWNERSHIP IS A LABEL, NOT A GUESS. Every instance this fleet creates carries `OWNER_LABEL: <fleet id>`. `list` returns only instances carrying it, and the kill switch
destroys only those: an account's other machines are never listed, counted or touched. The label is added by the interface (`Spec.with_owner`), so an adapter cannot forget it.

Stdlib only; Python 3.8.
"""
from __future__ import annotations

import re

#: The label key every machine this fleet owns carries; the value is the fleet id. Adapters map it onto the provider's own tag/label mechanism.
OWNER_LABEL = "galaxy-brain-fleet"
#: The label every machine carries naming the epoch second it must be gone by (written by the Governor at create). `list` returns it with the labels, so a machine whose
#: ledger entry was lost is still reaped, and still counted against the cap, by its own deadline.
EXPIRES_LABEL = "gb-expires"
#: Lifecycle states `status` reports.
PENDING, RUNNING, GONE = "pending", "running", "gone"
STATES = (PENDING, RUNNING, GONE)

_LABEL_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,62}\Z")
_FLEET_RE = _LABEL_RE


class CloudError(Exception):
    """Base class: anything this package refuses or a provider fails at."""


class CapExceeded(CloudError):
    """Refused BEFORE any provider call: creating this machine would pass the cost cap, the instance limit or the TTL ceiling."""


class ProviderError(CloudError):
    """A provider call failed (its message never carries a credential or the raw response body)."""


class NotOwned(ProviderError):
    """A destroy was refused because the machine does not carry this provider's ownership tag: nothing was terminated."""


class Spec(object):
    """What to start: size, region, image, labels, user-data and the machine's TTL in seconds.

    `ttl_s` is mandatory and has no default: a machine that can run forever is a bill nobody asked for. `user_data` is text handed to the machine at boot; it
    must never carry a secret (the sentinel test in the AWS part enforces that for the adapter).
    """

    __slots__ = ("size", "region", "image", "labels", "user_data", "ttl_s")

    def __init__(self, size, region, image, ttl_s, labels=None, user_data=""):
        for name, value in (("size", size), ("region", region), ("image", image)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Spec.%s must be a non-empty string" % name)
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, int) or ttl_s <= 0:
            raise ValueError("Spec.ttl_s must be a positive int number of seconds, got %r" % (ttl_s,))
        labels = dict(labels or {})
        for k, v in labels.items():
            if not (isinstance(k, str) and isinstance(v, str) and _LABEL_RE.match(k) and (v == "" or _LABEL_RE.match(v))):
                raise ValueError("a label is a plain name and a plain value (letters, digits, . _ -), got %r=%r" % (k, v))
        if not isinstance(user_data, str):
            raise ValueError("Spec.user_data must be text")
        self.size, self.region, self.image = size.strip(), region.strip(), image.strip()
        self.ttl_s, self.labels, self.user_data = ttl_s, labels, user_data

    def with_label(self, key, value):
        """A copy carrying `key=value`. Refuses a spec that already carries that key with a different value."""
        if not (isinstance(key, str) and isinstance(value, str) and _LABEL_RE.match(key) and _LABEL_RE.match(value)):
            raise ValueError("a label is a plain name and a plain value, got %r=%r" % (key, value))
        have = self.labels.get(key)
        if have not in (None, value):
            raise ValueError("this spec already has %s=%s" % (key, have))
        labels = dict(self.labels)
        labels[key] = value
        return Spec(self.size, self.region, self.image, self.ttl_s, labels, self.user_data)

    def with_owner(self, fleet):
        """A copy carrying the ownership label. Refuses a spec that already claims a different fleet."""
        if not isinstance(fleet, str) or not _FLEET_RE.match(fleet):
            raise ValueError("the fleet id is a plain name, got %r" % (fleet,))
        have = self.labels.get(OWNER_LABEL)
        if have not in (None, fleet):
            raise ValueError("this spec already names fleet %r" % have)
        labels = dict(self.labels)
        labels[OWNER_LABEL] = fleet
        return Spec(self.size, self.region, self.image, self.ttl_s, labels, self.user_data)

    def as_dict(self):
        return {"size": self.size, "region": self.region, "image": self.image, "ttl_s": self.ttl_s,
                "labels": dict(self.labels), "user_data_bytes": len(self.user_data.encode("utf-8"))}


class Instance(object):
    """One machine as a provider reports it."""

    __slots__ = ("id", "state", "labels", "size", "region", "created_at")

    def __init__(self, id, state, labels, size="", region="", created_at=0.0):
        self.id, self.state, self.labels = id, state, dict(labels)
        self.size, self.region, self.created_at = size, region, created_at

    def owned_by(self, fleet):
        return self.labels.get(OWNER_LABEL) == fleet


class Image(object):
    """One machine image as a provider reports it. `public` is whatever the provider says about who can launch it: a testbox image must never be public."""

    __slots__ = ("id", "state", "labels", "snapshots", "created_at", "public")

    def __init__(self, id, state, labels, snapshots=(), created_at=0.0, public=False):
        self.id, self.state, self.labels = id, state, dict(labels)
        self.snapshots, self.created_at, self.public = tuple(snapshots), created_at, bool(public)


class Provider(object):
    """The interface. An adapter subclasses this and implements all five; a call it does not support raises, it never pretends.

    `owner` is the `(key, value)` tag every machine this fleet creates carries (set by the adapter's constructor, from the operator's config). It is the ONLY thing that makes a
    machine ours: `list` filters on it, and `destroy` REFUSES (raising `NotOwned`, terminating nothing) a machine that does not carry it, so a wrong or stale id can never
    delete something else in the account.
    """

    name = "abstract"
    owner = (OWNER_LABEL, "")
    supports_images = False         # an adapter that can make images sets this True and implements the image calls and `image_month_usd`

    def create(self, spec):
        """Start one machine from `spec` (already carrying the ownership label). Returns the instance id. Refusing on the cost cap is NOT the adapter's job: the
        `Governor` does it before this is called."""
        raise NotImplementedError

    def destroy(self, instance_id):
        """Stop and delete the machine with its disk. IDEMPOTENT: an instance that is already gone is success, not an error. A machine that EXISTS but does not carry
        `owner` is refused with `NotOwned` and left running."""
        raise NotImplementedError

    def list(self, labels):
        """The machines carrying ALL of `labels` (the ownership label among them): never anything else in the account."""
        raise NotImplementedError

    def status(self, instance_id):
        """One of `STATES`; an unknown or deleted id is GONE."""
        raise NotImplementedError

    def price(self, spec):
        """Dollars per hour for `spec`, from a static table in the adapter, refreshed by hand. NEVER a live pricing call."""
        raise NotImplementedError

    def image_month_usd(self):
        """What ONE image costs per month in snapshot storage, from a static table like `price`. It recurs every month the image exists, so the cost cap counts it."""
        return 0.0

    # -- machine images (optional: an adapter that cannot do them says so) ---------------------------------------------
    def create_image(self, instance_id, name, labels):
        """Make a PRIVATE image of a STOPPED machine that carries `owner`, tagging the image and its snapshots with `labels` (which must carry `owner` too). Returns the image
        id. Refuses (`NotOwned`) a machine without the tag and (`ProviderError`) one that is not stopped. There is no call anywhere in this interface that makes an image
        public, and adapters must not grow one."""
        raise ProviderError("this provider cannot make images")

    def list_images(self, labels):
        """The images this account owns that carry ALL of `labels`. Never an image another account owns or shares."""
        raise ProviderError("this provider cannot list images")

    def deregister_image(self, image_id):
        """Remove an image and the snapshots behind it, but only those carrying `owner`. IDEMPOTENT. An image without `owner` is refused with `NotOwned`; a snapshot without
        it is left alone."""
        raise ProviderError("this provider cannot remove images")

    # -- the three things an image build needs of a machine (optional, like the image calls) -----------------------------
    def stop(self, instance_id):
        """Stop (not delete) a machine that carries `owner`; a machine without it is refused with `NotOwned`. Idempotent."""
        raise ProviderError("this provider cannot stop machines")

    def raw_state(self, instance_id):
        """The provider's own word for the machine's state: one of "pending", "running", "stopping", "stopped", "terminated", or "gone" for an unknown id. `status` folds
        these into three; an image build needs to know a machine has really STOPPED."""
        raise ProviderError("this provider cannot report a machine's raw state")

    def console_output(self, instance_id):
        """The tail (at most 64 KiB) of the machine's console, from a machine that carries `owner`. The way a machine with no credentials of its own reports to its controller."""
        raise ProviderError("this provider cannot read a console")

    # -- what `create --join` needs to know about a machine (optional) ------------------------------------------------------
    def address(self, instance_id):
        """Where to reach the machine over ssh: the host name or IP to use (its public one if it has one, else its private one), or "" while it has none. Read-only."""
        raise ProviderError("this provider cannot report a machine's address")

    def ingress(self, instance_id):
        """Every inbound firewall rule that applies to the machine, as dicts `{"group", "proto", "from", "to", "source"}`: one per source (a CIDR, or `sg:<id>` for a rule that
        names another group), `from`/`to` the port range (-1 for all), `proto` "tcp", "udp", "icmp" or "-1" for all. Read-only."""
        raise ProviderError("this provider cannot report a machine's firewall rules")

    def host_keys(self, instance_id):
        """The machine's SSH host PUBLIC keys as `known_hosts` key lines (`<key type> <base64 key blob>`), read from the machine's own console through the provider's API, so a
        party on the NETWORK between the controller and the machine cannot substitute its own. (The machine itself writes its console, so this pins the key against a man in the
        middle, not against the machine lying about itself.) [] if it has not printed them yet."""
        raise ProviderError("this provider cannot report a machine's host keys")
