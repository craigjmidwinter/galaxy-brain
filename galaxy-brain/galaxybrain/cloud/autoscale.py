"""The autoscaler's decision, and nothing else: `plan(state, config, now)` says which machines to start and which to stop, and why.

PURE. No I/O, no clock, no provider call except `state.price`, which is the provider's static price table (`Provider.price`, "NEVER a live pricing call"). The
caller reads the queue, the fleet and the Governor's figures into a `State`, calls `plan`, and carries out what comes back THROUGH the Governor, which checks again:
the plan's own cap check is there so that a launch the Governor would refuse is said as `Blocked`, with its reason, instead of being attempted every pass.

It returns a list of three kinds of step:

  Launch(type, labels, reason, ttl_s)   start one machine of `type` that lives `ttl_s`; it will carry `labels` (the type's labels from `type_labels`)
  Teardown(node, reason)         stop the cloud machine that joined as `node`
  Blocked(reason)                work is waiting that this pass will not start a machine for, and why

THE RULES (each has its own test and a planted fault in tests/test_cloud_autoscale.py):

  1. Launch only for a job that has waited at least `scale_out_after_s` and that NO node can satisfy: not a live one (busy or idle, a busy one will free up), and
     not a cloud machine already started for it that has not joined yet (otherwise every pass would start another while the first boots).
  2. One launch per unmet label set (jobs with the same `needs` share one machine), and at most `max_launch_per_pass` launches in a pass; the oldest waiting
     set goes first.
  3. The type is the cheapest in `allowed_types` whose `type_labels` satisfy the set, priced by `state.price` (the provider's `price`); ties go to the name.
  4. The Governor's limits are checked inside the plan, counting this pass's earlier launches: the TTL ceiling (`ttl_hours` over `max_ttl_hours`), the instance
     limit (`max_instances`) and the cap (`cap_usd`, against `state.committed_usd` and each launch's full TTL reservation). Each refusal is a `Blocked`.
  5. Teardown only a CLOUD-OWNED node that has been idle at least `idle_teardown_s`: never one with a job in flight, never a hand-added machine (one an operator
     installed: autoscale did not start it and does not stop it), and never below `min_nodes` cloud-owned live nodes (the longest idle goes first).
  6. The kill switch (`state.killed`): no launches, and every cloud-owned node is torn down, busy or not; hand-added machines are still never touched.
  7. No flapping: a node that could run a job that is waiting now (however briefly) is not torn down, so one pass never stops a machine and starts another for
     the same work; and rule 1's not-yet-joined machine means the next pass does not start a second one.
  8. A machine lives no longer than its work needs: when every job in the set says how long it may run (`Job.ttl_s`, from `job_from_spec`: the
     job's timeout plus BOOT_MARGIN_S), the launch's TTL is the longest of those, never more than `ttl_hours`; one job without it and the TTL is `ttl_hours`.
     The cap check reserves that TTL, because the Governor reserves a machine's whole TTL: four half-hour shards cost what they cost, not four days.

THE CONFIG is the cloud file (`cloud.json`, see config.py) with an `autoscale` block. Autoscale is off when the block is absent; when it is present EVERY field
is required, as everywhere else in that file:

  scale_out_after_s    seconds a job waits before a machine is started for it
  idle_teardown_s      seconds a cloud node sits idle before it is stopped
  max_launch_per_pass  the most machines one pass starts
  min_nodes            cloud-owned live nodes kept even when idle
  ttl_hours            the longest TTL a machine is started with (at most max_ttl_hours); shorter when its jobs say so (rule 8)
  type_labels          {instance type: {label: value}}: what a machine of that type can run; every type must be in allowed_types

Stdlib only; Python 3.8.
"""
from __future__ import annotations

from ..labels import NODE_KEY, matches
from .provider import Spec

AUTOSCALE_KEYS = ("scale_out_after_s", "idle_teardown_s", "max_launch_per_pass", "min_nodes", "ttl_hours", "type_labels")

#: A node's lifecycle as the caller reports it. PENDING is a cloud machine started but not yet joined (it cannot run work yet, but it is on its way).
LIVE, PENDING = "live", "pending"


#: A machine started for a job must boot and join before the job can start: the TTL a job asks for is its timeout plus this.
BOOT_MARGIN_S = 300


class Launch(object):
    __slots__ = ("type", "labels", "reason", "ttl_s")

    def __init__(self, type, labels, reason, ttl_s=None):
        self.type, self.labels, self.reason, self.ttl_s = type, dict(labels), reason, ttl_s

    def __eq__(self, other):
        return isinstance(other, Launch) and (self.type, self.labels, self.reason, self.ttl_s) == (other.type, other.labels, other.reason, other.ttl_s)



class Teardown(object):
    __slots__ = ("node", "reason")

    def __init__(self, node, reason):
        self.node, self.reason = node, reason

    def __eq__(self, other):
        return isinstance(other, Teardown) and (self.node, self.reason) == (other.node, other.reason)



class Blocked(object):
    __slots__ = ("reason",)

    def __init__(self, reason):
        self.reason = reason

    def __eq__(self, other):
        return isinstance(other, Blocked) and self.reason == other.reason



class Job(object):
    """A job waiting for a runner: its `needs` (placement selectors, D-20), when it started waiting, and how long a machine started for it must live
    (`ttl_s`, None when it does not say: rule 8)."""

    __slots__ = ("id", "needs", "waiting_since", "ttl_s")

    def __init__(self, id, needs, waiting_since, ttl_s=None):
        self.id, self.needs, self.waiting_since = id, dict(needs or {}), float(waiting_since)
        self.ttl_s = int(ttl_s) if ttl_s and int(ttl_s) > 0 else None   # never a non-positive TTL (Bosun N1)


def job_from_spec(spec, waiting_since):
    """A `Job` from a queued spec (`job-queued`'s payload): its selectors are its needs, and its `timeout_s` plus BOOT_MARGIN_S is the TTL a machine
    started for it needs. A job that cannot outlive its timeout never needs a machine that does."""
    timeout = spec.get("timeout_s")
    ttl = int(timeout) + BOOT_MARGIN_S if isinstance(timeout, int) and not isinstance(timeout, bool) and timeout > 0 else None
    return Job(spec.get("job_id"), spec.get("selectors") or {}, waiting_since, ttl)


class Node(object):
    """A runner as the caller sees it. `owned` is True only for a machine autoscale's cloud started (it carries the owner tag); a hand-added machine is False.
    `idle_since` is when its last job ended (or it joined), None while a job is in flight; `in_flight` counts its running jobs."""

    __slots__ = ("name", "labels", "owned", "state", "in_flight", "idle_since")

    def __init__(self, name, labels, owned, state=LIVE, in_flight=0, idle_since=None):
        self.name, self.labels, self.owned, self.state = name, dict(labels or {}), bool(owned), state
        self.in_flight, self.idle_since = int(in_flight), idle_since


class State(object):
    """Everything `plan` reads. `committed_usd` and `owned_count` are the Governor's figures (`Governor.committed_usd`, and the machines the provider lists under the
    owner tag together with the ledger's); `killed` is the ledger's kill switch; `price` is the provider's `price(spec)`."""

    __slots__ = ("jobs", "nodes", "committed_usd", "owned_count", "killed", "price")

    def __init__(self, jobs, nodes, committed_usd, owned_count, killed, price):
        self.jobs, self.nodes = list(jobs), list(nodes)
        self.committed_usd, self.owned_count, self.killed, self.price = float(committed_usd), int(owned_count), bool(killed), price


def check_config(cfg):
    """The `autoscale` block's problems as a list of strings (`[]` is a valid block). config.py turns them into a ConfigError."""
    block = cfg.get("autoscale")
    if not isinstance(block, dict):
        return ["autoscale must be a JSON object, got %r" % (block,)]
    bad = []
    extra = sorted(set(block) - set(AUTOSCALE_KEYS))
    if extra:
        bad.append("autoscale has unknown keys %s (allowed: %s)" % (extra, sorted(AUTOSCALE_KEYS)))
    for key in AUTOSCALE_KEYS:
        if key not in block:
            bad.append("autoscale needs %r (there are no built-in values)" % key)
    if bad:
        return bad

    def number(v):
        return not isinstance(v, bool) and isinstance(v, (int, float))

    for key in ("scale_out_after_s", "idle_teardown_s"):
        if not number(block[key]) or block[key] < 0:
            bad.append("autoscale %s must be a number of seconds, 0 or more, got %r" % (key, block[key]))
    for key, low in (("max_launch_per_pass", 1), ("min_nodes", 0)):
        v = block[key]
        if isinstance(v, bool) or not isinstance(v, int) or v < low:
            bad.append("autoscale %s must be an int, %d or more, got %r" % (key, low, v))
    ttl = block["ttl_hours"]
    if not number(ttl) or ttl <= 0:
        bad.append("autoscale ttl_hours must be a positive number of hours, got %r" % (ttl,))
    elif number(cfg.get("max_ttl_hours")) and ttl > cfg["max_ttl_hours"]:
        bad.append("autoscale ttl_hours %r is over max_ttl_hours %r" % (ttl, cfg["max_ttl_hours"]))
    types = block["type_labels"]
    if not isinstance(types, dict) or not types:
        bad.append("autoscale type_labels must be a non-empty object {type: {label: value}}, got %r" % (types,))
    else:
        allowed = cfg.get("allowed_types") if isinstance(cfg.get("allowed_types"), (list, tuple)) else []
        for t, labels in sorted(types.items()):
            if t not in allowed:
                bad.append("autoscale type_labels names %r, which is not in allowed_types %s" % (t, list(allowed)))
            if not isinstance(labels, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in labels.items()):
                bad.append("autoscale type_labels[%r] must be an object of string labels, got %r" % (t, labels))
            elif NODE_KEY in labels:
                bad.append("autoscale type_labels[%r] may not set %r: a machine's name is given when it is admitted" % (t, NODE_KEY))
    return bad


def _key(needs):
    return tuple(sorted((str(k), str(v)) for k, v in needs.items()))


def _say(needs):
    return ",".join("%s=%s" % kv for kv in _key(needs)) or "(no labels)"


def _cheapest(needs, cfg, ttl_s, price):
    """(type, $/h) of the cheapest allowed type whose labels satisfy `needs`, or (None, why)."""
    types = cfg["autoscale"]["type_labels"]
    best, unpriced = None, []
    for t in cfg["allowed_types"]:
        if t not in types or not matches(needs, types[t]):
            continue
        try:
            usd = float(price(Spec(t, cfg["region"], cfg["image"], ttl_s)))
        except Exception as exc:        # the static table does not know it: that type is not a candidate, and the reason says so
            unpriced.append("%s (%s)" % (t, exc))
            continue
        if best is None or (usd, t) < best:
            best = (usd, t)
    if best is not None:
        return best[1], best[0]
    if unpriced:
        return None, "no price for %s" % "; ".join(unpriced)
    return None, "no allowed type's type_labels satisfy it"


def plan(state, config, now):
    """The steps for this pass, launches and blocks first (oldest waiting set first), then teardowns (longest idle first). Same input, same output."""
    block = config["autoscale"]
    out = []
    owned_live = [n for n in state.nodes if n.owned and n.state == LIVE]

    # -- the kill switch: nothing starts, every cloud-owned machine stops ------------------------------------------------
    if state.killed:
        if any(now - j.waiting_since >= block["scale_out_after_s"] for j in state.jobs):
            out.append(Blocked("the kill switch was thrown: no machine is started until it is reset"))
        for n in sorted((n for n in state.nodes if n.owned), key=lambda n: n.name):
            out.append(Teardown(n.name, "the kill switch was thrown"))
        return out

    # -- scale out ---------------------------------------------------------------------------------------------------
    could_serve = [n for n in state.nodes if n.state == LIVE or (n.owned and n.state == PENDING)]
    unmet = {}                                                   # key -> (oldest wait start, needs, [job ids], [each job's ttl_s or None])
    for j in state.jobs:
        if now - j.waiting_since < block["scale_out_after_s"]:
            continue
        if any(matches(j.needs, n.labels, name=n.name) for n in could_serve):
            continue
        k = _key(j.needs)
        first, needs, ids, ttls = unmet.get(k, (j.waiting_since, j.needs, [], []))
        unmet[k] = (min(first, j.waiting_since), needs, ids + [j.id], ttls + [j.ttl_s])

    block_ttl_s = int(block["ttl_hours"] * 3600)
    launched, reserved = 0, 0.0
    for k in sorted(unmet, key=lambda k: (unmet[k][0], k)):
        _, needs, ids, ttls = unmet[k]
        ttl_s = min(block_ttl_s, max(ttls)) if all(ttls) else block_ttl_s   # rule 8
        what = "%s (waiting: %s)" % (_say(needs), ", ".join(sorted(ids)))
        if NODE_KEY in needs:
            out.append(Blocked("%s names a node (%s=%s): a new machine cannot be it" % (what, NODE_KEY, needs[NODE_KEY])))
            continue
        if launched >= block["max_launch_per_pass"]:
            out.append(Blocked("%s: max_launch_per_pass (%d) reached; the next pass starts it" % (what, block["max_launch_per_pass"])))
            continue
        if block_ttl_s > int(config["max_ttl_hours"] * 3600):
            out.append(Blocked("%s: ttl_hours %r is over max_ttl_hours %r" % (what, block["ttl_hours"], config["max_ttl_hours"])))
            continue
        t, usd = _cheapest(needs, config, ttl_s, state.price)
        if t is None:
            out.append(Blocked("%s: %s" % (what, usd)))
            continue
        if state.owned_count + launched >= config["max_instances"]:
            out.append(Blocked("%s: %d machines carry the owner tag; max_instances is %d" % (what, state.owned_count + launched, config["max_instances"])))
            continue
        need = usd * ttl_s / 3600.0
        if state.committed_usd + reserved + need > config["cap_usd"] + 1e-9:
            out.append(Blocked("%s: a %s reserves $%.4f; $%.4f of the $%.2f cap is already committed"
                               % (what, t, need, state.committed_usd + reserved, config["cap_usd"])))
            continue
        launched, reserved = launched + 1, reserved + need
        out.append(Launch(t, block["type_labels"][t], "%s: no node can run it; %s is the cheapest that can ($%.4f/h)" % (what, t, usd), ttl_s))

    # -- scale in ----------------------------------------------------------------------------------------------------
    keep = block["min_nodes"]
    idle = []
    for n in owned_live:
        if n.in_flight or n.idle_since is None or now - n.idle_since < block["idle_teardown_s"]:
            continue
        if any(matches(j.needs, n.labels, name=n.name) for j in state.jobs):
            continue                                             # work it could run is waiting: stopping it now is the flap
        idle.append(n)
    can_stop = max(0, len(owned_live) - keep)
    for n in sorted(idle, key=lambda n: (n.idle_since, n.name))[:can_stop]:
        out.append(Teardown(n.name, "idle %ds (idle_teardown_s %s)" % (int(now - n.idle_since), block["idle_teardown_s"])))
    return out
