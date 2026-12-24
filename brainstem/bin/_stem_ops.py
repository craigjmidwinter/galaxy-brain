"""_stem_ops — the stem-ops broker's shared logic (the M3 spec, built OFF).

The broker (`stem-opsd`) is the custody point for panel-op tokens: agents hand
it an `ops-request/1` through a forced-command door, it checks who may do what,
stamps the caller label, and forwards to the panel with a token no agent can
read. See docs/STEM-OPS.md and the spec it cites. Everything here is OFF until
the operator's lines in spec section 9; the selftests run on temp dirs and a fake
panel on loopback.

THE ONE RULE THAT SHAPES EVERY LINE BELOW: nothing here prints, logs, writes to
the audit, the spool or the bus, or puts into an error message a panel token or
a request body. Reasons are short codes; a validation finding names a PATH, cut
at the first key that is not a plain identifier, never the text.

VALIDATION IS THE VENDORED CONTRACT. The envelopes are checked by
`_stem_opscheck.ops_check`, a Python port of overview b2482ee's opsCheck, against
the schemas in vendor/panel-ops-b2482ee/ (hash-pinned; the broker refuses to
start on a mismatch).

WHAT IS INJECTABLE AND WHAT IS NOT. Every trusted path lives on an `OpsPaths`
object and every uid on an `Expect` object, both constructed in code. Tests pass
temp dirs and their own uid; production uses the defaults. NOTHING here reads a
path or a uid from an environment variable: an env override would let any
process of the operator's account point the broker at a registry it wrote. (`$CREDENTIALS_DIRECTORY` is
read by stem-opsd's main() only; systemd sets it for the unit and an
operator-account process cannot set the unit's environment.)

THIS MODULE IMPORTS NO `_stem`. The broker runs from /usr/local/lib/stem-ops as
`stemops` and must not need the operator-side tree. The one operator-side function,
`ingest()`, imports `_stem` lazily.
"""

import collections
import _stem_flock as FL
import hashlib
import http.client
import ipaddress
import json
import os
import pwd
import re
import secrets
import socket
import ssl
import stat
import struct
import sys
import threading
import time
import urllib.parse

import _stem_json as J
import _stem_opscheck as K

# ----- constants ---------------------------------------------------------------

EXIT_OK = 0             # a result was written (any status)
EXIT_MALFORMED = 2      # malformed or too large; nothing forwarded
EXIT_UNAVAILABLE = 3    # broker unavailable; nothing sent (retry later, SAME id)
EXIT_DOOR_RATE = 4      # the door's own per-caller limit (D7)
EXIT_NOT_ALLOWED = 5    # caller, peer, panel or capability not allowed
EXIT_NOT_INSTALLED = 7  # `stem-ops check-install` only: /etc/stem-ops absent (OFF)

SCHEMA_REQUEST = "ops-request/1"
SCHEMA_LOOKUP = "ops-lookup/1"
SCHEMA_RESULT = "ops-result/1"
SCHEMA_MESSAGE = "panel-agent-message/1"
SCHEMA_REPLY = "panel-agent-reply/1"
SCHEMA_AUDIT = "ops-audit/1"
#: The envelopes `submit` accepts, by their schema id, as opsCheck kinds.
SUBMIT_KINDS = {SCHEMA_REQUEST: "ops-request", SCHEMA_LOOKUP: "ops-lookup", SCHEMA_MESSAGE: "panel-agent-message"}
AGENT_MESSAGE = "agent.message"   # the mailbox's capability id (not in a manifest)
OPS_AUDIT = "ops.audit"           # the guard's own read capability (reconcile)
SCHEMA_CALLERS = "stem-ops-callers/1"
SCHEMA_PANELS = "stem-ops-panels/1"

# ops-result/1's closed lists (vendored b2482ee schema; the selftest checks they agree).
STATUSES = ("ok", "dry_run", "refused", "unknown", "rate_limited", "disabled", "not_seen")
REASONS = ("id_reuse", "bad_body", "bad_params", "no_such_capability", "too_large", "bad_content_type",
           "secret_in_body", "bad_characters", "rate_limited", "disabled", "unauthorized_scope", "internal")

DEFAULT_CAP = K.OPS_DEFAULT_MAX_BYTES   # D1: a capability with no max_bytes
HARD_CAP = K.OPS_MAX_BYTES_LIMIT        # 16 MiB, the contract's max_bytes bound (a reviewer: PAC's
                                        # file.upload declares 14 MiB; 10 MiB was rejected)
MESSAGE_CAP = 16 * 1024                 # the SDK guard's messageMaxBytes for POST /agent/messages
LOOKUP_CAP = 1024                       # an ops-lookup/1 is closed: schema, panel, request_id

# S3 (a reviewer's review of aac0073): bounded memory on a 3.8 GiB host. At most
# MAX_HANDLES connections are handled at once (each may buffer up to the 16 MiB
# ceiling plus a parsed copy, so about 4 x 50 MiB at worst), and one caller holds
# at most PER_CALLER of them. Above either, the door answers exit 4 at once,
# before reading a byte of the body.
MAX_HANDLES = 4
PER_CALLER = 1
# The whole of the header and body must arrive within this many seconds. 16 MiB
# on fabric's LAN (or loopback for fabric callers) takes well under 2 s; 20 s
# still admits a sender at about 0.8 MiB/s, and a stalled connection gives its
# slot back in a third of the old 60 s.
READ_TIMEOUT = 20.0
FORWARD_TIMEOUT = 30.0
REPLY_CAP = 1024 * 1024          # the most of a panel reply the broker reads
HEADER_CAP = 512                 # client -> broker header line
BUS_IDS_MAX = 20                 # ids carried on a bus event
MISMATCH_IDS_MAX = 20            # spec section 6
SPOOL_MAX = 8 * 1024 * 1024      # rotate the spool past this
MANIFEST_TTL = 60.0

DOOR_USER = "stemops-door"
BROKER_USER = "stemops"

#: S2 (door K2): the ONE command a door key may run, strictly. The capability
#: names what the body is, so the broker knows the cap before reading stdin.
#:   submit <capability>     an ops-request/1 for that capability
#:   submit agent.message    a panel-agent-message/1 (the mailbox's capability)
#:   submit lookup           an ops-lookup/1 (reserved: a panel capability
#:                           literally named `lookup` cannot be submitted)
DOOR_COMMAND_RE = re.compile(r"submit ([a-z][a-z0-9_-]{0,31}(?:\.[a-z][a-z0-9_-]{0,31}){0,3})\Z")
LOOKUP = "lookup"

# Caller labels are a subset of the contract's `from` pattern; the rest are the
# vendored schemas' own patterns (\Z, not $, so a trailing newline never passes).
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")
PANEL_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}\Z")
CAP_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}(\.[a-z][a-z0-9_-]{0,31}){0,3}\Z")
FAMILY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")
RID_RE = re.compile(r"^[A-Za-z0-9._:-]{8,64}\Z")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")

MISMATCH_KINDS = ("broker-ok-panel-missing", "panel-row-broker-missing", "status-disagree")

#: Where the vendored contract sits: <code dir>/vendor/<label> when installed,
#: <repo>/vendor/<label> in a checkout.
VENDOR_REL = os.path.join("vendor", K.VENDOR_LABEL)


def utc_iso(now=None):
    t = time.time() if now is None else now
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


def parse_iso(s):
    """Seconds since the epoch for an RFC 3339 string, or None."""
    if not K.is_date_time(s):
        return None
    return K.epoch_ms(s) / 1000.0


def family_of(capability):
    """The token family a capability belongs to. ASSUMPTION (docs/STEM-OPS.md):
    PANEL-OPS.md says one token per (panel, capability family) but never defines
    a family, so it is the capability's prefix before the first '.' (`ops.audit`
    is family `ops`, `agent.message` family `agent`; a dot-less id is its own)."""
    return capability.split(".", 1)[0]


#: The broker's own label, used ONLY for reconcile's ops.audit reads
#: (credential <panel>.stem-ops.ops). Never a door caller: callers.json may not
#: name it, and `submit` refuses it (spec section 12, reconcile identity).
RECONCILE_LABEL = "stem-ops"


def credential_name(panel, caller, family):
    """The systemd credential id for one (panel, CALLER, family) token (spec
    section 12 amendment, PANEL-OPS.md "Broker conventions" at 4b7f25d): the
    panel takes the actor label and the request_id scope from the token row,
    so every caller has its own. Panel and family hold no '.', so the name
    splits unambiguously at its first and last dot."""
    return "%s.%s.%s" % (panel, caller, family)


# ----- paths and expected owners ----------------------------------------------

class OpsPaths(object):
    """Every trusted path in one object. `OpsPaths()` is production; tests call
    `OpsPaths.under(tmp)`. There is deliberately no from_env()."""

    def __init__(self, etc_dir="/etc/stem-ops", code_dir="/usr/local/lib/stem-ops",
                 audit_dir="/var/lib/stem-ops", spool_dir="/var/lib/stem-ops-spool",
                 socket_path="/run/stem-ops/submit.sock",
                 credstore_dir="/etc/credstore.encrypted"):
        self.etc_dir = etc_dir
        self.code_dir = code_dir
        self.audit_dir = audit_dir
        self.spool_dir = spool_dir
        self.socket_path = socket_path
        self.credstore_dir = credstore_dir

    @classmethod
    def under(cls, root):
        return cls(etc_dir=os.path.join(root, "etc"), code_dir=os.path.join(root, "code"),
                   audit_dir=os.path.join(root, "audit"), spool_dir=os.path.join(root, "spool"),
                   socket_path=os.path.join(root, "run", "submit.sock"),
                   credstore_dir=os.path.join(root, "credstore"))

    registry = property(lambda s: os.path.join(s.etc_dir, "callers.json"))
    panels = property(lambda s: os.path.join(s.etc_dir, "panels.json"))
    disabled = property(lambda s: os.path.join(s.etc_dir, "disabled"))
    door_keys = property(lambda s: os.path.join(s.etc_dir, "door_authorized_keys"))
    reconcile_config = property(lambda s: os.path.join(s.etc_dir, "reconcile.json"))
    audit = property(lambda s: os.path.join(s.audit_dir, "audit.jsonl"))
    spool = property(lambda s: os.path.join(s.spool_dir, "bus-spool.jsonl"))
    vendor = property(lambda s: os.path.join(s.code_dir, VENDOR_REL))


class Expect(object):
    """The uids the install must have. Production resolves them by name; a test
    passes its own uid, because a test cannot chown to root."""

    def __init__(self, root_uid=0, stemops_uid=None, door_uid=None):
        self.root_uid = root_uid
        self.stemops_uid = stemops_uid
        self.door_uid = door_uid

    @classmethod
    def resolve(cls):
        def uid(name):
            try:
                return pwd.getpwnam(name).pw_uid
            except KeyError:
                return None
        return cls(0, uid(BROKER_USER), uid(DOOR_USER))


# ----- D6: the install guard ---------------------------------------------------

def install_problems(paths, expect=None, code_files=None, trust_root=None):
    """Every way this install lets a non-root uid change what the broker runs,
    whom it trusts, or what it records. [] means sound.

    Spec D6 and section 11B: the code, the registry and /etc/stem-ops must be
    root-owned and writable by nobody else; the audit directory must be 0700
    stemops; the spool directory 0755 stemops with a file nobody else can write.
    Ancestors are checked too, because an operator-writable parent can swap the whole
    directory. A symlink anywhere in the trusted set is a problem: it is how a
    root-owned name gets pointed at an operator-owned file.

    `code_files` are the files actually running (stem-opsd passes its own and
    this module's), so a broker started from an operator-owned checkout fails here even
    when /usr/local/lib/stem-ops looks perfect.

    `trust_root` is for SELFTESTS ONLY: a fresh 0700 directory the test made,
    above which the ancestor walk stops (it is checked itself). Production
    passes None and walks every ancestor to /. It exists so a selftest can run
    from a checkout whose own parents are group-writable without the real walk
    being weakened."""
    expect = expect or Expect.resolve()
    out = []
    roots = {0, expect.root_uid}

    def lst(p):
        try:
            return os.lstat(p)
        except OSError:
            return None

    def not_writable_by_others(p, st, owners, what):
        if stat.S_ISLNK(st.st_mode):
            out.append("%s %s is a symlink" % (what, p))
            return
        if st.st_uid not in owners:
            out.append("%s %s is owned by uid %d, not %s" % (
                what, p, st.st_uid, "/".join(str(o) for o in sorted(owners))))
        if st.st_mode & 0o022:
            out.append("%s %s is writable by group or others (mode %04o)" % (
                what, p, stat.S_IMODE(st.st_mode)))

    def ancestors(p, what):
        cur = os.path.dirname(os.path.abspath(p))
        seen = set()
        while cur and cur not in seen:
            seen.add(cur)
            st = lst(cur)
            if st is not None:
                sticky_root = (st.st_mode & stat.S_ISVTX) and st.st_uid in roots
                if stat.S_ISLNK(st.st_mode):
                    out.append("%s ancestor %s is a symlink" % (what, cur))
                elif st.st_uid not in roots:
                    out.append("%s ancestor %s is owned by uid %d" % (what, cur, st.st_uid))
                elif (st.st_mode & 0o022) and not sticky_root:
                    out.append("%s ancestor %s is writable by group or others" % (what, cur))
            parent = os.path.dirname(cur)
            if parent == cur or (trust_root and cur == trust_root):
                break
            cur = parent

    # code
    st = lst(paths.code_dir)
    if st is None:
        out.append("code dir %s is missing" % paths.code_dir)
    else:
        not_writable_by_others(paths.code_dir, st, roots, "code dir")
        ancestors(paths.code_dir, "code dir")
        if stat.S_ISDIR(st.st_mode):
            # recursive: the vendored contract (schemas the broker validates
            # with) lives under it and is as trusted as the code.
            for root, dirs, files in os.walk(paths.code_dir):
                for name in sorted(dirs + files):
                    p = os.path.join(root, name)
                    fst = lst(p)
                    if fst is not None:
                        not_writable_by_others(p, fst, roots, "code file")
        if lst(paths.vendor) is None:
            out.append("vendored contract %s is missing" % paths.vendor)
    for p in code_files or ():
        rp = os.path.realpath(p)
        if os.path.dirname(rp) != os.path.realpath(paths.code_dir):
            out.append("running code %s is not under %s" % (rp, paths.code_dir))
        fst = lst(rp)
        if fst is not None:
            not_writable_by_others(rp, fst, roots, "running code")

    # config + registry (recursive: a ca_file may sit in a subdirectory, S6)
    st = lst(paths.etc_dir)
    if st is None:
        out.append("config dir %s is missing" % paths.etc_dir)
    else:
        not_writable_by_others(paths.etc_dir, st, roots, "config dir")
        ancestors(paths.etc_dir, "config dir")
        if stat.S_ISDIR(st.st_mode):
            for root, dirs, files in os.walk(paths.etc_dir):
                for name in sorted(dirs + files):
                    p = os.path.join(root, name)
                    fst = lst(p)
                    if fst is not None:
                        not_writable_by_others(p, fst, roots, "config file")
        if lst(paths.registry) is None:
            out.append("registry %s is missing" % paths.registry)
        # S6: every ca_file is under /etc/stem-ops, so the walk above covers it
        if lst(paths.panels) is not None:
            try:
                for name, row in load_panels(paths.panels, paths.etc_dir).items():
                    if row["ca_file"] and lst(row["ca_file"]) is None:
                        out.append("panel %s ca_file %s is missing" % (name, row["ca_file"]))
            except ConfigError as e:
                out.append("panels %s: %s" % (paths.panels, e))
        # S5: every door key runs exactly the checked client, restricted and from=-pinned
        if lst(paths.door_keys) is not None:
            out.extend(door_key_problems(paths))

    # audit: 0700 stemops, exactly
    st = lst(paths.audit_dir)
    if st is None:
        out.append("audit dir %s is missing" % paths.audit_dir)
    else:
        if stat.S_ISLNK(st.st_mode):
            out.append("audit dir %s is a symlink" % paths.audit_dir)
        if expect.stemops_uid is None or st.st_uid != expect.stemops_uid:
            out.append("audit dir %s is not owned by %s" % (paths.audit_dir, BROKER_USER))
        if stat.S_IMODE(st.st_mode) != 0o700:
            out.append("audit dir %s is mode %04o, not 0700" % (
                paths.audit_dir, stat.S_IMODE(st.st_mode)))
        ancestors(paths.audit_dir, "audit dir")
        for p in Audit.files_of(paths.audit):
            fst = lst(p)
            if fst is not None:
                not_writable_by_others(p, fst, {expect.stemops_uid}, "audit file")

    # spool: 0755 stemops, file not writable by others
    st = lst(paths.spool_dir)
    if st is None:
        out.append("spool dir %s is missing" % paths.spool_dir)
    else:
        if stat.S_ISLNK(st.st_mode):
            out.append("spool dir %s is a symlink" % paths.spool_dir)
        if expect.stemops_uid is None or st.st_uid != expect.stemops_uid:
            out.append("spool dir %s is not owned by %s" % (paths.spool_dir, BROKER_USER))
        if stat.S_IMODE(st.st_mode) != 0o755:
            out.append("spool dir %s is mode %04o, not 0755" % (
                paths.spool_dir, stat.S_IMODE(st.st_mode)))
        ancestors(paths.spool_dir, "spool dir")
        for p in (paths.spool, paths.spool + ".1", Spool.lock_path_of(paths.spool)):
            fst = lst(p)
            if fst is not None:
                not_writable_by_others(p, fst, {expect.stemops_uid}, "spool file")
    return out


def door_command(paths, caller):
    """S5: the forced command for one caller, exactly. The client runs from the
    D6-checked code dir under `python3 -I`, never an `env python3` on PATH."""
    return "/usr/bin/python3 -I %s submit %s" % (os.path.join(paths.code_dir, "stem-ops"), caller)


def _key_options(line):
    """Split an authorized_keys line into ([(name, value|None)], rest). Options
    are comma-separated up to the first unquoted space; a value is quoted."""
    opts, i, n = [], 0, len(line)
    if re.match(r"(ssh-|ecdsa-|sk-)", line):
        return [], line
    while i < n:
        m = re.match(r"([A-Za-z0-9-]+)", line[i:])
        if not m:
            raise ValueError("option name")
        name = m.group(1).lower()
        i += m.end()
        val = None
        if i < n and line[i] == "=":
            if i + 1 >= n or line[i + 1] != '"':
                raise ValueError("option value")
            j, buf = i + 2, []
            while j < n and line[j] != '"':
                if line[j] == "\\" and j + 1 < n:
                    j += 1
                buf.append(line[j])
                j += 1
            if j >= n:
                raise ValueError("unterminated quote")
            val, i = "".join(buf), j + 1
        opts.append((name, val))
        if i < n and line[i] == ",":
            i += 1
            continue
        break
    return opts, line[i:].lstrip()


DOOR_KEY_RE = re.compile(r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp\d+|sk-ssh-ed25519@openssh\.com|"
                         r"sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/=]+( .*)?\Z")


def door_key_problems(paths):
    """S5: each door_authorized_keys line must carry `restrict`, a non-empty
    `from=`, and `command=` equal to door_command() for a valid caller label.
    Any other option is refused (after `restrict`, `pty` or `permitopen` would
    switch a restriction back on), except the harmless `no-*` ones. Reports
    line numbers, never key material."""
    out = []
    try:
        with open(paths.door_keys, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        return ["door keys %s unreadable (%s)" % (paths.door_keys, e.__class__.__name__)]
    for n, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        where = "door key line %d" % n
        try:
            opts, rest = _key_options(line)
        except ValueError as e:
            out.append("%s: options unparseable (%s)" % (where, e))
            continue
        names = [k for k, _ in opts]
        d = dict(opts)
        if "restrict" not in names:
            out.append("%s: no restrict" % where)
        if not d.get("from"):
            out.append("%s: no from=" % where)
        cmd = d.get("command")
        m = re.match(r"/usr/bin/python3 -I (\S+)/stem-ops submit (\S+)\Z", cmd or "")
        if not m or not LABEL_RE.match(m.group(2)) or cmd != door_command(paths, m.group(2)):
            out.append("%s: command= is not exactly %s" % (where, door_command(paths, "<caller>")))
        for k in names:
            if k not in ("restrict", "from", "command") and not k.startswith("no-"):
                out.append("%s: option %s is not allowed" % (where, k))
        if len(names) != len(set(names)):
            out.append("%s: an option is repeated" % where)
        if not DOOR_KEY_RE.match(rest):
            out.append("%s: no key after the options" % where)
    return out


# ----- vendored rules + validation --------------------------------------------

class Malformed(Exception):
    """A request the door refuses with exit 2. `str()` is a short code plus a
    sanitized path, never content."""


_PLAIN_PATH = re.compile(r"\$(?:(?:\.[A-Za-z0-9_-]{1,32}|\[\d{1,6}\])(?=[.\[]|\Z))*")


def safe_path(p):
    """A finding's path, cut at the first key that is not a plain identifier
    (the rest becomes `…`), so a body never reaches a message through a key."""
    m = _PLAIN_PATH.match(p or "")
    if not m:
        return "$…"
    return m.group(0) + ("…" if m.end() < len(p) else "")


def _no_dupes(pairs):
    seen = set()
    for k, _ in pairs:
        if k in seen:
            raise Malformed("duplicate_key")
        seen.add(k)
    return dict(pairs)


def _no_constants(name):
    raise Malformed("non_finite_number")


def parse_body(raw):
    """One JSON object, strict UTF-8, no duplicate keys, no NaN/Infinity."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Malformed("not_utf8")
    try:
        obj = J.loads(text, object_pairs_hook=_no_dupes, parse_constant=_no_constants)
    except Malformed:
        raise
    except (ValueError, RecursionError):
        raise Malformed("not_json")
    if not isinstance(obj, dict):
        raise Malformed("not_object")
    return obj


def validate(vendor, obj, params_schemas=None):
    """Spec section 3 step 2: the vendored opsCheck for the envelope `obj` names.
    Returns its schema id. Raises Malformed with the first finding (rule and
    sanitized path, never the text). `params_schemas` is opsCheck's
    {capability: resolved params schema} (K3, F2)."""
    schema = obj.get("schema")
    kind = SUBMIT_KINDS.get(schema) if isinstance(schema, str) else None
    if kind is None:
        raise Malformed("schema: not an envelope submit accepts")
    found = K.ops_check(vendor, kind, obj, params_schemas)
    if found:
        path, msg = found[0]
        raise Malformed("%s at %s" % (msg[:100], safe_path(path)))
    return schema


# ----- registry and panels -----------------------------------------------------

class ConfigError(Exception):
    pass


def load_registry(path):
    """`callers.json` (spec section 2), checked whole. A bad file raises."""
    try:
        with open(path, "rb") as f:
            doc = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError("registry unreadable (%s)" % e.__class__.__name__)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_CALLERS:
        raise ConfigError("registry schema")
    callers = doc.get("callers")
    if not isinstance(callers, dict):
        raise ConfigError("registry callers")
    out = {}
    for label, row in callers.items():
        if not isinstance(label, str) or not LABEL_RE.match(label) or not isinstance(row, dict):
            raise ConfigError("registry caller row")
        if label == RECONCILE_LABEL:
            raise ConfigError("registry: %s is the broker's own label, not a door caller" % RECONCILE_LABEL)
        panels = row.get("panels")
        if not isinstance(panels, dict):
            raise ConfigError("registry panels for %s" % label)
        clean = {}
        for p, caps in panels.items():
            if not isinstance(p, str) or not PANEL_RE.match(p) or not isinstance(caps, list):
                raise ConfigError("registry panel for %s" % label)
            for c in caps:
                if not isinstance(c, str) or not CAP_RE.match(c):
                    raise ConfigError("registry capability for %s" % label)
                if c == OPS_AUDIT:
                    # ops.audit returns ALL of a panel's rows whatever the token
                    # (SDK 0.1.2), so it is reconcile's alone.
                    raise ConfigError("registry: %s may not list %s" % (label, OPS_AUDIT))
            clean[p] = set(caps)
        rate = row.get("rate")
        if not isinstance(rate, dict):
            raise ConfigError("registry rate for %s" % label)
        pm, ph = rate.get("per_min"), rate.get("per_hour")
        for v in (pm, ph):
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise ConfigError("registry rate for %s" % label)
        caps_bytes = row.get("stdin_cap", {})
        if not isinstance(caps_bytes, dict):
            raise ConfigError("registry stdin_cap for %s" % label)
        for c, n in caps_bytes.items():
            if (not isinstance(c, str) or not CAP_RE.match(c) or isinstance(n, bool)
                    or not isinstance(n, int) or n < 1 or n > HARD_CAP):
                # Anything over the contract's 16 MiB is refused, and a
                # registry that declares it is a registry error, not a clamp.
                raise ConfigError("registry stdin_cap for %s" % label)
        out[label] = {"panels": clean, "per_min": pm, "per_hour": ph, "stdin_cap": dict(caps_bytes)}
    return out


def _loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_panel_url(url):
    """HTTPS, or plain HTTP to loopback only (spec section 3 step 7)."""
    u = urllib.parse.urlsplit(url)
    if u.scheme == "https" and u.hostname:
        return u
    if u.scheme == "http" and u.hostname and _loopback(u.hostname):
        return u
    raise ConfigError("panel url must be https, or http to loopback")


def load_panels(path, etc_dir):
    """`panels.json` — ASSUMPTION (docs/STEM-OPS.md): the spec names no file for
    where a panel lives. {"schema":"stem-ops-panels/1","panels":{"pac":{"url":
    "https://…","ca_file":null}}}. Root-owned under /etc/stem-ops like the rest.

    S6: a `ca_file` must be an absolute, normalised path under `etc_dir`, so
    install_problems' walk covers it. An operator-writable CA would let an agent
    mint a certificate for the panel host and receive the bearer token."""
    try:
        with open(path, "rb") as f:
            doc = json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError("panels unreadable (%s)" % e.__class__.__name__)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_PANELS or \
            not isinstance(doc.get("panels"), dict):
        raise ConfigError("panels schema")
    out = {}
    for name, row in doc["panels"].items():
        if not PANEL_RE.match(name) or not isinstance(row, dict) or not isinstance(row.get("url"), str):
            raise ConfigError("panels row")
        check_panel_url(row["url"])
        ca = row.get("ca_file")
        if ca is not None and not isinstance(ca, str):
            raise ConfigError("panels ca_file")
        if ca is not None:
            root = os.path.normpath(os.path.abspath(etc_dir))
            if not os.path.isabs(ca) or os.path.normpath(ca) != ca or not ca.startswith(root + os.sep):
                raise ConfigError("panels ca_file must be under %s" % root)
        out[name] = {"url": row["url"].rstrip("/"), "ca_file": ca}
    return out


def disabled_match(path, panel, capability):
    """Spec section 7: stat the file on every request. A file that exists and
    cannot be read disables EVERYTHING — a kill switch must fail closed."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError):
        return True
    for line in lines:
        e = line.strip()
        if not e or e.startswith("#"):
            continue
        if e == panel or e == "%s/%s" % (panel, capability):
            return True
    return False


# ----- door rate limit (D7) ----------------------------------------------------

class RateLimiter(object):
    """Per-caller sliding windows. In memory: a restart forgets, which errs
    toward allowing — the panel's own limit still stands behind it."""

    def __init__(self, now=time.time):
        self.now = now
        self.hits = collections.defaultdict(collections.deque)
        self.lock = threading.Lock()

    def allow(self, caller, per_min, per_hour):
        with self.lock:
            t = self.now()
            q = self.hits[caller]
            while q and q[0] <= t - 3600:
                q.popleft()
            last_min = sum(1 for x in q if x > t - 60)
            if last_min >= per_min or len(q) >= per_hour:
                return False
            q.append(t)
            return True


# ----- forwarding ----------------------------------------------------------------

CONNECT_FAILED = "connect_failed"   # nothing reached the panel
SENT_UNKNOWN = "sent_unknown"       # sent; no complete reply (timeout or broken)
REPLIED = "replied"


def http_call(url, method, path, token, body, timeout, ca_file=None, on_connected=None, extra_headers=None):
    """One request, no redirects followed (http.client never follows), TLS
    verified against the system store or an explicit CA file. Returns
    (phase, http_status, reply_bytes). Never raises with the token in it: the
    header is built here and no exception text is ever surfaced."""
    u = check_panel_url(url)
    host, port = u.hostname, u.port
    if u.scheme == "https":
        ctx = ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()
        conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    full = (u.path.rstrip("/") + path)
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json",
               "User-Agent": "stem-opsd/1"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    headers.update(extra_headers or {})
    try:
        try:
            conn.connect()
        except (OSError, ssl.SSLError, http.client.HTTPException):
            return CONNECT_FAILED, None, None
        if on_connected is not None:
            on_connected()
        deadline = time.monotonic() + timeout
        try:
            conn.request(method, full, body=body, headers=headers)
            conn.sock.settimeout(max(0.1, deadline - time.monotonic()))
            resp = conn.getresponse()
            data = resp.read(REPLY_CAP + 1)
            if len(data) > REPLY_CAP:
                return SENT_UNKNOWN, resp.status, None
            return REPLIED, resp.status, data
        except (OSError, ssl.SSLError, http.client.HTTPException, ValueError):
            return SENT_UNKNOWN, None, None
    finally:
        try:
            conn.close()
        except OSError:
            pass


def check_result(vendor, obj, request_id):
    """A panel's ops-result/1 for this request_id that passes the vendored
    opsCheck (schema plus resultRules), or None."""
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA_RESULT or obj.get("request_id") != request_id:
        return None
    return obj if not K.ops_check(vendor, "ops-result", obj) else None


def make_result(req, status, reason=None, now=None):
    r = {"schema": SCHEMA_RESULT, "request_id": req["request_id"], "panel": req["panel"]}
    if req.get("capability"):
        r["capability"] = req["capability"]
    r["status"] = status
    if reason:
        r["reason"] = reason
    r["at"] = utc_iso(now)
    return r


# ----- the spool (spec 11A): broker -> operator, one way ----------------------

#: The pinned payloads of spec section 5 (and section 6's mismatch). The spool
#: writer builds them from these names only; the ingester accepts nothing else.
SPOOL_KINDS = {
    "ops-requested": ("op", ("panel", "capability", "request_id", "dry_run"), ()),
    "ops-result": ("op", ("panel", "capability", "request_id", "dry_run", "status"), ("reason", "ids")),
    "panel-agent-reply": ("reply", ("panel", "request_id", "at"), ()),
    "ops-mismatch": ("mismatch", ("panel", "request_ids", "kind"), ()),
}


class Spool(object):
    """Append-only, rotated by size to `<spool>.1`. Mode 0644: the operator reads it,
    nobody but stemops writes it."""

    def __init__(self, path, max_bytes=SPOOL_MAX, now=time.time):
        self.path = path
        self.max_bytes = max_bytes
        self.now = now
        self.lock = threading.Lock()
        self.pause_before_rotate = None     # selftest seam: widens the race window

    @staticmethod
    def lock_path_of(path):
        return os.path.join(os.path.dirname(path), "bus-spool.lock")

    def write(self, session, state, payload):
        """S4: stat, rotate and append under a file lock (_stem_flock) on bus-spool.lock in the
        spool dir, which the broker AND `stem-ops reconcile` (two processes)
        both take. Without it two rotations can race and one os.replace drops
        a `.1` the ingester has not read."""
        key = SPOOL_KINDS[state][0]
        line = json.dumps({"ts": int(self.now()), "session": session, "state": state,
                           key: payload}, ensure_ascii=True, sort_keys=True) + "\n"
        data = line.encode("ascii")
        with self.lock:
            lfd = os.open(self.lock_path_of(self.path), os.O_RDWR | os.O_CREAT, 0o644)
            try:
                FL.lock_ex(lfd)
                try:
                    size = os.stat(self.path).st_size
                except FileNotFoundError:
                    size = 0
                if size and size + len(data) > self.max_bytes:
                    if self.pause_before_rotate:
                        self.pause_before_rotate()
                    os.replace(self.path, self.path + ".1")
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
                try:
                    os.write(fd, data)
                finally:
                    os.close(fd)
            finally:
                os.close(lfd)       # closing releases the flock

    def requested(self, caller, req):
        self.write(caller, "ops-requested", {
            "panel": req["panel"], "capability": req["capability"],
            "request_id": req["request_id"], "dry_run": bool(req.get("dry_run", False))})

    def result(self, caller, req, res):
        op = {"panel": req["panel"], "capability": req["capability"],
              "request_id": req["request_id"], "dry_run": bool(req.get("dry_run", False)),
              "status": res["status"]}
        if res.get("reason"):
            op["reason"] = res["reason"]
        if res.get("ids"):
            op["ids"] = list(res["ids"])[:BUS_IDS_MAX]
        self.write(caller, "ops-result", op)

    def agent_reply(self, caller, panel, request_id, at):
        """Spec section 5: the reply's TEXT never reaches the spool. How a reply
        reaches the broker is open (review M2/M5); this is the only writer."""
        self.write(caller, "panel-agent-reply", {"panel": panel, "request_id": request_id, "at": at})

    def mismatch(self, panel, kind, request_ids):
        self.write("stem-ops", "ops-mismatch", {
            "panel": panel, "kind": kind, "request_ids": list(request_ids)[:MISMATCH_IDS_MAX]})


# ----- the ingester (operator side) ----------------------------------------------

INGEST_READ_CAP = 256 * 1024   # bytes per pass
INGEST_LINE_CAP = 16 * 1024    # a spool line longer than this is poison


class Poison(Exception):
    pass


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def check_spool_line(obj):
    """Exact key sets and strict types, or Poison. A body or token cannot pass:
    every string field is a closed pattern with no spaces and no free text."""
    if not isinstance(obj, dict):
        raise Poison("not_object")
    state = obj.get("state")
    if not isinstance(state, str) or state not in SPOOL_KINDS:
        raise Poison("state")
    key, req, opt = SPOOL_KINDS[state]
    if set(obj) != {"ts", "session", "state", key}:
        raise Poison("top_keys")
    if not _is_int(obj["ts"]) or not (0 < obj["ts"] < 2 ** 33):
        raise Poison("ts")
    if not isinstance(obj["session"], str) or not LABEL_RE.match(obj["session"]):
        raise Poison("session")
    p = obj[key]
    if not isinstance(p, dict):
        raise Poison("payload")
    keys = set(p)
    if not set(req) <= keys or not keys <= set(req) | set(opt):
        raise Poison("payload_keys")
    checks = {
        "panel": lambda v: isinstance(v, str) and PANEL_RE.match(v),
        "capability": lambda v: isinstance(v, str) and CAP_RE.match(v),
        "request_id": lambda v: isinstance(v, str) and RID_RE.match(v),
        "dry_run": lambda v: isinstance(v, bool),
        "status": lambda v: isinstance(v, str) and v in STATUSES,
        "reason": lambda v: isinstance(v, str) and v in REASONS,
        "ids": lambda v: isinstance(v, list) and len(v) <= BUS_IDS_MAX and
        all(isinstance(i, str) and ID_RE.match(i) for i in v),
        "at": lambda v: K.is_date_time(v),
        "request_ids": lambda v: isinstance(v, list) and len(v) <= MISMATCH_IDS_MAX and
        all(isinstance(i, str) and RID_RE.match(i) for i in v),
        "kind": lambda v: isinstance(v, str) and v in MISMATCH_KINDS,
    }
    for k in keys:
        if not checks[k](p[k]):
            raise Poison("field:%s" % k)
    return state, key, p


def bus_event(obj):
    """The bus line for one checked spool line: the house envelope (as
    stem-artifact writes it) plus exactly one pinned payload. `msg` is derived
    from pinned fields only."""
    state, key, p = check_spool_line(obj)
    if state == "ops-requested":
        msg = "%s %s requested" % (p["panel"], p["capability"])
    elif state == "ops-result":
        msg = "%s %s %s" % (p["panel"], p["capability"], p["status"])
    elif state == "panel-agent-reply":
        msg = "%s agent replied to %s" % (p["panel"], p["request_id"])
    else:
        msg = "%s ops-mismatch %s (%d)" % (p["panel"], p["kind"], len(p["request_ids"]))
    ev = {"ts": obj["ts"], "session": obj["session"], "window": "", "state": state,
          "msg": msg, "cwd": "", "ntype": "", "source": "stem-ops", "last_msg": ""}
    ev[key] = {k: (list(v) if isinstance(v, list) else v) for k, v in p.items()}
    return ev


def _load_cursor(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            c = json.load(f)
        if isinstance(c, dict) and _is_int(c.get("ino")) and _is_int(c.get("offset")) \
                and c["offset"] >= 0 and isinstance(c.get("discard", False), bool):
            return {"ino": c["ino"], "offset": c["offset"], "discard": c.get("discard", False)}
    except (OSError, ValueError):
        pass
    return {"ino": 0, "offset": 0, "discard": False}


def _save_cursor(path, cur):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _ingest_file(path, cur, budget, append, stats, line_cap):
    """Read at most `budget` bytes of `path` from cur['offset']. Returns the
    (bytes consumed, reached EOF). Every line costs only itself."""
    try:
        with open(path, "rb") as f:
            f.seek(cur["offset"])
            chunk = f.read(budget)
    except OSError:
        return 0, True
    eof = len(chunk) < budget
    used = 0
    while used < len(chunk):
        nl = chunk.find(b"\n", used)
        if nl < 0:
            rest = len(chunk) - used
            if rest >= line_cap or (cur["discard"] and rest):
                # An over-long line with no end in sight: skip what we have and
                # keep discarding until its newline, so it cannot pin the cursor.
                if not cur["discard"]:
                    stats["skipped"] += 1
                cur["discard"] = True
                used = len(chunk)
            break
        line = chunk[used:nl]
        used = nl + 1
        if cur["discard"]:
            cur["discard"] = False
            continue
        if len(line) > line_cap:
            stats["skipped"] += 1
            continue
        try:
            ev = bus_event(json.loads(line.decode("utf-8")))
        except (Poison, ValueError, UnicodeDecodeError, TypeError, AttributeError, KeyError):
            stats["skipped"] += 1
            continue
        if not append(ev):
            # The bus refused the write: stop here, keep this line for next pass.
            used -= len(line) + 1
            stats["append_failed"] = True
            break
        stats["copied"] += 1
    cur["offset"] += used
    return used, eof


def ingest(spool_path, cursor_path, append=None, read_cap=INGEST_READ_CAP, line_cap=INGEST_LINE_CAP):
    """One bounded pass: copy new spool lines to the bus (spec 11A). The cursor
    survives rotation — on a new inode it finishes `<spool>.1` if that is the
    file it was reading — and truncation (size below the cursor) restarts at 0.
    Returns {"copied", "skipped", "offset", "rotated", "truncated"}."""
    if append is None:
        import sys
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import _stem
        append = _stem.append_event
    stats = {"copied": 0, "skipped": 0, "rotated": False, "truncated": False, "append_failed": False}
    cur = _load_cursor(cursor_path)
    budget = read_cap
    try:
        st = os.stat(spool_path)
    except OSError:
        st = None
    if st is not None and cur["ino"] and st.st_ino != cur["ino"]:
        stats["rotated"] = True
        try:
            ost = os.stat(spool_path + ".1")
        except OSError:
            ost = None
        if ost is not None and ost.st_ino == cur["ino"] and ost.st_size > cur["offset"]:
            used, eof = _ingest_file(spool_path + ".1", cur, budget, append, stats, line_cap)
            budget -= used
            if not eof or budget <= 0 or stats["append_failed"]:
                _save_cursor(cursor_path, cur)
                stats["offset"] = cur["offset"]
                return stats
            # A torn last line in the rotated file is never completed: drop it.
            try:
                if os.stat(spool_path + ".1").st_size > cur["offset"]:
                    stats["skipped"] += 1
            except OSError:
                pass
        cur = {"ino": st.st_ino, "offset": 0, "discard": False}
    elif st is not None:
        if not cur["ino"]:
            cur["ino"] = st.st_ino
        if st.st_size < cur["offset"]:
            stats["truncated"] = True
            cur = {"ino": st.st_ino, "offset": 0, "discard": False}
    if st is not None and budget > 0:
        _ingest_file(spool_path, cur, budget, append, stats, line_cap)
    _save_cursor(cursor_path, cur)
    stats["offset"] = cur["offset"]
    return stats


# ----- audit (spec section 4) -----------------------------------------------------

AUDIT_KEYS = ("ts", "caller", "panel", "capability", "request_id", "dry_run", "exit",
              "status", "reason", "bytes_in", "body_sha256", "ids", "latency_ms")


class Audit(object):
    """The broker's audit, append-only, one row per invocation.

    N3: rotated by size to `audit.jsonl.<nanoseconds>`. A rotated file is deleted
    only once its newest row is older than KEEP_S (48 h), judged by its mtime,
    the time of its last append. So the last 48 h are always whole.

    S3: lookups never read these files. An in-memory index (caller, panel,
    request_id) -> capability is kept on every append, and rebuilt at startup
    from the kept files (bounded to INDEX_REBUILD_CAP bytes and INDEX_MAX
    entries, oldest evicted)."""

    MAX_BYTES = 32 * 1024 * 1024
    KEEP_S = 48 * 3600
    INDEX_MAX = 100000
    INDEX_REBUILD_CAP = 128 * 1024 * 1024
    ROWS_CAP = 128 * 1024 * 1024

    def __init__(self, path, max_bytes=None, now=time.time):
        self.path = path
        self.max_bytes = max_bytes or self.MAX_BYTES
        self.now = now
        self.lock = threading.Lock()
        self.index = collections.OrderedDict()

    @staticmethod
    def files_of(path):
        """The kept rotated files, oldest first, then the current one."""
        d, base = os.path.dirname(path), os.path.basename(path)
        rotated = []
        try:
            for name in os.listdir(d):
                if name.startswith(base + "."):
                    tail = name[len(base) + 1:]
                    if tail.replace("-", "").isdigit():
                        rotated.append((tuple(int(x) for x in tail.split("-")), os.path.join(d, name)))
        except OSError:
            pass
        return [p for _, p in sorted(rotated)] + [path]

    def _index_row(self, row):
        rid, cap, caller, panel = row.get("request_id"), row.get("capability"), row.get("caller"), row.get("panel")
        if isinstance(rid, str) and isinstance(cap, str) and cap != "lookup" \
                and isinstance(caller, str) and isinstance(panel, str):
            key = (caller, panel, rid)
            self.index.pop(key, None)
            self.index[key] = cap
            while len(self.index) > self.INDEX_MAX:
                self.index.popitem(last=False)

    def rebuild_index(self):
        self.index.clear()
        for r in self.rows(cap=self.INDEX_REBUILD_CAP):
            self._index_row(r)
        return len(self.index)

    def find(self, caller, panel, request_id):
        """The capability THIS caller used for that id on that panel, or None."""
        with self.lock:
            return self.index.get((caller, panel, request_id))

    def _rotate(self):
        # Named by nanoseconds and only ever growing, so the name orders the
        # files and a pruned name is never reused for a newer file.
        t = max(int(self.now() * 1e9), time.time_ns())
        for p in self.files_of(self.path)[:-1]:
            try:
                t = max(t, int(os.path.basename(p).rsplit(".", 1)[1].split("-")[0]) + 1)
            except ValueError:
                pass
        dst = "%s.%d" % (self.path, t)
        os.replace(self.path, dst)
        for p in self.files_of(self.path)[:-1]:
            try:
                if os.stat(p).st_mtime < self.now() - self.KEEP_S:
                    os.unlink(p)
            except OSError:
                pass

    def write(self, row):
        assert set(row) == set(AUDIT_KEYS), sorted(row)
        data = (json.dumps(row, ensure_ascii=True, sort_keys=True) + "\n").encode("ascii")
        with self.lock:
            try:
                if os.stat(self.path).st_size + len(data) > self.max_bytes:
                    self._rotate()
            except FileNotFoundError:
                pass
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            self._index_row(row)

    def rows(self, cap=None):
        """Rows from the kept files, oldest first, at most `cap` bytes (the
        newest are kept when the cap bites). For reconcile and the rebuild."""
        cap = cap or self.ROWS_CAP
        chunks, total = [], 0
        for p in reversed(self.files_of(self.path)):
            try:
                with open(p, "rb") as f:
                    size = os.fstat(f.fileno()).st_size
                    take = min(size, cap - total)
                    if take <= 0:
                        break
                    if take < size:
                        f.seek(size - take)
                        f.readline()
                    data = f.read()
            except OSError:
                continue
            chunks.append(data)
            total += len(data)
        out = []
        for data in reversed(chunks):
            for line in data.splitlines():
                try:
                    r = json.loads(line.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(r, dict):
                    out.append(r)
        return out


# ----- reconcile (spec section 6) — reads the two audits, NEVER the bus --------

def reconcile(audit_rows, panel_rows, now, window=86400, incomplete=frozenset()):
    """Compare the broker's audit with each panel's for the last 24 h.

    `panel_rows` is {panel: [ops-audit/1 rows]} from the panel's `ops.audit`
    read. The panel's audit is authoritative; the broker's row is a claim.
    Returns [(panel, kind, [request_ids])], one per (panel, kind) that has any.

    - A broker `unknown` disagrees with nothing: it is the broker saying it does
      not know, and the stuck-unknown surface (B3) follows it up.
    - Per request_id, each side's FIRST definite status counts (a replay repeats
      it), and an `id_reuse` refusal is skipped: it is a refused resend, not the
      operation.
    - Panel rows that cannot be broker calls are skipped and never keyed by
      request_id: a gate refusal (request_id, capability and actor null,
      coalesced to one row per reason per minute with the repeats counted in
      `suppressed`), the guard's `unparsed-…` placeholder ids, and the
      `ops.audit` reads this job makes itself.

    A panel in `incomplete` was read only up to its page budget: a PREFIX by
    seq. Only claims about rows actually read are made for it:
    `panel-row-broker-missing` (a row that exists), and `status-disagree` where
    the panel's status read is definite. `broker-ok-panel-missing` is suppressed,
    because the row may sit in the unread remainder."""
    since = now - window
    broker = collections.defaultdict(dict)          # panel -> rid -> status
    for r in audit_rows:
        if r.get("exit") != EXIT_OK or r.get("capability") in (None, "lookup"):
            continue
        p, rid, s = r.get("panel"), r.get("request_id"), r.get("status")
        t = parse_iso(r.get("ts"))
        if not (isinstance(p, str) and isinstance(rid, str) and s in STATUSES) or t is None or t < since:
            continue
        if r.get("reason") == "id_reuse":
            continue                    # a refused resend says nothing about the op itself
        prev = broker[p].get(rid)
        if prev is None or prev == "unknown":
            broker[p][rid] = s          # the FIRST definite outcome; replays repeat it
    out = []
    for p in sorted(set(broker) | set(panel_rows)):
        prow = {}
        for r in panel_rows.get(p, []):
            if not isinstance(r, dict) or not isinstance(r.get("request_id"), str):
                continue
            if r["request_id"].startswith("unparsed-") or r.get("capability") == OPS_AUDIT:
                continue
            if r.get("status") in STATUSES and r.get("reason") != "id_reuse":
                if prow.get(r["request_id"]) in (None, "unknown"):
                    prow[r["request_id"]] = r["status"]
        b = broker.get(p, {})
        partial = p in incomplete
        kinds = {
            "broker-ok-panel-missing": [] if partial else
            sorted(rid for rid, s in b.items() if s == "ok" and rid not in prow),
            "panel-row-broker-missing": sorted(rid for rid in prow if rid not in b),
            "status-disagree": sorted(rid for rid, s in b.items()
                                      if rid in prow and s != "unknown" and prow[rid] != s
                                      and not (partial and prow[rid] == "unknown")),
        }
        for k in MISMATCH_KINDS:
            ids = [i for i in kinds[k] if RID_RE.match(i)]
            if ids:
                out.append((p, k, ids[:MISMATCH_IDS_MAX]))
    return out


class Unreconcilable(Exception):
    """This panel's audit cannot be compared without guessing: unreadable, failing
    opsCheck, rows without `seq`, a `seq` that does not strictly increase, or more
    pages than the bound. Reconcile reports the panel and raises nothing for it."""


#: Rows per ops.audit page: the contract's maximum (panel-ops.js
#: OPS_AUDIT_MAX_ROWS = 5000; SDK index.js AUDIT_MAX_ROWS).
AUDIT_PAGE_LIMIT = K.OPS_AUDIT_MAX_ROWS
#: THE RATE BUDGET. The guard limits ops.audit per hour across ALL tokens
#: (SDK 0.1.2 index.js: countSince(ops.audit, last hour) >= perHour, default
#: DEFAULTS.perHour = 100). Reconcile runs hourly, so pages per run x 1 run/hour
#: must stay under the panel's perHour: the default 10 pages (50,000 rows) uses
#: 10 of 100. /etc/stem-ops/reconcile.json may set page_budget up to
#: AUDIT_BUDGET_CEILING; a panel configured with a lower perHour for ops.audit
#: needs a budget below it.
AUDIT_PAGE_BUDGET = 10
AUDIT_BUDGET_CEILING = 50
SCHEMA_RECONCILE = "stem-ops-reconcile/1"


def load_reconcile_config(path):
    """{"schema":"stem-ops-reconcile/1","page_budget":N}, optional (absent: the
    default). N is 1..AUDIT_BUDGET_CEILING."""
    try:
        with open(path, "rb") as f:
            doc = json.loads(f.read().decode("utf-8"))
    except FileNotFoundError:
        return {"page_budget": AUDIT_PAGE_BUDGET}
    except (OSError, ValueError) as e:
        raise ConfigError("reconcile config unreadable (%s)" % e.__class__.__name__)
    n = doc.get("page_budget") if isinstance(doc, dict) else None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_RECONCILE or isinstance(n, bool) \
            or not isinstance(n, int) or not 1 <= n <= AUDIT_BUDGET_CEILING:
        raise ConfigError("reconcile config: page_budget must be 1..%d" % AUDIT_BUDGET_CEILING)
    return {"page_budget": n}


def page_audit(get_page, since_ms, until_ms, limit=AUDIT_PAGE_LIMIT, budget=AUDIT_PAGE_BUDGET):
    """Walk a panel's ops-audit/1 BY `after_seq` ONLY (spec section 6: gate rows
    have no request_id, so paging by `at` cannot de-duplicate a boundary).

    Each run starts at after_seq=0 and stores no high-water mark. It asks for
    `after_seq=<highest seq seen>&limit=<limit>` (with an explicit `since`, see
    http_audit_page) until a page returns fewer than `limit` rows, or until
    `budget` pages have been read. In the second case `complete` is False: what
    was read is a prefix by seq, and reconcile() makes only the claims that a
    prefix supports. Every row must carry a `seq` greater than every `seq`
    before it, or the panel is Unreconcilable. The 24 h window is ALSO applied
    here as a filter on `at`.

    `get_page(after_seq, limit)` returns one opsCheck-clean ops-audit/1 document
    or raises Unreconcilable (a rate_limited answer included: never retried
    within a run). Returns (rows in the window, stats)."""
    rows = []
    st = {"pages": 0, "rows_seen": 0, "in_window": 0, "gate_rows": 0, "suppressed": 0, "complete": False}
    after = 0
    while st["pages"] < budget:
        doc = get_page(after, limit)
        st["pages"] += 1
        page = doc["rows"]
        for r in page:
            if "seq" not in r:
                raise Unreconcilable("ops-audit rows carry no seq")
            if r["seq"] <= after:
                raise Unreconcilable("ops-audit seq does not strictly increase")
            after = r["seq"]
            st["rows_seen"] += 1
            if not (since_ms <= K.epoch_ms(r["at"]) <= until_ms):
                continue
            st["in_window"] += 1
            if r.get("request_id") is None:
                st["gate_rows"] += 1
                st["suppressed"] += r.get("suppressed", 0)
            rows.append(r)
        if len(page) < limit:
            st["complete"] = True
            break
    return rows, st


def http_audit_page(vendor, panel, cfg, token, timeout, since_iso):
    """get_page for page_audit over the guard's `ops.audit` capability:
    GET /api/ops/audit?since=<now-24h>&after_seq=N&limit=L, each answer through
    opsCheck. A rate_limited answer stops the panel for this run."""
    def get_page(after_seq, limit):
        q = urllib.parse.urlencode({"since": since_iso, "after_seq": str(after_seq), "limit": str(limit)})
        phase, status, data = http_call(cfg["url"], "GET", "/api/ops/audit?" + q, token, None,
                                        timeout, cfg["ca_file"])
        if phase != REPLIED:
            raise Unreconcilable("no ops-audit answer (%s)" % phase)
        try:
            doc = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise Unreconcilable("ops-audit answer is not JSON (HTTP %s)" % status)
        if isinstance(doc, dict) and doc.get("schema") == SCHEMA_RESULT and doc.get("status") == "rate_limited":
            raise Unreconcilable("rate_limited by the panel's ops.audit limit; not retried this run")
        if status != 200:
            raise Unreconcilable("no ops-audit answer (HTTP %s)" % status)
        if not isinstance(doc, dict) or doc.get("panel") != panel or K.ops_check(vendor, "ops-audit", doc):
            raise Unreconcilable("ops-audit answer fails opsCheck")
        return doc
    return get_page


def audit_fetcher(vendor, panels, credentials_dir, budget=AUDIT_PAGE_BUDGET, timeout=FORWARD_TIMEOUT,
                  limit=AUDIT_PAGE_LIMIT):
    """The fetch for run_reconcile: each panel's ops.audit under the broker's
    own label (credential <panel>.stem-ops.ops; one row per panel suffices,
    since ops.audit returns every row), `since` = the window start, at most
    `budget` pages."""
    def fetch(panel, since_ms, until_ms):
        name = credential_name(panel, RECONCILE_LABEL, "ops")
        try:
            with open(os.path.join(credentials_dir or "/nonexistent", name), encoding="ascii") as f:
                token = f.read().strip()
        except (OSError, UnicodeDecodeError):
            raise Unreconcilable("no %s credential" % name)
        since_iso = utc_iso(since_ms / 1000.0)
        return page_audit(http_audit_page(vendor, panel, panels[panel], token, timeout, since_iso),
                          since_ms, until_ms, limit=limit, budget=budget)
    return fetch


def run_reconcile(paths, panel_names, fetch, spool, now=None):
    """Read the broker's audit and each panel's audit, raise one ops-mismatch
    per (panel, kind) on the spool. Takes no bus path and opens none (11A:
    bus lines are claims any operator-account process can write).

    `fetch(panel, since_ms, until_ms)` returns (rows, stats) or raises
    Unreconcilable. Such a panel is returned in `unreconcilable` as
    {panel: reason}, is compared with nothing, and the next panel is still
    reconciled. A panel whose stats say `complete: False` (page budget reached)
    is reconciled for the sound kinds only. No new bus event kind exists for
    either; the caller reports them. Returns (found, unreconcilable, stats)."""
    now = time.time() if now is None else now
    rows = Audit(paths.audit).rows()
    since_ms, until_ms = int((now - 86400) * 1000), int(now * 1000)
    panel_rows, bad, stats = {}, {}, {}
    for p in panel_names:
        try:
            panel_rows[p], stats[p] = fetch(p, since_ms, until_ms)
        except Unreconcilable as e:
            bad[p] = str(e)
    rows = [r for r in rows if r.get("panel") not in bad]
    incomplete = {p for p, st in stats.items() if not st.get("complete", True)}
    found = reconcile(rows, panel_rows, now, incomplete=incomplete)
    for p, kind, ids in found:
        spool.mismatch(p, kind, ids)
    return found, bad, stats


# ----- rotate (spec section 7) ----------------------------------------------------

def rotate_commands(paths, panel, caller, family, unit="stem-opsd.service"):
    name = credential_name(panel, caller, family)
    return ([["systemd-creds", "encrypt", "--name=" + name, "-",
              os.path.join(paths.credstore_dir, name)],
             ["systemctl", "restart", unit]])


def rotate(paths, panel, caller, family, runner, token_bytes=32):
    """Mint a token, hand it to `systemd-creds encrypt` on STDIN (never argv,
    which /proc shows), restart the unit, and return ONLY the token's sha256 —
    the value the panel's token-hash list holds. `runner(cmd, stdin_bytes)`
    returns an exit code; tests inject one, so nothing real is ever called."""
    if not PANEL_RE.match(panel or "") or not FAMILY_RE.match(family or "") or not LABEL_RE.match(caller or ""):
        raise ValueError("bad panel, caller or family name")
    if caller == RECONCILE_LABEL and family != "ops":
        raise ValueError("%s holds only the ops (ops.audit) family" % RECONCILE_LABEL)
    if token_bytes < 32:
        raise ValueError("a token is at least 32 random bytes")
    token = secrets.token_urlsafe(token_bytes)
    digest = hashlib.sha256(token.encode("ascii")).hexdigest()
    enc, restart = rotate_commands(paths, panel, caller, family)
    if runner(enc, token.encode("ascii")) != 0:
        raise RuntimeError("systemd-creds encrypt failed; nothing rotated")
    del token
    if runner(restart, None) != 0:
        raise RuntimeError("credential written but the unit did not restart")
    return digest


# ----- client <-> broker framing ------------------------------------------------

#: macOS / FreeBSD: getsockopt(SOL_LOCAL, LOCAL_PEERCRED) fills a struct xucred, whose first two
#: fields are cr_version (XUCRED_VERSION, 0) and cr_uid. Python names neither constant on every
#: build, so the values from <sys/un.h> are the fallback (both 0 and 1 on Darwin and FreeBSD).
_SOL_LOCAL = getattr(socket, "SOL_LOCAL", 0)
_LOCAL_PEERCRED = getattr(socket, "LOCAL_PEERCRED", 1)
_XUCRED_SIZE = struct.calcsize("IIh2x16I")


def xucred_uid(data):
    """cr_uid from a struct xucred, or OSError when it is not one (fail closed)."""
    if len(data) < 8:
        raise OSError("short xucred")
    version, uid = struct.unpack("II", data[:8])
    if version != 0:
        raise OSError("unknown xucred version")
    return uid


def peer_uid(sock, platform=None, peercred=None):
    """The connecting process's uid, from the kernel. OSError when this OS gives no peer
    credential we know how to read, which the broker treats as not allowed. Linux has
    SO_PEERCRED; macOS has none (an AttributeError there was the "internal" refusal of every
    request on the 2026-12-03 Mac run), so it reads LOCAL_PEERCRED."""
    platform = platform or sys.platform
    if hasattr(socket, "SO_PEERCRED") if peercred is None else peercred:
        data = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", data)
        return uid
    if platform == "darwin" or platform.startswith("freebsd"):
        return xucred_uid(sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERCRED, _XUCRED_SIZE))
    raise OSError("no peer credential on this OS")


def encode_reply(exit_code, reason=None, result=None):
    return (json.dumps({"exit": exit_code, "reason": reason, "result": result},
                       ensure_ascii=True) + "\n").encode("ascii")


def parse_door_command(command):
    """The capability an SSH_ORIGINAL_COMMAND names, or None (S2, K2)."""
    m = DOOR_COMMAND_RE.match(command or "")
    return m.group(1) if m else None


def client_submit(caller, command, stdin, stdout, stderr, socket_path, chunk=64 * 1024,
                  reply_cap=4 * 1024 * 1024):
    """`stem-ops submit` (D5): stdin -> socket -> stdout. It never opens the
    credentials, a token file or the registry, and it does not parse the
    request. `command` is SSH_ORIGINAL_COMMAND. Anything but `submit
    <capability>` is exit 2 BEFORE stdin is read (S2). Exit codes as spec
    section 3; exit 3 says whether anything may have been sent (N1)."""
    if caller == RECONCILE_LABEL:
        stderr.write("stem-ops: %s is the broker's own label, not a door caller\n" % RECONCILE_LABEL)
        return EXIT_NOT_ALLOWED
    capability = parse_door_command(command)
    if capability is None:
        stderr.write("stem-ops: the door takes exactly 'submit <capability>', 'submit agent.message' or "
                     "'submit lookup'\n")
        return EXIT_MALFORMED
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(socket_path)
    except OSError:
        s.close()
        stderr.write("stem-ops: broker unavailable — nothing sent (retry later with the same request_id)\n")
        return EXIT_UNAVAILABLE
    maybe_sent = ("stem-ops: %s — retry with the SAME request_id; it may or may not have been sent\n")
    try:
        s.settimeout(120)
        try:
            s.sendall((json.dumps({"v": 1, "caller": caller, "capability": capability}) + "\n").encode("utf-8"))
            while True:
                buf = stdin.read(chunk)
                if not buf:
                    break
                s.sendall(buf)
        except (BrokenPipeError, ConnectionResetError):
            pass                       # the broker stopped reading: its reply says why
        except socket.timeout:
            stderr.write(maybe_sent % "the broker stopped responding")
            return EXIT_UNAVAILABLE
        try:
            s.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        data = b""
        try:
            while len(data) <= reply_cap:
                b = s.recv(65536)
                if not b:
                    break
                data += b
        except (OSError, socket.timeout):
            pass
    finally:
        s.close()
    try:
        rep = json.loads(data.decode("utf-8"))
        code = rep["exit"]
        assert code in (0, 2, 3, 4, 5)
    except (ValueError, KeyError, TypeError, AssertionError, UnicodeDecodeError):
        stderr.write(maybe_sent % "no reply from the broker")
        return EXIT_UNAVAILABLE
    if code == EXIT_OK:
        stdout.write(json.dumps(rep.get("result"), ensure_ascii=False) + "\n")
    else:
        reason = rep.get("reason")
        stderr.write("stem-ops: %s\n" % (reason if isinstance(reason, str) else "refused"))
    return code
