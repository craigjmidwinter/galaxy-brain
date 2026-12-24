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

This module reads the bus and creates claim files; it issues nothing.
"""
from __future__ import annotations

import os
import re
import time

from . import bus, ensure_dir, proc, state_home

STATE = "grant-clearance"
SOURCE = "stem-grant"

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
         state=None):
    """The newest usable clearance for exactly `capability` on `target`, or None.

    Returns the line's `clearance` object (`id`, `capability`, `target`, `actor`, `grant_id`,
    `verified`, `expires_at`). Only the last `tail_bytes` of the bus are read. A line with a
    top-level `origin` key was mirrored from another machine and never counts. A clearance is
    spent, and not returned, when a `proj` or `lane` payload in the same tail cites its id as
    `clearance_id` or its claim file exists. `state` is the state directory holding the claim files,
    as for `claim`; by default `state_home()`.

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
