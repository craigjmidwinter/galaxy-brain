"""_stem_secret — the fleet secret store's format, its conformance rules, and its writer.

The on-disk contract is the security reviewer's `SECRET-STORE-FORMAT.md` and the schemas
`secret-meta` and `secret-inventory`; they are AUTHORITATIVE and this module
follows them. `sync-state` has no schema file in the hand-off, so its rules
below are written from the spec prose — see `check_sync_state` and flag any
disagreement to the security reviewer rather than reconciling it here.

THIS MODULE HAS NO READ PATH FOR A VALUE. The one place a value exists is the
bytes handed to `age` on stdin; nothing here returns, logs, hashes or stores
one, and there is deliberately no `get`, `export`, `decrypt` or `copy`.

Shared by: bin/stem-secret (the writer), bin/stemd (serves the inventory),
deploy/secrets/fleet-secret-report (validates what the VM reports).
"""
import _stem_flock as FL
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402

PROG = "stem-secret"
DEFAULT_ROOT = "/var/lib/fleet-secrets"
NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,119}$")
AGE_RE = re.compile(r"^age1[0-9a-z]{20,2000}$")
DATE_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)$")
VALUE_MAX = 8192

# Exit codes (spec Part 1).
EXISTS, MISSING, RETIRED_ERR, FAIL_CLOSED, NONCONFORMANT = 3, 4, 5, 6, 7

# Any of these as a KEY at any depth is a conformance failure. Matched on the
# lower-cased key with '-' folded to '_'. `value_len` is a count and is not here.
FORBIDDEN_KEYS = frozenset((
    "value", "secret", "password", "passwd", "passphrase", "token", "plaintext",
    "ciphertext", "private_key", "identity", "master_password", "api_key",
    "apikey", "secret_key", "client_secret", "bearer", "credential"))

SYNC_STATUS = ("pending", "synced", "failed", "retired")
SYNCER_STATUS = ("ok", "locked", "error", "unknown")
ERROR_CLASSES = ("locked", "auth", "network", "bw-error", "decrypt", "fetch")


class StoreError(Exception):
    """A refusal with an exit code. The message never carries a value."""

    def __init__(self, msg, code=1):
        Exception.__init__(self, msg)
        self.code = code


def root():
    return os.environ.get("FLEET_SECRETS_DIR") or DEFAULT_ROOT


def utc(now=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now or time.time()))


# ----- conformance ------------------------------------------------------------


def _forbidden(doc, path="$"):
    out = []
    if isinstance(doc, dict):
        for k, v in doc.items():
            if str(k).lower().replace("-", "_") in FORBIDDEN_KEYS:
                out.append("%s.%s: value-bearing key" % (path, k))
            out += _forbidden(v, "%s.%s" % (path, k))
    elif isinstance(doc, list):
        for i, v in enumerate(doc):
            out += _forbidden(v, "%s[%d]" % (path, i))
    return out


def _is_int(v, lo):
    return isinstance(v, int) and not isinstance(v, bool) and v >= lo


def _str(doc, key, maxlen, out, where, required=True):
    v = doc.get(key)
    if v is None:
        if required:
            out.append("%s.%s: required" % (where, key))
        return
    if not isinstance(v, str):
        out.append("%s.%s: must be a string" % (where, key))
    elif len(v) > maxlen:
        out.append("%s.%s: longer than %d" % (where, key, maxlen))


def _date(doc, key, out, where, required=True, nullable=False):
    v = doc.get(key)
    if v is None:
        if required and not (nullable and key in doc):
            out.append("%s.%s: required" % (where, key))
        return
    if not isinstance(v, str) or not DATE_RE.match(v):
        out.append("%s.%s: not an RFC 3339 date-time" % (where, key))


def _retired(doc, out, where):
    r = doc.get("retired")
    if r is None:
        return
    if not isinstance(r, dict):
        out.append("%s.retired: must be an object or null" % where)
        return
    _date(r, "at", out, where + ".retired", required=False)
    for k in ("by", "reason"):
        if k in r and not isinstance(r[k], str):
            out.append("%s.retired.%s: must be a string" % (where, k))


def _entry_fields(doc, out, where, meta):
    """The fields secret-meta and a secret-inventory item share."""
    if not isinstance(doc.get("name"), str) or not NAME_RE.match(doc.get("name") or ""):
        out.append("%s.name: must match %s" % (where, NAME_RE.pattern))
    for k, n in (("purpose", 300), ("service", 120), ("scope", 200), ("owner", 80)):
        _str(doc, k, n, out, where)
    if meta:
        _str(doc, "registered_by", 80, out, where)
    ub = doc.get("used_by")
    if ub is not None:
        if not isinstance(ub, list) or not all(isinstance(x, str) and len(x) <= 200 for x in ub):
            out.append("%s.used_by: must be a list of strings (<= 200)" % where)
    _date(doc, "created", out, where)
    _date(doc, "updated", out, where)
    if not _is_int(doc.get("version"), 1):
        out.append("%s.version: integer >= 1 required" % where)
    if not _is_int(doc.get("value_len"), 0):
        out.append("%s.value_len: integer >= 0 required" % where)
    _retired(doc, out, where)


def check_meta(doc):
    """Violations of `secret-meta` (entries/<NAME>/meta.json). [] means conformant."""
    if not isinstance(doc, dict):
        return ["$: must be an object"]
    out = []
    _entry_fields(doc, out, "$", True)
    return out + _forbidden(doc)


def check_inventory(doc):
    """Violations of `secret-inventory/1`. [] means conformant."""
    if not isinstance(doc, dict):
        return ["$: must be an object"]
    out = []
    if doc.get("schema") != "secret-inventory/1":
        out.append("$.schema: must be secret-inventory/1")
    _date(doc, "generated", out, "$")
    sy = doc.get("syncer")
    if sy is not None:
        if not isinstance(sy, dict):
            out.append("$.syncer: must be an object")
        else:
            _date(sy, "last_run", out, "$.syncer", required=False)
            if "status" in sy and sy["status"] not in SYNCER_STATUS:
                out.append("$.syncer.status: one of %s" % ", ".join(SYNCER_STATUS))
    secs = doc.get("secrets")
    if not isinstance(secs, list):
        return out + ["$.secrets: must be a list"]
    for i, s in enumerate(secs):
        w = "$.secrets[%d]" % i
        if not isinstance(s, dict):
            out.append(w + ": must be an object")
            continue
        _entry_fields(s, out, w, False)
        sync = s.get("sync")
        if sync is None:
            continue
        if not isinstance(sync, dict):
            out.append(w + ".sync: must be an object")
            continue
        if "status" in sync and sync["status"] not in SYNC_STATUS:
            out.append(w + ".sync.status: one of %s" % ", ".join(SYNC_STATUS))
        sv = sync.get("synced_version")
        if sv is not None and not _is_int(sv, 0):
            out.append(w + ".sync.synced_version: integer or null")
        _date(sync, "synced_at", out, w + ".sync", required=False)
        _wallet_ref(sync, out, w + ".sync")
    return out + _forbidden(doc)


def _wallet_ref(doc, out, where):
    v = doc.get("wallet_ref")
    if v is None:
        return
    if not isinstance(v, str) or len(v) > 2000:
        out.append("%s.wallet_ref: string <= 2000" % where)
    elif not v.startswith("https://"):
        out.append("%s.wallet_ref: https locator only" % where)


def check_sync_state(doc):
    """Violations of `sync-state`.

    NO SCHEMA FILE WAS HANDED OVER for this one; these rules are the spec's
    prose (Part 4 and Part 5 step 7) plus the inventory schema's syncer enum:

        {"syncer": {"last_run", "status", "error_class"?},
         "items":  {NAME: {"synced_version", "status", "wallet_ref"?, "synced_at"?}}}

    Statuses, versions and https locators only; no value-bearing key at any depth.
    """
    if not isinstance(doc, dict):
        return ["$: must be an object"]
    out = []
    sy = doc.get("syncer")
    if not isinstance(sy, dict):
        out.append("$.syncer: required object")
    else:
        _date(sy, "last_run", out, "$.syncer", required=False)
        if sy.get("status") not in SYNCER_STATUS:
            out.append("$.syncer.status: one of %s" % ", ".join(SYNCER_STATUS))
        if "error_class" in sy and sy["error_class"] not in ERROR_CLASSES:
            out.append("$.syncer.error_class: one of %s" % ", ".join(ERROR_CLASSES))
    items = doc.get("items")
    if not isinstance(items, dict):
        return out + ["$.items: required object"]
    for name, it in items.items():
        w = "$.items.%s" % name
        if not NAME_RE.match(str(name)):
            out.append(w + ": key must be a secret name")
        if not isinstance(it, dict):
            out.append(w + ": must be an object")
            continue
        if it.get("status") not in SYNC_STATUS:
            out.append(w + ".status: one of %s" % ", ".join(SYNC_STATUS))
        sv = it.get("synced_version")
        if sv is not None and not _is_int(sv, 0):
            out.append(w + ".synced_version: integer or null")
        _date(it, "synced_at", out, w, required=False)
        _wallet_ref(it, out, w)
        if "error_class" in it and it["error_class"] not in ERROR_CLASSES:
            out.append(w + ".error_class: one of %s" % ", ".join(ERROR_CLASSES))
    return out + _forbidden(doc)


# ----- store ------------------------------------------------------------------


def entries_dir(r=None):
    return os.path.join(r or root(), "entries")


def age_name(version):
    return "v%04d.age" % version


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_meta(name, r=None):
    """The committed metadata, or None for a missing/abandoned entry. A
    meta.json that fails its own schema is an error, not an absent secret."""
    path = os.path.join(entries_dir(r), name, "meta.json")
    try:
        doc = read_json(path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise StoreError("entries/%s/meta.json is unreadable" % name, 1)
    bad = check_meta(doc)
    if bad:
        raise StoreError("entries/%s/meta.json is not conformant (%s)" % (name, bad[0]), NONCONFORMANT)
    return doc


def all_meta(r=None):
    """Every committed secret, name order. Directories without a meta.json are
    abandoned registers and are skipped."""
    out = []
    try:
        names = sorted(os.listdir(entries_dir(r)))
    except FileNotFoundError:
        return out
    for n in names:
        if not NAME_RE.match(n):
            continue
        m = load_meta(n, r)
        if m is not None:
            out.append(m)
    return out


def load_sync_state(r=None):
    """sync-state.json, or an empty shell. Tolerant on purpose: the VM may not
    have reported yet, and a bad file must not stop the inventory — it just
    leaves every secret `pending`."""
    empty = {"syncer": {"last_run": None, "status": "unknown"}, "items": {}}
    try:
        doc = read_json(os.path.join(r or root(), "sync-state.json"))
    except (OSError, ValueError):
        return empty
    return doc if isinstance(doc, dict) and not check_sync_state(doc) else empty


def build_inventory(r=None, now=None):
    state = load_sync_state(r)
    items = state.get("items") or {}
    secrets = []
    for m in all_meta(r):
        it = items.get(m["name"]) if isinstance(items.get(m["name"]), dict) else {}
        retired = isinstance(m.get("retired"), dict)
        if retired and it.get("status") == "retired":
            status = "retired"
        elif it.get("synced_version") == m["version"] and it.get("status") != "failed":
            status = "synced"
        elif it.get("status") == "failed":
            status = "failed"
        else:
            status = "pending"
        e = {k: m[k] for k in ("name", "purpose", "service", "scope", "owner", "created",
                               "updated", "version", "value_len")}
        if m.get("used_by"):
            e["used_by"] = m["used_by"]
        if retired:
            e["retired"] = m["retired"]
        e["sync"] = {"status": status,
                     "synced_version": it.get("synced_version"),
                     "synced_at": it.get("synced_at"),
                     "wallet_ref": it.get("wallet_ref")}
        secrets.append(e)
    sy = state.get("syncer") or {}
    return {"schema": "secret-inventory/1", "generated": utc(now),
            "syncer": {k: sy.get(k) for k in ("last_run", "status") if k in sy},
            "secrets": secrets}


def inventory_checked(r=None, now=None):
    """The inventory document, or StoreError(7) if it would not conform."""
    doc = build_inventory(r, now)
    bad = check_inventory(doc)
    if bad:
        raise StoreError("inventory is not conformant (%d violation(s), first: %s) — "
                         "nothing written" % (len(bad), bad[0]), NONCONFORMANT)
    return doc


def _fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def atomic_write(path, text, mode=0o664):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(os.path.dirname(path))


def write_inventory_unlocked(r=None, now=None):
    doc = inventory_checked(r, now)
    atomic_write(os.path.join(r or root(), "inventory.json"),
                 json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    return doc


class locked:
    """flock on <root>/.lock for the whole of a write."""

    def __init__(self, r=None):
        self.r = r or root()

    def __enter__(self):
        try:
            self.fd = os.open(os.path.join(self.r, ".lock"), os.O_RDWR | os.O_CREAT, 0o664)
        except OSError:
            raise StoreError("%s is not a usable store (no .lock) — run "
                             "ops/secrets/init-store.sh" % self.r, 1)
        FL.lock_ex(self.fd)
        return self

    def __exit__(self, *a):
        try:
            FL.unlock(self.fd)
        finally:
            os.close(self.fd)


def recipients_checked(r=None):
    """The recipients file, or StoreError(6). Fails closed BEFORE anything is
    written: no age, fewer than two recipients, or any line that is not an
    age1… public key (which also refuses an AGE-SECRET-KEY pasted by mistake)."""
    if not shutil.which("age"):
        raise StoreError("age is not installed — refusing to write (fail closed)", FAIL_CLOSED)
    path = os.path.join(r or root(), "recipients.txt")
    try:
        with open(path, encoding="utf-8") as f:
            lines = [x.strip() for x in f.read().splitlines()]
    except OSError:
        raise StoreError("recipients.txt is missing — refusing to write (fail closed)", FAIL_CLOSED)
    keys = [x for x in lines if x and not x.startswith("#")]
    if any(not AGE_RE.match(k) for k in keys):
        raise StoreError("recipients.txt has a line that is not an age1… public key "
                         "(fail closed)", FAIL_CLOSED)
    if len(keys) < 2:
        raise StoreError("recipients.txt has %d recipient(s); at least 2 required "
                         "(fail closed)" % len(keys), FAIL_CLOSED)
    return path


def encrypt_to(value, dest, r=None):
    """age -R recipients.txt, the value on stdin, ciphertext to `dest` (a tmp
    name), fsynced. age's own stderr is dropped: it is not ours to relay."""
    rec = recipients_checked(r)
    try:
        p = subprocess.run(["age", "-R", rec, "-o", dest], input=value,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.SubprocessError):
        p = None
    if p is None or p.returncode != 0 or not os.path.isfile(dest) or os.path.getsize(dest) == 0:
        try:
            os.remove(dest)
        except OSError:
            pass
        raise StoreError("encryption failed — nothing written", FAIL_CLOSED)
    fd = os.open(dest, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def audit(r, op, name, version, value_len, who):
    line = json.dumps({"ts": utc(), "actor": who, "op": op, "name": name,
                       "version": version, "value_len": value_len}) + "\n"
    fd = os.open(os.path.join(r, "audit.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o664)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def bus_event(state, name, version, owner):
    """DERIVED FIELDS ONLY: the payload is exactly {name, version}. Best effort,
    last: the store is the truth and the bus is the tap on the shoulder."""
    ev = {"ts": int(time.time()), "session": owner, "window": "", "state": state,
          "msg": ("%s v%d" % (name, version))[:400], "cwd": "", "ntype": "",
          "source": PROG, "last_msg": "", "secret": {"name": name, "version": version}}
    return C.append_event(ev)


def caller():
    import getpass
    try:
        who = C.actor() or getpass.getuser()
    except Exception:
        who = C.actor() or "unknown"
    return who[:80]


def _check_text(label, v, maxlen):
    v = (v or "").strip()
    if not v:
        raise StoreError("--%s is required" % label, 1)
    if len(v) > maxlen:
        raise StoreError("--%s is longer than %d" % (label, maxlen), 1)
    return v


def clean_stale(d):
    """An abandoned register's leftovers: files only, no meta.json."""
    for f in os.listdir(d):
        p = os.path.join(d, f)
        if os.path.isfile(p):
            os.remove(p)


def register(name, value, purpose, service, scope, used_by=(), owner="", r=None, now=None):
    """Create a secret. Returns (meta, event_sent)."""
    r = r or root()
    if not NAME_RE.match(name or ""):
        raise StoreError("NAME must match %s" % NAME_RE.pattern, 1)
    purpose, service, scope = (_check_text("purpose", purpose, 300),
                               _check_text("service", service, 120),
                               _check_text("scope", scope, 200))
    owner = _check_text("owner", owner, 80)
    used_by = [u.strip() for u in used_by if u and u.strip()]
    if any(len(u) > 200 for u in used_by):
        raise StoreError("--used-by entries are limited to 200 characters", 1)
    recipients_checked(r)
    with locked(r):
        d = os.path.join(entries_dir(r), name)
        os.makedirs(entries_dir(r), exist_ok=True)
        if load_meta(name, r) is not None:
            raise StoreError("%s is already registered — use `stem-secret rotate %s`" % (name, name), EXISTS)
        if os.path.isdir(d):
            clean_stale(d)               # abandoned register: start again
        else:
            os.mkdir(d, 0o2775)
        tmp, fin = os.path.join(d, age_name(1) + ".tmp"), os.path.join(d, age_name(1))
        encrypt_to(value, tmp, r)
        os.replace(tmp, fin)
        stamp = utc(now)
        meta = {"name": name, "purpose": purpose, "service": service, "scope": scope,
                "owner": owner, "registered_by": caller(), "created": stamp,
                "updated": stamp, "version": 1, "value_len": len(value)}
        if used_by:
            meta["used_by"] = used_by
        bad = check_meta(meta)
        if bad:
            raise StoreError("metadata would not conform (%s)" % bad[0], NONCONFORMANT)
        atomic_write(os.path.join(d, "meta.json"), json.dumps(meta, indent=2) + "\n")  # COMMIT
        audit(r, "register", name, 1, len(value), meta["registered_by"])
        _after_write(r)
    return meta, bus_event("secret-registered", name, 1, owner)


def rotate(name, value, r=None, now=None):
    r = r or root()
    if not NAME_RE.match(name or ""):
        raise StoreError("NAME must match %s" % NAME_RE.pattern, 1)
    recipients_checked(r)
    with locked(r):
        meta = load_meta(name, r)
        if meta is None:
            raise StoreError("%s is not registered" % name, MISSING)
        if isinstance(meta.get("retired"), dict):
            raise StoreError("%s is retired — a retired secret is not rotated" % name, RETIRED_ERR)
        n = meta["version"] + 1
        d = os.path.join(entries_dir(r), name)
        # An abandoned rotate left v000N.age above the committed version; that
        # name is overwritten (rename is atomic), never a committed one.
        tmp = os.path.join(d, age_name(n) + ".tmp")
        encrypt_to(value, tmp, r)
        os.replace(tmp, os.path.join(d, age_name(n)))
        meta.update({"version": n, "updated": utc(now), "value_len": len(value)})
        atomic_write(os.path.join(d, "meta.json"), json.dumps(meta, indent=2) + "\n")  # COMMIT
        audit(r, "rotate", name, n, len(value), caller())
        _after_write(r)
    return meta, bus_event("secret-rotated", name, n, meta["owner"])


def retire(name, reason, r=None, now=None):
    r = r or root()
    if not NAME_RE.match(name or ""):
        raise StoreError("NAME must match %s" % NAME_RE.pattern, 1)
    reason = _check_text("reason", reason, 300)
    with locked(r):
        meta = load_meta(name, r)
        if meta is None:
            raise StoreError("%s is not registered" % name, MISSING)
        if isinstance(meta.get("retired"), dict):
            raise StoreError("%s is already retired" % name, RETIRED_ERR)
        who = caller()
        meta["retired"] = {"at": utc(now), "by": who, "reason": reason}
        meta["updated"] = meta["retired"]["at"]
        atomic_write(os.path.join(entries_dir(r), name, "meta.json"),
                     json.dumps(meta, indent=2) + "\n")                      # COMMIT
        audit(r, "retire", name, meta["version"], meta["value_len"], who)
        _after_write(r)
    return meta, bus_event("secret-retired", name, meta["version"], meta["owner"])


def _after_write(r):
    """Regenerate the inventory after a COMMITTED write. A non-conformant
    document is refused (nothing written) but must not undo the commit."""
    try:
        write_inventory_unlocked(r)
    except StoreError as e:
        sys.stderr.write("%s: committed, but %s\n" % (PROG, e))
        raise StoreError("committed, but the inventory was not regenerated: %s" % e, NONCONFORMANT)


def regenerate_inventory(r=None, stdout=False):
    r = r or root()
    with locked(r):
        if stdout:
            return inventory_checked(r)
        doc = write_inventory_unlocked(r)
        audit(r, "inventory", "-", 0, 0, caller())
        return doc


def read_value_stdin_or_file(path=None, stdin=None):
    """The value, as bytes, from a file or stdin; or a no-echo prompt on a tty.
    NEVER argv or the environment. One trailing newline is stripped from stdin
    and from the prompt only; a file is taken exactly."""
    if path:
        try:
            with open(path, "rb") as f:
                v = f.read(VALUE_MAX + 2)
        except OSError:
            raise StoreError("cannot read --from-file %s" % path, 1)
    else:
        stdin = stdin or sys.stdin
        if stdin.isatty():
            import getpass
            v = getpass.getpass("value (hidden): ").encode("utf-8")
        else:
            v = stdin.buffer.read(VALUE_MAX + 2)
        if v.endswith(b"\n"):
            v = v[:-1]
    if not v:
        raise StoreError("empty value refused", 1)
    if len(v) > VALUE_MAX:
        raise StoreError("value is longer than %d bytes" % VALUE_MAX, 1)
    return v
