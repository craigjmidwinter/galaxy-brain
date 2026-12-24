"""Peer operations shared by the CLI verbs that revoke: `gb revoke` and `gb cloud` (a joined cloud machine is revoked by the SAME code before it is destroyed).

`revoke` is the whole of what `gb revoke` does to the files: every line that knows the peer (`peer-tokens`, whose hash moves to the tombstones, `admitted-peers`, `runners`),
this machine's own outbound secret for it, and one `peer-revoked` bus event. It prints nothing and asks nothing; the caller says what happened.
"""
from __future__ import annotations

import os
import re

from . import bus, events, labels as labels_mod, transport


def claimed_unfinished(name):
    """Job ids the bus shows claimed by `name` with no terminal event after. Read-only."""
    claimed, ended = [], set()
    try:
        with open(bus.bus_path(), "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                if '"job-' not in raw:
                    continue
                ev = bus.parse(raw)
                if not isinstance(ev, dict) or not isinstance(ev.get("job"), dict):
                    continue
                job_id = ev["job"].get("job_id")
                state = ev.get("state")
                if events.is_terminal_job_event(ev):       # a forgery notice is not an ending (N5)
                    ended.add(job_id)
                elif state == "job-claimed" and ev.get("source") == "runner/%s" % name:
                    claimed.append(job_id)
    except OSError:
        return []
    return [j for j in dict.fromkeys(claimed) if j not in ended]


def who():
    try:
        import getpass
        user = getpass.getuser()
    except Exception:                              # noqa: BLE001 -- no user is not a reason to fail
        user = "cli"
    return re.sub(r"[^A-Za-z0-9._-]", "", user)[:64] or "cli"


def revoke(fingerprint, name, by=None):
    """Cut `fingerprint` off, everywhere this machine knows it. Returns {"tokens", "admitted", "runners", "creds", "orphans", "by"}."""
    by = by or who()
    tokens = transport.revoke_peer_tokens(fingerprint, by=by)
    admitted = fingerprint in transport.read_admitted()
    transport.remove(fingerprint)
    inventory = transport.remove_inventory_line(fingerprint, labels_mod.inventory_path())
    creds = transport.delete_peer_cred(fingerprint)
    orphans = claimed_unfinished(name) if name else []
    bus.append(events.fabric_event(
        "peer-revoked", name or "unknown",
        {"fingerprint": fingerprint, "by": by, "peer_tokens": tokens, "admitted": admitted, "runners": bool(inventory), "peer_creds": creds, "orphaned_jobs": orphans},
        "revoked peer %s (%s)" % (name or "?", fingerprint), "gb"))
    return {"tokens": tokens, "admitted": admitted, "runners": bool(inventory), "creds": creds, "orphans": orphans, "by": by}


def own_name():
    """Best effort: this machine's name in the inventory, the runner env, else the host. (`gb peer-token` and `gb cloud` both say who the conductor is with this.)"""
    try:
        with open(transport.fingerprint_path(), "r", encoding="utf-8") as f:
            fp = f.read().strip()
    except OSError:
        fp = ""
    entry = labels_mod.read_inventory().get(fp) or {} if fp else {}
    name = entry.get("name") or os.environ.get("GB_RUNNER_NAME") or os.environ.get("FABRIC_RUNNER_NAME") or ""
    if not name:
        import socket
        name = (socket.gethostname() or "").split(".")[0]
    return name if transport.valid_name(name) else "<this-machine>"
