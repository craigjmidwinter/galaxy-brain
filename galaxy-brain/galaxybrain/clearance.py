"""gb's reader of the grant clearances `stem-grant check --emit-clearance` writes on the bus.

WHAT THIS IS NOT. Anyone who can append to this machine's bus as this user can write a
`grant-clearance` line, so a clearance is an interlock between cooperating tools, not a
defence against a compromised hub agent (review C1).

`need_signed=True` currently refuses every clearance: gb cannot verify the operator's signature
itself. The `verified` field on the line is a claim by whoever wrote the line and is never
trusted. The rule until gb can verify that signature: a consumer that needs a signed clearance gets
none, and says so, rather than believing the field.

A clearance is single use. A consumer calls `claim` BEFORE it appends the event that cites
the id in `clearance_id`, so two consumers cannot both use one clearance (review H5).

BOUND CLEARANCES (`find_bound`, `claim_bound`; condition C-1). `gb peer-token accept-device
--scope eye-act` checks the line itself instead of trusting its writer to have done so: it must
name an actor and a grant, live at most `MAX_LIFETIME_S` from its own `ts`, and carry the digest
of the device being accepted. Its claim is kept beside the bus the line was read from
(`bus_state`), so a caller that changes only GB_STATE does not get a second use. This is still
an interlock: whoever can append to the bus can write a line that passes every check here, for a
digest of their choosing. And a caller that also sets GB_BUS (or CC_COCKPIT_STATE or HOME, which
`bus.bus_path` reads too) chooses the bus, so it can point at
a copy (or a hard link in another directory) and get a fresh claims directory with it; a symlink
is resolved and does not. Such a caller already runs as this user and could edit the device
store directly.

This module reads the bus and creates claim files; it issues nothing.
"""
from __future__ import annotations

import hmac
import os
import re
import time

from . import bus, ensure_dir, eyedevices, proc, state_home

STATE = "grant-clearance"
SOURCE = "stem-grant"

#: A bound clearance expires at most this long after it was minted (its line's `ts`). The same
#: bound as stem-grant's largest --ttl, checked again here because the line may not be stem-grant's.
MAX_LIFETIME_S = 3600
#: How far ahead of this clock a bound clearance's `ts` may be. Both clocks are normally this
#: machine's, so this covers a small step backwards and nothing more.
CLOCK_SKEW_S = 60

# The id names a file under the state directory, so nothing but this shape is ever used.
_ID_RE = re.compile(r"c-[0-9a-f]{12}")


def _valid_id(clearance_id):
    return isinstance(clearance_id, str) and _ID_RE.fullmatch(clearance_id) is not None


def _claim_path(clearance_id, state=None):
    return os.path.join(state or state_home(), "clearances", clearance_id)


def _tail(path, tail_bytes):
    """The whole lines within the last `tail_bytes` of `path`; "" when it cannot be read."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            start = max(0, handle.tell() - tail_bytes)
            # One byte early, so a window that begins on a line boundary keeps that line.
            handle.seek(max(0, start - 1))
            raw = handle.read()
    except OSError:
        return ""
    if start:
        raw = raw[raw.find(b"\n") + 1:] if b"\n" in raw else b""
    return raw.decode("utf-8", "replace")


def find(capability, target, now=None, bus_path=None, tail_bytes=1 << 20, need_signed=False,
         state=None, usable=None):
    """The newest usable clearance for exactly `capability` on `target`, or None.

    Returns the line's `clearance` object (`id`, `capability`, `target`, `actor`, `grant_id`,
    `verified`, `expires_at`). Only the last `tail_bytes` of the bus are read. A line with a
    top-level `origin` key was mirrored from another machine and never counts. A clearance is
    spent, and not returned, when a `proj` or `lane` payload in the same tail cites its id as
    `clearance_id` or its claim file exists. `state` is the state directory holding the claim files,
    as for `claim`; by default `state_home()`.

    `usable(ev)`, when given, is asked about each line that passed the checks above; a line it
    refuses is skipped, so it neither counts nor hides an older one.

    With `need_signed=True` the answer is always None, whatever the lines say: nothing here can
    verify the operator's signature, and a line's `verified: "signed"` is not proof of it.
    """
    if need_signed:
        return None
    if now is None:
        now = time.time()
    candidates = []
    cited = set()
    for _raw, ev in bus.iter_events(_tail(bus_path or bus.bus_path(), tail_bytes)):
        if ev is None:
            continue
        for key in ("proj", "lane"):
            payload = ev.get(key)
            if isinstance(payload, dict) and isinstance(payload.get("clearance_id"), str):
                cited.add(payload["clearance_id"])
        if ev.get("state") != STATE or ev.get("source") != SOURCE or "origin" in ev:
            continue
        found = ev.get("clearance")
        if not isinstance(found, dict) or not _valid_id(found.get("id")):
            continue
        if found.get("capability") != capability or found.get("target") != target:
            continue
        expires_at = found.get("expires_at")
        if type(expires_at) is not int or expires_at <= now:
            continue
        if usable is not None and not usable(ev):
            continue
        candidates.append(found)
    for found in reversed(candidates):
        if found["id"] not in cited and not os.path.exists(_claim_path(found["id"], state)):
            return found
    return None


def claim(clearance_id, state=None):
    """Take `clearance_id` for this consumer by creating `<state>/clearances/<id>`.

    True when this call created the file. False when it already exists, or when the id is not
    a clearance id. Any other failure to create it raises OSError: the clearance is not claimed.
    """
    if not _valid_id(clearance_id):
        return False
    path = _claim_path(clearance_id, state)
    ensure_dir(os.path.dirname(path))
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    os.close(fd)
    if os.name == "nt" and not proc.restrict_windows_acl(path):
        os.remove(path)
        raise OSError("cannot restrict %s to this user" % path)
    return True


# ----- bound clearances (C-1) ----------------------------------------------------


def bus_state(bus_path=None):
    """The state directory of a bus: the directory its file is really in.

    `bus.bus_path()` returns GB_BUS when it is set, else `<state>/events.jsonl` of whichever state
    directory owns the bus (the coordinating agent's when this machine has one, else gb's own), so
    the file's directory is that state directory. realpath, so a symlink to the bus names the same one.
    """
    return os.path.dirname(os.path.realpath(bus_path or bus.bus_path()))


def binding_refusal(ev, digest, now):
    """None when a `grant-clearance` line may be spent for the device digest `digest`, else the
    rule it failed. `find` has already checked its source, target, capability and expiry. The answer
    names the rule only, never a value from the line."""
    found = ev["clearance"]
    for key in ("actor", "grant_id"):
        if not isinstance(found.get(key), str) or not found[key].strip():
            return "it names no %s" % key
    ts = ev.get("ts")
    if type(ts) is not int:
        return "it has no usable ts"
    if ts > now + CLOCK_SKEW_S:
        return "its ts is in the future"
    if found["expires_at"] - ts > MAX_LIFETIME_S:
        return "it expires more than %d s after it was minted" % MAX_LIFETIME_S
    carried = found.get("digest")
    carried = eyedevices.normalize_digest(carried) if isinstance(carried, str) else ""
    wanted = eyedevices.normalize_digest(digest)
    if not carried:
        return "it carries no device digest"
    if not wanted or not hmac.compare_digest(carried, wanted):
        return "it is for another device digest"
    return None


def find_bound(capability, target, digest, now, bus_path=None):
    """(clearance, "") for the newest unspent clearance that passes `binding_refusal`, or
    (None, why): the rule the newest refused line failed, "" when no line was refused. A refused
    line never hides an older good one. Spend it with `claim_bound` and the same `bus_path`."""
    path = bus_path or bus.bus_path()
    refused = []

    def usable(ev):
        why = binding_refusal(ev, digest, now)
        if why:
            refused.append(why)
        return not why
    found = find(capability, target, now=now, bus_path=path, state=bus_state(path), usable=usable)
    return found, ("" if found or not refused else refused[-1])


def claim_bound(clearance_id, bus_path=None):
    """`claim`, with the claim file kept beside the bus (`bus_state`), whatever GB_STATE says."""
    return claim(clearance_id, state=bus_state(bus_path))
