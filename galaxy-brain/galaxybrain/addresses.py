"""Runner addresses: what a runner says about where it is, and what the conductor remembers.

WHY THIS EXISTS (2026-10-07)
----------------------------
host-b was started with `--bind 192.0.2.31`. The operator plugged it into a USB-C dock, the
dock's NIC took the lease 192.0.2.32, and the runner went dark to the conductor: the
conductor mirrors a runner's `/api/bus` and fetches its `/api/health` at the `host=` label on
the runner's `runners` line, and both pointed at an address the machine no longer had. The
runner itself could still reach the conductor the whole time, because a runner's traffic to
the conductor is OUTBOUND — it pulls the conductor's bus every two seconds.

So the fix rides that outbound pull:

  * **The runner reports.** Every `GET /api/bus` it makes to the conductor may carry
    `X-Fabric-Runner-Report`: its fingerprint, name, port and every current LAN address. It is
    sent when the addresses change and once per heartbeat, on a request that already presents
    the bearer token — so the report is token-authed and needs no new route.
  * **The conductor remembers, keyed on the fingerprint and never on the address.** The
    address book (`state_home()/runner-addresses.json`) holds, per fingerprint, the reported
    addresses, the socket address the report came from, and the address that last answered.
    A change appends one `runner-address-changed` event (old -> new) to the bus.
  * **The conductor fails over.** Every fetch of a runner tries the address that last
    answered, then the reported ones, then the source address, then the `host=` label, and
    remembers which one worked.

WHY A SECOND FILE AND NOT AN EDIT TO `runners`
----------------------------------------------
`runners` is D-20's human-verified claim about what a machine IS, and the inventory reader
keeps the FIRST line for a fingerprint so that nothing appended can silently re-describe an
admitted machine. A daemon that rewrote it from network reports would turn every token holder
into an editor of that file. So `host=` stays the human's seed and fallback, and this book is
the machine-maintained overlay on top of it: it only ever holds entries for fingerprints the
inventory already lists, and it can be deleted at any time to fall back to the labels.

TWO MACHINES, ONE DOCK ADDRESS
------------------------------
The dock's lease 192.0.2.32 has belonged to the Mac and to host-b on different days.
Three things keep them apart:

  1. Everything is keyed on the fingerprint. An address is a property of a fingerprint for as
     long as that fingerprint is the latest to report it.
  2. A report that claims an address another fingerprint holds EVICTS it from the other
     entry (and says so on the bus), and a stale `host=` label that a different machine has
     since reported is skipped as a candidate.
  3. A runner's `/api/bus` and `/api/health` responses state `X-Fabric-Fingerprint`, and a
     client that knows who it meant to reach treats a different fingerprint as
     `transport.WrongPeer` — an absence, never data. A conductor that mirrored the Mac's bus
     under host-b's name would corrupt the cursor of both.

WHAT THE REPORT DOES NOT PROVE
------------------------------
Nothing on the wire proves possession of a fingerprint's key (see `transport`'s module
docstring: phase 1 authenticates with the shared bearer token only). So a token holder can
claim any inventory fingerprint's addresses. What bounds that: the claim is accepted only for
a fingerprint already in the inventory, only addresses the conductor's own bind guard admits
(`transport.is_allowed_bind` — never public, never outside `trusted-networks`) are kept, and
the fingerprint header in (3) means a lie redirects a fetch to a machine that then fails the
identity check. It is the same trust the token already grants, not a new one.

Standard library only, Python 3.8 compatible.
"""
from __future__ import annotations

import json
import os
import socket
import tempfile
import threading

from . import labels as labels_mod
from . import state_home
from . import transport
from .ids import now

#: The address book's file name under `state_home()`.
BOOK_FILE = "runner-addresses.json"

#: Report schema version. A conductor ignores a report whose `v` it does not know.
REPORT_VERSION = 1

#: At most this many addresses per runner are kept. A real machine has two or three LAN
#: addresses; anything past this is a bug or a stuffed report, and the book stays small.
MAX_ADDRESSES = 8

#: The header value is bounded too, before it is parsed.
MAX_REPORT_BYTES = 2048

#: How long a quick TCP probe of a fallback candidate may take. A dead LAN address costs a
#: connect timeout, and the mirror walks candidates on every poll while a runner is moving, so
#: this is short: on a LAN a live port answers in milliseconds.
PROBE_TIMEOUT_S = 1.5

#: `bind` value that means "every LAN interface this machine has, re-checked as they change".
LAN_BIND = "lan"

_LOCK = threading.Lock()


# ----- which addresses count --------------------------------------------------


def usable(addr):
    """True for an address a fabric peer may be reached at: private LAN, inside the guard.

    Not loopback (it names a different machine on every machine), not link-local (it needs a
    scope id nobody can carry across machines), not multicast, and it must pass THIS machine's
    `transport.is_allowed_bind`, which already refuses `0.0.0.0`, `::`, anything global and
    anything outside `trusted-networks`. On a runner that means "an address I may bind"; on the
    conductor it means "an address I may send the token to" — `peer_url` applies the same test.
    """
    ip = transport._parse_ip(addr)
    if ip is None:
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    return transport.is_allowed_bind(str(ip))


def _canon(addr):
    ip = transport._parse_ip(addr)
    return str(ip) if ip is not None else ""


def route_address(host, port=transport.DEFAULT_PORT):
    """The local address this machine would use to reach `host`, or "".

    A connected UDP socket sends nothing; `getsockname()` just reads the kernel's routing
    decision. It is the one address-discovery method that is the same on Linux, macOS and
    Windows, and it names exactly the interface the conductor will see a report arrive from.
    """
    if not host:
        return ""
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_DGRAM)
    except (socket.gaierror, OSError, UnicodeError):
        return ""
    for family, _type, _proto, _name, sockaddr in infos:
        sock = None
        try:
            sock = socket.socket(family, socket.SOCK_DGRAM)
            sock.connect(sockaddr)
            return _canon(sock.getsockname()[0])
        except OSError:
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return ""


def lan_addresses(local=None, route_to=None):
    """This machine's usable LAN addresses, the one that reaches `route_to` first.

    `local` is a callable returning raw addresses (default `transport.local_addresses`, looked
    up at call time so a test that replaces it is honoured). `route_to` is the conductor's
    host; its route address leads the list because it is the address the conductor will see.
    """
    lister = local if local is not None else transport.local_addresses
    raw = []
    if route_to:
        raw.append(route_address(route_to))
    try:
        raw.extend(lister() or [])
    except Exception:
        pass
    out = []
    for addr in raw:
        canon = _canon(addr)
        if canon and canon not in out and usable(canon):
            out.append(canon)
    return out[:MAX_ADDRESSES]


# ----- the report (runner side builds it, conductor side reads it) ------------


def make_report(fingerprint, name, addresses, port):
    return {"v": REPORT_VERSION, "fingerprint": str(fingerprint or ""),
            "name": str(name or ""), "port": int(port or transport.DEFAULT_PORT),
            "addresses": [str(a) for a in (addresses or [])][:MAX_ADDRESSES]}


def encode_report(report):
    """One header-safe line: compact ASCII JSON."""
    return json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def decode_report(text):
    """The report as a dict, or raise ValueError naming what is wrong with it."""
    if not text or len(text) > MAX_REPORT_BYTES:
        raise ValueError("empty or oversized report")
    try:
        report = json.loads(text)
    except ValueError:
        raise ValueError("report is not JSON")
    if not isinstance(report, dict) or report.get("v") != REPORT_VERSION:
        raise ValueError("unknown report version")
    if not isinstance(report.get("fingerprint"), str) or not report["fingerprint"]:
        raise ValueError("report has no fingerprint")
    addresses = report.get("addresses")
    if not isinstance(addresses, list) or not all(isinstance(a, str) for a in addresses):
        raise ValueError("report addresses must be a list of strings")
    try:
        port = int(report.get("port") or transport.DEFAULT_PORT)
    except (TypeError, ValueError):
        raise ValueError("report port is not an integer")
    if not 0 < port < 65536:
        raise ValueError("report port out of range")
    report["port"] = port
    return report


# ----- the address book (conductor side) ----------------------------------------


def book_path():
    return os.path.join(state_home(), BOOK_FILE)


def read_book(path=None):
    """`{fingerprint: entry}`. Missing or unreadable is `{}` — the labels are the fallback."""
    try:
        with open(path or book_path(), "r", encoding="utf-8") as f:
            book = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(book, dict):
        return {}
    return dict((k, v) for k, v in book.items() if isinstance(v, dict))


def _write_book(book, path=None):
    target = path or book_path()
    parent = os.path.dirname(os.path.abspath(target)) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".runner-addresses-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(book, f, sort_keys=True, indent=1)
            f.write("\n")
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _static_hosts(entry):
    """The `host=`/`addr=`/`address=` label of an inventory entry, as a list (url excluded)."""
    entry_labels = (entry or {}).get("labels") or {}
    for key in ("host", "addr", "address"):
        value = str(entry_labels.get(key) or "").strip()
        if value:
            return [value]
    return []


def record_report(report, seen_from="", inventory=None, path=None, ts=None):
    """Fold one runner report into the book. Returns `{"recorded", "reason", "changes"}`.

    `changes` is a list of `{fingerprint, name, old, new, seen_from, cause}` — one for the
    reporter when its address SET changed (reordering is not news), and one for every other
    fingerprint that lost an address to it. The caller turns each into a bus event; this
    function writes no events, so it stays testable without a bus.
    """
    inv = labels_mod.read_inventory() if inventory is None else (inventory or {})
    fp = report.get("fingerprint") or ""
    entry_inv = inv.get(fp)
    if entry_inv is None:
        return {"recorded": False, "changes": [],
                "reason": "fingerprint not in the runners inventory"}
    name = str(entry_inv.get("name") or report.get("name") or fp)
    reported = []
    for addr in report.get("addresses") or []:
        canon = _canon(addr)
        if canon and canon not in reported and usable(canon):
            reported.append(canon)
    reported = reported[:MAX_ADDRESSES]
    seen = _canon(seen_from)
    if seen and not usable(seen):
        seen = ""
    if not reported and not seen:
        return {"recorded": False, "changes": [],
                "reason": "no usable LAN address in the report or its source"}
    when = int(ts if ts is not None else now())
    claimed = set(reported + ([seen] if seen else []))
    changes = []
    with _LOCK:
        book = read_book(path)
        prior = book.get(fp) or {}
        old = list(prior.get("addresses") or _static_hosts(entry_inv))
        # Evict what this report claims from every OTHER fingerprint (the shared dock lease).
        for other_fp, other in sorted(book.items()):
            if other_fp == fp:
                continue
            kept = [a for a in other.get("addresses") or [] if a not in claimed]
            if len(kept) != len(other.get("addresses") or []):
                other_name = str((inv.get(other_fp) or {}).get("name")
                                 or other.get("name") or other_fp)
                changes.append({"fingerprint": other_fp, "name": other_name,
                                "old": list(other.get("addresses") or []), "new": kept,
                                "seen_from": "", "cause": "address now reported by %s" % name})
                other["addresses"] = kept
            if other.get("answered") in claimed:
                other["answered"] = ""
            if other.get("seen_from") in claimed:
                other["seen_from"] = ""
        entry = dict(prior)
        entry.update({"name": name, "addresses": reported, "port": report.get("port"),
                      "seen_from": seen, "reported_at": when})
        if entry.get("answered") and entry["answered"] not in claimed:
            entry["answered"] = ""
        book[fp] = entry
        if set(old) != set(reported):
            changes.insert(0, {"fingerprint": fp, "name": name, "old": old, "new": reported,
                               "seen_from": seen, "cause": "reported by the runner"})
        _write_book(book, path)
    return {"recorded": True, "reason": "changed" if changes else "unchanged",
            "changes": changes}


def record_answered(fingerprint, addr, path=None, ts=None):
    """Remember the address that just answered for `fingerprint`. Writes only on a change."""
    if not fingerprint or not addr:
        return False
    with _LOCK:
        book = read_book(path)
        entry = book.get(fingerprint) or {}
        if entry.get("answered") == addr:
            return False
        entry = dict(entry)
        entry["answered"] = addr
        entry["answered_at"] = int(ts if ts is not None else now())
        book[fingerprint] = entry
        _write_book(book, path)
    return True


def forget(fingerprint, addr, path=None):
    """Drop `addr` from `fingerprint`'s entry — it answered as a different machine."""
    if not fingerprint or not addr:
        return False
    with _LOCK:
        book = read_book(path)
        entry = book.get(fingerprint)
        if not entry:
            return False
        entry = dict(entry)
        before = list(entry.get("addresses") or [])
        entry["addresses"] = [a for a in before if a != addr]
        changed = entry["addresses"] != before
        for key in ("answered", "seen_from"):
            if entry.get(key) == addr:
                entry[key] = ""
                changed = True
        if changed:
            book[fingerprint] = entry
            _write_book(book, path)
    return changed


def address_list(fingerprint, static=(), book=None):
    """Addresses to try for `fingerprint`, best first, as strings.

    Last answered, then reported (in the runner's order: its route to us leads), then the
    socket address the report came from, then the human's `host=` label. Any address another
    fingerprint has REPORTED more recently is dropped — that is the dock lease that moved to a
    different machine — unless nothing else is left, in which case the fingerprint check on
    the response is what keeps the fetch honest.
    """
    book = read_book() if book is None else book
    entry = book.get(fingerprint) or {}
    ordered = []
    for addr in ([entry.get("answered")] + list(entry.get("addresses") or [])
                 + [entry.get("seen_from")] + list(static or ())):
        addr = (addr or "").strip()
        if addr and addr not in ordered:
            ordered.append(addr)
    others = set()
    for other_fp, other in book.items():
        if other_fp != fingerprint:
            others.update(other.get("addresses") or [])
    mine = set(entry.get("addresses") or [])
    filtered = [a for a in ordered if a in mine or a not in others]
    return filtered or ordered


def preferred(fingerprint, static="", book=None):
    """The single best address for `fingerprint`, or `static` when the book knows nothing."""
    found = address_list(fingerprint, [static] if static else [], book=book)
    return found[0] if found else static


def candidates(peer, book=None):
    """Peer records to try for `peer`, one per candidate address, best first.

    A peer declared by `url=` is the human pinning an exact endpoint and is returned as-is; so
    is a peer with no fingerprint (there is nothing to key a book entry on).
    """
    if not isinstance(peer, dict) or peer.get("url") or not peer.get("fingerprint"):
        return [peer]
    static = [peer["host"]] if peer.get("host") else []
    found = address_list(peer["fingerprint"], static, book=book)
    if not found:
        return [peer]
    out = []
    for addr in found:
        record = dict(peer)
        record["host"] = addr
        out.append(record)
    return out


def _port_open(peer, timeout_s=PROBE_TIMEOUT_S):
    host = peer.get("host") or ""
    port = int(peer.get("port") or transport.DEFAULT_PORT)
    try:
        sock = socket.create_connection((host, port), timeout=timeout_s)
    except (OSError, ValueError):
        return False
    try:
        sock.close()
    except OSError:
        pass
    return True


def fetch_with_failover(peer, call, *args, **kwargs):
    """`call(candidate, *args, **kwargs)` against each candidate address until one answers.

    `remember=True` (keyword, consumed here) records the address that answered and forgets one
    that answered as a different machine; only the daemon passes it, so a one-shot CLI never
    writes the conductor's book. With one candidate this is exactly `call(peer, ...)`. With
    several, each is TCP-probed first so a dead address costs `PROBE_TIMEOUT_S`, not the
    fetch's full timeout.

    `Unreachable` (and `WrongPeer`, which is one) moves on to the next candidate; any other
    transport error is a decision by a machine that DID answer as this peer, and is raised.
    """
    remember = bool(kwargs.pop("remember", False))
    cands = candidates(peer)
    if len(cands) <= 1:
        return call(cands[0] if cands else peer, *args, **kwargs)
    fingerprint = peer.get("fingerprint") or ""
    last = None
    for cand in cands:
        if not _port_open(cand):
            last = transport.Unreachable("%s:%s is not accepting connections"
                                         % (cand.get("host"), cand.get("port")))
            continue
        try:
            result = call(cand, *args, **kwargs)
        except transport.WrongPeer as exc:
            if remember:
                forget(fingerprint, cand.get("host"))
            last = exc
            continue
        except transport.Unreachable as exc:
            last = exc
            continue
        if remember:
            record_answered(fingerprint, cand.get("host"))
        return result
    raise last if last is not None else transport.Unreachable(
        "no candidate address for %s" % (peer.get("name") or fingerprint))


# ----- the conductor's half of `/api/bus` --------------------------------------


def accept_report(text, seen_from="", source="", append=None, inventory=None, path=None):
    """Decode, record, and put each change on the bus. Returns a short status string.

    Called from the `/api/bus` handler for an authorized request carrying the report header.
    Never raises: a bad report must never cost the runner its bus read, so the status string
    goes back in `X-Fabric-Report` for the runner's log and nothing else happens.
    """
    from . import bus, events
    try:
        report = decode_report(text)
    except ValueError as exc:
        return "ignored: %s" % exc
    try:
        result = record_report(report, seen_from=seen_from, inventory=inventory, path=path)
    except Exception as exc:                                   # noqa: BLE001
        return "ignored: %s" % type(exc).__name__
    if not result["recorded"]:
        return "ignored: %s" % result["reason"]
    writer = append or bus.append
    for change in result["changes"]:
        old = ", ".join(change["old"]) or "(none)"
        new = ", ".join(change["new"]) or "(none)"
        try:
            writer(events.fabric_event(
                "runner-address-changed", change["name"],
                {"fingerprint": change["fingerprint"], "old": change["old"],
                 "new": change["new"], "seen_from": change["seen_from"],
                 "cause": change["cause"]},
                "runner %s address %s -> %s" % (change["name"], old, new),
                source or "conductor"))
        except Exception:                                      # noqa: BLE001
            pass
    return result["reason"]
