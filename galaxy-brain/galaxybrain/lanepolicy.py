"""Lane placement policy and the chooser (LN-01).

The policy is the operator's file on the conductor, `<GB_STATE>/lane-policy.json`, mode 0600 and
owned by this user. Worker classes are label selectors over the runner inventory, with floors, caps,
closed windows and a commercial reserve. `examples/lane-policy.example.json` shows the shape.

`load` reads that file and nothing else does I/O here: `choose` and `effective_ttl` are pure, and the
caller passes in the inventory, the health lines and the live lane counts.

Required keys: `version`, `classes`, `defaults` (all three of its keys) and every key of a class.
`nodes` and `reserve` may be left out, and so may each key of a node. Any problem at all means no
policy: a half-read policy could drop a `never` or a window.

Tie-break: when every candidate is excluded, `reason` is the most frequent per-node code; codes that
are equally frequent are decided by `EXCLUSIONS` order (the first one listed wins).
"""
from __future__ import annotations

import calendar
import json
import os
import re
import stat
import time

from . import labels, state_home, winacl

POLICY_FILE = "lane-policy.json"
MAX_POLICY_BYTES = 1 << 20
HEALTH_MAX_AGE_S = 600

#: Per-node exclusion codes, in the order they are tested.
EXCLUSIONS = ("never", "window-closed", "stale-health", "below-floor", "full", "reserved")

ISOLATIONS = ("none", "uid")
PERMISSION_MODES = ("default", "auto")
FLOORS = ("disk_free_bytes", "mem_available_bytes")
DEFAULT_KEYS = ("ttl", "idle_reap", "max_ttl")

_SLUG_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,62}\Z")
_DURATION_RE = re.compile(r"\A([0-9]{1,6})([hd])\Z")
_INSTANT = "%Y-%m-%dT%H:%M:%SZ"


def duration_s(text):
    """Seconds in `<n>h` or `<n>d`, n > 0. Raises ValueError on anything else."""
    found = _DURATION_RE.match(text) if isinstance(text, str) else None
    if not found or not int(found.group(1)):
        raise ValueError("not a duration (<n>h or <n>d)")
    return int(found.group(1)) * (3600 if found.group(2) == "h" else 86400)


def _instant_s(text):
    """Epoch seconds of `YYYY-MM-DDTHH:MM:SSZ`. Raises ValueError or TypeError."""
    return calendar.timegm(time.strptime(text, _INSTANT))


# ----- validation --------------------------------------------------------------------------------

def _is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_slug(value):
    return isinstance(value, str) and bool(_SLUG_RE.match(value))


def _object(value, where, problems, required=(), optional=()):
    """True when `value` is an object; notes its unknown and missing keys."""
    if not isinstance(value, dict):
        problems.append("%s: not an object" % where)
        return False
    for key in sorted(value):
        if key not in required and key not in optional:
            problems.append("%s: unknown key %r" % (where, key))
    for key in required:
        if key not in value:
            problems.append("%s: missing key %r" % (where, key))
    return True


def _check(obj, key, ok, what, where, problems):
    if key in obj and not ok(obj[key]):
        problems.append("%s.%s: %s" % (where, key, what))


def _check_class(cls, where, problems):
    if not _object(cls, where, problems, required=(
            "select", "isolation", "permission_mode", "may_run", "max_lanes", "floors")):
        return
    _check(cls, "select",
           lambda v: isinstance(v, dict) and all(isinstance(x, str) for x in v.values()),
           "not an object of strings", where, problems)
    _check(cls, "isolation", lambda v: v in ISOLATIONS, "not one of none, uid", where, problems)
    _check(cls, "permission_mode", lambda v: v in PERMISSION_MODES,
           "not one of default, auto", where, problems)
    _check(cls, "may_run", lambda v: isinstance(v, list) and all(_is_slug(x) for x in v),
           "not a list of slugs", where, problems)
    _check(cls, "max_lanes", _is_count, "not a count", where, problems)
    if "floors" in cls and _object(cls["floors"], where + ".floors", problems, required=FLOORS):
        for key in FLOORS:
            _check(cls["floors"], key, _is_count, "not a count", where + ".floors", problems)


def _check_window(window, where, problems):
    if not _object(window, where, problems, required=("from", "until", "reason")):
        return
    for key in ("from", "until"):
        if key in window:
            try:
                _instant_s(window[key])
            except (TypeError, ValueError):
                problems.append("%s.%s: not a YYYY-MM-DDTHH:MM:SSZ instant" % (where, key))
    _check(window, "reason", _is_slug, "not a slug", where, problems)


def _check_node(node, where, problems):
    if not _object(node, where, problems, optional=("max_lanes", "never", "windows")):
        return
    _check(node, "max_lanes", _is_count, "not a count", where, problems)
    _check(node, "never", lambda v: isinstance(v, bool), "not true or false", where, problems)
    _check(node, "windows", lambda v: isinstance(v, list), "not a list", where, problems)
    windows = node.get("windows")
    if isinstance(windows, list):
        for index, window in enumerate(windows):
            _check_window(window, "%s.windows[%d]" % (where, index), problems)


def _validate(policy):
    problems = []
    if not _object(policy, "policy", problems, required=("version", "classes", "defaults"),
                   optional=("nodes", "reserve")):
        return problems
    _check(policy, "version", lambda v: _is_count(v) and v == 1, "not 1", "policy", problems)
    for key, check in (("classes", _check_class), ("nodes", _check_node)):
        if key not in policy:
            continue
        if not isinstance(policy[key], dict):
            problems.append("%s: not an object" % key)
            continue
        for name in sorted(policy[key]):
            check(policy[key][name], "%s.%s" % (key, name), problems)
    if "reserve" in policy and _object(policy["reserve"], "reserve", problems,
                                       optional=("commercial",)):
        _check(policy["reserve"], "commercial", _is_count, "not a count", "reserve", problems)
    if "defaults" in policy and _object(policy["defaults"], "defaults", problems,
                                        required=DEFAULT_KEYS):
        for key in DEFAULT_KEYS:
            if key in policy["defaults"]:
                try:
                    duration_s(policy["defaults"][key])
                except ValueError:
                    problems.append("defaults.%s: not a duration (<n>h or <n>d)" % key)
    return problems


# ----- loading -----------------------------------------------------------------------------------

def _read_private(path):
    """`(bytes, "")`, or `(None, problem)`. The checks are made on the open file, not on the path.

    A symlink, or anything but a regular file, is unsafe. Windows reports no POSIX mode or owner,
    so there the file's ACL decides (`winacl`)."""
    try:
        if stat.S_ISLNK(os.lstat(path).st_mode):
            return None, "policy-unsafe"
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None, "policy-absent"
    except OSError:
        return None, "policy-unreadable"
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode):
            return None, "policy-unsafe"
        if os.name == "nt":
            if winacl.owner_only_problem(path):
                return None, "policy-unsafe"
        elif stat.S_IMODE(st.st_mode) != 0o600 or st.st_uid != os.geteuid():
            return None, "policy-unsafe"
        return handle.read(MAX_POLICY_BYTES + 1), ""


def load(state=None):
    """`(policy, [])`, or `(None, problems)`. Never raises. `state` defaults to `state_home()`."""
    try:
        path = os.path.join(state if state else state_home(), POLICY_FILE)
        raw, problem = _read_private(path)
        if problem:
            return None, [problem]
        if len(raw) > MAX_POLICY_BYTES:
            return None, ["policy-too-large"]
        try:
            policy = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return None, ["policy-not-json"]
        problems = _validate(policy)
        return (None, problems) if problems else (policy, [])
    except Exception as exc:                      # total by contract: a refusal, not a traceback
        return None, ["policy-unreadable: %s" % type(exc).__name__]


# ----- choosing ----------------------------------------------------------------------------------

def _refuse(reason, nodes=None):
    return None, {"reason": reason, "nodes": nodes or {}}


def _measured(payload, key):
    value = payload.get(key)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _exclusion(rules, cls, payload, live, internal, reserve, now):
    """The first of `EXCLUSIONS` that applies to one node, or None."""
    if rules.get("never"):
        return "never"
    for window in rules.get("windows", ()):
        if _instant_s(window["from"]) <= now < _instant_s(window["until"]):
            return "window-closed"
    ts = _measured(payload, "ts")
    if ts is None or now - ts > HEALTH_MAX_AGE_S:
        return "stale-health"
    for key in FLOORS:
        value = _measured(payload, key)
        if value is None or value < cls["floors"][key]:       # unmeasured is not "enough"
            return "below-floor"
    cap = min(cls["max_lanes"], rules.get("max_lanes", cls["max_lanes"]))
    if live >= cap:
        return "full"
    if internal and cap - live - 1 < reserve:
        return "reserved"
    return None


def choose(lane, role, policy, inventory, health, live_counts, now, node=None):
    """`(node_name, None)`, or `(None, {"reason": code, "nodes": {name: code}})`.

    `inventory` is `labels.read_inventory()`'s result; `health` maps a node name to its last
    `runner-health` payload plus `ts`; `live_counts` maps a node name to its lanes in `requested`,
    `seeding` or `running`; `now` is epoch seconds. `policy` is what `load` returned. With `node`,
    only that node is considered, under the same exclusions. `lane` does not affect placement today.
    """
    if not policy:
        return _refuse("no-policy")
    class_name = (role or {}).get("worker_class")
    cls = policy["classes"].get(class_name) if isinstance(class_name, str) else None
    if cls is None:
        return _refuse("no-class")
    names = sorted(set(
        entry["name"] for entry in (inventory or {}).values()
        if (node is None or entry["name"] == node)
        and labels.matches(cls["select"], entry["labels"], entry["name"])))
    if not names:
        return _refuse("no-node-matches")

    internal = role.get("priority") == "internal"
    reserve = policy.get("reserve", {}).get("commercial", 0)
    excluded, survivors = {}, []
    for name in names:
        payload = (health or {}).get(name) or {}
        live = (live_counts or {}).get(name, 0)
        code = _exclusion(policy.get("nodes", {}).get(name, {}), cls, payload, live,
                          internal, reserve, now)
        if code:
            excluded[name] = code
            continue
        mem, disk = (payload[key] - cls["floors"][key]
                     for key in ("mem_available_bytes", "disk_free_bytes"))
        survivors.append((-mem, -disk, live, name))
    if survivors:
        return min(survivors)[3], None
    codes = list(excluded.values())
    # max() keeps the first of equals, so a tie goes to the earlier code in EXCLUSIONS.
    return _refuse(max(EXCLUSIONS, key=codes.count), excluded)


def effective_ttl(lane, policy):
    """`(ttl_s, idle_reap_s)`: the lane's `ttl` / `idle_reap`, else the policy default, each capped
    at `max_ttl`. A request that is not a duration counts as no request."""
    defaults = policy["defaults"]
    cap = duration_s(defaults["max_ttl"])
    out = []
    for key in ("ttl", "idle_reap"):
        try:
            seconds = duration_s((lane or {}).get(key))
        except ValueError:
            seconds = duration_s(defaults[key])
        out.append(min(seconds, cap))
    return tuple(out)
