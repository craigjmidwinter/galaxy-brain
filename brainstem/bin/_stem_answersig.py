"""N5: verify that a board answer was signed by Overview's answer-signing key.

The bytes are Overview's `docs/wire/ANSWER-SIGNING.md` at a8cc253 (Bosun's
REVIEW-N5 F3, F6, F8). This module is pure: it reads no file, no network and
no bus. stemd and stem-ask call it; nothing here decides what a failure does.

    message = UTF-8("midwinter.ask-answer.v1\\n") || UTF-8(JCS(object))
    sig     = Ed25519(key, message), base64url, 64 bytes

TRUST comes from the operator's `answer-keys.json` (read by _stem_operator,
never here): every call that verifies takes the pin as `keys`, and the
operator's identity as `for_` and `resolver`. There is no key, resolver or URL
in this source any more. The `keys_url` document Overview serves is only ever
COMPARED with the pin (F6).
"""
import base64
import hashlib
import json
import re

DOMAIN = b"midwinter.ask-answer.v1\n"

# The pin is operator config: $CC_COCKPIT_STATE/answer-keys.json (F6, and the
# operator-identity design). A kid is the first 16 hex of sha256 over the raw
# 32-byte key. status "revoked" fails closed exactly like an unknown kid.
# Rotation adds the new kid to the file first and keeps the old one for 7 days
# (Overview's runbook). The resolver is "board:<board_login>" from operator.json.
CLASS_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}\Z")
KID_RE = re.compile(r"[0-9a-f]{16}\Z")
# The feed-item fields ask_sha256 covers, each only when the item has it.
ASK_FIELDS = ("id", "kind", "store", "project", "text", "opened", "options", "image",
              "option_images", "spec", "default", "for", "class")
SAFE_INT = 2 ** 53 - 1
MAX_DEPTH = 32                     # server/jcs.js: a value at depth > 32 is refused


class JCSError(ValueError):
    """The value is outside the integer-only JCS subset Overview signs."""


# --- the wire, as Overview holds it ------------------------------------------

def as_js(value, _depth=0):
    """`value` as JavaScript's JSON.parse would hand it to Overview (Daisy's R-3).

    Overview hashes the feed item AFTER JSON.parse, where 1.0 is the number 1:
    an integral float is an integer there, so it is one here. Any other float
    stays a float and JCS refuses it on both sides. bool is never a number."""
    if _depth > MAX_DEPTH:             # checked on EVERY value, as canon() does (Daisy D-1)
        raise JCSError("nested deeper than %d" % MAX_DEPTH)
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise JCSError("NaN or Infinity")
        return int(value) if value.is_integer() and abs(value) <= SAFE_INT else value
    if isinstance(value, (list, tuple)):
        return [as_js(v, _depth + 1) for v in value]
    if isinstance(value, dict):
        return {k: as_js(v, _depth + 1) for k, v in value.items()}
    raise JCSError("not a JSON value: %s" % type(value).__name__)


def jcs(value, _depth=0):
    """RFC 8785, the integer-only subset of Overview's server/jcs.js, as str.

    Keys sort by UTF-16 code units. Strings escape as JSON.stringify does,
    which is json.dumps(ensure_ascii=False). Refused: a float, an unsafe
    integer, a lone surrogate, a non-str key, anything that is not JSON, and
    any value deeper than MAX_DEPTH (jcs.js: `if (depth > 32) throw` first)."""
    if _depth > MAX_DEPTH:
        raise JCSError("nested deeper than %d" % MAX_DEPTH)
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        if abs(value) > SAFE_INT:
            raise JCSError("integer outside the safe range")
        return str(value)
    if isinstance(value, float):
        raise JCSError("a float is outside the signed subset")
    if isinstance(value, str):
        _no_lone_surrogate(value)
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(jcs(v, _depth + 1) for v in value) + "]"
    if isinstance(value, dict):
        for k in value:
            if not isinstance(k, str):
                raise JCSError("a non-string key")
            _no_lone_surrogate(k)
        keys = sorted(value, key=lambda k: k.encode("utf-16-be"))
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + jcs(value[k], _depth + 1)
                              for k in keys) + "}"
    raise JCSError("not a JSON value: %s" % type(value).__name__)


def _no_lone_surrogate(s):
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        raise JCSError("a lone surrogate")


def ask_sha256(item):
    """hex sha256 of JCS(the ASK_FIELDS subset of the PUBLIC feed item).

    `item` is what GET /api/requests serves, i.e. _stem_request.public_item().
    It goes through as_js() first, because Overview hashes its JSON.parse'd
    copy. Raises JCSError where Overview would show no form at all."""
    pub = as_js(item)
    sub = {k: pub[k] for k in ASK_FIELDS if k in pub}
    return hashlib.sha256(jcs(sub).encode("utf-8")).hexdigest()


# --- the signed object --------------------------------------------------------

#: The two outcomes a signed answer object can carry. "dismissed" is the card's
#: reserved final option, "Dismiss / not needed" (_stem.DISMISS_LABEL): it is
#: signed with NO choice, verb or text, so a signature over a dismissal can never
#: be read as an answer, and an "answered" signature never as a dismissal.
OUTCOME_ANSWERED, OUTCOME_DISMISSED = "answered", "dismissed"


def answer_object(kid, item, *, ask_hash, answered_at, seq, for_, resolver, choice=None,
                  decision=None, text=None, dismiss=False):
    """The F3 object for one answer to the public feed item `item`.

    `for_` is the operator's name and `resolver` "board:<board_login>", both
    from operator.json: Overview signs the same two values.

    `choice` is the option INDEX stemd validates; the signed field is the
    option's own string (the option key). `decision` signs as `verb`. `text`
    signs as given; Overview trims the outer whitespace before it signs.
    `dismiss=True` is the reserved "Dismiss / not needed" option: `outcome` is
    "dismissed" and the object carries no choice, verb or text."""
    cls = item.get("class")
    obj = {"v": 1, "typ": "ask-answer", "kid": kid, "id": item["id"], "ask_sha256": ask_hash,
           "for": for_, "class": cls if isinstance(cls, str) and CLASS_RE.match(cls)
           else "unclassified",
           "outcome": OUTCOME_DISMISSED if dismiss is True else OUTCOME_ANSWERED,
           "resolver": resolver, "answered_at": answered_at, "seq": seq}
    if dismiss is True:
        return obj
    if choice is not None:
        obj["choice"] = _option_key(item["options"][choice])
    if decision is not None:
        obj["verb"] = decision
    if text is not None:
        obj["text"] = text
    return obj


def _option_key(opt):
    """Overview's optionKey: the option's own string, or a string `key` member.
    An empty or non-string key is refused, as Overview refuses it (Bosun N1)."""
    key = opt.get("key") if isinstance(opt, dict) else opt
    if not isinstance(key, str) or not key:
        raise JCSError("an option with no usable key")
    return key


def message(obj):
    return DOMAIN + jcs(obj).encode("utf-8")


# --- Ed25519 verification, strict (F8) ---------------------------------------
# The checks before the curve maths are the same whichever backend runs, so
# the two cannot disagree on what "strict" means: S < L, R and A canonically
# encoded, A not of small order. Then `cryptography` if it imports, else the
# stdlib RFC 8032 §5.1.7 equation below (cofactorless, as OpenSSL does).

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)
_BY = 4 * pow(5, _P - 2, _P) % _P


def _recover_x(y, sign):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P:
        return None
    if x & 1 != sign:
        x = _P - x
    return x


def _decode_point(b):
    """Extended coordinates of a canonically encoded point, else None."""
    if len(b) != 32:
        return None
    n = int.from_bytes(b, "little")
    sign, y = n >> 255, n & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def _add(p, q):
    a = (p[1] - p[0]) * (q[1] - q[0]) % _P
    b = (p[1] + p[0]) * (q[1] + q[0]) % _P
    c = 2 * p[3] * q[3] * _D % _P
    d = 2 * p[2] * q[2] % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(s, p):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _equal(p, q):
    return ((p[0] * q[2] - q[0] * p[2]) % _P == 0
            and (p[1] * q[2] - q[1] * p[2]) % _P == 0)


_IDENTITY = (0, 1, 1, 0)
_B = (_recover_x(_BY, 0), _BY, 1, _recover_x(_BY, 0) * _BY % _P)


def _strict_precheck(pub, sig):
    """None when the encodings pass the strict rules, else the reason."""
    if len(pub) != 32 or len(sig) != 64:
        return "length"
    if int.from_bytes(sig[32:], "little") >= _L:
        return "S not below L"
    a = _decode_point(pub)
    if a is None:
        return "non-canonical A"
    if _decode_point(sig[:32]) is None:
        return "non-canonical R"
    if _equal(_mul(8, a), _IDENTITY):
        return "small-order A"
    return None


def _verify_stdlib(pub, msg, sig):
    a, r = _decode_point(pub), _decode_point(sig[:32])
    s = int.from_bytes(sig[32:], "little")
    h = int.from_bytes(hashlib.sha512(sig[:32] + pub + msg).digest(), "little") % _L
    return _equal(_mul(s, _B), _add(r, _mul(h, a)))


def _verify_cryptography(pub, msg, sig):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(sig, msg)
        return True
    except InvalidSignature:
        return False


def backend():
    try:
        import cryptography.hazmat.primitives.asymmetric.ed25519  # noqa: F401
        return "cryptography"
    except ImportError:
        return "stdlib"


def ed25519_verify(pub, msg, sig, use=None):
    """True only for a valid signature that also passes the strict prechecks."""
    if _strict_precheck(pub, sig) is not None:
        return False
    if (use or backend()) == "cryptography":
        return _verify_cryptography(pub, msg, sig)
    return _verify_stdlib(pub, msg, sig)


def b64url_decode(s):
    """Unpadded base64url only, canonical: anything else is None."""
    if not isinstance(s, str) or not re.match(r"[A-Za-z0-9_-]*\Z", s) or len(s) % 4 == 1:
        return None
    raw = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    return raw if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") == s else None


def kid_of(pub_raw):
    return hashlib.sha256(pub_raw).hexdigest()[:16]


def pub_ok(pub_raw):
    """A 32-byte key that is canonically encoded and not of small order: what a
    pinned key must be (the strict rules of F8, applied when the pin is loaded)."""
    if not isinstance(pub_raw, (bytes, bytearray)) or len(pub_raw) != 32:
        return False
    a = _decode_point(bytes(pub_raw))
    return a is not None and not _equal(_mul(8, a), _IDENTITY)


# --- the one call a consumer makes -------------------------------------------

def verify_answer(item, attest, *, answered_at, seq, choice=None, decision=None, text=None,
                  dismiss=False, keys=None, for_=None, resolver=None, use=None, now=None):
    """(True, kid) or (False, reason) for one signed board answer.

    `dismiss=True` checks a signed DISMISSAL (outcome "dismissed", the card's
    reserved option) instead of an answer; it counts as the one answer field.

    `keys` is the pin ({kid: entry}, from answer-keys.json); None trusts
    nothing. `for_` and `resolver` are the operator's name and resolver (from
    operator.json); without both nothing verifies.

    `item` is the PUBLIC feed item as GET /api/requests served it; ask_sha256
    is recomputed from it here, never taken from the sender. `attest` is
    {alg, kid, sig}. Exactly one of choice / decision / text. A reason is a
    fixed phrase: it never echoes the body, and no input raises (Bosun N2).

    A pinned kid is trusted while its status is "active", or "verify-only"
    with `now` before its integer `not_after` (a rotation's 7-day tail)."""
    try:
        if not (isinstance(for_, str) and for_ and isinstance(resolver, str) and resolver):
            return False, "the operator is not configured"
        return _verify_answer(item, attest, answered_at, seq, choice, decision, text,
                              {} if keys is None else keys, for_, resolver, use, now, dismiss)
    except Exception:                  # a malformed input is a reject, never a crash
        return False, "the answer cannot be checked"


def _trusted(entry, now):
    if not isinstance(entry, dict):
        return False
    if entry.get("status") == "active":
        return True
    end = entry.get("not_after")
    if entry.get("status") == "verify-only" and type(end) is int:
        import time
        return (time.time() if now is None else now) < end
    return False


def _verify_answer(item, attest, answered_at, seq, choice, decision, text, keys, for_, resolver,
                   use, now, dismiss=False):
    if not isinstance(item, dict):
        return False, "the ask cannot be hashed"
    if dismiss not in (True, False):
        return False, "exactly one of choice, decision, text, dismiss"
    if sum(x is not None for x in (choice, decision, text)) + (dismiss is True) != 1:
        return False, ("exactly one of choice, decision, text, dismiss" if dismiss is True
                       else "exactly one of choice, decision, text")
    if not isinstance(attest, dict) or attest.get("alg") != "ed25519":
        return False, "no ed25519 attest"
    kid = attest.get("kid")
    if not isinstance(kid, str) or not KID_RE.match(kid):
        return False, "bad kid"
    entry = keys.get(kid)
    if not _trusted(entry, now):
        return False, "kid not pinned"
    pub = b64url_decode(entry.get("pub"))
    sig = b64url_decode(attest.get("sig"))
    if pub is None or len(pub) != 32 or kid_of(pub) != kid:
        return False, "pin is malformed"
    if sig is None or len(sig) != 64:
        return False, "bad sig encoding"
    for n in (answered_at, seq):
        if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= SAFE_INT:
            return False, "answered_at and seq must be integers"
    if choice is not None:
        # The index the caller recorded, checked as stemd's route checks it
        # (Daisy's P-1): Python would read -1 or True as an option too.
        opts = item.get("options")
        if (type(choice) is not int or not isinstance(opts, list)
                or not 0 <= choice < len(opts)):
            return False, "choice is not an option index"
    try:
        obj = answer_object(kid, item, ask_hash=ask_sha256(item), answered_at=answered_at,
                            seq=seq, for_=for_, resolver=resolver, choice=choice,
                            decision=decision, text=text, dismiss=dismiss is True)
        msg = message(obj)
    except (JCSError, KeyError, IndexError, TypeError, RecursionError):
        return False, "the ask cannot be hashed"
    if not ed25519_verify(pub, msg, sig, use=use):
        return False, "signature does not verify"
    return True, kid


DEVICE_ALG = "webauthn-es256"


#: The silent device key's envelope (_stem_eyewrite.DEVICE_ALG). It never verifies as an approval, by any route.
SILENT_ALG = "device-es256"


def is_silent_attest(attest):
    return isinstance(attest, dict) and attest.get("alg") == SILENT_ALG


def is_device_attest(attest):
    """True for the eye door's attest form: a WebAuthn ES256 assertion envelope
    {alg: "webauthn-es256", kid, authenticatorData, clientDataJSON, signature}
    (_stem_eyewrite). It never verifies through verify_answer (no ed25519 attest)."""
    return isinstance(attest, dict) and attest.get("alg") == DEVICE_ALG


def verify_device_answer(item, payload, kw, keys, use=None):
    """(True, kid) or (False, reason) for an answer line whose attest is a device's WebAuthn
    assertion: the challenge is sha256(JCS(the eye answer object)) rebuilt from the PUBLIC feed
    item `item`, checked against `keys` (answer-keys.json's es256 entries). No domain prefix: the
    object carries its own `domain` field (_stem_eyewrite.ANSWER_DOMAIN). `kw` is exactly one of
    choice / decision / text, as verify_answer takes them."""
    try:
        import _stem_eyewrite as EW
        return EW.verify_recorded(item, payload, kw, keys, use=use)
    except Exception:                  # noqa: BLE001 - a malformed line is a reject, never a crash
        return False, "the answer cannot be checked"


def pin_matches(wellknown, keys):
    """[] when the well-known document lists exactly the pinned ACTIVE keys,
    else the list of differences, as kids and fixed phrases (the daily check).
    The document is never a source of trust: this only compares.

    A "verify-only" kid (a rotation's tail) is not expected: its absence is no
    alarm (Bosun N3). Served, it is one, because v1 Overview serves only the
    key it signs with (Daisy D-2)."""
    want = {k: v["pub"] for k, v in keys.items() if v.get("status") == "active"}
    got, out = {}, []
    listed = wellknown.get("keys") if isinstance(wellknown, dict) else None
    if not isinstance(listed, list):
        return ["the document has no keys list"]
    for k in listed:
        if (isinstance(k, dict) and k.get("alg") == "ed25519" and isinstance(k.get("kid"), str)
                and KID_RE.match(k["kid"])):
            if k["kid"] in got:
                out.append("%s is served twice" % k["kid"])      # Bosun N4
            got[k["kid"]] = k.get("pub")
        else:
            out.append("a malformed key entry")
    tail = {k for k, v in keys.items() if isinstance(v, dict) and v.get("status") == "verify-only"}
    for kid in sorted(set(want) | set(got)):
        if kid in tail and kid not in want:
            # v1 Overview serves only the key it signs with, so a served tail
            # key means it is still signing with it (Daisy D-2).
            out.append("%s is served but verify-only" % kid if got[kid] == keys[kid].get("pub")
                       else "%s is served with a different key" % kid)
            continue
        if kid not in got:
            out.append("%s is pinned but not served" % kid)
        elif kid not in want:
            out.append("%s is served but %s" % (kid, "revoked" if kid in keys else "not pinned"))
        elif got[kid] != want[kid]:
            out.append("%s is served with a different key" % kid)
    return out


# --- the daily comparison (F6): what Overview serves, against the pin ---------

# The URL is answer-keys.json's `keys_url` (operator config); absent, no check.
WELLKNOWN_MAX = 65536


WELLKNOWN_TOTAL_S = 15


def _opener():
    """The opener every fetch uses: TLS verified, no redirect ever followed."""
    import ssl
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None                  # a 3xx is an HTTPError, not a second fetch

    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()), _NoRedirect)


def _read_capped(resp, deadline, cap=WELLKNOWN_MAX, clock=None):
    """The body, read in chunks against a WALL-CLOCK deadline and a size cap
    (Bosun's K1: a socket timeout is per read, so a byte every few seconds
    kept one read alive for minutes)."""
    import time
    clock = clock or time.monotonic
    chunks, n = [], 0
    while True:
        if clock() > deadline:
            raise TimeoutError("past the total deadline")
        b = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
        if not b:
            return b"".join(chunks)
        n += len(b)
        if n > cap:
            raise ValueError("over %d bytes" % cap)
        chunks.append(b)


def _fetch(url, timeout, total):
    import time
    import urllib.request
    deadline = time.monotonic() + total
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": "brainstem-key-check"})
    with _opener().open(req, timeout=timeout) as r:
        if r.status != 200:
            raise ValueError("status %d" % r.status)
        raw = _read_capped(r, deadline)
    return json.loads(raw.decode("utf-8"))


def fetch_wellknown(url, timeout=10, total=WELLKNOWN_TOTAL_S):
    """The served key document, parsed, or an exception. https only, no
    redirect followed, no token and no body sent, at most 64 KiB read, and
    the body read against `total` seconds of wall clock. What comes back is
    only ever compared with the pin (pin_matches), never trusted: a consumer
    never adds a key it learned here. DNS and the connect are bounded by the
    caller: stem-sweep runs this in a child process under a hard timeout."""
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError("not https")
    return _fetch(url, timeout, total)


# --- encoders (no key; the test signer lives in _stem_answersig_testkit) ------

def _encode_point(p):
    zi = pow(p[2], _P - 2, _P)
    x, y = p[0] * zi % _P, p[1] * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


# --- selftest (run by stem-request --selftest) --------------------------------

# RFC 8032 section 7.1, TESTs 1-3: (pub, msg, sig), hex. Public test data.
RFC8032 = (
    ("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    ("fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
     "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
)

# Daisy's R-3 vector: a NESTED spec with integral floats, as stemd's Python
# holds them. Overview's JSON.parse makes 600.0 and -0.0 the integers 600 and
# 0, so the canonical bytes are written out by hand here, not by jcs().
R3_ITEM = {"id": "20261126-def456", "kind": "live-control", "store": "ask", "project": "demo",
           "text": "drive it?", "opened": "2026-11-26T09:00:00Z", "version": "0123456789abcdef",
           "by": "conductor",
           "spec": {"target": "farm-c", "limits": {"max_secs": 600.0,
                                                 "steps": [1.0, {"b": -0.0, "a": "é"}]}}}
R3_CANONICAL = ('{"id":"20261126-def456","kind":"live-control","opened":"2026-11-26T09:00:00Z",'
                '"project":"demo","spec":{"limits":{"max_secs":600,"steps":[1,{"a":"é","b":0}]},'
                '"target":"farm-c"},"store":"ask","text":"drive it?"}')


def selftest(vectors_path):
    """Asserts; returns the number of checks. Needs no network and no state."""
    n = [0]

    def check(cond, what):
        n[0] += 1
        assert cond, what

    with open(vectors_path, encoding="utf-8") as f:
        vec = json.load(f)
    backends = ["stdlib"] + (["cryptography"] if backend() == "cryptography" else [])

    # 1. the shared Overview vectors: JCS, ask_sha256, kid, every signature
    for v in vec["jcs"]:
        check(jcs(v["input"]) == v["canonical"], "jcs canonical")
        check(jcs(v["input"]).encode("utf-8").hex() == v["canonical_hex"], "jcs bytes")
    a = vec["ask_sha256"]
    check(ask_sha256(a["item"]) == a["sha256"], "ask_sha256 vector")
    check(jcs({k: a["item"][k] for k in ASK_FIELDS if k in a["item"]}) == a["canonical"],
          "the subset leaves out version and priority")
    key = vec["key"]
    tpub = bytes.fromhex(key["pub_hex"])
    check(key["test_only"] is True and kid_of(tpub) == key["kid"] and b64url_decode(key["pub"]) == tpub,
          "test key kid")
    # A stand-in pin for the checks that need one that is NOT the test key: the
    # public RFC 8032 TEST 3 key. No real pin is in this source any more.
    pk = bytes.fromhex(RFC8032[2][0])
    PIN = {kid_of(pk): {"alg": "ed25519", "status": "active", "pub": _b64url(pk)}}
    check(key["kid"] not in PIN, "the stand-in pin is not the test key")
    # The operator the vectors were signed for, passed explicitly as for_/resolver.
    o0 = vec["signatures"][0]["object"]
    OP = {"for_": o0["for"], "resolver": o0["resolver"]}
    tkeys = {key["kid"]: {"alg": "ed25519", "status": "active", "pub": key["pub"]}}
    import _stem_answersig_testkit as TK     # selftest only: never a runtime import
    seed = bytes.fromhex(key["seed_hex"])
    check(TK.test_pin(seed) == tkeys, "the test signer's pin is the vectors' key")
    for s in vec["signatures"]:
        msg, sig = message(s["object"]), b64url_decode(s["sig"])
        check(TK.test_sign(seed, msg) == sig, "the test signer reproduces " + s["name"])
        check(msg.hex() == s["message_hex"], "message bytes: " + s["name"])
        for b in backends:
            check(ed25519_verify(tpub, msg, sig, use=b), "%s verifies on %s" % (s["name"], b))
            check(not ed25519_verify(tpub, msg + b"x", sig, use=b), "tampered on " + b)
        o = s["object"]
        kw = {}
        if "choice" in o:
            kw["choice"] = a["item"]["options"].index(o["choice"])
        if "verb" in o:
            kw["decision"] = o["verb"]
        if "text" in o:
            kw["text"] = o["text"]
        att = {"alg": "ed25519", "kid": o["kid"], "sig": s["sig"]}
        for b in backends:
            ok = verify_answer(a["item"], att, answered_at=o["answered_at"], seq=o["seq"],
                               keys=tkeys, use=b, **dict(kw, **OP))
            check(ok == (True, key["kid"]), "rebuilt from the item: %s %r" % (s["name"], ok))
            bad = verify_answer(a["item"], att, answered_at=o["answered_at"], seq=o["seq"] + 1,
                                keys=tkeys, use=b, **dict(kw, **OP))
            check(bad == (False, "signature does not verify"), "another seq fails")
        if "choice" in kw:
            other = verify_answer(a["item"], att, answered_at=o["answered_at"], seq=o["seq"],
                                  keys=tkeys, choice=1 - kw["choice"], **OP)
            check(other[0] is False, "the other option fails")
            changed = dict(a["item"], text="Which wallet, really?")
            check(verify_answer(changed, att, answered_at=o["answered_at"], seq=o["seq"],
                                keys=tkeys, **dict(kw, **OP))[0] is False, "a changed ask text fails")
            att0 = att

    # 2. RFC 8032 §7.1 on every backend
    for pub, m, sig in RFC8032:
        for b in backends:
            check(ed25519_verify(bytes.fromhex(pub), bytes.fromhex(m), bytes.fromhex(sig), use=b),
                  "RFC 8032 vector on " + b)

    # 3. strict rejects, the same on every backend (F8)
    pub1, sig1 = bytes.fromhex(RFC8032[0][0]), bytes.fromhex(RFC8032[0][2])
    s_plus_l = sig1[:32] + (int.from_bytes(sig1[32:], "little") + _L).to_bytes(32, "little")
    non_canon_r = (_P + 1).to_bytes(32, "little")         # y = p + 1: y >= p
    small = (1).to_bytes(32, "little")                    # the identity point, order 1
    order4 = (0).to_bytes(32, "little")                   # (x=0... y=0): sqrt(-1) case, order 4
    for b in backends:
        check(not ed25519_verify(pub1, b"", s_plus_l, use=b), "S >= L refused on " + b)
        check(not ed25519_verify(pub1, b"", non_canon_r + sig1[32:], use=b), "non-canonical R on " + b)
        check(not ed25519_verify(small, b"", sig1, use=b), "small-order A on " + b)
        check(not ed25519_verify(order4, b"", sig1, use=b), "order-4 A on " + b)
        check(not ed25519_verify(pub1[:31], b"", sig1, use=b), "short key on " + b)
    check(_strict_precheck(pub1, s_plus_l) == "S not below L", "reason S")
    check(_strict_precheck(small, sig1) == "small-order A", "reason small order")
    check(_strict_precheck((_P).to_bytes(32, "little"), sig1) == "non-canonical A", "y = p")
    check(b64url_decode(vec["key"]["pub"] + "=") is None, "padded base64url refused")
    check(b64url_decode("ab+/") is None and b64url_decode("A") is None, "non-url base64 refused")

    # 4. R-3: the hashed dict is the served one, through JSON.parse semantics
    want = hashlib.sha256(R3_CANONICAL.encode("utf-8")).hexdigest()
    check(ask_sha256(R3_ITEM) == want, "R-3 nested spec, integral floats hash as integers")
    wire = json.loads(json.dumps(R3_ITEM))
    check(isinstance(wire["spec"]["limits"]["max_secs"], float), "Python keeps 600.0 a float")
    check(ask_sha256(wire) == want, "the same over the wire copy")
    try:
        jcs(wire["spec"])
        check(False, "raw jcs must refuse a float")
    except JCSError:
        check(True, "raw jcs refuses a float")
    frac = json.loads(json.dumps(R3_ITEM))
    frac["spec"]["limits"]["max_secs"] = 1.5
    for bad in (frac, dict(R3_ITEM, spec={"x": 2.0 ** 60}), dict(R3_ITEM, text="\ud800"),
                dict(R3_ITEM, spec={"x": float("nan")})):
        try:
            ask_sha256(bad)
            check(False, "must refuse %r" % bad.get("spec"))
        except JCSError:
            check(True, "refused, as Overview shows no form")
    check(jcs({"": 1, "\U0001f600": 2}) == '{"\U0001f600":2,"":1}',
          "UTF-16 order, not code point order")
    check(jcs([True, False, None, 0, -1]) == "[true,false,null,0,-1]", "literals")

    # 5. what verify_answer refuses, by fixed phrase only
    o = vec["signatures"][0]["object"]
    base = dict(answered_at=o["answered_at"], seq=o["seq"], choice=1, keys=tkeys, **OP)
    check(verify_answer(a["item"], att0, **base) == (True, key["kid"]), "the base answer verifies")
    # the operator is config too: without it nothing verifies; another one's resolver or name fails
    for miss in ({"for_": None}, {"resolver": None}, {"for_": ""}, {"resolver": 7}):
        check(verify_answer(a["item"], att0, **dict(base, **miss)) ==
              (False, "the operator is not configured"), "no operator %r" % (miss,))
    check(verify_answer(a["item"], att0, **dict(base, resolver="board:someone-else"))
          == (False, "signature does not verify"), "another resolver is not what was signed")
    check(verify_answer(a["item"], att0, **dict(base, for_="someone-else"))
          == (False, "signature does not verify"), "another operator name is not what was signed")
    check(verify_answer(a["item"], None, **base) == (False, "no ed25519 attest"), "no attest")
    check(verify_answer(a["item"], dict(att0, alg="rsa"), **base)[1] == "no ed25519 attest", "alg")
    check(verify_answer(a["item"], dict(att0, kid="A05BBDD705BA3500"), **base)[1] == "bad kid", "kid shape")
    check(verify_answer(a["item"], dict(att0, kid="0" * 16), **base)[1] == "kid not pinned", "unknown kid")
    revoked = {key["kid"]: dict(tkeys[key["kid"]], status="revoked")}
    check(verify_answer(a["item"], att0, **dict(base, keys=revoked))[1] == "kid not pinned", "revoked")
    other_pub = base64.urlsafe_b64encode(bytes.fromhex(RFC8032[1][0])).rstrip(b"=").decode("ascii")
    lying = {key["kid"]: dict(tkeys[key["kid"]], pub=other_pub)}       # a real 32-byte key
    check(verify_answer(a["item"], att0, **dict(base, keys=lying))[1] == "pin is malformed",
          "a pin whose pub does not hash to its kid")
    check(verify_answer(a["item"], dict(att0, sig=att0["sig"][:-2]), **base)[1] == "bad sig encoding", "sig")
    check(verify_answer(a["item"], att0, **dict(base, seq=True))[1]
          == "answered_at and seq must be integers", "bool seq")
    for c in (7, 2, -1, True, False, 1.0, "1"):
        check(verify_answer(a["item"], att0, **dict(base, choice=c))[1] == "choice is not an option index",
              "choice %r refused (P-1)" % (c,))
    check(verify_answer(dict(a["item"], options="AB"), att0, **base)[1] == "choice is not an option index",
          "options that are not a list")
    check(verify_answer(a["item"], att0, **dict(base, keys=None))[1] == "kid not pinned",
          "no pin trusts nothing")
    check(verify_answer(a["item"], att0, **dict(base, keys=PIN))[1] == "kid not pinned",
          "another pin does not trust the test key")

    # 5b. Bosun's N1-N4 and T1 on ad8210d
    deep = {"x": 1}
    for _ in range(40):
        deep = {"d": deep}
    check(verify_answer(dict(a["item"], spec=deep), att0, **base) == (False, "the ask cannot be hashed"),
          "a 40-deep spec is a reject, not a RecursionError (N2)")
    deeper = [1]
    for _ in range(5000):
        deeper = [deeper]
    check(verify_answer(dict(a["item"], spec={"x": deeper}), att0, **base)[0] is False, "5000 deep")
    for junk in ("item", ["x"], 7, None):
        check(verify_answer(junk, att0, **base) == (False, "the ask cannot be hashed"),
              "a non-dict item %r (N2)" % (junk,))
    def nest(v, n):
        for _ in range(n):
            v = [v]
        return v
    for fn in (jcs, as_js):                   # jcs.js: depth > 32 refused, on every value (D-1)
        for leaf in (1, [], {}):
            try:
                fn(nest(leaf, 32))
                check(True, "%s accepts %r at depth 32" % (fn.__name__, leaf))
            except JCSError:
                check(False, "%s must accept %r at depth 32" % (fn.__name__, leaf))
            try:
                fn(nest(leaf, 33))
                check(False, "%s must refuse %r at depth 33" % (fn.__name__, leaf))
            except JCSError:
                check(True, "%s refuses %r at depth 33" % (fn.__name__, leaf))
    for fn in (jcs, as_js):                   # each layer caps depth on its own
        try:
            fn(deep)
            check(False, fn.__name__ + " must cap depth")
        except JCSError:
            check(True, fn.__name__ + " caps depth at %d" % MAX_DEPTH)
    nb = dict(base)
    nb.pop("choice")
    check(verify_answer(a["item"], att0, **nb)[1] == "exactly one of choice, decision, text",
          "no answer field (P1)")
    check(verify_answer(a["item"], att0, **dict(base, text="x"))[1]
          == "exactly one of choice, decision, text", "two answer fields")
    for opts in (["Wallet A", ""], ["Wallet A", 5], ["Wallet A", {"key": ""}]):
        check(verify_answer(dict(a["item"], options=opts), att0, **base) == (False, "the ask cannot be hashed"),
              "option key %r refused (N1)" % (opts[1],))
    check(_option_key({"key": "Wallet B"}) == "Wallet B", "a string key member")
    tail = {key["kid"]: dict(tkeys[key["kid"]], status="verify-only", not_after=2000000000)}
    check(verify_answer(a["item"], att0, **dict(base, keys=tail, now=1999999999)) == (True, key["kid"]),
          "verify-only before not_after (N3)")
    check(verify_answer(a["item"], att0, **dict(base, keys=tail, now=2000000000))[1] == "kid not pinned",
          "verify-only at not_after")
    for bad_end in (None, "2000000000", 2e9, True):
        t2 = {key["kid"]: dict(tail[key["kid"]], not_after=bad_end)}
        check(verify_answer(a["item"], att0, **dict(base, keys=t2, now=0))[1] == "kid not pinned",
              "not_after %r is not a date" % (bad_end,))
    live = dict(tail)
    live.update(PIN)
    k0 = sorted(PIN)[0]
    one = {"keys": [{"kid": k0, "alg": "ed25519", "pub": PIN[k0]["pub"]}]}
    check(pin_matches(one, keys=live) == [], "a verify-only tail not served is no alarm (N3)")
    both = {"keys": one["keys"] + [{"kid": key["kid"], "alg": "ed25519", "pub": key["pub"]}]}
    check(pin_matches(both, keys=live) == ["%s is served but verify-only" % key["kid"]],
          "a served tail means Overview still signs with it (D-2)")
    swapped = {"keys": one["keys"] + [{"kid": key["kid"], "alg": "ed25519", "pub": PIN[k0]["pub"]}]}
    check(pin_matches(swapped, keys=live) == ["%s is served with a different key" % key["kid"]],
          "a tail served with another key")
    check(pin_matches({"keys": one["keys"] * 2}, PIN) == ["%s is served twice" % k0], "a duplicate kid (N4)")
    # T1: an identity-A forgery. R = s*B and A = identity satisfy the raw
    # equation for ANY message; only the strict precheck stops it.
    s_t = 0x1234567
    rp = _mul(s_t, _B)
    zi = pow(rp[2], _P - 2, _P)
    x_aff, y_aff = rp[0] * zi % _P, rp[1] * zi % _P
    r_enc = (y_aff | ((x_aff & 1) << 255)).to_bytes(32, "little")
    ident = (1).to_bytes(32, "little")
    forged = r_enc + s_t.to_bytes(32, "little")
    check(_verify_stdlib(ident, b"anything at all", forged), "the raw equation accepts it")
    for b in backends:
        check(not ed25519_verify(ident, b"anything at all", forged, use=b),
              "identity-A forgery refused on " + b + " (T1)")

    # 5c. card dismiss: the reserved option is signed as outcome "dismissed" with no
    # answer field. It verifies only as a dismissal; an answer's signature never
    # verifies as one, and a dismissal's never as an answer.
    dobj = answer_object(key["kid"], a["item"], ask_hash=ask_sha256(a["item"]),
                         answered_at=o["answered_at"], seq=o["seq"], dismiss=True, **OP)
    check(dobj["outcome"] == OUTCOME_DISMISSED and not {"choice", "verb", "text"} & set(dobj),
          "a dismissal signs no choice, verb or text")
    datt = {"alg": "ed25519", "kid": key["kid"], "sig": _b64url(TK.test_sign(seed, message(dobj)))}
    dbase = dict(answered_at=o["answered_at"], seq=o["seq"], keys=tkeys, **OP)
    check(verify_answer(a["item"], datt, dismiss=True, **dbase) == (True, key["kid"]),
          "a signed dismissal verifies as one")
    for kw in ({"choice": 0}, {"choice": 1}, {"decision": "approve"}, {"text": "yes"}):
        check(verify_answer(a["item"], datt, **dict(dbase, **kw))[0] is False,
              "a dismissal's signature is not an answer %r" % (kw,))
        check(verify_answer(a["item"], datt, dismiss=True, **dict(dbase, **kw))
              == (False, "exactly one of choice, decision, text, dismiss"),
              "a dismissal with an answer field %r" % (kw,))
    check(verify_answer(a["item"], att0, dismiss=True, **dict(dbase))[1] == "signature does not verify",
          "an answer's signature is not a dismissal")
    for bad in (1, "yes", None):
        check(verify_answer(a["item"], datt, dismiss=bad, **dbase)[0] is False,
              "dismiss %r is not True" % (bad,))
    check(verify_answer(dict(a["item"], id="20991231-ffffff"), datt, dismiss=True, **dbase)[0] is False,
          "a dismissal of another ask")

    # 6. the (stand-in) pin itself, and the daily comparison
    check(pub_ok(pk) and not pub_ok((1).to_bytes(32, "little")) and not pub_ok(pk[:31]),
          "pub_ok: the load-time strict check")
    for kid, e in PIN.items():
        raw = b64url_decode(e["pub"])
        check(e["alg"] == "ed25519" and raw is not None and len(raw) == 32 and kid_of(raw) == kid,
              "pinned kid %s is the hash of its key" % kid)
        check(_strict_precheck(raw, sig1) is None, "pinned key %s is canonical, not small order" % kid)
    served = {"keys": [{"kid": k, "alg": "ed25519", "pub": e["pub"]} for k, e in PIN.items()]}
    check(pin_matches(served, PIN) == [], "the served list equals the pin")
    check(pin_matches({"keys": served["keys"] + [{"kid": key["kid"], "alg": "ed25519", "pub": key["pub"]}]}, PIN)
          == ["%s is served but not pinned" % key["kid"]], "an extra served key")
    check(pin_matches({"keys": []}, PIN) == ["%s is pinned but not served" % k for k in sorted(PIN)],
          "a missing key")
    k0 = sorted(PIN)[0]
    check(pin_matches({"keys": [{"kid": k0, "alg": "ed25519", "pub": key["pub"]}]}, PIN)
          == ["%s is served with a different key" % k0], "a swapped key")
    check(pin_matches([], PIN) == ["the document has no keys list"], "not a document")
    check(pin_matches({"keys": [{"kid": key["kid"], "alg": "ed25519", "pub": key["pub"]}]}, keys=revoked)
          == ["%s is served but revoked" % key["kid"]], "a revoked kid still served (N-1)")
    return n[0]


if __name__ == "__main__":
    # `python3 -I _stem_answersig.py --fetch-wellknown URL`: stem-sweep's child
    # for the daily key check; URL is answer-keys.json's keys_url. The document
    # on stdout, or only the exception's type name on stderr.
    import sys
    if len(sys.argv) != 3 or sys.argv[1] != "--fetch-wellknown":
        sys.exit(2)
    try:
        _doc = fetch_wellknown(sys.argv[2])
    except Exception as _e:              # noqa: BLE001
        sys.stderr.write(type(_e).__name__ + "\n")
        sys.exit(1)
    sys.stdout.write(json.dumps(_doc))
    sys.exit(0)
