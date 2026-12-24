# VENDORED COPY, DO NOT EDIT: galaxy-brain/galaxybrain/eyedevices.py at git blob 47f979f754ccbdcf6d0e1457a9bc444b4a6b35c5.
# It lets stemd's eye device check (the eye-act check and the device watch) run where the galaxybrain
# package is not importable: a standalone brainstem install. Below the marker line it is the upstream
# file byte for byte, except that its one `from . import state_home` line is replaced by a local
# state_home() that resolves the state home exactly as galaxybrain.state_home does. brainstem only
# READS the store through it (_stem_eyedevices.gb_devices); the writers stay in the copy only so that
# it stays byte-identical, and stem-keys --selftest asserts brainstem never calls them.
# Regenerate in the monorepo with `python3 tools/vendor_eyedevices.py --write`; `--check` fails on
# drift, and stem-keys --selftest checks body-sha256 (and upstream-blob, where the upstream file is).
# upstream-blob: 47f979f754ccbdcf6d0e1457a9bc444b4a6b35c5
# body-sha256: e467fa297fb5d4b349a25e021893efa05fa5cd084a27b7f96cb8715dfba9f951
# ---- vendored body below this line ----
"""galaxybrain.eyedevices: the eye's per-device credentials (eye plan SC-03).

WHAT A DEVICE CREDENTIAL IS. A device (a laptop's eye, a phone's eye) makes its own secret
and keeps it. Its bearer is the ASCII string `eye1.<device>.<43 base64url characters>`. This
machine is told only the sha256 of those exact ASCII bytes (no newline, no prefix), as 64
lowercase hex, by `gb peer-token accept-device`. So this file never holds a secret, and there is
no function here that could return one: only digests are stored, and only a `digest_id` (a hash
of the digest) is ever printed or put on the bus. `tests/fixtures/eye-device-token-vector.json`
pins the hashed bytes for both sides (the security review's C1).

THE STORE. Two JSON-lines files under `state_home()`, both 0600, both written only by atomic
rename (C5):

  eye-devices             {"v": 1, "name", "digest", "scopes", "accepted_at", "expires_at"
                           [, "clearance_id"]}   one live record per device
  eye-devices.tombstones  {"v": 1, "name", "digest", "revoked_at", "reason"}

`scopes` is `["eye-read"]` or `["eye-read", "eye-act"]`; `clearance_id` is present exactly when
`eye-act` is. A line that is not exactly that shape is skipped and counted, and can only ever
refuse. Two live records with one name, or one digest under two names, are both refused.

THE RULES THE REVIEW SET (security review B0-1, section 1):

* C1 `verify` compares the digest against EVERY live record and EVERY tombstone with
  `hmac.compare_digest`, never as a dict key and with no early exit, and checks the device
  name only after the digest matched.
* C2 the tombstones are a deny list: a tombstoned digest is refused by `verify` even when a
  live record with it reappears (a hand edit), and `accept` refuses it.
* C3 `accept(..., rotate=True)` yields `eye-read` only. `eye-act` needs a second accept with
  a new, unspent clearance (the caller claims it; `clearance_id` is required here).
* C5 "the file changed" means `stat_key()` changed: `(st_ino, st_size, st_mtime_ns,
  st_ctime_ns)` of both files, read with `lstat`.
* An unsafe file (a symlink, not a regular file, another owner, any group or other mode bit,
  over `MAX_BYTES`) makes the whole store refuse: `verify` returns None for everything.

WHO CALLS THIS. `gb peer-token accept-device` / `revoke` / `gb peers` (bin/gb), and brainstem's
stemd, which may import this module and nothing else of galaxybrain for it
(tools/boundaries.json). This module imports only `state_home` from the package, plus the
Windows ACL helpers, lazily and only on Windows. It never writes the bus: the CLI does, and
stemd reports any change it did not see announced (C15).
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
import time


def state_home():
    # VENDORED: this function replaces `from . import state_home`, the copy's one change. It is
    # galaxybrain.state_home restated: GB_STATE, else FABRIC_STATE, else ~/.fabric; ~ expanded and
    # the path made absolute. An empty variable counts as unset, as there.
    return os.path.abspath(os.path.expanduser(
        os.environ.get("GB_STATE") or os.environ.get("FABRIC_STATE") or "~/.fabric"))


DEVICES_FILE = "eye-devices"
TOMBSTONES_FILE = "eye-devices.tombstones"
LOCK_FILE = "eye-devices.lock"
LAST_SEEN_FILE = "eye-last-seen.json"

SCOPE_READ = "eye-read"
SCOPE_ACT = "eye-act"
SCOPES = (SCOPE_READ, SCOPE_ACT)
#: Decision 7: a record lives thirty days from its acceptance; re-pairing is `--rotate`.
LIFETIME_S = 30 * 86400
MAX_BYTES = 256 * 1024
LOCK_TIMEOUT_S = 5.0
LOCK_STALE_S = 30.0
LAST_SEEN_EVERY_S = 60

NAME_RE = re.compile(r"[a-z0-9-]{3,32}\Z")
DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
#: SC-02's token format. Checked before anything is hashed.
TOKEN_RE = re.compile(r"eye1\.([a-z0-9-]{3,32})\.[A-Za-z0-9_-]{43}\Z")
_CLEARANCE_RE = re.compile(r"c-[0-9a-f]{12}\Z")

_LIVE_KEYS = frozenset(("v", "name", "digest", "scopes", "accepted_at", "expires_at"))
_TOMB_KEYS = frozenset(("v", "name", "digest", "revoked_at", "reason"))
TOMB_REASONS = ("revoke", "rotated")

#: The changes `diff` reports, the vocabulary of brainstem's `eye-device-changed` line.
CHANGES = ("added", "scope-added", "scope-removed", "rotated", "removed", "expiry-changed")


def path():
    return os.path.join(state_home(), DEVICES_FILE)


def tombstones_path():
    return os.path.join(state_home(), TOMBSTONES_FILE)


def last_seen_path():
    return os.path.join(state_home(), LAST_SEEN_FILE)


def valid_name(name):
    return isinstance(name, str) and NAME_RE.match(name) is not None


def valid_digest(digest):
    return isinstance(digest, str) and DIGEST_RE.match(digest) is not None


def normalize_digest(text):
    """64 lowercase hex from what an operator pastes (`sha256:` prefix and upper case allowed),
    or "" when it is not one."""
    text = (text or "").strip()
    if text.lower().startswith("sha256:"):
        text = text[len("sha256:"):]
    text = text.lower()
    return text if valid_digest(text) else ""


def bearer_digest(bearer):
    """The digest of a bearer, or "" when it is not `eye1.<device>.<43>`.

    The hashed bytes are exactly the bearer's ASCII, nothing added (C1). The fixture vector in
    tests/fixtures/eye-device-token-vector.json pins them."""
    if not isinstance(bearer, str) or TOKEN_RE.match(bearer) is None:
        return ""
    return hashlib.sha256(bearer.encode("ascii")).hexdigest()


def token_device(bearer):
    """The device a well-formed bearer names, else ""."""
    m = TOKEN_RE.match(bearer) if isinstance(bearer, str) else None
    return m.group(1) if m else ""


def digest_id(digest):
    """A short, one-way id of a digest for lines and listings: `d-` + 12 hex. Never the digest."""
    return "d-" + hashlib.sha256(("gb-eye-device-id:" + digest).encode("ascii")).hexdigest()[:12]


def _int(value):
    return type(value) is int


# ----- reading ---------------------------------------------------------------


def _file_problem(st, target):
    """None when `st` (of an open descriptor) is a file we may trust, else a closed reason."""
    if not stat.S_ISREG(st.st_mode):
        return "not-a-regular-file"
    if st.st_size > MAX_BYTES:
        return "too-large"
    if os.name == "nt":
        from . import winacl
        return winacl.owner_only_problem(target)
    geteuid = getattr(os, "geteuid", None)
    if geteuid is not None and st.st_uid != geteuid():
        return "wrong-owner"
    if st.st_mode & 0o077:
        return "group-or-other-mode"
    return None


def _read_file(target):
    """(text, why). `why` is None and text "" for an absent file; a closed reason when the file
    is there and may not be trusted. Opened without following a symlink and checked on the open
    descriptor, so the file judged is the file read."""
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return "", None
    except OSError:
        return "", "unreadable"
    if stat.S_ISLNK(st.st_mode):
        return "", "symlink"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except FileNotFoundError:
        return "", None
    except OSError:
        return "", "unreadable"
    try:
        why = _file_problem(os.fstat(fd), target)
        if why:
            return "", why
        chunks, total = [], 0
        while True:
            block = os.read(fd, 65536)
            if not block:
                break
            total += len(block)
            if total > MAX_BYTES:
                return "", "too-large"
            chunks.append(block)
    except OSError:
        return "", "unreadable"
    finally:
        os.close(fd)
    try:
        return b"".join(chunks).decode("utf-8"), None
    except UnicodeDecodeError:
        return "", "not-utf8"


def _parse_live(obj):
    if not isinstance(obj, dict) or obj.get("v") != 1:
        return None
    keys = set(obj)
    act = isinstance(obj.get("scopes"), list) and SCOPE_ACT in obj["scopes"]
    if keys != (_LIVE_KEYS | {"clearance_id"} if act else _LIVE_KEYS):
        return None
    if not valid_name(obj["name"]) or not valid_digest(obj["digest"]):
        return None
    if obj["scopes"] not in ([SCOPE_READ], [SCOPE_READ, SCOPE_ACT]):
        return None
    if act and not (isinstance(obj["clearance_id"], str) and _CLEARANCE_RE.match(obj["clearance_id"])):
        return None
    if not (_int(obj["accepted_at"]) and _int(obj["expires_at"])
            and obj["accepted_at"] < obj["expires_at"]):
        return None
    return obj


def _parse_tomb(obj):
    if not isinstance(obj, dict) or obj.get("v") != 1 or set(obj) != _TOMB_KEYS:
        return None
    if not valid_name(obj["name"]) or not valid_digest(obj["digest"]):
        return None
    if not _int(obj["revoked_at"]) or obj["reason"] not in TOMB_REASONS:
        return None
    return obj


def _parse_lines(text, parse):
    out, malformed = [], 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            rec = parse(json.loads(line))
        except ValueError:
            rec = None
        if rec is None:
            malformed += 1
        else:
            out.append(rec)
    return out, malformed


def stat_key():
    """C5: what "the store changed" means. `(st_ino, st_size, st_mtime_ns, st_ctime_ns, st_mode,
    st_uid)` for each file, by `lstat`, or None for an absent one. Writers replace by rename, so a
    rewrite of the same size in the same second still changes the inode. The mode and owner are
    in the key because the kernel stamps ctime from a coarse clock: a chmod back to 0600 within
    the same tick as a chmod to 0644 left the ctime equal, and the cached "unsafe" verdict stood
    (the likely cause of a test-node failure). A trust verdict must never outlive the bits it was judged on."""
    key = []
    for target in (path(), tombstones_path()):
        try:
            st = os.lstat(target)
            key.append((st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode, st.st_uid))
        except OSError:
            key.append(None)
    return tuple(key)


def store_hash():
    """sha256 hex over both store files' bytes, each preceded by its name and length (an absent,
    symlinked or unreadable file hashes as a fixed marker, never followed). C5's STATED LIMIT: the
    stat key cannot see an in-place edit of exactly the same size inside one coarse ctime tick;
    stemd's watch hashes the store every 5 minutes to find such an edit. The hash is compared,
    never printed or put on the bus."""
    h = hashlib.sha256()
    for target in (path(), tombstones_path()):
        h.update(os.path.basename(target).encode("ascii") + b"\0")
        try:
            if stat.S_ISLNK(os.lstat(target).st_mode):
                h.update(b"symlink\0")
                continue
            fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except FileNotFoundError:
            h.update(b"absent\0")
            continue
        except OSError:
            h.update(b"unreadable\0")
            continue
        try:
            data, total = [], 0
            while total <= MAX_BYTES:
                block = os.read(fd, 65536)
                if not block:
                    break
                data.append(block)
                total += len(block)
        except OSError:
            data = [b"unreadable"]
        finally:
            os.close(fd)
        body = b"".join(data)
        h.update(str(len(body)).encode("ascii") + b"\0" + body)
    return h.hexdigest()


def forget():
    """Drop the cached store, so the next read re-reads the bytes even when the stat key is
    unchanged (the watch calls it when the hash moved and the stat key did not)."""
    _cache.update(key=None, store=None)


_cache = {"key": None, "where": None, "store": None}


def load():
    """{ok, why, live, tombs, malformed, refused}. Cached on `stat_key()` and the state home.

    `ok` False (with `why` "<file>: <reason>") means a file is there and may not be trusted, and
    every reader must refuse. `refused` names the live records dropped because their name or
    digest is not unique."""
    where = state_home()
    key = stat_key()
    if _cache["store"] is not None and _cache["key"] == key and _cache["where"] == where:
        return _cache["store"]
    text_l, why_l = _read_file(path())
    text_t, why_t = _read_file(tombstones_path())
    store = {"ok": True, "why": "", "live": [], "tombs": [], "malformed": 0, "refused": []}
    if why_l or why_t:
        store.update(ok=False, why="%s: %s" % ((DEVICES_FILE, why_l) if why_l else (TOMBSTONES_FILE, why_t)))
    else:
        live, bad_l = _parse_lines(text_l, _parse_live)
        tombs, bad_t = _parse_lines(text_t, _parse_tomb)
        names, digests = {}, {}
        for rec in live:
            names[rec["name"]] = names.get(rec["name"], 0) + 1
            digests[rec["digest"]] = digests.get(rec["digest"], 0) + 1
        keep = [r for r in live if names[r["name"]] == 1 and digests[r["digest"]] == 1]
        store.update(live=keep, tombs=tombs, malformed=bad_l + bad_t,
                     refused=sorted({r["name"] for r in live if r not in keep}))
    _cache.update(key=key, where=where, store=store)
    return store


# ----- the verifier ------------------------------------------------------------


def verify_detail(digest, now, name=None):
    """((name, scopes, expires_at) | None, reason).

    reason is one of: ok, malformed, store-unsafe, unknown, revoked, expired, wrong-device. The
    comparison runs over every tombstone and every live record whatever the outcome (C1); the
    name check comes after the digest match. A tombstoned digest is refused even when a live
    record carries it (C2)."""
    if not valid_digest(digest):
        return None, "malformed"
    store = load()
    if not store["ok"]:
        return None, "store-unsafe"
    dead = 0
    for rec in store["tombs"]:
        dead |= hmac.compare_digest(rec["digest"], digest)
    found = None
    for rec in store["live"]:
        if hmac.compare_digest(rec["digest"], digest) and found is None:
            found = rec
    if dead:
        return None, "revoked"
    if found is None:
        return None, "unknown"
    if found["expires_at"] <= now:
        return None, "expired"
    if name is not None and name != found["name"]:
        return None, "wrong-device"
    return (found["name"], tuple(found["scopes"]), found["expires_at"]), "ok"


def verify(digest, now, name=None):
    """`(name, scopes, expires_at)` for a live, unexpired, unrevoked digest, else None."""
    return verify_detail(digest, now, name=name)[0]


def verify_bearer(bearer, now):
    """`verify_detail` for a whole bearer: its format first, then its digest, then that the
    device it names is the device the digest is recorded for."""
    digest = bearer_digest(bearer)
    if not digest:
        return None, "malformed"
    return verify_detail(digest, now, name=token_device(bearer))


def device_state(name, now):
    """What the store says of one device name: live-act, live-read, expired, revoked (a
    tombstone and no live record), ambiguous (two live records claim it, so both are refused),
    unknown (never a device here), or unsafe (the store is not trusted)."""
    store = load()
    if not store["ok"]:
        return "unsafe"
    for rec in store["live"]:
        if rec["name"] == name:
            if rec["expires_at"] <= now:
                return "expired"
            return "live-act" if SCOPE_ACT in rec["scopes"] else "live-read"
    if name in store["refused"]:
        return "ambiguous"
    if any(rec["name"] == name for rec in store["tombs"]):
        return "revoked"
    return "unknown"


def snapshot(now=None):
    """{ok, why, devices: {name: {digest_id, scopes, expires_at}}, revoked: [names]}. No digest."""
    store = load()
    if not store["ok"]:
        return {"ok": False, "why": store["why"], "devices": {}, "revoked": []}
    return {"ok": True, "why": "",
            "devices": dict((r["name"], {"digest_id": digest_id(r["digest"]), "scopes": list(r["scopes"]),
                                         "expires_at": r["expires_at"]}) for r in store["live"]),
            "revoked": sorted({r["name"] for r in store["tombs"]})}


def diff(prev, cur):
    """[{device, change}] between two `snapshot()["devices"]` maps, sorted by device.

    A new digest under a name is one `rotated` (whatever else moved with it); otherwise a scope
    gained, a scope lost and a new expiry are each reported."""
    prev, cur = prev or {}, cur or {}
    out = []
    for name in sorted(set(prev) | set(cur)):
        a, b = prev.get(name), cur.get(name)
        if a is None:
            out.append({"device": name, "change": "added"})
        elif b is None:
            out.append({"device": name, "change": "removed"})
        elif a.get("digest_id") != b.get("digest_id"):
            out.append({"device": name, "change": "rotated"})
        else:
            sa, sb = set(a.get("scopes") or ()), set(b.get("scopes") or ())
            if sb - sa:
                out.append({"device": name, "change": "scope-added"})
            if sa - sb:
                out.append({"device": name, "change": "scope-removed"})
            if a.get("expires_at") != b.get("expires_at"):
                out.append({"device": name, "change": "expiry-changed"})
    return out


def list_devices(now):
    """Rows for `gb peers`: name, scopes, expires_at, days_left, expired, digest_id. No digest."""
    rows = []
    for rec in sorted(load()["live"], key=lambda r: r["name"]):
        left = rec["expires_at"] - now
        rows.append({"name": rec["name"], "scopes": list(rec["scopes"]), "expires_at": rec["expires_at"],
                     "days_left": max(0, int(left // 86400)), "expired": left <= 0,
                     "digest_id": digest_id(rec["digest"])})
    return rows


# ----- writing -------------------------------------------------------------------


@contextlib.contextmanager
def _lock():
    """One writer at a time: an O_EXCL lock file, waited on for LOCK_TIMEOUT_S, taken over when a
    crashed writer left it older than LOCK_STALE_S."""
    target = os.path.join(state_home(), LOCK_FILE)
    os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
    deadline = time.time() + LOCK_TIMEOUT_S
    while True:
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - os.lstat(target).st_mtime > LOCK_STALE_S:
                    os.unlink(target)
                    continue
            except OSError:
                continue
            if time.time() > deadline:
                raise OSError("another gb holds %s; nothing written" % LOCK_FILE)
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            os.unlink(target)
        except OSError:
            pass


def _write_lines(target, lines):
    """Replace `target` with `lines` by an atomic rename, 0600 before any byte is written."""
    parent = os.path.dirname(target)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=".tmp-eye-")
    try:
        if os.name == "nt":
            from . import proc
            os.close(fd)
            fd = None
            if not proc.restrict_windows_acl(tmp):
                raise OSError("could not make %s owner-only" % tmp)
            handle = open(tmp, "w", encoding="utf-8")
        else:
            os.fchmod(fd, 0o600)
            handle = os.fdopen(fd, "w", encoding="utf-8")
            fd = None
        with handle:
            for line in lines:
                handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        if fd is not None:
            os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _dump(rec):
    return json.dumps(rec, sort_keys=True, separators=(",", ":"))


def _tomb(rec, now, reason):
    return {"v": 1, "name": rec["name"], "digest": rec["digest"], "revoked_at": int(now), "reason": reason}


def _commit(store, live, new_tombs):
    """Tombstones first, then the live file: a crash between the two leaves the old digest in
    both files, which `verify` refuses (C2), never in neither."""
    if new_tombs:
        _write_lines(tombstones_path(), [_dump(r) for r in store["tombs"]] + [_dump(r) for r in new_tombs])
    _write_lines(path(), [_dump(r) for r in live])
    _cache.update(key=None, store=None)


def _writable_store():
    store = load()
    if not store["ok"]:
        raise ValueError("the device store is not trusted (%s); fix it by hand, nothing written" % store["why"])
    if store["malformed"] or store["refused"]:
        raise ValueError("the device store holds %d malformed line(s) and %d ambiguous device(s); "
                         "fix it by hand, nothing written" % (store["malformed"], len(store["refused"])))
    return store


def accept(name, digest, scope, now, rotate=False, clearance_id=None):
    """Record a device's digest, or add `eye-act` to it. Returns {change, name, scopes, expires_at,
    digest_id, dropped_eye_act}. Raises ValueError, naming the refusal, with nothing written.

    `eye-read`: a new device, or with `rotate` a new digest for an existing one (the old digest is
    tombstoned, the record is `eye-read` only and lives thirty days from now: C3).
    `eye-act`: the device must hold `eye-read` with this same digest, unexpired; `clearance_id`
    is the clearance the caller has already claimed. `rotate` is refused with it."""
    now = int(now)
    if not valid_name(name):
        raise ValueError("a device name is 3 to 32 of a-z, 0-9 and -")
    if not valid_digest(digest):
        raise ValueError("a digest is 64 lowercase hex: the sha256 the device printed")
    if scope not in SCOPES:
        raise ValueError("the scope is eye-read or eye-act")
    if scope == SCOPE_ACT and rotate:
        raise ValueError("--rotate yields eye-read only; grant eye-act after it, with a new clearance")
    if scope == SCOPE_ACT and not (isinstance(clearance_id, str) and _CLEARANCE_RE.match(clearance_id)):
        raise ValueError("eye-act needs the id of a claimed clearance")
    with _lock():
        store = _writable_store()
        dead = 0
        for rec in store["tombs"]:
            dead |= hmac.compare_digest(rec["digest"], digest)
        if dead:
            raise ValueError("that digest was revoked here and is never accepted again; pair the device anew")
        mine = [r for r in store["live"] if r["name"] == name]
        held = None
        for rec in store["live"]:
            if hmac.compare_digest(rec["digest"], digest) and held is None:
                held = rec
        others = [r for r in store["live"] if r["name"] != name]
        if scope == SCOPE_ACT:
            if not mine:
                raise ValueError("%s is not a device here; accept it with --scope eye-read first" % name)
            rec = mine[0]
            if held is not rec:
                raise ValueError("eye-act must name the digest %s already holds for eye-read" % name)
            if rec["expires_at"] <= now:
                raise ValueError("%s has expired; rotate it first" % name)
            if SCOPE_ACT in rec["scopes"]:
                raise ValueError("%s already holds eye-act" % name)
            new = dict(rec, scopes=[SCOPE_READ, SCOPE_ACT], clearance_id=clearance_id)
            _commit(store, others + [new], [])
            return {"change": "scope-added", "name": name, "scopes": list(new["scopes"]),
                    "expires_at": new["expires_at"], "digest_id": digest_id(digest), "dropped_eye_act": False}
        if held is not None and held["name"] != name:
            raise ValueError("that digest is already recorded for another device")
        if mine and not rotate:
            raise ValueError("%s is already a device here; --rotate replaces its digest" % name)
        if rotate and not mine:
            raise ValueError("%s is not a device here; there is nothing to rotate" % name)
        if rotate and held is not None:
            raise ValueError("--rotate needs a new digest, not the one %s holds" % name)
        new = {"v": 1, "name": name, "digest": digest, "scopes": [SCOPE_READ],
               "accepted_at": now, "expires_at": now + LIFETIME_S}
        dropped = bool(mine) and SCOPE_ACT in mine[0]["scopes"]
        _commit(store, others + [new], [_tomb(r, now, "rotated") for r in mine])
        return {"change": "rotated" if mine else "added", "name": name, "scopes": [SCOPE_READ],
                "expires_at": new["expires_at"], "digest_id": digest_id(digest), "dropped_eye_act": dropped}


def eye_act_ready(name, digest, now):
    """None when `accept(name, digest, "eye-act", ...)` could succeed but for the clearance,
    else the refusal. Lets the CLI refuse before it spends a clearance."""
    store = load()
    if not store["ok"]:
        return "the device store is not trusted (%s)" % store["why"]
    for rec in store["live"]:
        if rec["name"] == name:
            if not hmac.compare_digest(rec["digest"], digest):
                return "eye-act must name the digest %s already holds for eye-read" % name
            if rec["expires_at"] <= now:
                return "%s has expired; rotate it first" % name
            if SCOPE_ACT in rec["scopes"]:
                return "%s already holds eye-act" % name
            return None
    return "%s is not a device here; accept it with --scope eye-read first" % name


def revoke(name, now):
    """Move `name`'s record to the tombstones. Returns {name, digest_id, scopes}, or None when
    there is no such live device. The verifier sees it at its next stat (C5)."""
    if not valid_name(name):
        return None
    with _lock():
        store = _writable_store()
        gone = [r for r in store["live"] if r["name"] == name]
        if not gone:
            return None
        _commit(store, [r for r in store["live"] if r["name"] != name], [_tomb(r, now, "revoke") for r in gone])
        return {"name": name, "digest_id": digest_id(gone[0]["digest"]), "scopes": list(gone[0]["scopes"])}


# ----- last seen (written by stemd's door, read by `gb peers`) --------------------

_seen_noted = {}


def note_seen(name, now):
    """Record that `name` was seen, at most once a minute per device. Never raises."""
    now = int(now)
    if not valid_name(name) or now - _seen_noted.get(name, -LAST_SEEN_EVERY_S) < LAST_SEEN_EVERY_S:
        return False
    try:
        seen = last_seen()
        seen[name] = now
        _write_lines(last_seen_path(), [json.dumps(seen, sort_keys=True)])
    except OSError:
        return False
    _seen_noted[name] = now
    return True


def last_seen():
    """{name: epoch seconds} from eye-last-seen.json; {} when it is absent or not trusted."""
    text, why = _read_file(last_seen_path())
    if why or not text:
        return {}
    try:
        doc = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(doc, dict):
        return {}
    return dict((k, v) for k, v in doc.items() if valid_name(k) and _int(v))
