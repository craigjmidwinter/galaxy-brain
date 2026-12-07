"""The spend guards: a hard cost cap, a per-machine TTL ceiling, an instance limit and a kill switch, wrapped around ANY provider.

`Governor` is the only way a cloud machine is created. It refuses, with `CapExceeded` and BEFORE the provider is called, when creating the machine would pass any
limit, so a provider that is slow, misconfigured or hostile never gets the chance to cost money. The same wrapper guards the fake and every real adapter.

THE MONEY MODEL (worst case, on purpose). Creating a machine RESERVES `price_per_hour * ttl_hours`: what it costs if it runs its whole TTL. `committed` is what has
already been spent on machines that ended (`price * min(actual runtime, ttl)`) plus the reservations of the live ones. A create is refused when
`committed + this reservation > cap_usd`. A machine is destroyed at its TTL by `reap()`; until it is, its full reservation stays counted, so the cap is a ceiling on
what could be spent, never an estimate of what probably was.

TTL IS MANDATORY AND BOUNDED. `Spec.ttl_s` has no default; `Budget.max_ttl_s` is the longest any machine may be asked to live. `reap(now)` destroys every owned
machine whose `created + ttl` has passed, and the Governor does it before every create so a forgotten machine cannot block or hide behind a new one.

THE PROVIDER'S LISTING IS TRUTH, THE LEDGER IS MEMORY. The cap and the instance limit count what `provider.list()` returns under the owner tag as well as what the ledger holds, a
listed machine the ledger does not know is reserved at its worst case, and one past its `gb-expires` tag (stamped at create) is reaped.

THE KILL SWITCH asks the PROVIDER what the fleet owns (`list` by the ownership label), not the ledger, because a lost ledger must not leave machines running. It destroys
exactly those and nothing else in the account, then refuses further creates until `reset_kill()`.
"""
from __future__ import annotations

from .provider import EXPIRES_LABEL, GONE, CapExceeded, NotOwned, ProviderError, Spec


class Budget(object):
    """The limits. All three are required: there is no 'unlimited'."""

    __slots__ = ("cap_usd", "max_ttl_s", "max_instances", "allowed_types")

    def __init__(self, cap_usd, max_ttl_s, max_instances, allowed_types):
        if isinstance(cap_usd, bool) or not isinstance(cap_usd, (int, float)) or cap_usd <= 0:
            raise ValueError("cap_usd must be a positive number of dollars, got %r" % (cap_usd,))
        for name, v in (("max_ttl_s", max_ttl_s), ("max_instances", max_instances)):
            if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
                raise ValueError("%s must be a positive int, got %r" % (name, v))
        if (not isinstance(allowed_types, (list, tuple)) or not allowed_types
                or not all(isinstance(t, str) and t for t in allowed_types)):
            raise ValueError("allowed_types must be a non-empty list of instance types, got %r" % (allowed_types,))
        self.cap_usd, self.max_ttl_s, self.max_instances = float(cap_usd), max_ttl_s, max_instances
        self.allowed_types = tuple(allowed_types)


class Ledger(object):
    """What this fleet created and what it cost so far. In memory here; `to_dict`/`from_dict` let a later part persist it."""

    def __init__(self):
        self.live = {}          # id -> {"created": t, "ttl_s": n, "price": $/h}
        self.spent_usd = 0.0
        self.spent_log = []     # [[time, usd], ...]: what each ended machine cost and when, so a cap can be a rolling window
        self.killed = False

    def spent_since(self, t):
        """What ended machines cost after time `t` (the whole total when `t` is None)."""
        if t is None:
            return self.spent_usd
        return sum(usd for when, usd in self.spent_log if when > t)

    def to_dict(self):
        return {"live": {k: dict(v) for k, v in self.live.items()}, "spent_usd": self.spent_usd, "spent_log": [list(e) for e in self.spent_log[-2000:]],
                "killed": self.killed}

    @classmethod
    def from_dict(cls, d):
        led = cls()
        led.live = {str(k): dict(v) for k, v in (d.get("live") or {}).items()}
        led.spent_usd = float(d.get("spent_usd") or 0.0)
        led.spent_log = [[float(a), float(b)] for a, b in (d.get("spent_log") or [])]
        led.killed = bool(d.get("killed"))
        return led


def reservation(price_per_hour, ttl_s):
    return price_per_hour * ttl_s / 3600.0


class Governor(object):
    """The guarded calls. Ownership is the PROVIDER's `owner` tag (from the operator's config): the Governor stamps it and `gb-expires` on every spec, and asks the provider what
    carries it (`list`) when it counts: a machine the ledger forgot, or another run created, still counts against the cap and the instance limit, and is still reaped by its own
    `gb-expires` deadline."""

    def __init__(self, provider, budget, clock, ledger=None, window_s=None, revoker=None):
        """`window_s`: when set, the cap is a ROLLING window: only what ended machines cost in the last `window_s` seconds counts as spent (live reservations always count)."""
        self.provider, self.budget, self.clock, self.window_s = provider, budget, clock, window_s
        self.revoker = revoker              # callable(instance_id) -> [problems]: undoes a machine's membership of the fleet BEFORE it is destroyed (None: nothing is joined)
        self.problems = []                  # what a revoker could not undo, as "id: what"; a caller reports them (the machine is destroyed regardless)
        self.ledger = ledger or Ledger()

    # -- what the provider says is ours -------------------------------------------------------------------------
    def _owned(self):
        key, value = self.provider.owner
        return self.provider.list({key: value})

    @staticmethod
    def _expires(inst, now, ceiling):
        """When a listed machine must be gone by: its `gb-expires` tag, or (no tag, or nonsense) now + the TTL ceiling: the worst case."""
        raw = inst.labels.get(EXPIRES_LABEL, "")
        if raw.isdigit() and int(raw) > 0:
            return min(float(raw), now + ceiling)
        return now + ceiling

    def _price_of(self, inst):
        return self.provider.price(Spec(inst.size or "unknown", inst.region or "unknown", "unknown", 1))

    # -- accounting ---------------------------------------------------------------------------------------------
    def _images(self):
        """The images the provider lists under the owner tag; [] for a provider that cannot make images. An error from one that can is NOT swallowed: an unknown count would
        silently undercount a recurring cost."""
        if not getattr(self.provider, "supports_images", False):
            return []
        key, value = self.provider.owner
        return list(self.provider.list_images({key: value}))

    def committed_usd(self, owned=None, now=None, images=None):
        """Spent so far + the reservations of the ledger's live machines + the worst-case remainder of every machine the provider lists under the tag that the ledger does
        not know (`owned` is that listing; None means ledger only) + a MONTH of snapshot storage for every image listed (`images`): storage recurs until the image is removed,
        so it is reserved at its full monthly figure, outside the rolling window."""
        now = self.clock() if now is None else now
        since = None if self.window_s is None else now - self.window_s
        total = self.ledger.spent_since(since) + sum(reservation(v["price"], v["ttl_s"]) for v in self.ledger.live.values())
        if images:
            total += len(images) * self.provider.image_month_usd()
        if owned is not None:
            for inst in owned:
                if inst.id not in self.ledger.live:
                    remaining = max(0.0, self._expires(inst, now, self.budget.max_ttl_s) - now)
                    total += reservation(self._price_of(inst), remaining)
        return total

    def _settle(self, iid, now):
        rec = self.ledger.live.pop(iid, None)
        if rec is not None:
            ran = max(0.0, min(now - rec["created"], rec["ttl_s"]))
            cost = rec["price"] * ran / 3600.0
            self.ledger.spent_usd += cost
            self.ledger.spent_log.append([now, cost])

    def _reconcile(self, owned, now):
        """A machine the ledger holds that the provider no longer lists is gone (its own self-destruct, or someone else): settle it at what it cost."""
        listed = {i.id for i in owned}
        for iid in [k for k in self.ledger.live if k not in listed]:
            self._settle(iid, now)

    # -- the guarded calls --------------------------------------------------------------------------------------
    def create(self, spec, extra_usd=0.0):
        """Create one owned machine, or raise CapExceeded without having called the provider's `create`. `extra_usd` is reserved on top of the machine's own reservation
        (an image build passes the month of storage for the image it is about to make)."""
        if self.ledger.killed:
            raise CapExceeded("the kill switch was thrown: no machine is created until reset_kill()")
        now = self.clock()
        self.reap(now)
        if spec.size not in self.budget.allowed_types:
            raise CapExceeded("instance type %r is not in allowed_types %s" % (spec.size, list(self.budget.allowed_types)))
        if spec.ttl_s > self.budget.max_ttl_s:
            raise CapExceeded("ttl %ds is over the ceiling of %ds" % (spec.ttl_s, self.budget.max_ttl_s))
        key, value = self.provider.owner
        owned = self._owned()
        self._reconcile(owned, now)
        live = set(self.ledger.live) | {i.id for i in owned}
        if len(live) >= self.budget.max_instances:
            raise CapExceeded("%d machines carry the %s=%s tag; the limit is %d" % (len(live), key, value, self.budget.max_instances))
        stamped = spec.with_label(key, value).with_label(EXPIRES_LABEL, str(int(now + spec.ttl_s)))
        price = self.provider.price(stamped)                 # a static-table lookup, never a billable call
        need = reservation(price, stamped.ttl_s) + extra_usd
        committed = self.committed_usd(owned, now, self._images())
        if committed + need > self.budget.cap_usd + 1e-9:
            raise CapExceeded("creating this machine reserves $%.4f; $%.4f of the $%.2f cap is already committed (the ledger and what the provider lists under %s=%s)"
                              % (need, committed, self.budget.cap_usd, key, value))
        iid = self.provider.create(stamped)
        self.ledger.live[iid] = {"created": now, "ttl_s": stamped.ttl_s, "price": price}
        return iid

    def _revoke_first(self, instance_id):
        """Run the revoker for a machine about to be destroyed. It runs BEFORE the destroy, in the same call, and never stops the destroy: a machine that cannot be revoked
        cleanly is still ended (it costs money and the kill switch must work), and what is left is in `self.problems`."""
        if self.revoker is None:
            return
        try:
            left = self.revoker(instance_id)
        except Exception as exc:                            # noqa: BLE001
            left = ["revoking failed (%s)" % type(exc).__name__]
        self.problems += ["%s: %s" % (instance_id, p) for p in left]

    def destroy(self, instance_id):
        """Destroy one machine and settle what it cost. Idempotent. The Governor refuses an id that is neither in its ledger nor listed by the provider under the owner tag
        (`NotOwned`, nothing called), as well as the provider refusing one that does not carry the tag: two checks, so a bug in either is not a terminated stranger."""
        if instance_id not in self.ledger.live and instance_id not in {i.id for i in self._owned()}:
            if self.provider.status(instance_id) == GONE:
                self._revoke_first(instance_id)                 # the machine is already gone, but a joined one may still have a credential, a runners line or a tunnel to undo
                return
            raise NotOwned("%s is not a machine this fleet owns (no ledger entry, not listed under %s=%s): not destroyed" % ((instance_id,) + tuple(self.provider.owner)))
        self._revoke_first(instance_id)
        self.provider.destroy(instance_id)
        self._settle(instance_id, self.clock())

    def revoke_gone(self, instance_ids):
        """Revoke any of `instance_ids` the provider no longer has: a machine that ended by itself (its TTL self-destruct) while joined, or whose earlier revoke could not finish."""
        for iid in instance_ids:
            if self.provider.status(iid) == GONE:
                self._revoke_first(iid)

    def reap(self, now=None):
        """Destroy every machine whose TTL has passed: the ledger's, and any the provider lists under the tag whose `gb-expires` has passed. Returns their ids."""
        now = self.clock() if now is None else now
        due = [iid for iid, v in self.ledger.live.items() if now >= v["created"] + v["ttl_s"]]
        for inst in self._owned():
            raw = inst.labels.get(EXPIRES_LABEL, "")
            if inst.id not in self.ledger.live and raw.isdigit() and now >= int(raw):
                due.append(inst.id)
        for iid in due:
            self._revoke_first(iid)
            self.provider.destroy(iid)
            self._settle(iid, now)
        return due

    def kill_all(self):
        """The kill switch: destroy everything the PROVIDER says carries the owner tag (not what the ledger remembers), then refuse new creates.

        A machine whose destroy raises stays reported and the others are still attempted; the raised errors are returned, not swallowed."""
        errors = []
        for inst in self._owned():
            self._revoke_first(inst.id)
            try:
                self.provider.destroy(inst.id)
                self._settle(inst.id, self.clock())
            except ProviderError as exc:
                errors.append((inst.id, str(exc)))
        for iid in list(self.ledger.live):                   # the ledger's own, if the provider had already lost them
            self._settle(iid, self.clock())
        self.ledger.killed = True
        return errors

    def reset_kill(self):
        self.ledger.killed = False
