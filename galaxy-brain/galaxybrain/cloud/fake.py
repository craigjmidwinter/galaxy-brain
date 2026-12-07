"""An in-memory provider: no account, no network, no spend. What the conformance tests and every later layer run against first.

It keeps a CALL LOG (`calls`) so a test can assert what was NOT called: the cost cap must refuse before `create` is ever reached, and that is only checkable
if a refused request leaves the log without a `create`. It also holds machines it did not create (`add_foreign`) to prove the ownership label keeps `list`,
`destroy_all` and the kill switch away from the rest of an account.
"""
from __future__ import annotations

from .provider import Image, GONE, OWNER_LABEL, PENDING, RUNNING, Instance, NotOwned, Provider, ProviderError

#: Dollars per hour, a static table like an adapter's. Unknown sizes are refused, not guessed.
PRICES = {"t.tiny": 0.01, "t.small": 0.02, "t.large": 0.10}


class FakeProvider(Provider):
    name = "fake"
    supports_images = True

    def image_month_usd(self):
        return self._image_usd

    def __init__(self, clock=None, prices=None, boot_calls=0, owner=(OWNER_LABEL, "fleet-a"), image_usd=0.0):
        self.owner = tuple(owner)
        self._image_usd = image_usd
        self._clock = clock or (lambda: 0.0)
        self._prices = dict(PRICES if prices is None else prices)
        self._boot_calls = boot_calls            # status() calls before a new machine reads RUNNING (0 = immediately)
        self._items = {}                         # id -> Instance
        self._images = {}                        # id -> Image
        self._stopped = set()
        self.rules = {}                          # id -> ingress rules a test sets
        self.keys = {}                           # id -> host key lines a test sets
        self.consoles = {}                       # id -> console text a test sets, as a machine would print it
        self._snaps = {}                         # snapshot id -> labels
        self._polls = {}
        self._n = 0
        self.calls = []                          # (name, arg) in order, for "never called" assertions
        self.fail_create = False                 # a test switch: the next create raises ProviderError

    # -- the interface --------------------------------------------------------------------------------------------
    def create(self, spec):
        self.calls.append(("create", spec.size))
        if self.fail_create:
            raise ProviderError("the fake was told to fail")
        if spec.labels.get(self.owner[0]) != self.owner[1]:
            raise ProviderError("refusing to create a machine that does not carry this provider's ownership tag %s=%s" % self.owner)
        self._price_of(spec.size)
        self._n += 1
        iid = "fake-%04d" % self._n
        self._items[iid] = Instance(iid, PENDING if self._boot_calls else RUNNING, spec.labels, spec.size, spec.region, self._clock())
        self._polls[iid] = 0
        return iid

    def destroy(self, instance_id):
        self.calls.append(("destroy", instance_id))
        item = self._items.get(instance_id)
        if item is None:
            return                               # idempotent: gone is success
        if item.labels.get(self.owner[0]) != self.owner[1]:
            raise NotOwned("%s does not carry the ownership tag %s=%s: not destroyed" % ((instance_id,) + self.owner))
        del self._items[instance_id]
        self._polls.pop(instance_id, None)

    def list(self, labels):
        self.calls.append(("list", tuple(sorted(labels.items()))))
        return [i for i in self._items.values() if all(i.labels.get(k) == v for k, v in labels.items())]

    def status(self, instance_id):
        self.calls.append(("status", instance_id))
        item = self._items.get(instance_id)
        if item is None:
            return GONE
        if item.state == PENDING:
            self._polls[instance_id] += 1
            if self._polls[instance_id] >= self._boot_calls:
                item.state = RUNNING
        return item.state

    def price(self, spec):
        self.calls.append(("price", spec.size))
        return self._price_of(spec.size)

    # -- build operations -----------------------------------------------------------------------------------------------
    def _owned_item(self, instance_id, what):
        item = self._items.get(instance_id)
        if item is not None and item.labels.get(self.owner[0]) != self.owner[1]:
            raise NotOwned("%s does not carry the ownership tag %s=%s: %s refused" % ((instance_id,) + self.owner + (what,)))
        return item

    def stop(self, instance_id):
        self.calls.append(("stop", instance_id))
        if self._owned_item(instance_id, "stop") is not None:
            self._stopped.add(instance_id)

    def raw_state(self, instance_id):
        self.calls.append(("raw_state", instance_id))
        item = self._items.get(instance_id)
        if item is None:
            return "gone"
        return "stopped" if instance_id in self._stopped else ("pending" if item.state == PENDING else "running")

    def console_output(self, instance_id):
        self.calls.append(("console_output", instance_id))
        self._owned_item(instance_id, "console read")
        return self.consoles.get(instance_id, "")[-65536:]

    # -- what a join needs to know ---------------------------------------------------------------------------------------
    def address(self, instance_id):
        self.calls.append(("address", instance_id))
        if self._owned_item(instance_id, "address read") is None:
            return ""
        return "%s.example.test" % instance_id if self._ready(instance_id) else ""

    def _ready(self, instance_id):
        return self._items[instance_id].state == RUNNING

    def ingress(self, instance_id):
        self.calls.append(("ingress", instance_id))
        self._owned_item(instance_id, "firewall read")
        return [dict(r) for r in self.rules.get(instance_id, [])]

    def host_keys(self, instance_id):
        self.calls.append(("host_keys", instance_id))
        self._owned_item(instance_id, "host key read")
        return list(self.keys.get(instance_id, []))

    # -- images -------------------------------------------------------------------------------------------------------
    def create_image(self, instance_id, name, labels):
        self.calls.append(("create_image", instance_id))
        item = self._items.get(instance_id)
        if item is None:
            raise ProviderError("%s is not a machine" % instance_id)
        if item.labels.get(self.owner[0]) != self.owner[1]:
            raise NotOwned("%s does not carry the ownership tag %s=%s: no image made" % ((instance_id,) + self.owner))
        if instance_id not in self._stopped:
            raise ProviderError("%s is not stopped: an image of a running machine is not made (it would reboot it)" % instance_id)
        if labels.get(self.owner[0]) != self.owner[1]:
            raise ProviderError("an image must carry this provider's ownership tag %s=%s" % self.owner)
        self._n += 1
        aid = "fake-img-%04d" % self._n
        self._images[aid] = Image(aid, "available", labels, ("fake-snap-%04d" % self._n,), self._clock())
        self._snaps["fake-snap-%04d" % self._n] = dict(labels)
        return aid

    def list_images(self, labels):
        self.calls.append(("list_images", tuple(sorted(labels.items()))))
        return [i for i in self._images.values() if all(i.labels.get(k) == v for k, v in labels.items())]

    def deregister_image(self, image_id):
        self.calls.append(("deregister_image", image_id))
        img = self._images.get(image_id)
        if img is None:
            return
        if img.labels.get(self.owner[0]) != self.owner[1]:
            raise NotOwned("%s does not carry the ownership tag %s=%s: not removed" % ((image_id,) + self.owner))
        del self._images[image_id]
        for sid in img.snapshots:
            if self._snaps.get(sid, {}).get(self.owner[0]) == self.owner[1]:
                del self._snaps[sid]

    # -- test helpers (not part of the interface) -----------------------------------------------------------------
    def _price_of(self, size):
        if size not in self._prices:
            raise ProviderError("no price for size %r in the static table" % size)
        return self._prices[size]

    def add_foreign(self, labels=None, size="t.tiny"):
        """A machine in the account that this fleet did NOT create (no ownership label unless `labels` gives another fleet's)."""
        self._n += 1
        iid = "fake-%04d" % self._n
        self._items[iid] = Instance(iid, RUNNING, labels or {"Name": "someone-elses"}, size, "r", self._clock())
        return iid

    def add_foreign_image(self, labels=None):
        self._n += 1
        aid = "fake-img-%04d" % self._n
        self._images[aid] = Image(aid, "available", labels or {"Name": "someone-elses"}, ("fake-snap-%04d" % self._n,), self._clock())
        self._snaps["fake-snap-%04d" % self._n] = dict(labels or {})
        return aid

    def count(self, name):
        return sum(1 for c in self.calls if c[0] == name)
