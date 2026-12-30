"""_stem_operator — who the operator is, and which keys may answer for them. Operator config.

Two files in $CC_COCKPIT_STATE, both trust-bearing (a review of the
operator-identity design, Amendment 2 accepted), both read the way
`lease-relays` and `infra-members` are read:

  operator.json     {"version": 1, "name", "board_login", "overview_actor"}
                    `name` is the human's id on the wire: the only value
                    `granted_by` may carry (who may grant), `stem-ask --for`,
                    and the "by"/"for" fields. `board_login` makes the one
                    resolver /respond accepts: "board:<board_login>".
                    `overview_actor` is the `by` written for wire actions.
                    `s1_fallback_before` (optional, "YYYY-MM-DDTHH:MM:SSZ"):
                    an answer signed when a question was still served on one
                    line verifies over that one line, for an ask opened before
                    this time (see S1 FALLBACK below).
  answer-keys.json  {"version": 1, "keys": {kid: {alg, status, pub}}, "keys_url"?}
                    the trust root of POST /api/requests/<id>/respond: the
                    ed25519 keys an answer may be signed with. `keys_url` is
                    the document the daily check (F6) COMPARES with them; it
                    is never a source of trust. An `alg: "es256"` entry is an
                    eye device's WebAuthn credential, kept apart in `es256`
                    (see "device keys" below): 7431 never verifies against it.

THE READER (both files): O_NOFOLLOW, fstat, a regular file, owned by this
user, no group or other write bit, at most 64 KiB, JSON object, `version` 1
(missing = 1; any other value is refused with the reason). Anything else and
the file counts as not there, with the reason on stderr once per change of the
file and in /api/health (`operator`, `answer_keys`).

FAIL CLOSED (C1-C5). Without a safe, valid operator.json no `granted_by`
matches (every grant is refused `granted-by-not-operator`), /respond answers
503 `operator_not_configured`, and display-only uses fall back to the neutral
DEFAULTS. A fresh install therefore never trusts a default name. Without at
least one valid active key, /respond answers 503 `answering_not_configured`.
The grant fold runs from byte 0, so while operator.json is missing or unsafe,
grants already on the bus fold as refused too (C5); they come back as soon as
the file is right again.

S1 FALLBACK (the one optional setting of operator.json). A question's text keeps
its line breaks now; it was served on one line before, and the operator signed
what they were served. So a signed answer to an older question of several lines
no longer verifies, unless `s1_fallback_before` names the time the machine began
to keep the lines: then an ask opened before it is checked against its one-line
text too. No setting, no fallback. A value that is not such a time, or is later than
now when the file is read, is no fallback
either, said once on stderr; the rest of the file still counts.

RE-READ ON CHANGE (C3): each file is cached on its stat key (path, inode,
mtime_ns, size, mode, uid), as `relay_table` is, so a running stemd picks up a
revocation or a rotation without a restart. A key entry whose kid is not the
first 16 hex of sha256 over its raw key is DROPPED, with the reason on stderr.

OVERRIDE_* are for selftests only and are never set in production.
"""
import calendar
import json
import os
import re
import stat
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

OPERATOR_FILE = "operator.json"
KEYS_FILE = "answer-keys.json"
VERSION = 1
MAX_BYTES = 65536
# A security reviewer's C1: each identity value is a short lowercase slug, or the file is malformed.
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
IDENTITY = ("name", "board_login", "overview_actor")
FALLBACK_KEY = "s1_fallback_before"
_FALLBACK_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9]Z\Z")
DEFAULTS = {"name": "operator", "board_login": "operator", "overview_actor": "operator-overview"}
KEY_STATUSES = ("active", "verify-only", "revoked")
URL_MAX = 2048

OVERRIDE_OPERATOR = None    # selftests: a dict of the three identity values
OVERRIDE_KEYS = None        # selftests: {"keys": {...}, "keys_url": str|None}

_cache = {}                 # path -> [stat key, result, said]


def _home(home):
    if home:
        return home
    import _stem as C
    return C.state_home()


def _say(path, text):
    sys.stderr.write("brainstem: %s: %s\n" % (path, text))


def read_config(path):
    """(doc, None) for a safe, version-1 JSON object at `path`, else (None, why).
    `why` is a fixed phrase plus numbers: it never quotes the file."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))   # N3: no FIFO wait
    except OSError as e:
        return None, "unsafe: cannot open (%s)" % (e.strerror or type(e).__name__)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "unsafe: not a regular file"
        import _stem_winacl as WACL           # mode bits on POSIX, the ACL on Windows (R18 at 60dac51)
        why = WACL.trust_problem(st, path)
        if why:
            return None, "unsafe: " + why
        if st.st_size > MAX_BYTES:
            return None, "unsafe: over %d bytes" % MAX_BYTES
        try:
            with os.fdopen(fd, "rb") as f:
                fd = None
                raw = f.read(MAX_BYTES + 1)
        except OSError:
            return None, "unsafe: unreadable"
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw) > MAX_BYTES:
        return None, "unsafe: over %d bytes" % MAX_BYTES
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, "malformed: not JSON"
    if not isinstance(doc, dict):
        return None, "malformed: not a JSON object"
    v = doc.get("version", VERSION)
    if type(v) is not int:
        return None, "malformed: version is not an integer"
    if v != VERSION:
        return None, "malformed: version %d is not supported (this build reads version %d)" % (v, VERSION)
    return doc, None


def _stat_key(path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (path, st.st_ino, st.st_mtime_ns, st.st_size, st.st_mode, st.st_uid)


def _cached(path, build, note):
    """`build(path)` -> (result, [lines to say]), cached on the stat key. The
    lines are said once per change of the file; `note` "all" says them, also
    an absent file's; "problems" says all but the absent note; "none" nothing."""
    key = _stat_key(path)
    hit = _cache.get(path)
    if hit is None or hit[0] != key:
        res, lines = build(path if key is not None else None)
        hit = _cache[path] = [key, res, lines, False]
    if not hit[3] and hit[2] and note != "none" and (key is not None or note == "all"):
        for line in hit[2]:
            _say(path, line)
        hit[3] = True
    return hit[1]


# --- operator.json --------------------------------------------------------------

def fixed(name, board_login, overview_actor):
    """A trusted operator record from explicit values (selftests, overrides)."""
    return {"name": name, "board_login": board_login, "overview_actor": overview_actor,
            "trusted": True, "status": "ok"}


def _untrusted(status):
    return dict(DEFAULTS, trusted=False, status=status)


def _fallback_time(v):
    """`s1_fallback_before` as epoch seconds, or None when it is not one UTC time
    written YYYY-MM-DDTHH:MM:SSZ."""
    if not isinstance(v, str) or not _FALLBACK_RE.match(v):
        return None
    try:
        return calendar.timegm(time.strptime(v, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return None


def _build_operator(path):
    if path is None:
        return _untrusted("absent"), ["absent; grants are refused and /respond is closed "
                                      "until the operator writes it"]
    doc, why = read_config(path)
    if doc is None:
        return _untrusted(why), ["%s; grants are refused and /respond is closed" % why]
    for k in IDENTITY:
        v = doc.get(k)
        if not isinstance(v, str) or not NAME_RE.match(v):
            why = "malformed: %s must match [a-z0-9][a-z0-9-]{0,39}" % k
            return _untrusted(why), ["%s; grants are refused and /respond is closed" % why]
    op, lines = fixed(doc["name"], doc["board_login"], doc["overview_actor"]), []
    if FALLBACK_KEY in doc:
        cut = _fallback_time(doc[FALLBACK_KEY])
        if cut is not None and cut > time.time():
            lines.append("%s is later than now, so it counts as unset; answers signed over the old "
                         "one-line text do not verify" % FALLBACK_KEY)
        elif cut is None:
            lines.append("%s is not a UTC time like 2026-01-31T00:00:00Z; answers signed over the old "
                         "one-line text do not verify" % FALLBACK_KEY)
        else:
            op[FALLBACK_KEY] = cut
    return op, lines


def operator(home=None, note="all"):
    """{name, board_login, overview_actor, trusted, status, s1_fallback_before?}. Untrusted means
    the DEFAULTS, for display only: callers that decide trust read `trusted`."""
    if OVERRIDE_OPERATOR is not None:
        o = OVERRIDE_OPERATOR
        return fixed(o["name"], o["board_login"], o["overview_actor"])
    return _cached(os.path.join(_home(home), OPERATOR_FILE), _build_operator, note)


def trusted_name(home=None):
    """The one name that may grant, or None (absent, unsafe, malformed)."""
    o = operator(home)
    return o["name"] if o["trusted"] else None


def display_name(home=None):
    """The operator's name for display and labels; "operator" when not configured."""
    return operator(home, note="problems")["name"]


def overview_actor(home=None):
    return operator(home, note="problems")["overview_actor"]


def resolver_of(op):
    """"board:<board_login>" for a trusted operator record, else None."""
    return "board:" + op["board_login"] if op and op.get("trusted") else None


def resolver(home=None):
    return resolver_of(operator(home))


# --- answer-keys.json -------------------------------------------------------------

def _keys_result(keys, url, status, problems=(), labels=None, es256=None, device_send=None, send_auth=None):
    return {"keys": keys, "keys_url": url, "status": status, "problems": list(problems),
            "labels": dict(labels or {}), "es256": dict(es256 or {}), "device_send": dict(device_send or {}),
            "send_auth": {} if send_auth is None else send_auth}


# --- device keys: ES256 WebAuthn credentials (the eye-writes ruling, item 2) ------------------
#
# An entry with `alg: "es256"` is an eye device's platform-authenticator credential:
#   {alg: "es256", status, pub: base64url of the 65-byte uncompressed P-256 point,
#    credential_id: base64url (1-1023 bytes), rp_id: _stem_eyewrite.RP_ID exactly,
#    label: the device's name, assurance: "click"}
# Its kid is the first 16 hex of sha256 over the 65 raw bytes. It is held APART from `keys`
# (the ed25519 pin 7431's respond route, stem-ask --verify and the daily key check read), in the
# result's `es256`: only the eye door's writes (_stem_eyewrite) verify against it, and only a
# click key whose label names a device holding eye-act. `assurance` must be written and must be
# `click` (the security ruling's S-5: a device's WebAuthn key is never typed words); an es256 entry
# without it, with any other value, or with `class` instead, is dropped. The last signCount is
# stemd's own state (eye-signcount.json), never this file.
ES256_STATUSES = ("active", "revoked")
ASSURANCES = ("click",)
#
# THE SILENT SEND KEY (the no-Hello ruling, 2026-12-24): an es256 entry with assurance "device" is a key the
# device signs SENDS with and no prompt: {alg: "es256", status, pub, label, assurance: "device"}, no
# credential_id and no rp_id. It is held APART again, in the result's `device_send`, never in `es256`, so no
# answer, unlock or recorded-answer check can see it: only _stem_eyewrite's send and chat read use it.
DEVICE_ASSURANCE = "device"
# Per device, the operator's choice for its sends, in the same file: "send_auth": {LABEL: "device" | "presence"}.
# Unlisted is "device" (the default). Any other value for a label, or a `send_auth` that is not an object, is
# read as "presence": what cannot be read asks for more, never for less. Set by `stem-keys policy` alone.
SEND_AUTHS = ("device", "presence")


def send_auth(label, res):
    """"device" or "presence": how `label`'s sends must be signed, from an answer_keys() result."""
    listed = res.get("send_auth")
    if not isinstance(listed, dict):
        return "presence"
    return "device" if listed.get(label, "device") == "device" else "presence"


def _es256_problem(kid, e):
    import _stem_answersig as A
    import _stem_eyewrite as EW
    if not isinstance(kid, str) or not A.KID_RE.match(kid):
        return "a malformed kid"
    if e.get("status") not in ES256_STATUSES:
        return "status is not one of %s" % ", ".join(ES256_STATUSES)
    raw = A.b64url_decode(e.get("pub"))
    if raw is None or EW.decode_pub(raw) is None:
        return "pub is not an uncompressed P-256 point on the curve"
    if EW.kid_of(raw) != kid:
        return "the kid is not the first 16 hex of sha256 over the key"
    if e.get("assurance") == DEVICE_ASSURANCE:
        if "class" in e or "credential_id" in e or "rp_id" in e:
            return "a device send key carries no credential_id, rp_id or class"
        if not isinstance(e.get("label"), str) or not DEVICE_NAME_RE.match(e["label"]):
            return "an es256 key needs a device label"
        return None
    cid = A.b64url_decode(e.get("credential_id"))
    if cid is None or not 1 <= len(cid) <= 1023:
        return "credential_id is not 1-1023 base64url bytes"
    if e.get("rp_id") != EW.RP_ID:
        return "rp_id is not the eye's relying party id"
    if not isinstance(e.get("label"), str) or not DEVICE_NAME_RE.match(e["label"]):
        return "an es256 key needs a device label"
    if "class" in e or e.get("assurance") not in ASSURANCES:
        return "assurance must be click (and class is not read for an es256 key)"
    return None


def _entry_problem(kid, e):
    import _stem_answersig as A
    if not isinstance(kid, str) or not A.KID_RE.match(kid):
        return "a malformed kid"
    if not isinstance(e, dict):
        return "not an object"
    if e.get("alg") != "ed25519":
        return "alg is not ed25519"
    if e.get("status") not in KEY_STATUSES:
        return "status is not one of %s" % ", ".join(KEY_STATUSES)
    raw = A.b64url_decode(e.get("pub"))
    if raw is None or len(raw) != 32:
        return "pub is not a 32-byte base64url key"
    if A.kid_of(raw) != kid:
        return "the kid is not the first 16 hex of sha256 over the key"
    if not A.pub_ok(raw):
        return "the key is not canonical or is of small order"
    return None


def _build_keys(path):
    if path is None:
        return _keys_result({}, None, "absent"), ["absent; /respond is closed (answering_not_configured)"]
    doc, why = read_config(path)
    if doc is None:
        return _keys_result({}, None, why), ["%s; /respond is closed" % why]
    listed = doc.get("keys")
    if not isinstance(listed, dict):
        why = "malformed: keys is not an object"
        return _keys_result({}, None, why), ["%s; /respond is closed" % why]
    keys, lines, labels, es256, device_send = {}, [], {}, {}, {}
    for kid, e in listed.items():
        if isinstance(e, dict) and e.get("alg") == "es256":
            bad = _es256_problem(kid, e)
            if bad:
                lines.append(("key %s dropped: %s" % (kid, bad)) if isinstance(kid, str)
                             and re.match(r"[0-9a-f]{16}\Z", kid) else "a key entry dropped: %s" % bad)
                continue
            if e["assurance"] == DEVICE_ASSURANCE:
                device_send[kid] = {k: e[k] for k in ("alg", "status", "pub", "label", "assurance")}
                labels[kid] = e["label"]
                continue
            es256[kid] = {k: e[k] for k in ("alg", "status", "pub", "credential_id", "rp_id", "label",
                                            "assurance")}
            labels[kid] = e["label"]
            continue
        bad = _entry_problem(kid, e)
        if bad:
            if isinstance(kid, str) and re.match(r"[0-9a-f]{16}\Z", kid):
                lines.append("key %s dropped: %s" % (kid, bad))
            else:
                lines.append("a key entry dropped: %s" % bad)       # never echo a malformed kid
            continue
        keys[kid] = {k: e[k] for k in ("alg", "status", "pub", "not_after") if k in e}
        if "label" in e:
            # Read ONLY to refuse (the C4 ruling): a key whose label names an eye device
            # that is revoked or lacks eye-act never verifies. It grants nothing, and the
            # entry above keeps its four fields; label as a field of trust is D-12's.
            if isinstance(e["label"], str) and DEVICE_NAME_RE.match(e["label"]):
                labels[kid] = e["label"]
    url, problems = doc.get("keys_url"), []
    if url is not None and not (isinstance(url, str) and url.startswith("https://")
                                and len(url) <= URL_MAX and re.match(r"[\x21-\x7e]+\Z", url)):
        lines.append("keys_url ignored: it must be one https:// URL of at most %d characters" % URL_MAX)
        problems.append("keys_url is not https")
        url = None
    active = sum(1 for e in keys.values() if e["status"] == "active")
    if not active:
        status = "empty: no valid active key"
        lines.append("%s; /respond is closed" % status)
    else:
        status = "ok (%d kid%s)" % (len(keys), "" if len(keys) == 1 else "s")
    auth = doc.get("send_auth", {})
    if not isinstance(auth, dict):
        lines.append("send_auth is not an object: every eye send needs presence")
        auth = "malformed"
    return _keys_result(keys, url, status, problems, labels, es256, device_send, auth), lines


# --- eye devices: a revoked device's key never answers (the C4 ruling, 2026-12-23) -------
#
# The device store is galaxy-brain's (read through galaxybrain.eyedevices, or brainstem's vendored
# copy of it where the package is absent: _stem_eyedevices.gb_devices); this reads it and never writes
# it. A key entry whose `label` could name an eye device (DEVICE_NAME_RE, restating
# galaxybrain.eyedevices.NAME_RE) is accepted ONLY while the store says that device is "live-act";
# in any other state it is treated as revoked, whatever answer-keys.json says, so the window
# between `gb peer-token revoke` and stemd removing the entry never accepts an answer. That covers
# the ed25519 answer keys (answer_keys, via _deny_device_keys) and the es256 eye keys (the same,
# plus _stem_eyewrite.verify_recorded asking device_refusal for `stem-ask --verify`).
#
# "UNKNOWN" REFUSES (the security review's pre-enable condition 3, 2026-12-23). The store says
# "unknown" when it has no file, when its lines are malformed and skipped, or when the device is
# simply not in it; none of those is evidence the device may answer, and a missing store must
# never let a revoked key pass. So "unknown" refuses like "revoked", "live-read", "expired",
# "ambiguous" and "unsafe" (the store untrusted: a symlink, group or other bits, another owner,
# too large, unreadable). Any state this code does not know refuses too. A label that cannot be a
# device name is not a device's and is not looked up: unlabelled keys are unaffected.
#
# FAIL CLOSED (security review of SC-03, answer 1): when the store cannot be consulted at all
# (no store reader imports, or asking it raises), every LABELLED key is refused as
# "unavailable". The waking `eye-device-store-unavailable` line is stemd's watch's, once per
# state change, never here: this runs on every verify.
DEVICE_ALLOWED = ("live-act",)
DEVICE_DENIED = ("revoked", "live-read", "expired", "ambiguous", "unsafe", "unavailable", "unknown")
DEVICE_NAME_RE = re.compile(r"[a-z0-9-]{3,32}\Z")
UNAVAILABLE = "unavailable"
OVERRIDE_DEVICE_STATE = None    # selftests: a callable (label, now) -> state, or UNAVAILABLE


def device_state_fn():
    """(label, now) -> state from the device store reader _stem_eyedevices.gb_devices() picks
    (galaxybrain.eyedevices, else the vendored copy: the same reader the watch uses), or None when
    neither imports (then every labelled key is refused: fail closed)."""
    if OVERRIDE_DEVICE_STATE is not None:
        return None if OVERRIDE_DEVICE_STATE == UNAVAILABLE else OVERRIDE_DEVICE_STATE
    try:
        import _stem_eyedevices as ED
        ed = ED.gb_devices()
    except Exception:           # noqa: BLE001 - absent or broken: the store cannot be consulted
        return None
    return None if ed is None else ed.device_state


def device_refusal(label, now=None, state_of=None):
    """None when the store says `label` holds eye-act ("live-act"), else the state that refuses it
    ("unknown" included; "unavailable" when the store cannot be consulted or asking it raises).
    `state_of` is device_state_fn()'s answer when the caller already has it."""
    import time
    now = time.time() if now is None else now
    if state_of is None:
        state_of = device_state_fn()
    if state_of is None:
        return UNAVAILABLE
    try:
        state = state_of(label, now)
    except Exception:           # noqa: BLE001 - a store that cannot answer is not a yes
        return UNAVAILABLE
    if state in DEVICE_ALLOWED:
        return None
    return state if state in DEVICE_DENIED else "unknown"


def _deny_device_keys(res, now=None):
    """`res` with every key whose label names a refused device turned "revoked", and every
    labelled key turned "revoked" when the store cannot be consulted. A new dict; the cached
    result is never touched."""
    labels = res.get("labels") or {}
    if not labels:
        return res
    state_of = device_state_fn()
    if state_of is None:
        state_of = lambda label, now: UNAVAILABLE      # noqa: E731 - no reader: every label refuses
    import time
    now = time.time() if now is None else now
    keys, problems, changed = dict(res["keys"]), list(res.get("problems") or []), False
    es256, device_send = dict(res.get("es256") or {}), dict(res.get("device_send") or {})
    for kid, label in sorted(labels.items()):
        held = es256 if kid in es256 else device_send if kid in device_send else None
        if held is not None:
            # a device key: the same refusal, in its own dict (it is never in `keys`)
            state = device_refusal(label, now, state_of)
            if state is not None and held[kid].get("status") != "revoked":
                held[kid] = dict(held[kid], status="revoked")
                problems.append("key %s refused: its device label is %s" % (kid, state))
                changed = True
            continue
        if kid not in keys:
            continue
        state = device_refusal(label, now, state_of)
        if state is not None:
            if keys[kid].get("status") != "revoked":
                keys[kid] = dict(keys[kid], status="revoked")
                changed = True
            problems.append("key %s refused: its device label is %s" % (kid, state))
    if not changed and len(problems) == len(res.get("problems") or []):
        return res
    active = sum(1 for e in keys.values() if e.get("status") == "active")
    status = ("ok (%d kid%s)" % (len(keys), "" if len(keys) == 1 else "s")) if active \
        else "empty: no valid active key"
    return dict(res, keys=keys, problems=problems, status=status, es256=es256, device_send=device_send)


def has_device_labels(home=None):
    """True when answer-keys.json holds a key whose label could name an eye device: the only
    case in which the device store being unreachable matters."""
    raw = _cached(os.path.join(_home(home), KEYS_FILE), _build_keys, "none")
    return bool(raw.get("labels"))


def answer_keys(home=None, note="all"):
    """{keys: {kid: entry} (valid entries only), keys_url: str|None, status}.
    status is "ok (N kids)" only with at least one valid active key. A key whose label names
    an eye device that is revoked or lacks eye-act reads as "revoked" (C4)."""
    if OVERRIDE_KEYS is not None:
        keys = dict(OVERRIDE_KEYS.get("keys") or {})
        n = sum(1 for e in keys.values() if e.get("status") == "active")
        return _keys_result(keys, OVERRIDE_KEYS.get("keys_url"),
                            "ok (%d kid%s)" % (len(keys), "" if len(keys) == 1 else "s") if n
                            else "empty: no valid active key", es256=OVERRIDE_KEYS.get("es256"))
    return _deny_device_keys(_cached(os.path.join(_home(home), KEYS_FILE), _build_keys, note))


def remove_labelled(label, home=None, kid=None):
    """Remove every answer-keys.json entry whose `label` is exactly `label` (only `kid` when given), as the file's owner
    (the C4 ruling: brainstem owns the file; gb never writes it). Returns the kids removed, []
    when none matched or the file is absent. Raises ValueError, with nothing written, when the
    label is not a name or the file is unsafe or malformed. The rewrite is atomic, owner-only,
    and is abandoned (and re-read) if the file changed while this was deciding."""
    if not isinstance(label, str) or not NAME_RE.match(label):
        raise ValueError("a label is a short lowercase slug")
    target = os.path.join(_home(home), KEYS_FILE)
    for _attempt in range(3):
        before = _stat_key(target)
        if before is None:
            return []
        doc, why = read_config(target)
        if doc is None:
            raise ValueError(why)
        listed = doc.get("keys")
        if not isinstance(listed, dict):
            raise ValueError("malformed: keys is not an object")
        gone = sorted(k for k, e in listed.items() if isinstance(e, dict) and e.get("label") == label
                      and kid in (None, k))
        if not gone:
            return []
        new = dict(doc, keys=dict((k, e) for k, e in listed.items() if k not in gone))
        tmp = _write_private_tmp(target, json.dumps(new, indent=2, sort_keys=False) + "\n")
        if _stat_key(target) != before:
            os.unlink(tmp)
            continue
        os.replace(tmp, target)
        _cache.pop(target, None)
        return gone
    raise ValueError("answer-keys.json kept changing while it was being rewritten; nothing written")


def add_device_key(label, pub, credential_id, home=None, assurance="click"):
    """Enrol one es256 device key (see _es256_problem) labelled `label`, assurance click (or `device`, the
    silent send key: `credential_id` None, one beside the click key), status
    active, as the file's owner. Returns its kid. Raises ValueError, with nothing written, when the
    entry is invalid, the kid is already listed, the label already has a key (one per device: remove
    it first), or the file is unsafe or malformed. An absent file is created owner-only. The
    rewrite is atomic and is abandoned (and retried) if the file changed while this was deciding."""
    import _stem_answersig as A
    import _stem_eyewrite as EW
    if not isinstance(label, str) or not DEVICE_NAME_RE.match(label):
        raise ValueError("a label is 3 to 32 of a-z, 0-9 and -")
    raw = A.b64url_decode(pub)
    if raw is None or EW.decode_pub(raw) is None:
        raise ValueError("pub is not an uncompressed P-256 point on the curve")
    kid = EW.kid_of(raw)
    entry = {"alg": "es256", "status": "active", "pub": pub, "credential_id": credential_id,
             "rp_id": EW.RP_ID, "label": label, "assurance": "click"}
    if assurance != "click":
        entry = {"alg": "es256", "status": "active", "pub": pub, "label": label, "assurance": assurance}
        if credential_id is not None:
            raise ValueError("a device send key has no credential id")
    bad = _es256_problem(kid, entry)
    if bad:
        raise ValueError(bad)
    target = os.path.join(_home(home), KEYS_FILE)
    for _attempt in range(3):
        before = _stat_key(target)
        if before is None:
            doc = {"version": VERSION, "keys": {}}
        else:
            doc, why = read_config(target)
            if doc is None:
                raise ValueError(why)
        listed = doc.get("keys")
        if not isinstance(listed, dict):
            raise ValueError("malformed: keys is not an object")
        if kid in listed:
            raise ValueError("kid %s is already listed" % kid)
        if any(isinstance(e, dict) and e.get("label") == label
               and (e.get("assurance") == DEVICE_ASSURANCE) == (assurance == DEVICE_ASSURANCE)
               for e in listed.values()):
            raise ValueError("a key is already labelled %s: remove it first" % label)
        new = dict(doc, keys=dict(listed, **{kid: entry}))
        tmp = _write_private_tmp(target, json.dumps(new, indent=2, sort_keys=False) + "\n")
        if _stat_key(target) != before:
            os.unlink(tmp)
            continue
        os.replace(tmp, target)
        _cache.pop(target, None)
        return kid
    raise ValueError("answer-keys.json kept changing while it was being rewritten; nothing written")


def set_send_auth(label, value, home=None):
    """Record how `label`'s sends must be signed ("device" or "presence"), as the file's owner. Returns the
    value it had. Raises ValueError, with nothing written, for another value, a label no key carries, or a
    file that is absent, unsafe or malformed. Atomic, like add_device_key."""
    if value not in SEND_AUTHS:
        raise ValueError("the policy is device or presence")
    target = os.path.join(_home(home), KEYS_FILE)
    for _attempt in range(3):
        before = _stat_key(target)
        if before is None:
            raise ValueError("no key is labelled %s" % label)
        doc, why = read_config(target)
        if doc is None:
            raise ValueError(why)
        listed, auth = doc.get("keys"), doc.get("send_auth", {})
        if not isinstance(listed, dict) or not isinstance(auth, dict):
            raise ValueError("malformed: keys or send_auth is not an object")
        if not any(isinstance(e, dict) and e.get("label") == label for e in listed.values()):
            raise ValueError("no key is labelled %s" % label)
        was = send_auth(label, {"send_auth": auth})     # none set yet is the default, not "unreadable"
        new = dict(doc, send_auth=dict(auth, **{label: value}))
        tmp = _write_private_tmp(target, json.dumps(new, indent=2, sort_keys=False) + "\n")
        if _stat_key(target) != before:
            os.unlink(tmp)
            continue
        os.replace(tmp, target)
        _cache.pop(target, None)
        return was
    raise ValueError("answer-keys.json kept changing while it was being rewritten; nothing written")


def _write_private_tmp(target, text):
    """A temp file beside `target` holding `text`, owner-only before any byte is written."""
    import tempfile
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".tmp-answer-keys-")
    try:
        if os.name == "nt":
            os.close(fd)
            fd = None
            import _stem_winacl as WACL
            if not WACL.restrict(tmp):
                raise OSError("could not make the new answer-keys.json owner-only")
            handle = open(tmp, "w", encoding="utf-8", newline="")
        else:
            os.fchmod(fd, 0o600)
            handle = os.fdopen(fd, "w", encoding="utf-8", newline="")
            fd = None
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if fd is not None:
            os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return tmp


def keys_ok(ak):
    return isinstance(ak, dict) and str(ak.get("status", "")).startswith("ok")


# --- what the answer route and /api/health read ----------------------------------

def answering_refusal(home=None, op=None, keys=None):
    """None when /respond may go on to its own checks, else (503, json). The review's
    C4: stemd calls this only AFTER the host gate and the respond token, so an
    unauthenticated caller never learns the answering config. `op` and `keys`
    (a {kid: entry} pin) are for selftests; None reads the files."""
    op = operator(home) if op is None else op
    if not op.get("trusted"):
        return 503, {"error": "answering is closed: operator.json is not configured "
                              "(see /api/health)", "code": "operator_not_configured"}
    if keys is None:
        configured = keys_ok(answer_keys(home))
    else:
        configured = any(isinstance(e, dict) and e.get("status") == "active" for e in keys.values())
    if not configured:
        return 503, {"error": "answering is closed: answer-keys.json holds no valid active key "
                              "(see /api/health)", "code": "answering_not_configured"}
    return None


def health(home=None):
    """The two /api/health fields: "ok" / "ok (N kids)", or why not."""
    return {"operator": operator(home)["status"], "answer_keys": answer_keys(home)["status"]}


# --- selftest -------------------------------------------------------------------

def selftest():
    """Every reader rule against scratch files in a temp dir passed as `home`
    (never the state home). Returns the number of checks."""
    import shutil
    import tempfile
    import _stem_answersig as A
    global OVERRIDE_OPERATOR, OVERRIDE_KEYS, OVERRIDE_DEVICE_STATE
    n = [0]

    def check(cond, what):
        n[0] += 1
        assert cond, what

    saved = OVERRIDE_OPERATOR, OVERRIDE_KEYS
    OVERRIDE_OPERATOR = OVERRIDE_KEYS = None
    tmp = tempfile.mkdtemp(prefix="stem-operator-")
    err = []
    real_say = globals()["_say"]
    globals()["_say"] = lambda path, text: err.append((os.path.basename(path), text))
    try:
        op_path, k_path = os.path.join(tmp, OPERATOR_FILE), os.path.join(tmp, KEYS_FILE)

        def put(path, doc, mode=0o600, raw=None):
            # a NEW inode each time, as an editor's save is; the stat key sees it
            t = path + ".new"
            with open(t, "w", encoding="utf-8") as f:
                f.write(raw if raw is not None else json.dumps(doc))
            os.chmod(t, mode)
            os.replace(t, path)

        # absent: neutral display names, nothing trusted, both closures
        o = operator(tmp)
        check(o == dict(DEFAULTS, trusted=False, status="absent"), o)
        check(trusted_name(tmp) is None and resolver(tmp) is None, "absent trusts no name")
        check(display_name(tmp) == "operator" and overview_actor(tmp) == "operator-overview",
              "display falls back to the neutral defaults")
        check(answering_refusal(tmp)[1]["code"] == "operator_not_configured", "absent: 503 operator")
        check(health(tmp) == {"operator": "absent", "answer_keys": "absent"}, health(tmp))
        check(len([e for e in err if e[0] == OPERATOR_FILE]) == 1, "the reason once, not per call")
        operator(tmp)
        check(len([e for e in err if e[0] == OPERATOR_FILE]) == 1, "still once")

        good = {"version": 1, "name": "ada", "board_login": "ada", "overview_actor": "ada-overview"}
        put(op_path, good)
        check(operator(tmp) == fixed("ada", "ada", "ada-overview"), "a good file is trusted")
        check(trusted_name(tmp) == "ada" and resolver(tmp) == "board:ada", "name and resolver")
        put(op_path, {k: v for k, v in good.items() if k != "version"})
        check(operator(tmp)["trusted"], "a missing version reads as 1")
        # unsafe: group write, other write, a symlink, not regular, too big, another owner (skipped as non-root)
        for mode in (0o620, 0o602, 0o666):
            put(op_path, good, mode=mode)
            o = operator(tmp)
            check(not o["trusted"] and o["status"] == "unsafe: group or other can write it"
                  and o["name"] == "operator", (mode, o))
        put(op_path, good)
        os.rename(op_path, op_path + ".real")
        os.symlink(op_path + ".real", op_path)
        o = operator(tmp)
        check(not o["trusted"] and o["status"].startswith("unsafe: cannot open"), ("symlink", o))
        os.unlink(op_path)
        os.mkdir(op_path)
        check(operator(tmp)["status"] in ("unsafe: not a regular file",)
              or operator(tmp)["status"].startswith("unsafe: cannot open"), operator(tmp))
        os.rmdir(op_path)
        put(op_path, None, raw=json.dumps(dict(good, pad="x" * MAX_BYTES)))
        check(operator(tmp)["status"] == "unsafe: over %d bytes" % MAX_BYTES, operator(tmp))
        # malformed: JSON, object, version, each identity value (C1)
        for raw, want in (("{", "malformed: not JSON"), ("[1]", "malformed: not a JSON object"),
                          (json.dumps(dict(good, version=2)),
                           "malformed: version 2 is not supported (this build reads version 1)"),
                          (json.dumps(dict(good, version="1")), "malformed: version is not an integer"),
                          (json.dumps(dict(good, version=True)), "malformed: version is not an integer")):
            put(op_path, None, raw=raw)
            check(operator(tmp)["status"] == want and trusted_name(tmp) is None, (raw, operator(tmp)))
        for k in IDENTITY:
            for bad in ("Ada", "ada smith", "-ada", "a" * 41, "ada.b", "ada_b", "", 7, None, "ada\n"):
                put(op_path, dict(good, **{k: bad}))
                o = operator(tmp)
                check(not o["trusted"] and o["status"].startswith("malformed: %s must match" % k)
                      and answering_refusal(tmp)[1]["code"] == "operator_not_configured", (k, bad, o))
            d = dict(good)
            d.pop(k)
            put(op_path, d)
            check(not operator(tmp)["trusted"], "%s missing" % k)
        put(op_path, dict(good, name="a" * 40, board_login="0-x", future_key={"x": 1}))
        check(operator(tmp)["trusted"], "40 characters, a digit first, and an unknown key are fine")
        put(op_path, good)

        # s1_fallback_before: absent or not one UTC time means no fallback, never an untrusted file
        put(op_path, dict(good, s1_fallback_before="2026-02-03T04:05:06Z"))
        check(operator(tmp) == dict(fixed("ada", "ada", "ada-overview"), s1_fallback_before=1770091506),
              ("the cutoff, as epoch seconds", operator(tmp)))
        for bad in ("not a date", "", "2026-02-03", "2026-02-03T04:05:06", "2026-02-03T04:05:06+00:00", "2026-13-01T00:00:00Z",
                    "2026-02-30T00:00:00Z", "2026-02-03T04:05:06Z\n", 1770091506, True, None, ["2026-02-03T04:05:06Z"]):
            err[:] = []
            put(op_path, dict(good, s1_fallback_before=bad))
            check(operator(tmp) == fixed("ada", "ada", "ada-overview"), ("a bad cutoff is no cutoff", bad, operator(tmp)))
            operator(tmp)
            check(len(err) == 1 and err[0][1].startswith("s1_fallback_before is not a UTC time"),
                  ("a bad cutoff is said once", bad, err))
        # one later than now would keep the second check on for new questions: it counts as unset, and that is said once
        at = lambda s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + s))   # noqa: E731
        for ahead in (at(120), at(400 * 86400), "9999-12-31T23:59:59Z"):
            err[:] = []
            put(op_path, dict(good, s1_fallback_before=ahead))
            check(operator(tmp) == fixed("ada", "ada", "ada-overview"), ("a cutoff in the future is no cutoff", ahead, operator(tmp)))
            operator(tmp)
            check(len(err) == 1 and err[0][1].startswith("s1_fallback_before is later than now"), ("said once", ahead, err))
        put(op_path, dict(good, s1_fallback_before=at(-2)))
        check("s1_fallback_before" in operator(tmp), "one just past counts")
        put(op_path, good)
        check("s1_fallback_before" not in operator(tmp), "no setting, no cutoff")

        # answer-keys.json: the RFC 8032 TEST keys stand in, never a real pin
        def entry(pub_hex, status="active"):
            raw = bytes.fromhex(pub_hex)
            return A.kid_of(raw), {"alg": "ed25519", "status": status, "pub": A._b64url(raw)}
        k1, e1 = entry(A.RFC8032[0][0])
        k2, e2 = entry(A.RFC8032[1][0])
        check(answering_refusal(tmp)[1]["code"] == "answering_not_configured", "no keys: 503 keys")
        put(k_path, {"version": 1, "keys": {k1: e1}, "keys_url": "https://overview.example/.well-known/k.json"})
        ak = answer_keys(tmp)
        check(ak["status"] == "ok (1 kid)" and ak["keys"] == {k1: e1}
              and ak["keys_url"] == "https://overview.example/.well-known/k.json", ak)
        check(answering_refusal(tmp) is None, "both files good: the route goes on")
        check(health(tmp) == {"operator": "ok", "answer_keys": "ok (1 kid)"}, health(tmp))
        # C3: a mismatched kid is dropped, the rest kept
        err[:] = []
        put(k_path, {"keys": {k1: e1, k2: e1, "nothex": e2, k2.upper(): e2}})
        ak = answer_keys(tmp)
        check(set(ak["keys"]) == {k1} and ak["status"] == "ok (1 kid)", ak)
        check(sum("dropped" in t for _, t in err) == 3 and all(e1["pub"] not in t for _, t in err),
              "each dropped entry said once, never its key")
        for bad in (dict(e1, alg="rsa"), dict(e1, status="pending"), dict(e1, pub=e1["pub"] + "="),
                    dict(e1, pub=A._b64url(b"\x01" + b"\x00" * 31)), "x"):
            put(k_path, {"keys": {k1: bad}})
            check(answer_keys(tmp)["keys"] == {} and answer_keys(tmp)["status"] == "empty: no valid active key"
                  and answering_refusal(tmp)[1]["code"] == "answering_not_configured", bad)
        small = (1).to_bytes(32, "little")                      # the identity point: small order
        put(k_path, {"keys": {A.kid_of(small): {"alg": "ed25519", "status": "active",
                                                "pub": A._b64url(small)}}})
        check(answer_keys(tmp)["keys"] == {}, "a small-order key is dropped even with a matching kid")
        # C3: revocation and rotation picked up on a file change, no restart
        put(k_path, {"keys": {k1: e1}})
        check(answering_refusal(tmp) is None, "active")
        put(k_path, {"keys": {k1: dict(e1, status="revoked")}})
        check(answer_keys(tmp)["status"] == "empty: no valid active key"
              and answer_keys(tmp)["keys"][k1]["status"] == "revoked", "a revocation, seen at once")
        put(k_path, {"keys": {k1: dict(e1, status="verify-only", not_after=2000000000), k2: e2}})
        check(answer_keys(tmp)["status"] == "ok (2 kids)", "a rotation: new active, old verify-only")
        with open(k_path, "r+", encoding="utf-8") as f:           # an in-place edit, same inode
            body = f.read().replace('"active"', '"revoked"')
            f.seek(0)
            f.write(body + " ")
            f.truncate()
        check(answer_keys(tmp)["status"] == "empty: no valid active key", "an in-place edit too")
        # keys_url (C6): https only, else ignored and said
        for url in ("http://overview.example/k.json", "https://a b", 7, "https://" + "x" * URL_MAX):
            put(k_path, {"keys": {k1: e1}, "keys_url": url})
            ak = answer_keys(tmp)
            check(ak["keys_url"] is None and ak["problems"] == ["keys_url is not https"]
                  and ak["status"] == "ok (1 kid)", (url, ak))
        put(k_path, {"keys": {k1: e1}})
        check(answer_keys(tmp)["keys_url"] is None and answer_keys(tmp)["problems"] == [], "absent url")
        # the same reader rules as operator.json
        for raw, mode, want in (('{"keys": {}}', 0o600, "empty: no valid active key"),
                                ('{"version": 2, "keys": {}}', 0o600,
                                 "malformed: version 2 is not supported (this build reads version 1)"),
                                ('{"keys": []}', 0o600, "malformed: keys is not an object"),
                                (json.dumps({"keys": {k1: e1}}), 0o664, "unsafe: group or other can write it")):
            put(k_path, None, mode=mode, raw=raw)
            check(answer_keys(tmp)["status"] == want and answering_refusal(tmp)[1]["code"]
                  == "answering_not_configured", (raw, answer_keys(tmp)))
        put(k_path, {"keys": {k1: e1}})
        os.rename(k_path, k_path + ".real")
        os.symlink(k_path + ".real", k_path)
        check(answer_keys(tmp)["status"].startswith("unsafe: cannot open"), "a symlinked key file")
        os.unlink(k_path)
        os.rename(k_path + ".real", k_path)
        # an unsafe operator.json closes the route even with good keys; order: operator first
        put(op_path, good, mode=0o666)
        check(answering_refusal(tmp)[1]["code"] == "operator_not_configured", "operator first")
        put(op_path, good)
        check(answering_refusal(tmp) is None, "and back, without a restart")
        # explicit pins (selftests of the route) and the overrides
        check(answering_refusal(tmp, op=fixed("a", "a", "a-o"), keys={})[1]["code"]
              == "answering_not_configured", "an explicit empty pin")
        check(answering_refusal(tmp, op=_untrusted("absent"), keys={k1: e1})[1]["code"]
              == "operator_not_configured", "an explicit untrusted operator")
        # THE C4 RULING (eye devices, 2026-12-23): a key whose label names an eye device that
        # is revoked or lacks eye-act reads as revoked at verify time, before stemd removes it
        states = {"laptop-eye": "revoked"}
        OVERRIDE_DEVICE_STATE = lambda label, now: states.get(label, "unknown")
        put(k_path, {"keys": {k1: dict(e1, label="laptop-eye"), k2: dict(e2, label="Overview Main")}})
        ak = answer_keys(tmp)
        check(ak["keys"][k1]["status"] == "revoked" and ak["keys"][k2]["status"] == "active"
              and "label" not in ak["keys"][k1] and ak["status"] == "ok (2 kids)", ak)
        check(ak["problems"] == ["key %s refused: its device label is revoked" % k1], ak["problems"])
        for st, refused in (("live-read", True), ("expired", True), ("ambiguous", True), ("unsafe", True),
                            ("live-act", False), ("unknown", True), ("a-state-from-later", True)):
            states["laptop-eye"] = st
            check((answer_keys(tmp)["keys"][k1]["status"] == "revoked") is refused, st)
            # ...with the state stated: "unknown" (no store, a malformed store, no such device) is
            # named as such, and a state this code does not know reads as unknown
            want = None if not refused else ("unknown" if st == "a-state-from-later" else st)
            check(device_refusal("laptop-eye", 0, lambda label, now: st) == want, ("device_refusal", st))
            if refused:
                check("key %s refused: its device label is %s" % (k1, want) in answer_keys(tmp)["problems"],
                      ("the reason is stated", st))
        check(device_refusal("laptop-eye", 0, lambda label, now: 1 / 0) == UNAVAILABLE, "asking raises")
        # FAIL CLOSED: the store cannot be consulted (import fails, or asking raises): every
        # labelled key is refused, the unlabelled one (and a non-device label) is not
        put(k_path, {"keys": {k1: dict(e1, label="laptop-eye"), k2: e2}})
        check(has_device_labels(tmp), "a device label is seen")
        OVERRIDE_DEVICE_STATE = UNAVAILABLE
        ak = answer_keys(tmp)
        check(ak["keys"][k1]["status"] == "revoked" and ak["keys"][k2]["status"] == "active"
              and ak["problems"] == ["key %s refused: its device label is unavailable" % k1], ak)

        def broken(label, now):
            raise OSError("the store cannot be read")
        OVERRIDE_DEVICE_STATE = broken
        check(answer_keys(tmp)["keys"][k1]["status"] == "revoked", "a store that raises refuses")
        put(k_path, {"keys": {k1: e1, k2: dict(e2, label="Overview Main")}})
        OVERRIDE_DEVICE_STATE = UNAVAILABLE
        check(not has_device_labels(tmp) and answer_keys(tmp)["status"] == "ok (2 kids)"
              and all(e["status"] == "active" for e in answer_keys(tmp)["keys"].values()),
              "no device label: an unreachable store changes nothing")
        OVERRIDE_DEVICE_STATE = lambda label, now: states.get(label, "unknown")
        states["laptop-eye"] = "revoked"
        put(k_path, {"keys": {k1: dict(e1, label="laptop-eye")}})
        check(answer_keys(tmp)["status"] == "empty: no valid active key"
              and answering_refusal(tmp)[1]["code"] == "answering_not_configured",
              "the only key, refused for its device, closes /respond")
        def never(label, now):
            raise AssertionError("the device store was asked about an unlabelled key")
        OVERRIDE_DEVICE_STATE = never
        put(k_path, {"keys": {k1: e1}})
        check(answer_keys(tmp)["status"] == "ok (1 kid)", "unlabelled keys never ask the device store")
        OVERRIDE_DEVICE_STATE = None
        # remove_labelled: brainstem removes the entry as the file's owner, atomically
        put(k_path, {"keys": {k1: dict(e1, label="laptop-eye"), k2: e2},
                     "keys_url": "https://overview.example/.well-known/k.json"})
        check(remove_labelled("laptop-eye", tmp) == [k1], "the labelled entry goes")
        with open(k_path, encoding="utf-8") as f:
            doc = json.load(f)
        check(set(doc["keys"]) == {k2} and doc["keys"][k2] == e2
              and doc["keys_url"] == "https://overview.example/.well-known/k.json", doc)
        check(os.name == "nt" or stat.S_IMODE(os.stat(k_path).st_mode) == 0o600, "still owner-only")
        check(answer_keys(tmp)["keys"] == {k2: e2}, "a running reader sees the rewrite")
        check(remove_labelled("laptop-eye", tmp) == [], "idempotent: nothing left to remove")
        check(remove_labelled("tablet-eye", tmp) == [], "no entry carries that label")
        for bad in ("", "Laptop Eye", None, "x" * 41):
            try:
                remove_labelled(bad, tmp)
                check(False, "a bad label is refused: %r" % (bad,))
            except ValueError:
                check(True, "refused")
        if os.name != "nt":
            put(k_path, {"keys": {k1: dict(e1, label="laptop-eye")}}, mode=0o664)
            before = _stat_key(k_path)
            try:
                remove_labelled("laptop-eye", tmp)
                check(False, "an unsafe file is not rewritten")
            except ValueError:
                check(_stat_key(k_path) == before, "and nothing was written")
        os.unlink(k_path)
        check(remove_labelled("laptop-eye", tmp) == [], "absent: nothing to remove")
        check(not [n for n in os.listdir(tmp) if n.startswith(".tmp-answer-keys-")], "no temp file left")
        OVERRIDE_OPERATOR = {"name": "x", "board_login": "y", "overview_actor": "z"}
        OVERRIDE_KEYS = {"keys": {k2: e2}, "keys_url": None}
        check(resolver(tmp) == "board:y" and answer_keys(tmp)["keys"] == {k2: e2}, "overrides")
    finally:
        OVERRIDE_OPERATOR, OVERRIDE_KEYS = saved
        OVERRIDE_DEVICE_STATE = None
        globals()["_say"] = real_say
        shutil.rmtree(tmp, ignore_errors=True)
        for p in list(_cache):
            if p.startswith(tmp + os.sep):
                _cache.pop(p, None)
    return n[0]


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        print("selftest ok — %d checks" % selftest())
        sys.exit(0)
    sys.exit(2)
