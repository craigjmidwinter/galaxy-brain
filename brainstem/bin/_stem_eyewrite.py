"""_stem_eyewrite: the eye's signed writes (eye plan SC-06 and SC-11; the eye-writes ruling, items 2 and 3).

WHAT THIS IS. The verifier for a WebAuthn ES256 (P-256) assertion made by an enrolled device key, and the
three writes it authorises: an answer (`POST /api/requests/<id>/respond`), an unlock that opens a send
window (`POST /api/eye/unlock`), and a send (`POST /api/send`). It serves no request and binds nothing:
the eye door's handler calls `eye_write_post(handler, path)` from its do_POST, and everything below that
is a pure function of (path, headers, body bytes, now) plus the state paths a `Writer` was built with.

WRITES ARE AUTHENTICATED BY THE SIGNATURE ALONE. The door has no device bearer. A write is accepted only
when it carries an assertion by a key enrolled in answer-keys.json as `alg: es256`, `assurance: click`,
status active, whose `label` names a device that holds eye-act in the eye device store (state
`live-act`), and the body's `device` equals that label exactly.

NOTHING LEAKS BEFORE A SIGNATURE VERIFIES (the security ruling's S-1). Every refusal made before the
assertion verified (a bad field, an unknown or other device's key, a stale ts, a seen nonce, an ask that
is missing, answered, changed or of a kind the eye may not answer) is 422 `bad_attest` over HTTP; its
closed code and reason are on the waking eye-act-refused line only. After verification the route's own
status and code stand (403, 409, 429, 400 with a queue code). Not covered, as they say nothing about
any state: 400/413/415 for a malformed request and 503 `starting` / `protected-list-unset`.

THE ASSERTION (docs/EYE-WRITES.md has the bytes). `{alg: "webauthn-es256", kid, authenticatorData,
clientDataJSON, signature}`, each base64url without padding. Checked, in order: the key (above); the
authenticator data is exactly 37 bytes, its rpIdHash is sha256(RP_ID), UP and UV are set and AT and ED are
not; clientDataJSON is a JSON object with type "webauthn.get", origin ORIGIN, no crossOrigin true, and a
challenge equal to sha256(JCS(the act object)); the signature is strict DER ECDSA P-256 over
authenticatorData || sha256(clientDataJSON); an envelope that names a `credentialId` names the enrolled one;
then the signCount; then the rate (MF-2): RATE_MAX VERIFIED signatures a minute per key, 429 and one
waking `answer-rate-exceeded` past it. A signature that fails never counts against its key: failures go
to one bucket every key shares (FAIL_MAX a minute; past it they are 429, one waking line a minute).
THE SIGNCOUNT: a key that has only ever reported 0 (a platform authenticator that does not count) is
accepted at 0 every time; once a key has reported a nonzero count, every later count must be strictly
above the last (never lower, equal or back to 0). It is persisted in SIGNCOUNT_FILE, so it never goes back
across a restart. Replay protection does NOT rest on it: answers are bound to the ask and answered once,
sends and unlocks carry a nonce and a ts.

THE ACT OBJECTS. Each carries its own `domain` byte constant, so a signature over one can never stand for
another (the challenge is a hash of the whole object):
  answer  {domain: ANSWER_DOMAIN, v, typ: "ask-answer", kid, device, id, ask_sha256, class, outcome,
           answered_at, seq, choice | verb | text}   (rebuilt by stemd from the open ask, never taken
           from the body; an ask is answered once). Only a `choose` or an `approve` ask (S-2): never
           free text, never a live-control grant, never a secret.
  unlock  {domain: UNLOCK_DOMAIN, v, verb: "unlock", device, host, nonce, ts, window_key}
  send    {domain: SEND_DOMAIN, v, verb: "send", device, session, host, text_sha256, collapse, nonce, ts}

THE SEND WINDOW, SERVER-SIDE (the security review's C13, S-6). An unlock is a presence assertion that also
names `window_key`, a fresh Ed25519 public key the eye holds in memory. Until min(now, ts + FUTURE_S) +
WINDOW_S (a hard 10 minutes from the Hello), a send to a session that is NOT protected may be signed by
that window key instead (`{alg: "window-ed25519", sig}` over the same 32-byte challenge), which needs no
prompt. A send to a PROTECTED session needs its own presence assertion every time. With no open window
every send needs a presence assertion. Windows live in memory only: a restart closes them.

WHAT AN EYE SEND TYPES (MF-1, S-10). The text, prefixed `[eye:<device>] `: a click's, never the operator's
typed words, and never a typed grant. A collapse key becomes `eye:<device>:<key>`, so it can only replace
the same device's own pending send.

PROTECTED (C14, MF-1). By name in code, casefolded: ALWAYS_PROTECTED (the coordinating session and the
security review's session) and C.CONDUCTOR_NAME; every session whose name ends with one of
PROTECTED_SUFFIXES; every session a pane with an @cc_role belongs to (the `roles` hook); the names in
$STEM_EYE_PROTECTED_SESSIONS (read once, at import, and REQUIRED: unset, every write is 503
`protected-list-unset` and door_may_start() is False); and the operator's personal list. The personal list
ABSENT protects nothing more; PRESENT but unreadable or untrusted protects EVERY target and writes one
waking `eye-protected-list` line per change of state, with a count and never a name (N-6).

REPLAY AND FRESHNESS FOR SENDS AND UNLOCKS (C12). `ts` must be within STALE_S in the past and FUTURE_S in
the future; a `nonce` is accepted once. The nonce cache is in memory and bounded (NONCE_MAX live nonces;
past that, nothing more is accepted until some expire: fail closed), so for NONCE_TTL_S after a Writer
starts every send and unlock is refused (503 `starting`): a signature made before a restart is stale by
the time one is accepted again. A body nested past the parser's depth, or a string holding a lone
surrogate, is 400 `bad-field` (S-8).

LINES. After each accepted act, one `eye-act` line (C.eye_act_event: device, verb, the mid or request id,
protected, attached, door "port"; never text, never a label, never an option). A refused act writes no
eye-act line. A refused presence check, a replay, a stale ts and a 429 each write one identifiers-only
waking `eye-act-refused` line, at most one per device per minute and REFUSED_PER_MINUTE in all (C16). None
of these kinds is in any quiet set (C.EYE_ACT_QUIET_ALLOWED is False).

P-256 verification is pure Python (no new dependency), with `cryptography` used when it imports, as
_stem_answersig does for Ed25519; the selftest runs both and the RFC 6979 vectors on each.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402
import _stem_answersig as A  # noqa: E402
import _stem_json as J  # noqa: E402

ALG = "webauthn-es256"
WINDOW_ALG = "window-ed25519"
#: The WebAuthn relying party id and origin every assertion is made for. Constants, never config, and
#: this is their one source (docs/EYE-WRITES.md documents them). The rpId is a reserved .invalid name no
#: web origin can legitimately claim; the origin is not a web origin at all: the native eye writes it
#: into its own clientDataJSON, so an assertion a browser made (it carries an https origin) is refused
#: and a web page cannot obtain a usable one.
EYE_WEBAUTHN_RP_ID = "eye.brainstem.invalid"
EYE_WEBAUTHN_ORIGIN = "brainstem-eye:native"
RP_ID, ORIGIN = EYE_WEBAUTHN_RP_ID, EYE_WEBAUTHN_ORIGIN
ANSWER_DOMAIN = "brainstem.eye-answer.v1"
SEND_DOMAIN = "brainstem.eye-send.v1"
UNLOCK_DOMAIN = "brainstem.eye-unlock.v1"
WINDOW_S = 600
STALE_S = 60
#: A Windows client's clock may run ahead; up to 30 s is accepted by the security ruling (N-7). The
#: nonce lifetime (NONCE_TTL_S) stays above STALE_S + FUTURE_S, so a nonce outlives its timestamp.
FUTURE_S = 30
NONCE_TTL_S = 120
NONCE_MAX = 4096
#: VERIFIED signatures a minute per key (MF-2). A signature that fails verification never counts here.
RATE_MAX = 12
#: FAILED verifications a minute, all keys together (MF-2): a separate bucket that throttles only
#: failures, so a stream of forged signatures naming a key cannot lock its real owner out.
FAIL_MAX = 30
RATE_WINDOW_S = 60
REFUSED_EVERY_S = 60
REFUSED_PER_MINUTE = 10
REFUSED_HELD_MAX = 256           # devices whose held refusal counts are remembered (S-b, S-9)
MAX_BODY = 64 * 1024
BODY_DEADLINE_S = 10.0            # the whole POST body must arrive within this (M-a)
CLIENT_DATA_MAX = 2048
#: The zero-width joiners RSEND.clean keeps (ZWNJ U+200C, ZWJ U+200D). Invisible, so a text that ends in a
#: backslash and then one of these still ends in a backslash as far as the composer is concerned: the
#: trailing-backslash check (security condition 3) looks past them.
ZERO_WIDTH_JOINERS = "\u200c\u200d"
SIGNCOUNT_FILE = "eye-signcount.json"
PROTECTED_SUFFIXES = ("-steward",)
#: Protected IN CODE (the eye-writes security ruling, MF-1): the coordinating session and the security
#: review's session, by name, compared casefolded. Never config: a missing env var or personal list
#: cannot unprotect them.
ALWAYS_PROTECTED = ("conductor", "bosun")
#: The operator's own protected names, comma-separated. REQUIRED: with it unset (or naming no valid
#: session) the write routes refuse everything, 503 `protected-list-unset` (MF-1, fail closed).
PROTECTED_ENV = "STEM_EYE_PROTECTED_SESSIONS"
#: The prefix stemd puts on every text an eye send types (MF-1): text that carries it is a click's,
#: never the operator's typed words, and never a typed grant.
TEXT_PREFIX = "[eye:%s] "
#: The ask kinds an eye answer may close (S-2): a choice or an approve/deny. A free-text answer, a
#: live-control grant and a secret are never answered through the eye.
EYE_ANSWER_KINDS = ("choose", "approve")
#: The write routes a door serves with eye_write_post, for its route table.
WRITE_ROUTES = (("POST", "/api/requests/<id>/respond"), ("POST", "/api/eye/unlock"), ("POST", "/api/send"))

ACT_REFUSED = "eye-act-refused"
RATE_EXCEEDED = "answer-rate-exceeded"
PROTECTED_LIST = "eye-protected-list"
KINDS = (C.EYE_ACT, ACT_REFUSED, RATE_EXCEEDED, PROTECTED_LIST)

RESPOND_RE = re.compile(r"^/api/requests/([A-Za-z0-9_.-]{1,64})/respond$")
NAME_RE = re.compile(r"[a-z0-9-]{3,32}\Z")
CODE_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}\Z")
NONCE_RE = re.compile(r"[A-Za-z0-9_-]{16,64}\Z")
SESSION_RE = re.compile(r"[A-Za-z0-9_.@:+-]{1,128}\Z")
COLLAPSE_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")
SEND_FIELDS = ("session", "text", "collapse", "device", "nonce", "ts", "attest")
UNLOCK_FIELDS = ("device", "nonce", "ts", "window_key", "attest")
#: Fields only stemd sets (SC-06): naming one is 400 bad-field, as is any other unknown field.
FORCED_FIELDS = ("source", "actor", "env", "host", "allow_dead", "resolver", "login")

#: Hooks stemd fills in at import (the respond route, this node's name, the attached check, the personal
#: list's path). A selftest passes its own to Writer.
HOOKS = {}


# --- P-256 -------------------------------------------------------------------------------------

P = 2 ** 256 - 2 ** 224 + 2 ** 192 + 2 ** 96 - 1
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5
_INF = (1, 1, 0)


def on_curve(x, y):
    return 0 <= x < P and 0 <= y < P and (y * y - (x * x * x - 3 * x + B)) % P == 0


def _dbl(p):
    x1, y1, z1 = p
    if z1 == 0 or y1 == 0:
        return _INF
    delta = z1 * z1 % P
    gamma = y1 * y1 % P
    beta = x1 * gamma % P
    alpha = 3 * (x1 - delta) * (x1 + delta) % P
    x3 = (alpha * alpha - 8 * beta) % P
    z3 = ((y1 + z1) * (y1 + z1) - gamma - delta) % P
    y3 = (alpha * (4 * beta - x3) - 8 * gamma * gamma) % P
    return (x3, y3, z3)


def _add(p, q):
    if p[2] == 0:
        return q
    if q[2] == 0:
        return p
    x1, y1, z1 = p
    x2, y2, z2 = q
    z1z1, z2z2 = z1 * z1 % P, z2 * z2 % P
    u1, u2 = x1 * z2z2 % P, x2 * z1z1 % P
    s1, s2 = y1 * z2 * z2z2 % P, y2 * z1 * z1z1 % P
    if u1 == u2:
        return _dbl(p) if s1 == s2 else _INF
    h, r = (u2 - u1) % P, (s2 - s1) % P
    hh = h * h % P
    hhh = h * hh % P
    x3 = (r * r - hhh - 2 * u1 * hh) % P
    y3 = (r * (u1 * hh - x3) - s1 * hhh) % P
    return (x3, y3, h * z1 * z2 % P)


def _mul(k, p):
    q = _INF
    for bit in bin(k)[2:]:
        q = _dbl(q)
        if bit == "1":
            q = _add(q, p)
    return q


def _affine(p):
    if p[2] == 0:
        return None
    zi = pow(p[2], P - 2, P)
    zi2 = zi * zi % P
    return (p[0] * zi2 % P, p[1] * zi2 * zi % P)


G = (GX, GY, 1)


def decode_pub(raw):
    """(x, y) of an uncompressed SEC1 P-256 point that is on the curve, else None."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) != 65 or raw[0] != 4:
        return None
    x, y = int.from_bytes(raw[1:33], "big"), int.from_bytes(raw[33:], "big")
    return (x, y) if on_curve(x, y) else None


def _der_int(b, i):
    if i + 2 > len(b) or b[i] != 0x02:
        return None, i
    n = b[i + 1]
    if not 1 <= n <= 33 or i + 2 + n > len(b):
        return None, i
    v = b[i + 2:i + 2 + n]
    if v[0] & 0x80:
        return None, i                      # negative
    if n > 1 and v[0] == 0 and not v[1] & 0x80:
        return None, i                      # not minimal
    return int.from_bytes(v, "big"), i + 2 + n


def der_decode(sig):
    """(r, s) of a strict DER ECDSA signature with 1 <= r, s < N, else None."""
    if not isinstance(sig, (bytes, bytearray)) or not 8 <= len(sig) <= 72 or sig[0] != 0x30 \
            or sig[1] != len(sig) - 2:
        return None
    r, i = _der_int(sig, 2)
    if r is None:
        return None
    s, i = _der_int(sig, i)
    if s is None or i != len(sig) or not (1 <= r < N and 1 <= s < N):
        return None
    return r, s


def der_encode(r, s):
    def one(v):
        raw = v.to_bytes(max(1, (v.bit_length() + 7) // 8), "big")
        if raw[0] & 0x80:
            raw = b"\x00" + raw
        return b"\x02" + bytes([len(raw)]) + raw
    body = one(r) + one(s)
    return b"\x30" + bytes([len(body)]) + body


def _verify_stdlib(pt, data, r, s):
    e = int.from_bytes(hashlib.sha256(data).digest(), "big")
    w = pow(s, N - 2, N)
    x = _affine(_add(_mul(e * w % N, G), _mul(r * w % N, (pt[0], pt[1], 1))))
    return x is not None and x[0] % N == r


def _verify_cryptography(pt, data, der):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    pub = ec.EllipticCurvePublicNumbers(pt[0], pt[1], ec.SECP256R1()).public_key()
    try:
        pub.verify(der, data, ec.ECDSA(hashes.SHA256()))
        return True
    except InvalidSignature:
        return False


def backend():
    try:
        import cryptography.hazmat.primitives.asymmetric.ec  # noqa: F401
        return "cryptography"
    except ImportError:
        return "stdlib"


def p256_verify(pub_raw, data, der, use=None):
    """True only for a strict DER ECDSA-P256-SHA256 signature over `data` by the on-curve key `pub_raw`
    (65-byte uncompressed SEC1). The encoding checks run first, whichever backend verifies."""
    pt, rs = decode_pub(pub_raw), der_decode(der)
    if pt is None or rs is None:
        return False
    if (use or backend()) == "cryptography":
        return _verify_cryptography(pt, data, bytes(der))
    return _verify_stdlib(pt, data, rs[0], rs[1])


def kid_of(pub_raw):
    return hashlib.sha256(pub_raw).hexdigest()[:16]


def b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


# --- the act objects and the challenge ---------------------------------------------------------

def challenge(obj):
    """The 32 bytes an assertion's clientDataJSON.challenge carries: sha256 of JCS(obj)."""
    return hashlib.sha256(A.jcs(obj).encode("utf-8")).digest()


def answer_object(kid, device, item, answered_at, seq, choice=None, decision=None, text=None):
    """The signed answer for the public feed item `item` (what GET /api/requests served)."""
    cls = item.get("class")
    obj = {"domain": ANSWER_DOMAIN, "v": 1, "typ": "ask-answer", "kid": kid, "device": device,
           "id": item["id"], "ask_sha256": A.ask_sha256(item),
           "class": cls if isinstance(cls, str) and A.CLASS_RE.match(cls) else "unclassified",
           "outcome": "answered", "answered_at": answered_at, "seq": seq}
    if choice is not None:
        obj["choice"] = A._option_key(item["options"][choice])
    if decision is not None:
        obj["verb"] = decision
    if text is not None:
        obj["text"] = text
    return obj


def ends_in_backslash(text):
    """True when `text`, with every zero-width joiner (ZWNJ, ZWJ) removed, ends in a backslash: the
    trailing-backslash refusal (security condition 3), which an invisible joiner after the backslash
    must not get round."""
    for ch in ZERO_WIDTH_JOINERS:
        text = text.replace(ch, "")
    return text.endswith("\\")


def send_object(device, session, host, text, collapse, nonce, ts):
    """C12's whole send. text_sha256 is over the exact UTF-8 of the text as received, before any
    normalisation the queue makes."""
    return {"domain": SEND_DOMAIN, "v": 1, "verb": "send", "device": device, "session": session,
            "host": host, "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "collapse": collapse, "nonce": nonce, "ts": ts}


def unlock_object(device, host, nonce, ts, window_key):
    """`host` is stemd's node name (S-7): an unlock signed for one node opens nothing on another."""
    return {"domain": UNLOCK_DOMAIN, "v": 1, "verb": "unlock", "device": device, "host": host,
            "nonce": nonce, "ts": ts, "window_key": window_key}


# --- the assertion -----------------------------------------------------------------------------

def verify_assertion(pub_raw, att, chal, rp_id=RP_ID, origin=ORIGIN, use=None, credential_id=None):
    """(True, sign_count) or (False, reason) for a WebAuthn assertion envelope `att` against the
    expected 32-byte challenge. The reason is a closed code; nothing from the input is echoed.
    An envelope that names a `credentialId` must name the enrolled one (`credential_id`)."""
    try:
        return _verify_assertion(pub_raw, att, chal, rp_id, origin, use, credential_id)
    except Exception:                   # noqa: BLE001 - malformed input is a refusal, never a crash
        return False, "malformed"


def _verify_assertion(pub_raw, att, chal, rp_id, origin, use, credential_id):
    if not isinstance(att, dict):
        return False, "malformed"
    if "credentialId" in att and att.get("credentialId") != credential_id:
        return False, "wrong-credential"
    ad = A.b64url_decode(att.get("authenticatorData"))
    cd = A.b64url_decode(att.get("clientDataJSON"))
    sig = A.b64url_decode(att.get("signature"))
    if ad is None or cd is None or sig is None or len(cd) > CLIENT_DATA_MAX:
        return False, "malformed"
    if len(ad) != 37:
        return False, "authenticator-data"
    if not hmac.compare_digest(ad[:32], hashlib.sha256(rp_id.encode("utf-8")).digest()):
        return False, "wrong-rp"
    flags = ad[32]
    if not flags & 0x01:
        return False, "up-not-set"
    if not flags & 0x04:
        return False, "uv-not-set"
    if flags & 0xC0:
        return False, "authenticator-data"
    try:
        cdj = json.loads(cd.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False, "malformed"
    if not isinstance(cdj, dict):
        return False, "malformed"
    if cdj.get("type") != "webauthn.get":
        return False, "wrong-type"
    got = A.b64url_decode(cdj.get("challenge"))
    if got is None or len(got) != 32 or not hmac.compare_digest(got, chal):
        return False, "wrong-challenge"
    if cdj.get("origin") != origin or cdj.get("crossOrigin") not in (None, False):
        return False, "wrong-origin"
    if der_decode(sig) is None:
        return False, "bad-signature"
    if not p256_verify(pub_raw, ad + hashlib.sha256(cd).digest(), sig, use=use):
        return False, "bad-signature"
    return True, int.from_bytes(ad[33:37], "big")


def recorded(att):
    """The attest written on the answer lines: the envelope, verbatim, and nothing else."""
    return {k: att[k] for k in ("alg", "kid", "credentialId", "authenticatorData", "clientDataJSON",
                                "signature") if k in att}


def verify_recorded(item, payload, kw, keys, use=None):
    """(ok, why) for an answer line already on the bus (stem-ask --verify): the key must still be an
    active click key with a device label, that device must hold eye-act in the store now
    (_stem_operator.device_refusal: "unknown" refuses), and the assertion must verify against the answer object
    rebuilt from the ask as it stood. The signCount and the rate are the route's, not re-checked."""
    att = payload.get("attest") if isinstance(payload, dict) else None
    if not isinstance(att, dict) or att.get("alg") != ALG:
        return False, "not a device assertion"
    if "dismiss" in kw:                  # F-1: refused by name, not only because answer_object cannot build one
        return False, "a device never dismisses an ask"
    if item.get("kind") not in EYE_ANSWER_KINDS:
        return False, "not an ask the eye may answer"
    kid = att.get("kid")
    entry = (keys or {}).get(kid) if isinstance(kid, str) else None
    if not _usable(entry):
        return False, "kid not pinned"
    # The device must hold eye-act in the store NOW, whatever pin the caller handed in: "unknown"
    # (no store, a malformed store, no such device) and "unavailable" (no reader) refuse like
    # "revoked" (the security review's pre-enable condition 3). answer_keys() already marks such a
    # key revoked; this does not depend on the pin having come from there.
    import _stem_operator as O
    denied = O.device_refusal(entry["label"])
    if denied is not None:
        return False, "device %s" % denied
    at, seq = payload.get("answered_at"), payload.get("seq")
    if type(at) is not int or type(seq) is not int:
        return False, "answered_at and seq must be integers"
    try:
        obj = answer_object(kid, entry["label"], item, at, seq, **kw)
    except Exception:                   # noqa: BLE001
        return False, "the ask cannot be hashed"
    ok, why = verify_assertion(A.b64url_decode(entry["pub"]), att, challenge(obj), use=use,
                               credential_id=entry.get("credential_id"))
    return (True, kid) if ok else (False, why)


def _usable(entry):
    return (isinstance(entry, dict) and entry.get("alg") == "es256" and entry.get("status") == "active"
            and entry.get("assurance") == "click" and isinstance(entry.get("label"), str)
            and NAME_RE.match(entry["label"]) is not None)


# --- the protected set (C14) -------------------------------------------------------------------

def _env_protected(environ=None):
    """The names in $STEM_EYE_PROTECTED_SESSIONS, casefolded; None when it is unset or names no valid
    session (then the write routes refuse: MF-1)."""
    raw = (os.environ if environ is None else environ).get(PROTECTED_ENV)
    if raw is None:
        return None
    names = frozenset(x.strip().casefold() for x in raw.split(",") if x.strip() and SESSION_RE.match(x.strip()))
    return names or None


ENV_PROTECTED = _env_protected()


def door_may_start(env=None):
    """(True, "") when the write routes may be served, else (False, reason). The door calls this at
    start and serves no write route while it is False; Writer.post refuses on the same rule."""
    if (ENV_PROTECTED if env is None else env) is None:
        return False, "%s is unset or names no session" % PROTECTED_ENV
    return True, ""


def personal_state(path):
    """("absent", set()) when the personal list does not exist (a fresh install), ("ok", names), or
    ("unreadable", reason) when it is there but cannot be trusted: wrong owner or mode, a symlink, too
    large, empty, bad JSON, or `sessions` not a list. Distinct on purpose (the C14 ruling)."""
    import _stem_remote_send as RSEND
    try:
        os.lstat(path)
    except FileNotFoundError:
        return "absent", frozenset()
    except OSError:
        return "unreadable", "unstattable"
    text = RSEND._read_trusted(path)
    if text is None:
        return "unreadable", "untrusted"
    if not text.strip():
        return "unreadable", "empty"
    try:
        doc = json.loads(text)
    except ValueError:
        return "unreadable", "not-json"
    plist = doc.get("sessions") if isinstance(doc, dict) else None
    if not isinstance(plist, list):
        return "unreadable", "no-sessions-list"
    return "ok", frozenset(x["session"] for x in plist
                           if isinstance(x, dict) and isinstance(x.get("session"), str))


# --- the writer --------------------------------------------------------------------------------

def _line(state, payload_key, payload, msg, now):
    return {"ts": int(now), "session": "", "window": "", "state": state, "msg": msg, "cwd": "",
            "ntype": "", "source": "stemd", "mid": "", "last_msg": "", payload_key: payload}


def _refusal(status, code, reason=None, **extra):
    out = {"error": "refused: %s" % code, "code": code}
    if reason:
        out["reason"] = reason
    out.update(extra)
    return status, out


def _bad_attest():
    """S-1: the one HTTP answer to every refusal made before a signature verified, on all three routes.
    Nothing about the ask, the key, the nonce or the body's shape leaks through it; the closed code and
    reason are on the waking eye-act-refused line instead (N-5)."""
    return 422, {"error": "refused: bad_attest", "code": "bad_attest"}


def _no_lone_surrogates(doc):
    """False when any string in the parsed body (a key or a value) holds a lone surrogate, which
    `\\ud800` in JSON decodes to and no UTF-8 can carry (S-8). Iterative: depth is not a recursion."""
    stack = [doc]
    while stack:
        x = stack.pop()
        if isinstance(x, str):
            try:
                x.encode("utf-8")
            except UnicodeEncodeError:
                return False
        elif isinstance(x, dict):
            stack.extend(x.keys())
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return True


#: A closed `code` for a respond refusal that carries none (the contract: every refusal has one).
RESPOND_CODES = {400: "bad-field", 404: "no-such-request", 409: "conflict", 413: "too-large",
                 415: "bad-content-type", 422: "bad-request", 429: "rate-limited", 503: "unavailable"}


class Writer(object):
    """The writes' state: nonces, windows, the rate, the signCounts, the refusal cap. Thread-safe.

    `keys` () -> {kid: es256 entry} (default: answer-keys.json's es256 keys, device denial applied);
    `device_state` (label, now) -> state (default: the eye device store, via _stem_operator);
    `hooks` the respond/node/attached/personal_path/roles callables (default: HOOKS, filled by stemd);
    `env` the $STEM_EYE_PROTECTED_SESSIONS names (default: read at import; None means unset, and then
    every write is refused); `always` more names protected beside ALWAYS_PROTECTED (never fewer)."""

    def __init__(self, home=None, append=None, hooks=None, keys=None, device_state=None, now=None,
                 always=None, use=None, env=False):
        self.home = home
        self.append = append or C.append_event
        self.hooks = hooks
        self._keys = keys
        self._device_state = device_state
        self.started = time.time() if now is None else now
        self.env = ENV_PROTECTED if env is False else (None if env is None else
                                                        frozenset(x.casefold() for x in env) or None)
        self.always = (frozenset(x.casefold() for x in ALWAYS_PROTECTED + (C.CONDUCTOR_NAME,) + tuple(always or ()))
                       | (self.env or frozenset()))
        self.use = use
        self.lock = threading.RLock()
        self.nonces = {}                    # nonce -> expiry
        self.windows = {}                   # device -> {kid, pub, until}
        self.rate = {}                      # kid -> [ts of VERIFIED signatures]
        self.rate_said = {}                 # kid -> ts of the last answer-rate-exceeded
        self.fails = []                     # ts of failed verifications, every key (MF-2)
        self.fail_said = None               # ts of the last failures line
        self.refused_at = {}                # device -> ts of the last eye-act-refused
        self.refused_times = []
        self.refused_held = {}              # device -> [count, verb, code, reason, first held, seq] (S-b)
        self.trace = None                   # a list only in the selftest: the window check's steps
        self.refused_seq = 0               # arrival order, the tie-break between equal first-held times
        self.refused_lost = 0               # refusals past REFUSED_HELD_MAX devices, for the overflow line
        self.refused_over_said = None       # ts of the last overflow line
        self.counts = None                 # kid -> last signCount (loaded lazily)
        self.plist = None                   # the personal list's last state key

    # -- plumbing ---------------------------------------------------------------------------

    def _home(self):
        return self.home or C.state_home()

    def _hook(self, name):
        h = self.hooks if self.hooks is not None else HOOKS
        return h.get(name)

    def keys(self):
        if self._keys is not None:
            return self._keys()
        import _stem_operator as O
        return O.answer_keys(self.home, note="problems").get("es256") or {}

    def device_state(self, label, now):
        if self._device_state is not None:
            return self._device_state(label, now)
        import _stem_operator as O
        fn = O.device_state_fn()
        if fn is None:
            return O.UNAVAILABLE
        try:
            return fn(label, now)
        except Exception:               # noqa: BLE001 - a store that cannot answer is not a yes
            return O.UNAVAILABLE

    def _write(self, ev):
        self.append(ev)
        return ev

    # -- the signCount ------------------------------------------------------------------------

    def _counts_path(self):
        return os.path.join(self._home(), SIGNCOUNT_FILE)

    def _load_counts(self):
        if self.counts is not None:
            return
        try:
            with open(self._counts_path(), encoding="utf-8") as f:
                doc = json.loads(f.read(1 << 16))
        except (OSError, ValueError):
            doc = {}
        got = doc.get("counts") if isinstance(doc, dict) else None
        self.counts = dict((k, v) for k, v in (got or {}).items()
                           if isinstance(k, str) and A.KID_RE.match(k) and type(v) is int and v >= 0)

    def _count_ok(self, kid, count):
        """True, and the count recorded, when `count` moves forward, or when it is 0 and the key has
        never reported anything but 0. A key that has counted never drops back to 0."""
        with self.lock:
            self._load_counts()
            last = self.counts.get(kid, 0)
            if count == 0 and last == 0:
                return True
            if count <= last:
                return False
            self.counts[kid] = count
            self._save_counts()
            return True

    def _save_counts(self):
        target = self._counts_path()
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".tmp-eye-signcount-")
            fchmod = getattr(os, "fchmod", None)
            if fchmod is not None:
                fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(json.dumps({"v": 1, "counts": self.counts}, sort_keys=True) + "\n")
            os.replace(tmp, target)
        except OSError:
            sys.stderr.write("stemd: eye writes: could not write %s\n" % SIGNCOUNT_FILE)

    # -- the rate, the refusal lines -------------------------------------------------------------

    def _rate_ok(self, kid, device, verb, now):
        """Called only AFTER a signature verified (MF-2). False (and one waking line per key per
        minute) past RATE_MAX verified signatures a minute for the key."""
        with self.lock:
            ts = [t for t in self.rate.get(kid, []) if now - t < RATE_WINDOW_S]
            ts.append(now)
            self.rate[kid] = ts
            if len(ts) <= RATE_MAX:
                return True
            said = now - self.rate_said.get(kid, -RATE_WINDOW_S) < RATE_WINDOW_S
            if not said:
                self.rate_said[kid] = now
        if not said:
            self._write(_line(RATE_EXCEEDED, "eye", {"kid": kid, "device": device, "verb": verb, "door": "port",
                                                     "limit": RATE_MAX, "scope": "verified"},
                              "eye key %s (%s) signed more than %d times in a minute" % (kid, device, RATE_MAX),
                              now))
        return False

    def _failed(self, verb, now):
        """One failed verification, into the bucket every key shares (MF-2). True when the bucket holds
        more than FAIL_MAX this minute: the refusal is then 429, and one waking line a minute says so.
        Verification still runs for every request, so the real key's good signature still passes."""
        with self.lock:
            self.fails = [t for t in self.fails if now - t < RATE_WINDOW_S]
            self.fails.append(now)
            over = len(self.fails) > FAIL_MAX
            say = over and (self.fail_said is None or now - self.fail_said >= RATE_WINDOW_S)
            if say:
                self.fail_said = now
        if say:
            self._write(_line(RATE_EXCEEDED, "eye", {"kid": "", "device": "", "verb": verb, "door": "port",
                                                     "limit": FAIL_MAX, "scope": "failures"},
                              "more than %d eye signatures failed verification in a minute" % FAIL_MAX, now))
        return over

    def _refused(self, device, verb, code, reason, now):
        """S-b: refusals are COALESCED, never dropped uncounted. Each refusal is held against its device:
        `count`, the latest verb, code and reason, and WHEN IT WAS FIRST HELD (plus an arrival sequence for
        ties). A refusal for a device whose minute has passed drains EVERY due device, oldest first-held
        first, not only its own (like the door tally's N1); flush_refused drains the same way. So the line
        budget goes to the refusals held longest, never to a device name that happens to sort first, and a
        sender repeating one device cannot keep the others off the bus. Each line carries `count`, every
        refusal since that device's last line. Past REFUSED_PER_MINUTE lines in a minute, the minute writes
        ONE overflow line (code `overflow`) with the refusals held and how many devices hold them. Held
        devices are bounded (REFUSED_HELD_MAX); past that a refusal is counted as `lost` on that line."""
        dev = device if isinstance(device, str) and NAME_RE.match(device) else ""
        out = []
        with self.lock:
            if len(self.refused_at) > 256:       # S-9: a stream of new device names stays bounded
                self.refused_at = dict((k, v) for k, v in self.refused_at.items()
                                       if now - v < REFUSED_EVERY_S or k in self.refused_held)
            rec = self.refused_held.get(dev)
            if rec is None:
                if len(self.refused_held) >= REFUSED_HELD_MAX:
                    self.refused_lost += 1
                    out += self._overflow_locked(now)
                else:
                    self.refused_seq += 1
                    rec = self.refused_held[dev] = [0, verb, code, reason, now, self.refused_seq]
            if rec is not None:
                rec[0] += 1
                rec[1:4] = [verb, code, reason]
                if self._refused_due(dev, now):
                    out += self._drain_refused_locked(now)
        for ev in out:
            self._write(ev)

    def _refused_due(self, dev, now):
        return now - self.refused_at.get(dev, -REFUSED_EVERY_S) >= REFUSED_EVERY_S

    def _drain_refused_locked(self, now):
        """Every held device whose minute has passed, OLDEST FIRST-HELD FIRST (ties by arrival, never by
        name), within the minute's line budget; then, if any are still due, the minute's one overflow
        line. Called with the lock held, from _refused and flush_refused alike."""
        self.refused_times = [t for t in self.refused_times if now - t < 60]
        out = []
        due = sorted((r[4], r[5], d) for d, r in self.refused_held.items() if self._refused_due(d, now))
        for _first, _seq, d in due:
            if len(self.refused_times) >= REFUSED_PER_MINUTE:
                out += self._overflow_locked(now)
                break
            out.append(self._refused_line_locked(d, now))
        return out

    def _refused_line_locked(self, dev, now):
        count, verb, code, reason = self.refused_held.pop(dev)[:4]
        self.refused_at[dev] = now
        self.refused_times.append(now)
        payload = {"device": dev, "verb": verb, "code": code, "door": "port", "count": count}
        if reason:
            payload["reason"] = reason
        return _line(ACT_REFUSED, "eye", payload,
                     "eye %s refused for device %s (%s%s) x%d" % (verb, dev or "-", code,
                                                                ", " + reason if reason else "", count), now)

    def _overflow_locked(self, now):
        """At most one overflow line a minute: how many refusals are held (and lost), on how many devices."""
        if self.refused_over_said is not None and now - self.refused_over_said < 60:
            return []
        self.refused_over_said = now
        held = sum(r[0] for r in self.refused_held.values()) + self.refused_lost
        payload = {"device": "", "verb": "other", "code": "overflow", "door": "port", "count": held,
                   "keys": len(self.refused_held), "lost": self.refused_lost}
        self.refused_lost = 0
        return [_line(ACT_REFUSED, "eye", payload,
                      "eye refusals past %d lines a minute: %d held on %d devices"
                      % (REFUSED_PER_MINUTE, held, len(self.refused_held)), now)]

    def flush_refused(self, now=None):
        """The same drain as a refusal's (_drain_refused_locked). stemd calls this from the door's flush
        loop, so a device that stops being refused still has its count written."""
        now = time.time() if now is None else now
        with self.lock:
            out = self._drain_refused_locked(now)
        for ev in out:
            self._write(ev)
        return out

    def _deny(self, device, verb, now, status, code, reason=None, **extra):
        """A refusal AFTER a signature was checked: its own status and code (S-1 allows them here)."""
        self._refused(device, verb, code, reason, now)
        return _refusal(status, code, reason, **extra)

    def _pre(self, device, verb, now, code, reason=None):
        """A refusal BEFORE any signature verified (S-1): 422 bad_attest over HTTP whatever the cause;
        the closed code and reason go on the waking eye-act-refused line only."""
        self._refused(device, verb, code, reason, now)
        return _bad_attest()

    def _verify_failed(self, device, verb, why, now):
        """A signature that did not verify: 403 presence-failed, or 429 once the failure bucket is full."""
        if self._failed(verb, now):
            return self._deny(device, verb, now, 429, "rate-limited", "failures", retry_after=RATE_WINDOW_S)
        return self._deny(device, verb, now, 403, "presence-failed", why)

    # -- the key, and one presence assertion ------------------------------------------------------

    def _key(self, kid, device, now):
        """(entry, None) for an enrolled click key labelled `device` whose device holds eye-act; else
        (None, (code, reason))."""
        if not isinstance(kid, str) or not A.KID_RE.match(kid):
            return None, ("key-not-enrolled", "bad-kid")
        entry = self.keys().get(kid)
        if not isinstance(entry, dict) or entry.get("alg") != "es256" or entry.get("status") != "active":
            return None, ("key-not-enrolled", "kid-not-pinned")
        if entry.get("assurance") != "click":
            return None, ("key-not-enrolled", "not-a-click-key")
        if entry.get("label") != device:
            return None, ("key-not-this-device", None)
        if self.device_state(device, now) != "live-act":
            return None, ("key-not-this-device", "device-not-eye-act")
        return entry, None

    def _presence(self, att, device, verb, obj, now):
        """None when `att` is a valid presence assertion over `obj` by `device`'s key, else the
        refusal (status, json), with its line written. Order (MF-2): the key, the signature, the
        signCount, and only then the per-key rate, which counts verified signatures alone."""
        entry, err = self._key(att.get("kid"), device, now)
        if err:
            return self._pre(device, verb, now, *err)
        kid = att["kid"]
        ok, why = verify_assertion(A.b64url_decode(entry["pub"]), att, challenge(obj), use=self.use,
                                   credential_id=entry.get("credential_id"))
        if not ok:
            return self._verify_failed(device, verb, why, now)
        if not self._count_ok(kid, why):
            return self._deny(device, verb, now, 403, "presence-failed", "sign-count")
        if not self._rate_ok(kid, device, verb, now):
            return self._deny(device, verb, now, 429, "rate-limited", None, retry_after=RATE_WINDOW_S)
        return None

    def _fresh(self, body, device, verb, now):
        """None when nonce and ts are fresh (the nonce is NOT spent here), else the refusal. Before any
        signature is checked, so every refusal but `starting` is 422 bad_attest (S-1)."""
        if now - self.started < NONCE_TTL_S:
            return _refusal(503, "starting", None, retry_after=int(NONCE_TTL_S - (now - self.started)) + 1)
        ts, nonce = body.get("ts"), body.get("nonce")
        if type(ts) is not int or not isinstance(nonce, str) or not NONCE_RE.match(nonce):
            return self._pre(device, verb, now, "bad-field")
        if ts < now - STALE_S or ts > now + FUTURE_S:
            return self._pre(device, verb, now, "stale")
        with self.lock:
            self.nonces = dict((k, v) for k, v in self.nonces.items() if v > now)
            seen = nonce in self.nonces
        if seen:
            return self._pre(device, verb, now, "replay")
        return None

    def _spend(self, nonce, now):
        """True once per nonce (the race between two identical requests is decided here). The store
        is bounded: only verified acts spend one, each key signs at most RATE_MAX a minute, and past
        NONCE_MAX live nonces nothing more is accepted until they expire (fail closed)."""
        with self.lock:
            if nonce in self.nonces and self.nonces[nonce] > now:
                return False
            if len(self.nonces) >= NONCE_MAX:
                self.nonces = dict((k, v) for k, v in self.nonces.items() if v > now)
                if len(self.nonces) >= NONCE_MAX:
                    return False
            self.nonces[nonce] = now + NONCE_TTL_S
            return True

    # -- the protected set ----------------------------------------------------------------------

    def protected(self, session, now):
        """C14 and MF-1, computed once per request: the same value decides the check and goes on the
        line. Names compare casefolded (N-4). Protected: ALWAYS_PROTECTED and the env names, a name
        ending in PROTECTED_SUFFIXES, a session whose panes (or panes it owns) carry any @cc_role
        (the `roles` hook, as remote send's guard reads them; a hook that fails protects), and the
        personal list (absent: nothing more; unreadable: everything)."""
        s = session.casefold()
        if s in self.always or any(s.endswith(x) for x in PROTECTED_SUFFIXES):
            return True
        roles = self._hook("roles")
        if roles is not None:
            try:
                if any(r for r in roles(session)):
                    return True
            except Exception:           # noqa: BLE001 - a pane table that cannot be read protects
                return True
        path = (self._hook("personal_path") or (lambda: os.path.join(self._home(), "personal-sessions.json")))()
        state, what = personal_state(path)
        self._note_plist(state, what, now)
        if state == "unreadable":
            return True
        return s in frozenset(x.casefold() for x in what)

    def _note_plist(self, state, what, now):
        """One waking line per change of the personal list's state. A count only, never a name (N-6):
        the names are the operator's personal sessions and stay off the bus."""
        key = (state, what if state == "unreadable" else tuple(sorted(what)))
        with self.lock:
            prev, self.plist = self.plist, key
        if prev == key or (prev is None and state != "unreadable"):
            return
        if state == "unreadable":
            payload = {"change": "unreadable", "reason": what}
            msg = "the personal session list cannot be trusted (%s): every eye send needs presence" % what
        else:
            payload = {"change": "absent" if state == "absent" else "changed", "count": len(what)}
            msg = "the personal session list changed (%s, %d names)" % (state, len(what))
        self._write(_line(PROTECTED_LIST, "eye", payload, msg, now))

    # -- the three writes -----------------------------------------------------------------------

    def post(self, path, headers, raw, now=None, enqueue=None):
        """(status, json) for one POST on the door. `headers` a mapping, `raw` the body bytes."""
        now = time.time() if now is None else now
        if not door_may_start(self.env)[0]:
            return _refusal(503, "protected-list-unset")
        if not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_BODY:
            return _refusal(413, "too-large")
        try:
            body = J.loads(bytes(raw).decode("utf-8") or "{}")
        except (J.TooDeep, RecursionError):
            return _refusal(400, "bad-field", "too-deep")              # S-8
        except (ValueError, UnicodeDecodeError):
            return _refusal(400, "bad-json")
        if not isinstance(body, dict):
            return _refusal(400, "bad-json")
        if not _no_lone_surrogates(body):
            return _refusal(400, "bad-field", "lone-surrogate")        # S-8
        m = RESPOND_RE.match(path)
        if m:
            return self.answer(m.group(1), headers, body, now)
        if path == "/api/eye/unlock":
            return self.unlock(body, now)
        if path == "/api/send":
            return self.send(body, now, enqueue)
        return 404, {"error": "not found", "code": "not-found"}

    def answer(self, rid, headers, body, now):
        """SC-11: the respond route's own checks, with a device assertion in place of the ed25519
        attest. The resolver is the operator's, stamped here; a body naming one is refused.

        S-1: until the assertion has verified, every refusal is 422 bad_attest, whatever the ask's
        state (missing, answered, changed, of a kind the eye may not answer) or the key's; the cause
        is on the eye-act-refused line. After it verified, the route's own status and code stand. An
        exact resubmit of an answer already recorded is the route's idempotent 200 replay only when
        its assertion is the one recorded (respond_http compares them)."""
        import _stem_operator as O
        device = body.get("device")
        if any(f in body for f in FORCED_FIELDS) or not isinstance(device, str) or not NAME_RE.match(device):
            return self._pre(device, "answer", now, "bad-field")
        att = body.get("attest")
        if not isinstance(att, dict) or att.get("alg") != ALG:
            return self._pre(device, "answer", now, "presence-required", "no-device-assertion")
        entry, err = self._key(att.get("kid"), device, now)
        if err:
            return self._pre(device, "answer", now, *err)
        op = O.operator(self.home)
        resolver = O.resolver_of(op)
        if resolver is None:
            return 503, {"error": "answering is closed: operator.json is not configured",
                         "code": "operator_not_configured"}
        check = _AnswerCheck(self, entry, att["kid"], device, now)
        respond = self._hook("respond")
        if respond is None:
            return 503, {"error": "answering is not wired here", "code": "unavailable"}
        status, out = respond(rid, dict(body, resolver=resolver), (headers or {}).get("Idempotency-Key"),
                              eye=check)
        out = dict(out) if isinstance(out, dict) else {"error": "unavailable"}
        if check.rate_limited:
            return self._deny(device, "answer", now, 429, "rate-limited", None, retry_after=RATE_WINDOW_S)
        if status == 200 and out.get("ok"):
            if not out.get("replay"):
                self._write(C.eye_act_event(device=device, verb="answer", request=rid, protected=False,
                                            attached=False, now=now))
            return status, out
        code = out.get("code") or RESPOND_CODES.get(status, "refused")
        if not check.verified:
            if check.failed:
                if check.fail_over:
                    return self._deny(device, "answer", now, 429, "rate-limited", "failures",
                                      retry_after=RATE_WINDOW_S)
                return self._pre(device, "answer", now, "presence-failed", check.failed)
            return self._pre(device, "answer", now, code if CODE_RE.match(code) else "refused")
        out["code"] = code
        return status, out

    def unlock(self, body, now):
        """C13: a presence assertion that opens a WINDOW_S window for sends signed by `window_key`."""
        device = body.get("device")
        if set(body) - set(UNLOCK_FIELDS) or not isinstance(device, str) or not NAME_RE.match(device):
            return self._pre(device, "unlock", now, "bad-field")
        wk = A.b64url_decode(body.get("window_key"))
        if wk is None or len(wk) != 32 or not A.pub_ok(wk):
            return self._pre(device, "unlock", now, "bad-field")
        stale = self._fresh(body, device, "unlock", now)
        if stale:
            return stale
        att = body.get("attest")
        if not isinstance(att, dict) or att.get("alg") != ALG:
            return self._pre(device, "unlock", now, "presence-required")
        node = self._hook("node")
        obj = unlock_object(device, node() if node else "", body["nonce"], body["ts"], body["window_key"])
        bad = self._presence(att, device, "unlock", obj, now)
        if bad:
            return bad
        if not self._spend(body["nonce"], now):
            return self._deny(device, "unlock", now, 403, "replay")
        # S-6: a hard WINDOW_S from the Hello. The signed ts bounds it, and a ts ahead of the clock
        # (FUTURE_S at most) never lengthens it past now.
        until = int(min(now, body["ts"] + FUTURE_S)) + WINDOW_S
        with self.lock:
            self.windows[device] = {"kid": att["kid"], "pub": wk, "until": until}
        self._write(C.eye_act_event(device=device, verb="unlock", protected=False, attached=False, now=now))
        return 200, {"ok": True, "device": device, "window_until": until}

    def _window_check(self, device, att, chal, now):
        """(window, None) when `att` is a valid window signature over `chal` for `device`'s open window,
        else (window or None, (code, reason)). Knows nothing of the target: send() calls it the same way
        for a protected session and any other, so both run these steps (condition 2). Each step is noted
        in self.trace when the selftest sets it to a list."""
        tr = self.trace
        if tr is not None:
            tr.append("window")
        with self.lock:
            win = self.windows.get(device)
            if win and win["until"] <= now:
                self.windows.pop(device, None)
                win = None
        if win is None:
            return None, ("presence-required", "no-window")
        if tr is not None:
            tr.append("key")
        entry, err = self._key(win["kid"], device, now)
        if err:
            with self.lock:
                self.windows.pop(device, None)
            return win, err
        if tr is not None:
            tr.append("verify")
        sig = A.b64url_decode(att.get("sig"))
        if sig is None or len(sig) != 64 or not A.ed25519_verify(win["pub"], chal, sig):
            return win, ("presence-failed", "bad-signature")
        return win, None

    def send(self, body, now, enqueue=None):
        """SC-06 with C12-C14: the body is closed, the identity fields are stemd's, and the queue's own
        rules decide delivery exactly as for any other send."""
        device = body.get("device")
        if any(f in body for f in FORCED_FIELDS) or set(body) - set(SEND_FIELDS):
            return self._pre(device, "send", now, "bad-field")
        session, text = body.get("session"), body.get("text")
        collapse = body.get("collapse")
        if not (isinstance(device, str) and NAME_RE.match(device) and isinstance(session, str)
                and SESSION_RE.match(session) and isinstance(text, str)
                and (collapse is None or (isinstance(collapse, str) and COLLAPSE_RE.match(collapse)))):
            return self._pre(device, "send", now, "bad-field")
        if not text.strip():
            return self._pre(device, "send", now, "empty")
        stale = self._fresh(body, device, "send", now)
        if stale:
            return stale
        node = self._hook("node")
        host = node() if node else ""
        protected = self.protected(session, now)
        obj = send_object(device, session, host, text, collapse, body["nonce"], body["ts"])
        chal = challenge(obj)
        att = body.get("attest")
        alg = att.get("alg") if isinstance(att, dict) else None
        if alg == ALG:
            bad = self._presence(att, device, "send", obj, now)
            if bad:
                return bad
            via = "presence"
        elif alg == WINDOW_ALG:
            # S-a: a window send that fails answers ALIKE whether the session is protected or not
            # (422, or 429 once the shared failure bucket is full), so the answer is no oracle for
            # the protected set; the cause is on the eye-act-refused line only. NO TIMING ORACLE either
            # (security condition 2): the window, the key and the signature are checked in full for a
            # protected target exactly as for any other, with no early return; only then does
            # `protected` turn the result into a refusal, and the failure bucket counts it the same.
            win, failed = self._window_check(device, att, chal, now)
            if protected:
                failed = ("presence-required", "protected")
            if failed:
                if self._failed("send", now):
                    return self._deny(device, "send", now, 429, "rate-limited", "failures",
                                      retry_after=RATE_WINDOW_S)
                return self._pre(device, "send", now, *failed)
            if not self._rate_ok(win["kid"], device, "send", now):
                return self._deny(device, "send", now, 429, "rate-limited", None, retry_after=RATE_WINDOW_S)
            via = "window"
        else:
            return self._pre(device, "send", now, "presence-required", "protected" if protected else None)
        # B1: AFTER verification, the text must be exactly what a typed line may be. The idle path types it
        # with send-keys -l, so a CR or LF would submit what follows WITHOUT the eye prefix (a `!` shell
        # line, a /command, forged typed words), and ESC or Ctrl-U could erase the prefix. Refused, never
        # cleaned: what is typed is what was signed. RSEND.clean is the one rule set (no C0, DEL, C1, ESC,
        # CR, LF, Cf but ZWNJ/ZWJ, bidi controls, U+2028/2029; spaces folded, trimmed).
        import _stem_remote_send as RSEND
        if RSEND.clean(text) != text:
            return self._deny(device, "send", now, 400, "bad-field", "unclean-text")
        # A text ending in a backslash: the composer reads backslash-Enter as a line continuation, so the
        # Enter would not submit and the NEXT text typed there would join this marked line (security
        # condition 3). Refused, like any other text that is not typed exactly as signed. Checked with the
        # zero-width joiners removed, so 'x\' + ZWJ (or ZWNJ) is refused the same way.
        if ends_in_backslash(text):
            return self._deny(device, "send", now, 400, "bad-field", "trailing-backslash")
        if not self._spend(body["nonce"], now):
            return self._deny(device, "send", now, 403, "replay")
        attached_fn = self._hook("attached")
        try:
            attached = True if attached_fn is None else bool(attached_fn(session))
        except Exception:               # noqa: BLE001 - unknown is attached
            attached = True
        # MF-1: what the eye types is marked as the eye's, so no reader takes it for typed words; S-10:
        # its collapse key lives in the device's own namespace and can never replace another sender's.
        args = {"session": session, "text": TEXT_PREFIX % device + text, "source": "eye",
                "actor": "eye:" + device}
        if collapse is not None:
            args["collapse"] = "eye:%s:%s" % (device, collapse)
        if enqueue is None:
            return 503, {"error": "sending is not wired here", "code": "unavailable"}
        out = enqueue(args)
        if not isinstance(out, dict) or out.get("error") or not isinstance(out.get("queued"), dict):
            return 400, _enqueue_refusal(out if isinstance(out, dict) else {})
        q = out["queued"]
        self._write(C.eye_act_event(device=device, verb="send", session=session, host=host,
                                    mid=q.get("id") or "", protected=protected, attached=attached,
                                    via=via, now=now))
        return 200, {"queued": {"id": q.get("id"), "session": q.get("session") or session, "state": "queued"}}


def _enqueue_refusal(out):
    """The enqueue op's refusal as the contract's closed code (SC-06). Status stays 400."""
    err = str(out.get("error") or "")
    if out.get("ids_collide"):
        res = {"code": "ids-collide"}
    elif err == "no such session":
        res = {"code": "no-such-session"}
    elif err == "text too long":
        res = {"code": "text-too-long", "size": out.get("size"), "limit": out.get("limit")}
    elif err == "session and text are required":
        res = {"code": "empty"}
    else:
        res = {"code": "refused"}
    res["error"] = "not queued: %s" % res["code"]
    return res


class _AnswerCheck(object):
    """What the respond route calls in place of the ed25519 check, for one door answer."""

    #: the ask kinds respond_http lets an eye answer close (S-2)
    kinds = EYE_ANSWER_KINDS

    def __init__(self, writer, entry, kid, device, now):
        self.w, self.entry, self.kid, self.device, self.now = writer, entry, kid, device, now
        self.failed = None              # why the assertion did not verify (None: not reached, or it did)
        self.fail_over = False          # the failure bucket was full (MF-2)
        self.verified = False           # the signature verified and the signCount moved forward
        self.rate_limited = False       # verified, but past RATE_MAX this minute

    def pin(self):
        return {self.kid: self.entry}

    def verify_answer(self, item, att, answered_at, seq, kw, now=None):
        """(True, kid) or (False, reason) for the assertion over the answer object rebuilt from `item`."""
        if not isinstance(att, dict) or att.get("alg") != ALG or att.get("kid") != self.kid:
            self.failed = "no-device-assertion"
            return False, self.failed
        if "dismiss" in kw:              # F-1: refused by name, not only because answer_object cannot build one
            self.failed = "dismissal-not-for-eye"
            return False, self.failed
        if item.get("kind") not in EYE_ANSWER_KINDS:
            self.failed = "kind-not-for-eye"
            return False, self.failed
        try:
            obj = answer_object(self.kid, self.device, item, answered_at, seq, **kw)
        except Exception:               # noqa: BLE001
            self.failed = "unhashable"
            return False, "the ask cannot be hashed"
        ok, why = verify_assertion(A.b64url_decode(self.entry["pub"]), att, challenge(obj), use=self.w.use,
                                   credential_id=self.entry.get("credential_id"))
        if not ok:
            self.failed = why
            self.fail_over = self.w._failed("answer", self.now)
            return False, why
        if not self.w._count_ok(self.kid, why):
            self.failed = "sign-count"
            return False, "sign-count"
        if not self.w._rate_ok(self.kid, self.device, "answer", self.now):
            self.rate_limited = True
            return False, "rate-limited"
        self.verified = True
        return True, self.kid

    @staticmethod
    def recorded(att):
        return recorded(att)


#: The one Writer stemd runs (created on first use, or by stemd's main at start).
WRITER = None
_WRITER_LOCK = threading.Lock()


def writer():
    global WRITER
    with _WRITER_LOCK:
        if WRITER is None:
            WRITER = Writer()
        return WRITER


def _read_body(handler, n):
    """Exactly `n` body bytes within ONE total deadline of BODY_DEADLINE_S (M-a), or None. The socket's
    own timeout bounds a silence, not a trickle: a byte every few seconds would hold the connection (and
    one of the door's connection slots) for as long as the sender likes. Each read gets what is left of
    the deadline; a short read, a timeout or a reset is None, and the connection is then closed."""
    import socket as _socket
    sock = getattr(handler, "connection", None)
    end = time.monotonic() + BODY_DEADLINE_S
    old = None
    chunks, got = [], 0
    try:
        if sock is not None:
            old = sock.gettimeout()
        rfile = handler.rfile
        read = getattr(rfile, "read1", None) or rfile.read
        while got < n:
            left = end - time.monotonic()
            if left <= 0:
                return None
            if sock is not None:
                sock.settimeout(left)
            b = read(min(n - got, 65536))
            if not b:
                return None
            chunks.append(b)
            got += len(b)
    except (_socket.timeout, OSError, ValueError):
        return None
    finally:
        if sock is not None:
            try:
                sock.settimeout(old)
            except OSError:
                pass
    return b"".join(chunks)


def eye_write_post(handler, path):
    """The door's do_POST calls this for a write route, after its own Host gate. The door has no
    bearer: the signature is the authentication. JSON only, no Transfer-Encoding, MAX_BODY at most."""
    hdr = handler.headers
    if hdr.get("Transfer-Encoding") is not None:
        handler.close_connection = True
        return handler._json({"error": "send Content-Length", "code": "bad-request"}, 400)
    ctype = (hdr.get("Content-Type") or "").split(";")[0].strip().lower()
    if ctype != "application/json":
        handler.close_connection = True
        return handler._json({"error": "writes require Content-Type: application/json",
                              "code": "bad-content-type"}, 415)
    try:
        n = int(hdr.get("Content-Length") or 0)
    except ValueError:
        n = -1
    if n < 0 or n > MAX_BODY:
        handler.close_connection = True
        return handler._json({"error": "bad or too large Content-Length", "code": "too-large"}, 413)
    raw = _read_body(handler, n) if n else b""
    if raw is None:
        handler.close_connection = True
        return handler._json({"error": "the body did not arrive within %gs" % BODY_DEADLINE_S,
                              "code": "body-timeout"}, 408)
    headers = {"Idempotency-Key": hdr.get("Idempotency-Key")}

    def enqueue(args):
        return handler._h("enqueue", args, getattr(handler, "queues", None))
    status, out = writer().post(path, headers, raw, enqueue=enqueue)
    return handler._json(out, status)


# --- selftest ----------------------------------------------------------------------------------

# RFC 6979 A.2.5: the P-256 key and its two SHA-256 signatures (public test data).
RFC6979_D = 0xC9AFA9D845BA75166B5C215767B1D6934E50C3DB36E89B127B8A622B120F6721
RFC6979_UX = 0x60FED4BA255A9D31C961EB74C6356D68C049B8923B61FA6CE669622E60F29FB6
RFC6979_UY = 0x7903FE1008B8BC99A41AE9E95628BC64F2F1B20C2D7E9F5177A3C294D4462299
RFC6979_SIGS = (
    (b"sample", 0xEFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716,
     0xF7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8),
    (b"test", 0xF1ABB023518351CD71D881567B1EA663ED3EFCF6C5132B354F28D3B0B7D38367,
     0x019F4113742A2B14BD25926B49C649155F267E60D3814B4C0CC84250E46F0083),
)


def selftest():
    """Everything here against scratch state in a temp dir passed explicitly, appends caught in memory.
    Returns the number of checks."""
    import shutil
    import _stem_eyewrite_testkit as TK     # selftest only: never a runtime import
    import _stem_operator as O
    import _stem_request as R
    n = [0]

    def check(cond, what):
        n[0] += 1
        assert cond, what

    backends = ["stdlib"] + (["cryptography"] if backend() == "cryptography" else [])

    # 0. the fixed relying party: one source, the values the eye lead was given
    check((EYE_WEBAUTHN_RP_ID, EYE_WEBAUTHN_ORIGIN) == ("eye.brainstem.invalid", "brainstem-eye:native")
          and (RP_ID, ORIGIN) == (EYE_WEBAUTHN_RP_ID, EYE_WEBAUTHN_ORIGIN), "the rpId and origin")

    # 1. the curve and the RFC 6979 vectors, on every backend
    check(on_curve(GX, GY), "G is on the curve")
    check(_affine(_mul(N, G)) is None, "n*G is the point at infinity")
    check(_affine(_mul(RFC6979_D, G)) == (RFC6979_UX, RFC6979_UY), "d*G is the RFC 6979 public key")
    upub = b"\x04" + RFC6979_UX.to_bytes(32, "big") + RFC6979_UY.to_bytes(32, "big")
    for b in backends:
        for msg, r, s in RFC6979_SIGS:
            der = der_encode(r, s)
            check(der_decode(der) == (r, s), "DER round trip")
            check(p256_verify(upub, msg, der, use=b), "RFC 6979 %r on %s" % (msg, b))
            check(not p256_verify(upub, msg + b"x", der, use=b), "a changed message fails on " + b)
            check(not p256_verify(upub, msg, der_encode(r, (s + 1) % N), use=b), "a changed s fails on " + b)
    # strict encodings: the key and the DER
    check(decode_pub(upub) is not None and decode_pub(upub[:64]) is None, "65 bytes")
    check(decode_pub(b"\x03" + upub[1:]) is None, "uncompressed only")
    off = b"\x04" + RFC6979_UX.to_bytes(32, "big") + ((RFC6979_UY + 1) % P).to_bytes(32, "big")
    check(decode_pub(off) is None, "a point off the curve is refused")
    check(decode_pub(b"\x04" + P.to_bytes(32, "big") + RFC6979_UY.to_bytes(32, "big")) is None, "x >= p")
    r0, s0 = RFC6979_SIGS[0][1], RFC6979_SIGS[0][2]
    good = der_encode(r0, s0)
    padded = b"\x30" + bytes([good[1] + 1]) + b"\x02" + bytes([good[3] + 1]) + b"\x00" + good[4:]
    check(der_decode(padded) is None, "a non-minimal integer is refused")
    check(der_decode(good + b"\x00") is None, "trailing bytes are refused")
    check(der_decode(der_encode(0, s0)) is None and der_decode(der_encode(r0, N)) is None, "r, s in [1, n)")
    check(der_decode(b"\x30\x06\x02\x01\x01\x02\x01\x01") == (1, 1), "the smallest well-formed signature")
    check(der_decode(b"\x30\x06\x02\x01\x81\x02\x01\x01") is None, "a negative integer is refused")
    check(der_decode(b"\x30" + bytes([good[1] + 3]) + good[2:] + b"\x02\x01\x01") is None,
          "a third element is refused")
    for b in backends:
        check(not p256_verify(off, b"sample", good, use=b), "an off-curve key never verifies on " + b)

    # 2. the testkit signer round trip, on every backend
    d = TK.KEY_D
    pub = TK.pub_raw(d)
    for b in backends:
        sig = TK.sign(d, b"hello")
        check(p256_verify(pub, b"hello", sig, use=b), "testkit signature verifies on " + b)

    # 3. the assertion, each refusal by its closed reason
    obj = send_object("laptop-eye", "lane-a", "node-1", "hi", None, "n" * 16, 1000)
    ch = challenge(obj)
    for b in backends:
        att = TK.assertion(d, ch)
        check(verify_assertion(pub, att, ch, use=b) == (True, 1), "a good assertion on " + b)
    cases = (
        ("uv-not-set", dict(flags=0x01)),
        ("up-not-set", dict(flags=0x04)),
        ("authenticator-data", dict(flags=0x45)),
        ("wrong-rp", dict(rp_id="evil.example")),
        ("wrong-challenge", dict(chal=hashlib.sha256(b"other").digest())),
        ("wrong-type", dict(typ="webauthn.create")),
        ("wrong-origin", dict(origin="https://evil.example")),
        ("wrong-origin", dict(origin="https://" + EYE_WEBAUTHN_RP_ID)),     # a browser's assertion
        ("wrong-rp", dict(rp_id=EYE_WEBAUTHN_RP_ID + ".")),
        ("wrong-origin", dict(cross=True)),
        ("authenticator-data", dict(extra=b"\x00")),
    )
    for why, kw in cases:
        check(verify_assertion(pub, TK.assertion(d, ch, **kw), ch) == (False, why), "%s %r" % (why, kw))
    att = TK.assertion(d, ch)
    check(verify_assertion(pub, dict(att, signature=b64u(der_encode(r0, s0))), ch) == (False, "bad-signature"),
          "another signature")
    check(verify_assertion(TK.pub_raw(d + 1), att, ch) == (False, "bad-signature"), "another key")
    check(verify_assertion(pub, dict(att, clientDataJSON=att["clientDataJSON"] + "="), ch)[1] == "malformed",
          "padded base64url")
    check(verify_assertion(pub, None, ch) == (False, "malformed"), "no envelope")

    # 4. the writer, end to end, against scratch state
    tmp = tempfile.mkdtemp(prefix="stem-eyewrite-")
    got, queued = [], []
    T = 2000000000
    saved_append = C.append_event
    saved_op = O.OVERRIDE_OPERATOR
    try:
        C.append_event = lambda e, *a, **k: (got.append(e), True)[1]     # respond's own lines, in memory
        kid = kid_of(pub)
        entry = {"alg": "es256", "status": "active", "pub": b64u(pub), "label": "laptop-eye",
                 "assurance": "click", "credential_id": b64u(b"cred-laptop"), "rp_id": RP_ID}
        other_d = TK.KEY_D + 7
        other_pub = TK.pub_raw(other_d)
        other_kid = kid_of(other_pub)
        keys = {kid: entry, other_kid: dict(entry, pub=b64u(other_pub), label="phone-eye")}
        states = {"laptop-eye": "live-act", "phone-eye": "live-act"}
        plist = os.path.join(tmp, "personal-sessions.json")
        OP = O.fixed("ada", "ada", "ada-overview")
        O.OVERRIDE_OPERATOR = {"name": "ada", "board_login": "ada", "overview_actor": "ada-overview"}

        q = C.ask_event("20991126-e1e1e1", C.ASK_OPEN, "harbor", "which branch?", now=T - 60)
        q["ask"]["kind"] = "choose"
        q["ask"]["spec"] = {"options": ["main", "dev"]}
        q2 = C.ask_event("20991126-e2e2e2", C.ASK_OPEN, "harbor", "the db password", now=T - 60)
        q2["ask"]["kind"] = "enter-secret"
        q2["ask"]["spec"] = {"name": "db", "sink": "vault"}
        q3 = C.ask_event("20991126-e3e3e3", C.ASK_OPEN, "harbor", "ship?", now=T - 60)
        q3["ask"]["kind"] = "approve"
        q4 = C.ask_event("20991126-e4e4e4", C.ASK_OPEN, "harbor", "which tag?", now=T - 60)
        q4["ask"]["kind"] = "choose"
        q4["ask"]["spec"] = {"options": ["v1", "v2"]}
        q5 = C.ask_event("20991126-e5e5e5", C.ASK_OPEN, "harbor", "say why", now=T - 60)
        q5["ask"]["kind"] = "answer"
        q6 = C.ask_event("20991126-e6e6e6", C.ASK_OPEN, "harbor", "take the controls?", now=T - 60)
        q6["ask"]["kind"] = "live-control"
        lines = [json.dumps(x) for x in (q, q2, q3, q4, q5, q6)]

        def respond(rid, body, idem, eye=None):
            if (idem or "") != rid:
                return 422, {"error": "Idempotency-Key must equal the request id"}
            return R.respond_http(rid, body, lines=list(lines), board=[], op=OP, now=T, eye=eye)

        def enqueue(args):
            queued.append(args)
            if args["session"] == "ghost":
                return {"error": "no such session", "session": "ghost", "sessions": []}
            return {"queued": {"id": "m-%d" % len(queued), "session": args["session"], "text": args["text"]}}

        roled = {"lead-pane": ["conductor"]}
        hooks = {"respond": respond, "node": lambda: "node-1", "attached": lambda s: s == "watched",
                 "personal_path": lambda: plist, "roles": lambda s: roled.get(s, [])}

        def mk(now=T - NONCE_TTL_S - 1, env=("ops-lane",)):
            return Writer(home=tmp, append=got.append, hooks=hooks, keys=lambda: keys,
                          device_state=lambda label, now: states.get(label, "unknown"), now=now, env=env)

        w = mk()

        def pitem(rid):
            return R.public_item({i["id"]: i for i in R.collect(lines, [])}[rid])
        pub_item = pitem("20991126-e1e1e1")
        ver = pub_item["version"]

        def answer_body(choice=0, seq=1, at=T, dkey=d, dkid=kid, device="laptop-eye", **akw):
            o = answer_object(dkid, device, pub_item, at, seq, choice=choice)
            return {"kind": "choose", "choice": choice, "version": ver, "device": device, "answered_at": at,
                    "seq": seq, "attest": dict(TK.assertion(dkey, challenge(o), **akw), kid=dkid)}

        def post(path, body, writer=None, now=T, idem=None):
            return (writer or w).post(path, {"Idempotency-Key": idem}, json.dumps(body).encode("utf-8"),
                                      now=now, enqueue=enqueue)

        RP = "/api/requests/20991126-e1e1e1/respond"
        IDEM = "20991126-e1e1e1"
        BA = (422, "bad_attest")

        def sc(res):
            return res[0], res[1].get("code")

        def body_for(rid, kind, seq=1, count=1, dkey=d, dkid=kid, device="laptop-eye", **ans):
            p = pitem(rid)
            o = answer_object(dkid, device, p, T, seq, **ans)
            b = {"kind": kind, "version": p["version"], "device": device, "answered_at": T, "seq": seq,
                 "attest": dict(TK.assertion(dkey, challenge(o), count=count), kid=dkid)}
            for k in ("choice", "decision", "text"):
                if k in ans:
                    b[k] = ans[k]
            return b

        # S-1: every refusal before the assertion verified is 422 bad_attest over HTTP, whatever caused
        # it (the key, the body, the ask's state); the cause is on the waking line. None writes an act
        # line or an answer line.
        del got[:]
        unknown = TK.KEY_D + 99
        pre = (
            ("UV not set", answer_body(flags=0x01), IDEM),
            ("wrong challenge", answer_body(chal=hashlib.sha256(b"x").digest()), IDEM),
            ("wrong rpId", answer_body(rp_id="evil.example"), IDEM),
            ("another device's name", dict(answer_body(), device="phone-eye"), IDEM),
            ("a key of another device",
             dict(answer_body(dkey=other_d, dkid=other_kid, device="phone-eye"), device="laptop-eye"), IDEM),
            ("an unenrolled key", answer_body(dkey=unknown, dkid=kid_of(TK.pub_raw(unknown))), IDEM),
            ("a body naming the resolver", dict(answer_body(), resolver="board:ada"), IDEM),
            ("no device", dict((k, v) for k, v in answer_body().items() if k != "device"), IDEM),
            ("a version the ask no longer has", dict(answer_body(), version="0" * 16), IDEM),
            ("the Idempotency-Key rule", answer_body(), "wrong"),
        )
        for what, b, idem in pre:
            check(sc(post(RP, b, idem=idem)) == BA, what)
        first = [e for e in got if e.get("state") == ACT_REFUSED]
        check(first and first[0]["eye"]["code"] == "presence-failed" and first[0]["eye"]["reason"] == "uv-not-set",
              ("the cause is on the line, not in HTTP", first))
        for what, change in (("a revoked key", dict(entry, status="revoked")),
                             ("a typed key never answers through the door (C9)", dict(entry, assurance="typed"))):
            keys[kid] = change
            check(sc(post(RP, answer_body(), idem=IDEM)) == BA, what)
        keys[kid] = entry
        states["laptop-eye"] = "live-read"
        check(sc(post(RP, answer_body(), idem=IDEM)) == BA, "a device without eye-act")
        states["laptop-eye"] = "live-act"
        wc = answer_body()
        wc["attest"]["credentialId"] = b64u(b"cred-other")
        check(sc(post(RP, wc, idem=IDEM)) == BA, "another credential id")
        ed_body = answer_body()
        ed_body["attest"] = {"alg": "ed25519", "kid": kid, "sig": "A" * 86}
        check(sc(post(RP, ed_body, idem=IDEM)) == BA, "an ed25519 attest is not taken on the door")
        check(sc(post("/api/requests/20991126-ffffff/respond", answer_body(), idem="20991126-ffffff")) == BA,
              "no ask-state oracle: a missing ask reads as bad_attest too")
        # S-2: a secret, a free-text answer and a live-control grant are never answered through the eye
        check(sc(post("/api/requests/20991126-e2e2e2/respond", dict(answer_body(), kind="enter-secret"),
                      idem="20991126-e2e2e2")) == BA, "a secret")
        check(sc(post("/api/requests/20991126-e5e5e5/respond", body_for("20991126-e5e5e5", "answer", text="x"),
                      idem="20991126-e5e5e5")) == BA, "a free-text ask")
        check(sc(post("/api/requests/20991126-e6e6e6/respond",
                      body_for("20991126-e6e6e6", "live-control", decision="grant"),
                      idem="20991126-e6e6e6")) == BA, "a live-control grant")
        check(not [e for e in got if e.get("state") in (C.EYE_ACT, C.ASK_RESOLVED, R.RESPONDED)],
              "no refused answer wrote an act or an answer line")
        # F-1: a device never dismisses an ask. The signed object below is the one that would verify if
        # answer_object ever took `dismiss`; it is given that parameter here, so the explicit refusals
        # (not the missing parameter) are what this checks.
        import types
        DIS = "20991126-e3e3e3"
        mods = [m for m in (sys.modules[__name__], sys.modules.get("_stem_eyewrite"))
                if isinstance(m, types.ModuleType)]
        plain_object = answer_object

        def object_with_dismiss(okid, device, item, at, seq, dismiss=False, **ans):
            o = plain_object(okid, device, item, at, seq, **ans)
            return dict(o, outcome="dismissed") if dismiss is True else o
        dp = pitem(DIS)
        dobj = object_with_dismiss(kid, "laptop-eye", dp, T, 1, dismiss=True)
        datt = dict(TK.assertion(d, challenge(dobj)), kid=kid)
        check(verify_assertion(pub, datt, challenge(dobj), credential_id=entry["credential_id"])[0] is True,
              "the device's signature over the dismissal is itself good")
        dbody = {"kind": "approve", "dismiss": True, "version": dp["version"], "device": "laptop-eye",
                 "answered_at": T, "seq": 1, "attest": datt}
        forged = C.ask_event(DIS, C.ASK_RESOLVED, "harbor", now=T)
        forged["ask"].update(resolver="board:ada", why=C.DISMISS_WHY, outcome=C.DISMISS_OUTCOME,
                             verdict=C.DISMISS_VERDICT, answered_at=T, seq=1, attest=recorded(datt))
        check(C.claims_dismissal(forged["ask"]), "the forged line claims a dismissal")
        import _stem_answersig_testkit as AK
        # answering without the door is configured by an ed25519 key; the device key is beside it, to be refused
        both_pins = dict(AK.test_pin(b"\x07" * 32), **{kid: entry})
        saved_dis = O.OVERRIDE_DEVICE_STATE
        try:
            O.OVERRIDE_DEVICE_STATE = lambda label, now: "live-act"
            for takes in (True, False):
                for m in mods:
                    m.answer_object = object_with_dismiss if takes else plain_object
                del got[:]
                check(sc(mk().post("/api/requests/%s/respond" % DIS, {"Idempotency-Key": DIS},
                                   json.dumps(dbody).encode("utf-8"), now=T, enqueue=enqueue)) == BA,
                      ("a device-signed dismissal on the door", takes))
                why = [e["eye"].get("reason") for e in got if e.get("state") == ACT_REFUSED]
                check(why == ["dismissal-not-for-eye"], ("the door names the refusal on its line", takes, why))
                st, out = R.respond_http(DIS, dict(dbody, resolver="board:ada"), lines=list(lines), board=[],
                                         keys=both_pins, op=OP, now=T, eye=None)
                check((st, out.get("code")) == BA, ("a device-signed dismissal without the door", takes, st, out))
                check(not [e for e in got if e.get("state") in (C.EYE_ACT, C.ASK_RESOLVED, R.RESPONDED)],
                      ("a refused dismissal wrote no act and no answer line", takes))
                check(verify_recorded(dp, forged["ask"], {"dismiss": True}, keys)
                      == (False, "a device never dismisses an ask"), ("verify_recorded names the refusal", takes))
                ok, line, _n = R.verify_resolved(DIS, lines + [json.dumps(forged)], keys={}, op=OP, now=T, eye_keys=keys)
                check(ok is False and "unverified" in line, ("a forged dismissal line never verifies", takes, line))
        finally:
            O.OVERRIDE_DEVICE_STATE = saved_dis
            for m in mods:
                m.answer_object = plain_object
            del got[:]
        # the good answer: same lines as a card click apart from attest, answered_at and seq
        del got[:]
        good_body = answer_body(choice=1, seq=3)
        st, out = post(RP, good_body, idem=IDEM)
        check((st, out) == (200, {"ok": True, "id": IDEM}), (st, out))
        res = [e for e in got if e.get("state") == C.ASK_RESOLVED]
        acts = [e for e in got if e.get("state") == C.EYE_ACT]
        check(len(res) == 1 and res[0]["ask"]["resolver"] == "board:ada" and res[0]["ask"]["choice"] == 1
              and res[0]["ask"]["attest"]["alg"] == ALG and res[0]["ask"]["seq"] == 3, res)
        check(len(acts) == 1 and acts[0]["eye"] == {"door": "port", "device": "laptop-eye", "verb": "answer",
                                                   "request": IDEM, "protected": False, "attached": False}, acts)
        check('"dev"' not in json.dumps(acts) and "choice" not in json.dumps(acts), "no option on the act line")
        # stem-ask --verify: the recorded line verifies with the es256 pin, is MARKED as the eye's
        # (S-2), and never counts as a typed grant
        lines_after = lines + [json.dumps(res[0])]
        import _stem_operator as O
        saved_vds = O.OVERRIDE_DEVICE_STATE
        try:
            O.OVERRIDE_DEVICE_STATE = lambda label, now: "live-act"      # the store says eye-act
            ok, line, _n = R.verify_resolved(IDEM, lines_after, keys={}, op=OP, now=T, eye_keys=keys)
            check(ok and line.endswith(", via eye device laptop-eye, assurance click"), line)
            okv, _l, _n, ans = R.verified_answer(IDEM, lines_after, now=T, keys={}, op=OP, allow_eye=True,
                                                 eye_keys=keys)
            check(okv and ans["eye_device"] == "laptop-eye" and ans["assurance"] == "click", ans)
            ok4 = R.verified_answer(IDEM, lines_after, now=T, keys={}, lapse=False, op=OP)[0]
            check(ok4 is False, "the grant fold's check (no eye keys) never counts a door answer")
            keys2 = {kid: dict(entry, status="revoked")}
            check(not R.verify_resolved(IDEM, lines_after, keys={}, op=OP, now=T, eye_keys=keys2)[0],
                  "a revoked key fails --verify")
            check(verify_recorded(pitem("20991126-e5e5e5"), res[0]["ask"], {"choice": 1}, keys)[0] is False,
                  "a device answer recorded against a free-text ask never verifies (S-2)")
            # PRE-ENABLE CONDITION 3: the device must hold eye-act in the store NOW, even with an active
            # pin handed in. "unknown" (no store file, a malformed store, the device not in it), no
            # reader ("unavailable"), and every other state refuse --verify, each with its reason
            for st in ("unknown", "revoked", "live-read", "expired", "ambiguous", "unsafe", "a-state-from-later"):
                O.OVERRIDE_DEVICE_STATE = lambda label, now, st=st: st
                why = "unknown" if st == "a-state-from-later" else st
                check(verify_recorded(pitem(IDEM), res[0]["ask"], {"choice": 1}, keys) == (False, "device " + why),
                      ("verify_recorded refuses", st))
                check(not R.verify_resolved(IDEM, lines_after, keys={}, op=OP, now=T, eye_keys=keys)[0],
                      ("--verify refuses", st))
            O.OVERRIDE_DEVICE_STATE = O.UNAVAILABLE                       # no store reader imports
            check(verify_recorded(pitem(IDEM), res[0]["ask"], {"choice": 1}, keys) == (False, "device unavailable"),
                  "no reader: refused")
            check(not R.verify_resolved(IDEM, lines_after, keys={}, op=OP, now=T, eye_keys=keys)[0],
                  "no reader: --verify refuses")
            O.OVERRIDE_DEVICE_STATE = lambda label, now: "live-act"
            check(verify_recorded(pitem(IDEM), res[0]["ask"], {"choice": 1}, keys) == (True, kid),
                  "eye-act again: the same line verifies")
        finally:
            O.OVERRIDE_DEVICE_STATE = saved_vds
        # replay: the very assertion recorded is idempotent with no second act; any other is unverified
        lines.append(json.dumps(res[0]))
        lines.append(json.dumps([e for e in got if e.get("state") == R.RESPONDED][0]))
        del got[:]
        st, out = post(RP, good_body, idem=IDEM)
        check(st == 200 and out.get("replay") is True and not [e for e in got if e.get("state") == C.EYE_ACT],
              ("an exact replay is idempotent and writes no act", st, out))
        check(sc(post(RP, answer_body(choice=1, seq=4), idem=IDEM)) == BA,
              "the same answer under another assertion is not a replay: it never verified")
        # the signCount never goes back (approve ask, count 1 after count 5 was seen)
        RP3 = "/api/requests/20991126-e3e3e3/respond"
        back, fwd = (body_for("20991126-e3e3e3", "approve", count=c, decision="approve") for c in (1, 9))
        w._count_ok(kid, 5)
        del got[:]
        check(sc(post(RP3, back, idem="20991126-e3e3e3", now=T + 61)) == BA, "signCount going back")
        check([e["eye"].get("reason") for e in got if e.get("state") == ACT_REFUSED] == ["sign-count"], got)
        w2 = mk()
        check(w2._count_ok(kid, 5) is False, "the signCount persists across a restart")
        st, out = post(RP3, fwd, idem="20991126-e3e3e3")
        check(st == 200, ("a forward count passes", st, out))
        # a platform credential that always reports signCount 0 (Windows Hello): accepted at 0, and a
        # replay is refused by the route's own record, not by the count: the same envelope is the
        # idempotent replay, another one (seq 2) is refused
        RP4 = "/api/requests/20991126-e4e4e4/respond"
        z1, z2 = (body_for("20991126-e4e4e4", "choose", seq=s, count=0, dkey=other_d, dkid=other_kid,
                           device="phone-eye", choice=1) for s in (1, 2))
        del got[:]
        st, out = post(RP4, z1, idem="20991126-e4e4e4")
        check(st == 200 and len([e for e in got if e.get("state") == C.EYE_ACT]) == 1, ("count 0 answers", st, out))
        lines.append(json.dumps([e for e in got if e.get("state") == C.ASK_RESOLVED][0]))
        lines.append(json.dumps([e for e in got if e.get("state") == R.RESPONDED][0]))
        del got[:]
        st, out = post(RP4, z1, idem="20991126-e4e4e4")
        check(st == 200 and out.get("replay") is True and not got, ("the count-0 envelope again", st, out, got))
        check(sc(post(RP4, z2, idem="20991126-e4e4e4")) == BA
              and not [e for e in got if e.get("state") in (C.EYE_ACT, C.ASK_RESOLVED)],
              "a second count-0 answer to an answered ask")
        with open(os.path.join(tmp, SIGNCOUNT_FILE), encoding="utf-8") as f:
            sctext = f.read()
        check(kid in sctext and (os.name == "nt" or os.stat(os.path.join(tmp, SIGNCOUNT_FILE)).st_mode & 0o077 == 0),
              "the signCount file: kids only, owner-only")

        # 4b. enrolment: answer-keys.json holds an es256 credential apart from the ed25519 pin, and
        # enrolment and removal each write a waking line (scratch home; never a live file)
        import _stem_eyedevices as ED
        kh = os.path.join(tmp, "keys-home")
        os.makedirs(kh)
        saved_ds = O.OVERRIDE_DEVICE_STATE
        O.OVERRIDE_DEVICE_STATE = lambda label, now: "live-act"
        try:
            del got[:]
            check(ED.add_key("laptop-eye", b64u(pub), b64u(b"cred-laptop"), "stem-keys", append=got.append,
                             home=kh, now=T) == kid, "enrolled")
            check([(e["state"], e["answer_key"]["change"], e["answer_key"]["kids"]) for e in got]
                  == [(ED.KEY_CHANGED, "added", [kid])] and C.quiet_info(got[0]) == "", got)
            check(b64u(pub) not in json.dumps(got), "the line carries the kid, never the key")
            ak = O.answer_keys(kh)
            check(kid in ak["es256"] and kid not in ak["keys"] and ak["status"].startswith("empty"),
                  "the device key is never in 7431's ed25519 pin")
            check(ak["es256"][kid]["assurance"] == "click" and ak["es256"][kid]["rp_id"] == RP_ID
                  and ak["es256"][kid]["label"] == "laptop-eye", ak["es256"])
            for args in (("laptop-eye", b64u(other_pub), b64u(b"c")),       # one key per device
                         ("tablet-eye", b64u(pub), b64u(b"c")),             # the kid is listed
                         ("tablet-eye", b64u(off), b64u(b"c")),             # off the curve
                         ("tablet-eye", b64u(other_pub), ""),               # no credential id
                         ("Tablet", b64u(other_pub), b64u(b"c"))):          # not a device name
                try:
                    ED.add_key(*args, via="stem-keys", append=got.append, home=kh)
                    check(False, "must refuse %r" % (args[0],))
                except ValueError:
                    check(len(got) == 1, "a refused enrolment writes nothing")
            fe = dict(ak["es256"][kid])
            check(O._es256_problem(kid, fe) is None, "the stored entry is valid")
            for bad in (dict(fe, rp_id="example.com"), dict(fe, **{"class": "click"}), dict(fe, assurance="typed"),
                        dict((k, v) for k, v in fe.items() if k != "assurance"), dict(fe, label="Bad"),
                        dict(fe, pub=b64u(other_pub))):
                check(O._es256_problem(kid, bad) is not None, "dropped: %r" % sorted(bad))
            wk = Writer(home=kh, append=got.append, hooks=hooks)
            check(wk.keys()[kid]["status"] == "active", "the default writer reads the enrolled key")
            O.OVERRIDE_DEVICE_STATE = lambda label, now: "revoked"
            check(wk.keys()[kid]["status"] == "revoked", "a revoked device's key reads revoked (C4)")
            check(ED.remove_keys("laptop-eye", "stem-keys", append=got.append, home=kh, now=T) == [kid]
                  and got[-1]["state"] == ED.KEY_REMOVED and C.quiet_info(got[-1]) == "", "removal wakes")
            check(kid not in O.answer_keys(kh)["es256"], "gone")
            # S-4: an enrolment whose waking line cannot be written is not made
            try:
                ED.add_key("laptop-eye", b64u(pub), b64u(b"cred-laptop"), "stem-keys", append=lambda e: False,
                           home=kh, now=T)
                check(False, "an unheard enrolment must be refused")
            except ValueError:
                check(kid not in O.answer_keys(kh)["es256"], "and the key was removed again")
        finally:
            O.OVERRIDE_DEVICE_STATE = saved_ds

        # 5. sends: presence, the window, the protected set, replay, staleness, the rate
        S = T + 1000
        w = mk(S - NONCE_TTL_S - 1)
        ctr = [100]

        def nonce():
            ctr[0] += 1
            return b64u(hashlib.sha256(b"%d" % ctr[0]).digest()[:18])

        def send_body(session, text, presence=True, dkey=d, ts=S, nn=None, window=None, collapse=None, **akw):
            nn = nn or nonce()
            b = {"session": session, "text": text, "device": "laptop-eye", "nonce": nn, "ts": ts}
            if collapse is not None:
                b["collapse"] = collapse
            o = send_object("laptop-eye", session, "node-1", text, collapse, nn, ts)
            if presence:
                ctr[0] += 1
                b["attest"] = dict(TK.assertion(dkey, challenge(o), count=ctr[0], **akw), kid=kid_of(TK.pub_raw(dkey)))
            elif window is not None:
                b["attest"] = {"alg": WINDOW_ALG, "sig": b64u(TK.ed_sign(window, challenge(o)))}
            return b

        SMARK = "zq-marked-send-4410"
        del got[:], queued[:]
        st, out = post("/api/send", send_body("lane-a", SMARK, presence=False), now=S)
        check((st, out.get("code")) == BA, ("no window, no presence: before any verification", st, out))
        check([e["eye"]["code"] for e in got if e.get("state") == ACT_REFUSED] == ["presence-required"], got)
        st, out = post("/api/send", send_body("lane-a", SMARK, flags=0x01), now=S)
        check((st, out.get("code"), out.get("reason")) == (403, "presence-failed", "uv-not-set"), (st, out))
        st, out = post("/api/send", send_body("lane-a", SMARK, rp_id="evil.example"), now=S)
        check(out.get("reason") == "wrong-rp", out)
        check(not queued and not [e for e in got if e.get("state") == C.EYE_ACT], "refused sends queue nothing")
        st, out = post("/api/send", send_body("lane-a", SMARK), now=S)
        check(st == 200 and out["queued"]["id"] == "m-1" and set(out["queued"]) == {"id", "session", "state"},
              (st, out))
        check(queued[-1] == {"session": "lane-a", "text": "[eye:laptop-eye] " + SMARK, "source": "eye",
                             "actor": "eye:laptop-eye"}, ("MF-1: the typed text says it is the eye's", queued[-1]))
        acts = [e for e in got if e.get("state") == C.EYE_ACT]
        check(len(acts) == 1 and acts[0]["eye"]["verb"] == "send" and acts[0]["eye"]["mid"] == "m-1"
              and acts[0]["eye"]["protected"] is False and acts[0]["eye"]["door"] == "port", acts)
        check(SMARK not in json.dumps(got), "the marked send text is on no line this module wrote")
        # replay and staleness
        rb = send_body("lane-a", "again")
        check(post("/api/send", rb, now=S)[0] == 200, "first")
        st, out = post("/api/send", rb, now=S + 1)
        check(sc((st, out)) == BA, ("a replayed send", st, out))
        check(sc(post("/api/send", send_body("lane-a", "x", ts=S - STALE_S - 1), now=S)) == BA, "a stale ts")
        check(sc(post("/api/send", send_body("lane-a", "x", ts=S + FUTURE_S + 1), now=S)) == BA, "a ts from the future")
        check(post("/api/send", send_body("lane-a", "drift", ts=S + FUTURE_S), now=S)[0] == 200,
              "a clock up to FUTURE_S (30 s) ahead is accepted (N-7)")
        # forced and unknown fields, and an empty text: before any verification
        for f, v in (("source", "gui"), ("actor", "x"), ("env", {}), ("host", "h"), ("allow_dead", True),
                     ("extra", 1)):
            check(sc(post("/api/send", dict(send_body("lane-a", "x"), **{f: v}), now=S)) == BA, "field %s" % f)
        check(sc(post("/api/send", send_body("lane-a", "   "), now=S)) == BA, "empty")
        st, out = post("/api/send", send_body("ghost", "x"), now=S)
        check((st, out.get("code")) == (400, "no-such-session"), ("after verification the queue's code", st, out))
        # S-10: a collapse key lives in the device's own namespace
        check(post("/api/send", send_body("lane-a", "c", collapse="drain"), now=S)[0] == 200
              and queued[-1]["collapse"] == "eye:laptop-eye:drain", queued[-1])
        # B1: after verification, a text that is not exactly its cleaned self is 400 bad-field, nothing
        # queued and a line naming the cause: a CR or LF would submit what follows without the eye
        # prefix ('x\r!cmd' types a bash-mode line), Ctrl-U or ESC could erase the prefix
        nq = len(queued)
        for bad in ("x\r!cmd", "x\n/clear", "\nx", "x\r\n", "x\x15", "x\x15!cmd", "x\x1b", "x\x1b[2K",
                    "x\x7f", "x\x00y", "x\x85y", "x\x9bA", "x\u2028y", "x\u2029y", "a\u202eb", "a\u2066b",
                    "a\u200eb", "a\u200bb", "a\ufeffb", "x\ty", "x  y", " x", "x "):
            wb = mk(S - NONCE_TTL_S - 1)
            got_n = len(got)
            st, out = post("/api/send", send_body("lane-a", bad), writer=wb, now=S)
            check((st, out.get("code"), out.get("reason")) == (400, "bad-field", "unclean-text"), (repr(bad), st, out))
            check([(e["eye"]["code"], e["eye"].get("reason")) for e in got[got_n:] if e.get("state") == ACT_REFUSED]
                  == [("bad-field", "unclean-text")], (repr(bad), got[got_n:]))
        check(len(queued) == nq, "an unclean text queues nothing")
        for good in ("a clean line", "a\u200db joined", "caf\u00e9 \U0001F600"):
            wb = mk(S - NONCE_TTL_S - 1)
            st, out = post("/api/send", send_body("lane-a", good), writer=wb, now=S)
            check(st == 200 and queued[-1]["text"] == "[eye:laptop-eye] " + good, (repr(good), st, out))
        # signCount 0 on every assertion (a platform credential that does not count): accepted at 0
        # again and again; a replay of the same envelope is refused by its nonce all the same
        def send0(text, nn=None):
            nn = nn or nonce()
            b = {"session": "lane-a", "text": text, "device": "phone-eye", "nonce": nn, "ts": S}
            o = send_object("phone-eye", "lane-a", "node-1", text, None, nn, S)
            b["attest"] = dict(TK.assertion(other_d, challenge(o), count=0), kid=other_kid)
            return b
        check(post("/api/send", send0("z1"), now=S)[0] == 200 and post("/api/send", send0("z2"), now=S)[0] == 200,
              "signCount 0, twice")
        z3 = send0("z3")
        check(post("/api/send", z3, now=S)[0] == 200, "signCount 0, a third time")
        check(sc(post("/api/send", z3, now=S + 1)) == BA, "the same count-0 envelope is a replay (its nonce)")
        # once a key has counted, it never drops to 0 and never goes back
        w0 = mk()
        check(w0._count_ok("00000000000000aa", 0) and w0._count_ok("00000000000000aa", 0), "0 then 0")
        check(w0._count_ok("00000000000000aa", 4), "then counting")
        check(not w0._count_ok("00000000000000aa", 0) and not w0._count_ok("00000000000000aa", 3)
              and not w0._count_ok("00000000000000aa", 4) and w0._count_ok("00000000000000aa", 5),
              "nonzero then zero, lower or equal is refused; higher passes")
        # the unlock window: a window-signed send to an unprotected session needs no prompt; to a
        # protected one it is presence-required; the window ends after WINDOW_S
        wseed = hashlib.sha256(b"window").digest()
        wpub = TK.ed_pub(wseed)
        def unlock_body(ts, host="node-1", wk=wpub):
            un = nonce()
            uo = unlock_object("laptop-eye", host, un, ts, b64u(wk))
            ctr[0] += 1
            return {"device": "laptop-eye", "nonce": un, "ts": ts, "window_key": b64u(wk),
                    "attest": dict(TK.assertion(d, challenge(uo), count=ctr[0]), kid=kid)}
        ub = unlock_body(S)
        del got[:]
        st, out = post("/api/eye/unlock", dict(ub, attest=dict(ub["attest"], signature=b64u(der_encode(r0, s0)))),
                       now=S)
        check(st == 403 and not w.windows, ("a bad unlock opens nothing", st, out))
        st, out = post("/api/eye/unlock", unlock_body(S, host="node-2"), now=S)
        check((st, out.get("reason")) == (403, "wrong-challenge") and not w.windows,
              ("S-7: an unlock signed for another node opens nothing here", st, out))
        st, out = post("/api/eye/unlock", ub, now=S)
        check(st == 200 and out["window_until"] == S + WINDOW_S, (st, out))
        check([e["eye"]["verb"] for e in got if e.get("state") == C.EYE_ACT] == ["unlock"], "the unlock is loud")
        # S-6: a hard WINDOW_S from the Hello, never stretched by a clock ahead or a late delivery
        w6 = mk(S - NONCE_TTL_S - 1)
        check(post("/api/eye/unlock", unlock_body(S - 50), writer=w6, now=S)[1]["window_until"]
              == S - 50 + FUTURE_S + WINDOW_S, "a late unlock: from its ts (+ FUTURE_S at most)")
        check(post("/api/eye/unlock", unlock_body(S + FUTURE_S), writer=w6, now=S)[1]["window_until"]
              == S + WINDOW_S, "an unlock from a clock ahead: from now")
        st, out = post("/api/send", send_body("lane-b", "via window", presence=False, window=wseed), now=S + 5)
        check(st == 200, ("a window send", st, out))
        check([e["eye"].get("via") for e in got if e.get("state") == C.EYE_ACT][-1] == "window", "via window")
        # MF-1 and N-4: protected by name in code (casefolded), by suffix, by the env, by a pane's role
        for prot in ("conductor", "Conductor", "bosun", "BOSUN", "ops-steward", "OPS-Steward", "ops-lane",
                     "Ops-Lane", "lead-pane"):
            st, out = post("/api/send", send_body(prot, "x", presence=False, window=wseed), now=S + 6)
            check(sc((st, out)) == BA, ("protected %s" % prot, st, out))
        hooks["roles"] = lambda s: 1 / 0
        check(sc(post("/api/send", send_body("lane-b", "x", presence=False, window=wseed), now=S + 6)) == BA,
              "a pane table that cannot be read protects")
        hooks["roles"] = lambda s: roled.get(s, [])
        st, out = post("/api/send", send_body("bosun", "x"), now=S + 6)
        check(st == 200, ("a per-send presence reaches a protected session", st, out))
        check([e["eye"]["protected"] for e in got if e.get("state") == C.EYE_ACT][-1] is True, "protected on the line")
        other_w = hashlib.sha256(b"not-the-window").digest()
        w.refused_at.clear()
        w.refused_times = []
        n0 = len(got)
        st, out = post("/api/send", send_body("lane-b", "x", presence=False, window=other_w), now=S + 7)
        check(sc((st, out)) == BA, ("another window key: 422 like a protected session's (S-a)", st, out))
        check([(e["eye"]["code"], e["eye"].get("reason")) for e in got[n0:] if e.get("state") == ACT_REFUSED]
              == [("presence-failed", "bad-signature")], ("the cause is on the line only", got[n0:]))
        # S-a: a protected session and an unprotected one answer a failed window send byte for byte alike
        pa = post("/api/send", send_body("ops-lane", "x", presence=False, window=other_w), now=S + 7)
        pb = post("/api/send", send_body("lane-b", "x", presence=False, window=other_w), now=S + 7)
        check(pa == pb and sc(pa) == BA, ("no protected-set oracle", pa, pb))
        # condition 2, no timing oracle: a protected target runs the SAME window steps as any other (the
        # window, the key, the signature), with a good window signature and a bad one, and counts in the
        # failure bucket the same; the check itself never sees the target
        wt = mk(S - NONCE_TTL_S - 1)
        for wkey in (other_w, wseed):
            traces, fails = [], []
            for target in ("ops-lane", "lane-b"):
                wt.windows["laptop-eye"] = {"kid": kid, "pub": wpub, "until": S + WINDOW_S}
                wt.trace = []
                f0 = len(wt.fails)
                post("/api/send", send_body(target, "x", presence=False, window=wkey), writer=wt, now=S + 8)
                traces.append(wt.trace)
                fails.append(len(wt.fails) - f0)
            check(traces[0] == traces[1] == ["window", "key", "verify"], ("the same steps", wkey == wseed, traces))
            if wkey is other_w:
                check(fails == [1, 1], ("a protected and an unprotected failure count alike", fails))
            else:
                check(fails == [1, 0], ("a good signature to a protected target still counts as a failure", fails))
        wt.trace = None
        wc = Writer._window_check.__code__
        check(not {"protected", "session", "protected_for"} & set(wc.co_varnames + wc.co_names),
              "the window check takes no target")
        # condition 3: a text ending in a backslash is refused (backslash-Enter continues the line)
        # ...and it looks past the zero-width joiners RSEND.clean keeps: a ZWJ or ZWNJ after the backslash
        # (one, several, mixed) is still a trailing backslash
        for bad in ("x\\", "line\\\\", "a b\\", "x\\\u200d", "x\\\u200c", "x\\\u200d\u200c\u200d", "x\u200d\\\u200d"):
            check(ends_in_backslash(bad), repr(bad))
            st, out = post("/api/send", send_body("lane-a", bad), writer=mk(S - NONCE_TTL_S - 1), now=S + 8)
            check((st, out.get("code"), out.get("reason")) == (400, "bad-field", "trailing-backslash"),
                  (repr(bad), st, out))
        check(not ends_in_backslash("a\\\u200db") and not ends_in_backslash("\u200d"), "a joiner then text is not")
        st, out = post("/api/send", send_body("lane-a", "a\\b c"), writer=mk(S - NONCE_TTL_S - 1), now=S + 8)
        check(st == 200 and queued[-1]["text"] == "[eye:laptop-eye] a\\b c", ("a backslash inside is text", st, out))
        st, out = post("/api/send", send_body("lane-a", "a\\\u200db"), writer=mk(S - NONCE_TTL_S - 1), now=S + 8)
        check(st == 200 and queued[-1]["text"] == "[eye:laptop-eye] a\\\u200db",
              ("a backslash then a joiner then text is text", st, out))
        st, out = post("/api/send", send_body("lane-b", "x", presence=False, window=wseed, ts=S + WINDOW_S + 1),
                       now=S + WINDOW_S + 1)
        check(sc((st, out)) == BA, ("the window closed", st, out))
        # the personal list: absent protects nothing more; present protects its names; unreadable
        # protects everything and wakes once per change
        check(personal_state(plist) == ("absent", frozenset()), "absent")
        w.windows["laptop-eye"] = {"kid": kid, "pub": wpub, "until": S + 10 * WINDOW_S}
        with open(plist, "w", encoding="utf-8") as f:
            f.write(json.dumps({"sessions": [{"session": "mine"}]}))
        os.chmod(plist, 0o600)
        import _stem_winacl as WACL
        WACL.fixture_owner_only(plist)
        check(personal_state(plist) == ("ok", frozenset(["mine"])), personal_state(plist))
        S2 = S + 3 * WINDOW_S
        del got[:]
        for who in ("mine", "MINE"):
            check(sc(post("/api/send", send_body(who, "x", presence=False, window=wseed, ts=S2), now=S2)) == BA,
                  "a personal session needs presence: %s" % who)
        check(post("/api/send", send_body("lane-c", "x", presence=False, window=wseed, ts=S2), now=S2)[0] == 200,
              "another session takes the window")
        pl = [e for e in got if e.get("state") == PROTECTED_LIST]
        check(len(pl) == 1 and pl[0]["eye"] == {"change": "changed", "count": 1} and "mine" not in json.dumps(pl),
              ("N-6: a count on the bus, never a personal session's name", pl))
        del got[:]
        with open(plist, "w", encoding="utf-8") as f:
            f.write("{not json")
        check(personal_state(plist) == ("unreadable", "not-json"), personal_state(plist))
        check(sc(post("/api/send", send_body("lane-c", "x", presence=False, window=wseed, ts=S2), now=S2)) == BA,
              "unreadable: every target is protected")
        post("/api/send", send_body("lane-d", "x", presence=False, window=wseed, ts=S2), now=S2)
        pl = [e for e in got if e.get("state") == PROTECTED_LIST]
        check(len(pl) == 1 and pl[0]["eye"]["change"] == "unreadable", pl)
        if os.name != "nt":
            with open(plist, "w", encoding="utf-8") as f:
                f.write(json.dumps({"sessions": []}))
            os.chmod(plist, 0o620)
            check(personal_state(plist) == ("unreadable", "untrusted"), "group-writable is untrusted")
        os.unlink(plist)
        # the rate: RATE_MAX signatures a minute per key, then 429 and ONE waking line
        w = mk(S2 - NONCE_TTL_S - 1)
        del got[:]
        codes = [post("/api/send", send_body("lane-a", "r%d" % i, ts=S2), now=S2)[0] for i in range(RATE_MAX + 3)]
        check(codes[:RATE_MAX] == [200] * RATE_MAX and codes[RATE_MAX:] == [429] * 3, codes)
        check(len([e for e in got if e.get("state") == RATE_EXCEEDED]) == 1, "one waking rate line")
        # MF-2: failures never count against the key; they share one bucket, which throttles only them
        wf = mk(S2 - NONCE_TTL_S - 1)
        del got[:]
        forged = []
        for i in range(FAIL_MAX + 5):
            fb = send_body("lane-a", "f%d" % i, ts=S2)
            fb["attest"]["signature"] = b64u(der_encode(r0, s0))
            forged.append(post("/api/send", fb, writer=wf, now=S2)[0])
        check(forged == [403] * FAIL_MAX + [429] * 5, forged)
        fl = [e for e in got if e.get("state") == RATE_EXCEEDED]
        check(len(fl) == 1 and fl[0]["eye"]["scope"] == "failures" and fl[0]["eye"]["limit"] == FAIL_MAX, fl)
        good = [post("/api/send", send_body("lane-a", "g%d" % i, ts=S2), writer=wf, now=S2)[0] for i in range(RATE_MAX)]
        check(good == [200] * RATE_MAX, ("a stream of forgeries naming the key never locks its owner out", good))
        # MF-1: with $STEM_EYE_PROTECTED_SESSIONS unset (or naming nothing) every write is refused
        check(_env_protected({}) is None and _env_protected({PROTECTED_ENV: " , "}) is None
              and _env_protected({PROTECTED_ENV: "Ops-Lane, x"}) == frozenset(["ops-lane", "x"]), "the env")
        check(door_may_start(None)[0] is False and door_may_start(frozenset(["x"])) == (True, ""), "door_may_start")
        unset = mk(S2 - NONCE_TTL_S - 1, env=None)
        for path, b in (("/api/send", send_body("lane-a", "x", ts=S2)), (RP, answer_body()),
                        ("/api/eye/unlock", unlock_body(S2))):
            check(sc(post(path, b, writer=unset, now=S2, idem=IDEM)) == (503, "protected-list-unset"), path)
        # S-8: a body nested past our own limit, and a lone surrogate, are 400 bad-field on every Python
        for raw, why in ((b"[" * 60000, "too-deep"), (b'{"session": "\\ud800"}', "lone-surrogate"),
                         (b'{"\\udfff": 1}', "lone-surrogate")):
            st, out = wf.post("/api/send", {}, raw, now=S2)
            check((st, out.get("code"), out.get("reason")) == (400, "bad-field", why), (raw[:20], st, out))
        # ...in any field of any write: at the limit it is parsed (and refused as a wrong type), one past it is not
        for path, b in (("/api/send", send_body("lane-a", "x", ts=S2)), (RP, answer_body()),
                        ("/api/eye/unlock", unlock_body(S2))):
            for k in sorted(b):
                for lv in (J.MAX_DEPTH, J.MAX_DEPTH + 1):      # the object itself is one level
                    deep = "[" * (lv - 1) + "]" * (lv - 1)
                    raw = json.dumps(dict(b, **{k: "@deep@"})).replace('"@deep@"', deep).encode("utf-8")
                    wd = mk(S2 - NONCE_TTL_S - 1)
                    st, out = wd.post(path, {"Idempotency-Key": IDEM, "Content-Type": "application/json"}, raw, now=S2)
                    check(400 <= st < 500 and out.get("code"), (path, k, lv, st, out))
                    check((out.get("reason") == "too-deep") == (lv > J.MAX_DEPTH), (path, k, lv, st, out))
        # ...and brackets in a message are text: it is queued
        check(post("/api/send", send_body("lane-a", "[{" * 200 + " \\\"[[ ]", ts=S2), writer=mk(S2 - NONCE_TTL_S - 1),
                   now=S2)[0] == 200, "a message full of brackets still sends")
        # the count itself: brackets inside strings and escapes do not nest, siblings do not add up, bytes in
        # another encoding are read as the parser reads them
        for ok in ('{"a": "%s"}' % ("[" * 500), '["\\"[[[", "\\\\", %s]' % ", ".join(["[]"] * 500), "[" * 64 + "]" * 64,
                   ("[" * 64 + "]" * 64).encode("utf-16"), b"\xef\xbb\xbf{}"):
            J.loads(ok)
        for bad in ("[" * 65, "[" * 65 + "]" * 65, '{"a":' * 65, '["\\\\", ' * 65, ("[" * 65).encode("utf-16"),
                    ('["\\"",' * 65).encode("utf-16-le"), ('["\\"",' * 65).encode("utf-32")):
            try:
                J.loads(bad)
                check(False, ("too deep, and parsed", bad[:12]))
            except J.TooDeep:
                check(True, "too deep")
        # unbalanced or cut short: always refused, as bad JSON or as too deep, never parsed and never another error.
        # Closers first cannot buy depth: the parser stops at the first bracket that does not match.
        for bad in ("[", "]", "[[]", "[]]", "[}", '{"a": ]', '{"a": [}', '"[[[', '["[[[', '["\\', '["\\"', "[" * 64,
                    "]" * 70 + "[" * 60000, "[]" + "]" * 70 + "[" * 60000, "[" + "}" * 70 + "[" * 60000,
                    '["' + "]" * 70 + '", ' + "[" * 65):
            try:
                J.loads(bad)
                check(False, ("unbalanced, and parsed", bad[:12]))
            except ValueError:                # TooDeep is one; a RecursionError would not be
                check(True, "refused")
        # S-9: the refusal cap's memory stays bounded under a stream of device names
        wf.refused_at = dict(("dev-%d" % i, S2 - 3600) for i in range(300))
        wf._refused("laptop-eye", "send", "stale", None, S2 + 120)
        check(len(wf.refused_at) <= 2, len(wf.refused_at))
        # starting: no send or unlock in the first NONCE_TTL_S
        fresh = mk(S2)
        check(post("/api/send", send_body("lane-a", "x", ts=S2), writer=fresh, now=S2 + 1)[1].get("code")
              == "starting", "the nonce cache is warming")
        # cross-domain: a send signature presented as an unlock (and an answer's as a send) fails
        nn = nonce()
        sb = send_body("lane-a", "x", ts=S2, nn=nn)
        cross = {"device": "laptop-eye", "nonce": nn, "ts": S2, "window_key": b64u(wpub), "attest": sb["attest"]}
        w3 = mk(S2 - NONCE_TTL_S - 1)
        check(post("/api/eye/unlock", cross, writer=w3, now=S2)[1].get("reason") == "wrong-challenge",
              "a send signature is not an unlock")
        ab = answer_body(seq=9)
        ab_send = {"session": "lane-a", "text": "x", "device": "laptop-eye", "nonce": nonce(), "ts": S2,
                   "attest": ab["attest"]}
        check(post("/api/send", ab_send, writer=w3, now=S2)[1].get("reason") in ("wrong-challenge", "sign-count"),
              "an answer signature is not a send")
        # the refusal cap: one line per device per minute
        w4 = mk(S2 - NONCE_TTL_S - 1)
        del got[:]
        for i in range(5):
            post("/api/send", send_body("lane-a", "x", presence=False, ts=S2), writer=w4, now=S2)
        check(len([e for e in got if e.get("state") == ACT_REFUSED]) == 1, "refusals capped per device per minute")
        # S-b: the repeats are held and COUNTED, never dropped: the flush after the minute writes them
        check([e["eye"]["count"] for e in got if e.get("state") == ACT_REFUSED] == [1], "the first line counts itself")
        check(w4.flush_refused(S2 + 30) == [], "nothing is due inside the minute")
        fl = w4.flush_refused(S2 + REFUSED_EVERY_S)
        check([(e["eye"]["device"], e["eye"]["count"]) for e in fl] == [("laptop-eye", 4)], fl)
        check(w4.flush_refused(S2 + 3 * REFUSED_EVERY_S) == [], "a count is written once")
        # past REFUSED_PER_MINUTE lines in a minute: ONE overflow line with the held count, the rest later
        w5 = mk(S2 - NONCE_TTL_S - 1)
        del got[:]
        for i in range(REFUSED_PER_MINUTE + 5):
            w5._refused("dev-%02d" % i, "send", "presence-required", None, S2)
            w5._refused("dev-%02d" % i, "send", "presence-required", None, S2 + 1)
        lines_ = [e["eye"] for e in got if e.get("state") == ACT_REFUSED]
        over = [x for x in lines_ if x["code"] == "overflow"]
        check(len(lines_) == REFUSED_PER_MINUTE + 1 and len(over) == 1, lines_)
        check(over[0]["verb"] == "other" and over[0]["device"] == "" and over[0]["keys"] >= 1 and over[0]["count"] >= 1, over)
        later = [e for e in w5.flush_refused(S2 + 2 * REFUSED_EVERY_S) + w5.flush_refused(S2 + 4 * REFUSED_EVERY_S)
                 if e["eye"]["code"] != "overflow"]
        total = sum(x["count"] for x in lines_ if x["code"] != "overflow") + sum(e["eye"]["count"] for e in later)
        check(total == 2 * (REFUSED_PER_MINUTE + 5), ("every refusal is counted on some device line", total))
        # held devices are bounded; past the bound a refusal is counted as lost on the overflow line
        w6b = mk(S2 - NONCE_TTL_S - 1)
        w6b.refused_times = [S2] * REFUSED_PER_MINUTE
        for i in range(REFUSED_HELD_MAX + 3):
            w6b._refused("dv-%04d" % i, "send", "stale", None, S2)
        check(len(w6b.refused_held) == REFUSED_HELD_MAX, len(w6b.refused_held))
        # condition 1: the drain is OLDEST FIRST-HELD FIRST on both paths, never by name. Device names are
        # chosen to sort first ("000-...", "aaa-..."); the device held longest still gets the one line left.
        def ordered(path):
            wo = mk(S2 - NONCE_TTL_S - 1)
            wo.refused_times = [S2] * REFUSED_PER_MINUTE          # the minute's budget is spent
            wo._refused("zzz-held-longest", "send", "stale", None, S2)
            wo._refused("000-sorts-first", "send", "stale", None, S2 + 10)
            wo._refused("aaa-sorts-second", "send", "stale", None, S2 + 10)
            wo.refused_times = [S2] * (REFUSED_PER_MINUTE - 1)    # one line left in this minute
            del got[:]
            if path == "flush":
                wo.flush_refused(S2 + 30)
            else:                                                  # a refusal from another device drains
                wo._refused("001-trigger", "send", "stale", None, S2 + 30)
            return [e["eye"]["device"] for e in got if e.get("state") == ACT_REFUSED and e["eye"]["code"] != "overflow"]
        for path in ("flush", "note"):
            check(ordered(path) == ["zzz-held-longest"], ("oldest first-held first, not by name", path))
        # ties (the same first-held time) go by arrival, never alphabetically
        wo = mk(S2 - NONCE_TTL_S - 1)
        wo.refused_times = [S2] * REFUSED_PER_MINUTE
        wo._refused("zzz-came-first", "send", "stale", None, S2)
        wo._refused("aaa-came-second", "send", "stale", None, S2)
        wo.refused_times = [S2] * (REFUSED_PER_MINUTE - 1)
        del got[:]
        wo.flush_refused(S2 + 30)
        check([e["eye"]["device"] for e in got if e.get("state") == ACT_REFUSED and e["eye"]["code"] != "overflow"]
              == ["zzz-came-first"], ("a tie goes by arrival", got))
        # every kind here wakes, and the act line's payload is identifiers only
        for k in KINDS:
            ev = _line(k, "eye", {"device": "laptop-eye", "door": "port"}, "x", T)
            check(C.quiet_info(ev) == "" and C.event_noise(ev) is None, "%s must wake" % k)
        for door in ("port", "unix", None):
            for prot in (True, False):
                for att_ in (True, False):
                    ev = C.eye_act_event(device="laptop-eye", verb="send", session="s", mid="m", protected=prot,
                                         attached=att_, now=T)
                    if door is None:
                        ev["eye"].pop("door")
                    else:
                        ev["eye"]["door"] = door
                    check(C.quiet_info(ev) == "", "loud while EYE_ACT_QUIET_ALLOWED is False")
                    check(bool(C.eye_act_quiet(ev, allowed=True)) == (door == "port" and not prot and not att_),
                          "with the constant true only port, unprotected, unattached is quiet")
        check(C.EYE_ACT_QUIET_ALLOWED is False, "the constant ships False")
        ev = C.eye_act_event(device="laptop-eye", verb="send", session="s", mid="m", protected=False,
                             attached=False, now=T)
        check(set(ev["eye"]) <= {"door", "device", "verb", "session", "host", "mid", "request", "protected",
                                 "attached", "via"}, ev)
        check(_enqueue_refusal({"error": "text too long", "size": 9, "limit": 3}) ==
              {"code": "text-too-long", "size": 9, "limit": 3, "error": "not queued: text-too-long"}, "codes")
        check(_enqueue_refusal({"error": "ids collide", "refused": True, "ids_collide": True})["code"]
              == "ids-collide", "ids-collide")
        check(post("/api/nothing", {}, writer=w4, now=S2)[0] == 404, "other paths are not found")
    finally:
        C.append_event = saved_append
        O.OVERRIDE_OPERATOR = saved_op
        shutil.rmtree(tmp, ignore_errors=True)
    return n[0]


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        print("selftest ok — %d checks" % selftest())
        sys.exit(0)
    sys.exit(2)
