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
to one bucket every key shares (FAIL_MAX a minute; past it they are 429, one waking line a minute, and a Hello
answer is 429 good or bad, before its ask is looked up).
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
  answer by the silent key  {domain: DEVICE_ANSWER_DOMAIN, v, typ: "ask-answer", device, host, kid, id, ask_sha256,
           gated, nonce, ts, choice (an index) | verb}   (input only: recorded with `grant: no`, and --verify
           never passes on it)
  unlock  {domain: UNLOCK_DOMAIN, v, verb: "unlock", device, host, nonce, ts, window_key}
  send    {domain: SEND_DOMAIN, v, verb: "send", device, session, host, text_sha256, collapse, nonce, ts}
  read    {domain: READ_DOMAIN, v, verb: "read", device, session, host, nonce, ts}   (the silent key or a presence
           assertion; it opens one session's chat, as _stem_chat serves it, to that device for READ_S)

THE SEND WINDOW, SERVER-SIDE (the security review's C13, S-6). An unlock is a presence assertion that also
names `window_key`, a fresh Ed25519 public key the eye holds in memory. Until min(now, ts + FUTURE_S) +
WINDOW_S (a hard 10 minutes from the Hello), a send to a session that is NOT protected may be signed by
that window key instead (`{alg: "window-ed25519", sig}` over the same 32-byte challenge), which needs no
prompt. A send to a PROTECTED session needs its own presence assertion every time. With no open window
every send needs a presence assertion. Windows live in memory only: a restart closes them.

THE SILENT DEVICE KEY (the no-Hello ruling, 2026-12-24). A paired device's second key, `assurance: device`,
signs a SEND with no prompt: `{alg: "device-es256", kid, signature}`, signature over the same 32-byte challenge. It is
kept in a map of its own (device_keys), so it can never sign a Hello answer or an unlock. It may send to any
session but those the OPERATOR lists (presence_listed), unless `stem-keys policy` set the device to
presence; DEVICE_RATES caps it; its line says via "device" and names the kid. Such a send is an ordinary
message, never an approval.

WHAT AN EYE SEND TYPES (MF-1, S-10). The text, prefixed `[eye:<device>] `: a click's, never the operator's
typed words, and never a typed grant. A collapse key becomes `eye:<device>:<key>`, so it can only replace
the same device's own pending send.

PROTECTED (C14, MF-1). By name in code, casefolded: ALWAYS_PROTECTED (the coordinating session and the
security review's session) and C.CONDUCTOR_NAME; every session whose name ends with one of
PROTECTED_SUFFIXES; every session a pane with an @cc_role belongs to (the `roles` hook); the names in
$STEM_EYE_PROTECTED_SESSIONS (read once, at import, and REQUIRED, empty for none: unset, every write is 503
`protected-list-unset` and door_may_start() is False); and the operator's personal list. The personal list
ABSENT protects nothing more; PRESENT but unreadable or untrusted, or NAMED by $STEM_PERSONAL_SESSIONS and
missing, protects EVERY target and writes one
waking `eye-protected-list` line per change of state, with a count and never a name (N-6).

REPLAY AND FRESHNESS FOR SENDS AND UNLOCKS (C12). `ts` must be within STALE_S in the past and FUTURE_S in
the future; a `nonce` is accepted once. The nonce cache is in memory and bounded (NONCE_MAX live nonces;
past that, nothing more is accepted until some expire: fail closed), so a restart forgets it. Two rules stand
in for it. The newest ts each key has spent is on disk (LAST_TS_FILE) BEFORE the act, and after a restart
nothing of that key at or under it is accepted; a ts that cannot be kept refuses the act (503 `not-saved`).
Where that is not known (no file, one that cannot be trusted, a key not in it), nothing with a ts up to this
start + FUTURE_S is accepted (503 `starting`): what was accepted before the start had no later one. A body
nested past the parser's depth, or a string holding a lone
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
#: A device's SILENT key: ES256 over the 32 challenge bytes, no prompt, no presence claimed. Sends only.
DEVICE_ALG = "device-es256"
#: What a send may be signed with, for /api/health (an eye uses its silent key only where this lists it).
SEND_ALGS = (ALG, WINDOW_ALG, DEVICE_ALG)
#: What an ANSWER may be signed with, likewise: never the window key.
ANSWER_ALGS = (ALG, DEVICE_ALG)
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
READ_DOMAIN = "brainstem.eye-read.v1"
DEVICE_ANSWER_DOMAIN = "brainstem.eye-device-answer.v1"
WINDOW_S = 600
READ_S = 600                    # how long one signed read request opens a session's chat for its device
READS_MAX = 16                  # sessions one device may have open at once; past that its oldest closes
READS_PER_HOUR = 30             # openings by one device past which one line an hour wakes
READ_PAGES_PER_MIN = 60
READ_SLOTS = 2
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
#: VERIFIED silent-key signatures per key, (seconds, most): the no-Hello ruling's caps.
DEVICE_RATES = ((60, 20), (3600, 300))
#: VERIFIED silent answers per device, (seconds, most), on top of DEVICE_RATES. One the ask then refused counts too.
DEVICE_ANSWERS = (600, 10)
#: Nonces of capped (429) silent sends kept per key, apart from the shared store: a flood closes only its own key.
DEVICE_BURNT_MAX = 512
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
#: The newest `ts` each key has spent, so that a restart cannot forget it: {"version": 1, "last": {kid: ts}}.
LAST_TS_FILE = "eye-last-ts.json"
PROTECTED_SUFFIXES = ("-steward",)
#: Protected IN CODE (the eye-writes security ruling, MF-1): the coordinating session and the security
#: review's session, by name, compared casefolded. Never config: a missing env var or personal list
#: cannot unprotect them.
ALWAYS_PROTECTED = ("conductor", "bosun")
#: The operator's own protected names, comma-separated, EMPTY for none. REQUIRED: with it unset (or naming no valid
#: session) the write routes refuse everything, 503 `protected-list-unset` (MF-1, fail closed).
PROTECTED_ENV = "STEM_EYE_PROTECTED_SESSIONS"
#: The prefix stemd puts on every text an eye send types (MF-1): text that carries it is a click's,
#: never the operator's typed words, and never a typed grant.
TEXT_PREFIX = "[eye:%s] "
#: Says to the queue op "this send came through the eye door and its signature verified". An OBJECT, compared
#: by identity: no request body or socket line can carry it, while `source` and `actor` are any caller's claim.
EYE_DOOR_MARK = object()
#: The ask kinds an eye answer may close (S-2): a choice or an approve/deny. A free-text answer, a
#: live-control grant and a secret are never answered through the eye.
EYE_ANSWER_KINDS = ("choose", "approve")
#: The write routes a door serves with eye_write_post, for its route table.
WRITE_ROUTES = (("POST", "/api/requests/<id>/respond"), ("POST", "/api/eye/unlock"), ("POST", "/api/eye/read"),
                ("POST", "/api/send"))

ACT_REFUSED = "eye-act-refused"
EYE_READ = C.EYE_READ
RATE_EXCEEDED = "answer-rate-exceeded"
PROTECTED_LIST = "eye-protected-list"
KINDS = (C.EYE_ACT, ACT_REFUSED, RATE_EXCEEDED, PROTECTED_LIST, EYE_READ)

RESPOND_RE = re.compile(r"^/api/requests/([A-Za-z0-9_.-]{1,64})/respond$")
NAME_RE = re.compile(r"[a-z0-9-]{3,32}\Z")
CODE_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}\Z")
NONCE_RE = re.compile(r"[A-Za-z0-9_-]{16,64}\Z")
SESSION_RE = re.compile(r"[A-Za-z0-9_.@:+-]{1,128}\Z")
COLLAPSE_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")
SEND_FIELDS = ("session", "text", "collapse", "device", "nonce", "ts", "attest")
UNLOCK_FIELDS = ("device", "nonce", "ts", "window_key", "attest")
READ_FIELDS = ("device", "session", "nonce", "ts", "attest")
DEVICE_ANSWER_FIELDS = ("kind", "version", "ask_sha256", "gated", "choice", "decision", "device", "nonce", "ts", "attest")
SHA_RE = re.compile(r"[0-9a-f]{64}\Z")
#: Fields only stemd sets (SC-06): naming one is 400 bad-field, as is any other unknown field.
FORCED_FIELDS = ("source", "actor", "env", "host", "allow_dead", "resolver", "login")

#: Hooks stemd fills in at import (the respond route, this node's name, the attached check, the personal
#: list's path and whether it was named). A selftest passes its own to Writer.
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


def device_answer_object(device, host, kid, rid, ask_sha256, gated, nonce, ts, choice=None, decision=None):
    """What the silent key signs to answer an ask: the ask by its own hash and its gated class ("" for none), the
    option by index (the hash fixes the options and their order) or the decision, and this node."""
    obj = {"domain": DEVICE_ANSWER_DOMAIN, "v": 1, "typ": "ask-answer", "device": device, "host": host, "kid": kid,
           "id": rid, "ask_sha256": ask_sha256, "gated": gated, "nonce": nonce, "ts": ts}
    if choice is not None:
        obj["choice"] = choice
    if decision is not None:
        obj["verb"] = decision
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


def read_object(device, session, host, nonce, ts):
    """What a device's silent key signs to read one session's chat for READ_S (docs/EYE-WRITES.md)."""
    return {"domain": READ_DOMAIN, "v": 1, "verb": "read", "device": device, "session": session, "host": host,
            "nonce": nonce, "ts": ts}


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
    """The names in $STEM_EYE_PROTECTED_SESSIONS, casefolded; an EMPTY set when it is set to nothing (the
    operator said "none"); None when it is unset, names nobody (`,`) or holds any name that is not a valid
    session (then the write routes refuse: MF-1)."""
    raw = (os.environ if environ is None else environ).get(PROTECTED_ENV)
    if raw is None:
        return None
    if not raw.strip():
        return frozenset()
    parts = [x.strip() for x in raw.split(",") if x.strip()]
    if not parts or not all(SESSION_RE.match(x) for x in parts):
        return None                     # one bad name closes them all: dropped, it would go unprotected
    return frozenset(x.casefold() for x in parts)


ENV_PROTECTED = _env_protected()


def door_may_start(env=None):
    """(True, "") when the write routes may be served, else (False, reason). The door calls this at
    start and serves no write route while it is False; Writer.post refuses on the same rule."""
    if (ENV_PROTECTED if env is None else env) is None:
        return False, "%s is unset or names no valid session (set it empty for none)" % PROTECTED_ENV
    return True, ""


def personal_state(path, named=False):
    """("absent", set()) when the personal list does not exist and nobody named one (a fresh install), ("ok", names), or
    ("unreadable", reason) when it is there but cannot be trusted: wrong owner or mode, a symlink, too
    large, or anything _stem_remote_send.parse_personal does not take. Distinct on purpose (the C14 ruling). `named` is true
    when $STEM_PERSONAL_SESSIONS names the path: a named list that is not there is lost, not empty, so it is
    ("unreadable", "missing"). A dangling symlink is there, and untrusted."""
    import _stem_remote_send as RSEND
    try:
        os.lstat(path)
    except FileNotFoundError:
        return ("unreadable", "missing") if named else ("absent", frozenset())
    except OSError:
        return "unreadable", "unstattable"
    text = RSEND._read_trusted(path)
    if text is None:
        return "unreadable", "untrusted"
    names, why = RSEND.parse_personal(text)             # one parser with remote send, mid-turn and the ssh door
    return ("unreadable", why) if names is None else ("ok", names)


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


def _write_synced(target, text):
    """`text` in `target`, 0600, replaced in one step, and on disk when this returns: the file is synced before the
    rename and the directory after it. OSError otherwise, and then nobody may count on it."""
    folder = os.path.dirname(target)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-eye-last-ts-")       # mkstemp makes it 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if os.name != "nt":                     # Windows has no sync of a directory
        dfd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)


class Writer(object):
    """The writes' state: nonces, windows, the rate, the signCounts, the refusal cap. Thread-safe.

    `keys` () -> {kid: es256 entry} (default: answer-keys.json's es256 keys, device denial applied);
    `device_state` (label, now) -> state (default: the eye device store, via _stem_operator);
    `hooks` the respond/node/attached/personal_path/personal_named/roles callables (default: HOOKS, filled by stemd);
    `env` the $STEM_EYE_PROTECTED_SESSIONS names (default: read at import; None means unset, and then
    every write is refused); `always` more names protected beside ALWAYS_PROTECTED (never fewer)."""

    def __init__(self, home=None, append=None, hooks=None, keys=None, device_state=None, now=None,
                 always=None, use=None, env=False, device_keys=None, send_auth=None):
        self.home = home
        self.append = append or C.append_event
        self.hooks = hooks
        self._keys = keys
        self._device_keys, self._send_auth = device_keys, send_auth
        self._device_state = device_state
        self.started = time.time() if now is None else now
        self.env = ENV_PROTECTED if env is False else (None if env is None else
                                                        frozenset(x.casefold() for x in env))
        self.always = (frozenset(x.casefold() for x in ALWAYS_PROTECTED + (C.CONDUCTOR_NAME,) + tuple(always or ()))
                       | (self.env or frozenset()))
        self.use = use
        self.lock = threading.RLock()
        self.nonces = {}                    # nonce -> expiry
        self.windows = {}                   # device -> {kid, pub, until}
        self.reads = {}                     # (device, session) -> {kid, pass, until, pages}: chats open to read
        self.read_times, self.read_slots = [], threading.BoundedSemaphore(READ_SLOTS)
        self.read_opens, self.read_said = {}, {}       # device -> its openings this hour; when it was last said
        self.rate = {}                      # kid -> [ts of VERIFIED signatures]
        self.rate_said = {}                 # kid -> ts of the last answer-rate-exceeded
        self.device_rate = {}               # kid -> [ts of verified silent-key signatures], at most an hour's
        self.answer_times = {}              # device -> [ts of verified silent answers], DEVICE_ANSWERS' span
        self.device_burnt = {}              # kid -> {nonce of a capped send: until}; "" = the key is closed until then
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
        self.floor = None                   # kid -> the newest ts spent before this start, as read from LAST_TS_FILE
        self.last_ts = {}                   # kid -> the newest ts spent, as it is on disk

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

    def device_keys(self):
        """{kid: entry} of the silent send keys. A map of its own: keys() never holds one, so an answer
        and an unlock cannot be signed by one whatever envelope it is put in."""
        if self._device_keys is not None:
            return self._device_keys()
        if self._keys is not None:
            return {}
        import _stem_operator as O
        return O.answer_keys(self.home, note="problems").get("device_send") or {}

    def only_device(self):
        """The one device the operator's key store names, revoked ones counted, or None when it names none or
        several, or cannot be read. A read on the door does not say which device asks: this is what it may assume."""
        try:
            names = {e.get("label") for held in (self.keys(), self.device_keys()) for e in held.values()}
        except Exception:          # noqa: BLE001 - not known is not one
            return None
        return names.pop() if len(names) == 1 else None

    def send_auth(self, device):
        """"device" or "presence": the operator's policy for this device's sends, read every time."""
        if self._send_auth is not None:
            return self._send_auth(device)
        if self._keys is not None:
            return "device"
        import _stem_operator as O
        return O.send_auth(device, O.answer_keys(self.home, note="problems"))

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

    # -- the newest ts each key has spent (the restart ruling) -------------------------------------

    def _floor_of(self, kid):
        """The newest ts `kid` had spent when this stemd started, or None when that is not known. Read once, at
        the first signed request: those come through the door alone, so its port is bound by then and no earlier
        stemd still writes the file. Missing, unreadable, not ours, not 0600 or a bad value: not known."""
        with self.lock:
            if self.floor is None:
                import _stem_operator as O
                path, got = os.path.join(self._home(), LAST_TS_FILE), None
                try:
                    if os.name == "nt" or not os.lstat(path).st_mode & 0o077:
                        got = (O.read_config(path)[0] or {}).get("last")
                except OSError:
                    pass
                self.floor = dict((k, v) for k, v in (got if isinstance(got, dict) else {}).items()
                                  if A.KID_RE.match(k) and type(v) is int and v > 0)
                self.last_ts = dict(self.floor)
            return self.floor.get(kid)

    def _keep_ts(self, kid, ts):
        """True once `ts`, or a newer one of `kid`'s, is on disk: called for every nonce that is spent, BEFORE the
        act. False when it could not be written: the caller then refuses. The value only goes up."""
        with self.lock:
            self._floor_of(kid)
            if ts <= self.last_ts.get(kid, 0):
                return True
            last = dict(self.last_ts, **{kid: ts})
            try:
                _write_synced(os.path.join(self._home(), LAST_TS_FILE),
                              json.dumps({"version": 1, "last": last}, sort_keys=True) + "\n")
            except OSError:
                sys.stderr.write("stemd: eye writes: could not write %s: the send or unlock is refused\n" % LAST_TS_FILE)
                return False
            self.last_ts = last
            return True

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

    def _burnt(self, kid, nonce, now):
        """Was `nonce` on a send of `kid`'s that the cap refused? Then it is spent."""
        with self.lock:
            return self.device_burnt.get(kid, {}).get(nonce, 0) > now

    def _device_rate(self, kid, device, now, nonce=None, verb="send"):
        """None, and the signature counted, while `kid` is inside every DEVICE_RATES cap; else the 429, and
        one waking line per key per minute. Called only after the signature verified. A refused one is not
        counted, so the list is bounded and the cap frees up as time passes, but its `nonce` is spent. Past
        DEVICE_BURNT_MAX of those the key itself is closed for NONCE_TTL_S from the last, when all are stale."""
        with self.lock:
            ts = [t for t in self.device_rate.get(kid, []) if now - t < DEVICE_RATES[-1][0]]
            self.device_rate[kid] = ts
            burnt = dict((k, v) for k, v in self.device_burnt.get(kid, {}).items() if v > now)
            self.device_burnt[kid] = burnt
            over = [(span, most, sorted(ts)[-most]) for span, most in DEVICE_RATES
                    if sum(1 for t in ts if now - t < span) >= most]
            if not over and "" not in burnt:
                ts.append(now)
                return None
            if nonce is not None:
                burnt[nonce if len(burnt) < DEVICE_BURNT_MAX else ""] = now + NONCE_TTL_S
            span, most = (over[-1] if over else DEVICE_RATES[0])[:2]    # the longest cap reached
            until = max([o[2] + o[0] for o in over] + [burnt.get("", 0)])       # when a send fits again
            say = now - self.rate_said.get(kid, -RATE_WINDOW_S) >= RATE_WINDOW_S
            if say:
                self.rate_said[kid] = now
        if say:
            self._write(_line(RATE_EXCEEDED, "eye", {"kid": kid, "device": device, "verb": verb, "door": "port",
                                                     "limit": most, "scope": "device-%ds" % span},
                              "eye send key %s (%s) passed %d sends in %d s" % (kid, device, most, span), now))
        return _refusal(429, "rate-limited", None, retry_after=int(until - now) + 1)

    def _answer_rate(self, kid, device, now):
        """None, and the answer counted, while `device` is inside DEVICE_ANSWERS; else the 429 and its waking line."""
        span, most = DEVICE_ANSWERS
        with self.lock:
            ts = self.answer_times[device] = [t for t in self.answer_times.get(device, []) if now - t < span]
            if len(ts) < most:
                ts.append(now)
                return None
            until, key = min(ts) + span, "answers:" + device
            say = now - self.rate_said.get(key, -RATE_WINDOW_S) >= RATE_WINDOW_S
            if say:
                self.rate_said[key] = now
        if say:
            self._write(_line(RATE_EXCEEDED, "eye", {"kid": kid, "device": device, "verb": "answer", "door": "port",
                                                     "limit": most, "scope": "answers-%ds" % span},
                              "eye device %s passed %d answers in %d s" % (device, most, span), now))
        return _refusal(429, "rate-limited", None, retry_after=max(1, int(until - now) + 1))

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

    def _fail_full(self, now):
        """Is the shared failure bucket past FAIL_MAX? Asked before a Hello answer's ask is looked up."""
        with self.lock:
            self.fails = [t for t in self.fails if now - t < RATE_WINDOW_S]
            return len(self.fails) > FAIL_MAX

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
        signature is checked, so every refusal but `starting` is 422 bad_attest (S-1). The kid the body names
        only picks the floor: another key's name makes the signature fail."""
        ts, nonce = body.get("ts"), body.get("nonce")
        if type(ts) is not int or not isinstance(nonce, str) or not NONCE_RE.match(nonce):
            return self._pre(device, verb, now, "bad-field")
        if ts < now - STALE_S or ts > now + FUTURE_S:
            return self._pre(device, verb, now, "stale")
        # Nonces from before a restart are forgotten. What was spent then has a ts at or under the key's floor;
        # with no floor, one of at most this start + FUTURE_S, because a later one was in nobody's future yet.
        att = body.get("attest")
        att = att if isinstance(att, dict) else {}
        kid = (self.windows.get(device) or {}).get("kid") if att.get("alg") == WINDOW_ALG else att.get("kid")
        floor = self._floor_of(kid) if isinstance(kid, str) else None
        if floor is None:
            until = int(self.started + FUTURE_S)
            if ts <= until:
                return _refusal(503, "starting", None, retry_after=max(1, until + 1 - int(now)))
        elif ts <= floor:
            return self._pre(device, verb, now, "replay")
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

    def _unsaved(self, device, verb, nonce, now):
        """The refusal when a spent nonce's ts could not be kept: nothing was done, and the nonce is spent."""
        self._spend(nonce, now)
        return self._deny(device, verb, now, 503, "not-saved")

    # -- the protected set ----------------------------------------------------------------------

    def protected(self, session, now):
        """C14 and MF-1, computed once per request: the same value decides the check and goes on the
        line. Names compare casefolded (N-4). Protected: ALWAYS_PROTECTED and the env names, a name
        ending in PROTECTED_SUFFIXES, a session whose panes (or panes it owns) carry any @cc_role
        (the `roles` hook, as remote send's guard reads them; a hook that fails protects), and the
        personal list (absent: nothing more; unreadable, or named and missing: everything)."""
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
        return self._on_personal_list(session, now)

    def _on_personal_list(self, session, now):
        """The ONE reading of the operator's personal list, for protected() and presence_listed(): True when it names
        `session` (_stem_remote_send.listed, the match every typing path uses) and True for every session when it is
        unreadable, or named by $STEM_PERSONAL_SESSIONS and missing. Absent and unnamed: nobody."""
        path = (self._hook("personal_path") or (lambda: os.path.join(self._home(), "personal-sessions.json")))()
        state, what = personal_state(path, bool((self._hook("personal_named") or (lambda: False))()))
        self._note_plist(state, what, now)
        if state == "unreadable":
            return True
        import _stem_remote_send as RSEND
        return RSEND.listed(session, what)

    def presence_listed(self, session, now):
        """Must a SILENT-KEY send to `session` ask for presence instead? Only the operator's own lists say so:
        $STEM_EYE_PROTECTED_SESSIONS and the personal list (absent: nobody; unreadable: everybody). Not the
        names, suffixes and roles protected in code: the no-Hello ruling gives those up for these sends,
        because such a send is an ordinary message and never an approval."""
        s = session.casefold()
        if s in (self.env or ()):
            return True
        return self._on_personal_list(session, now)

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
        if path == "/api/eye/read":
            return self.read(body, now)
        if path == "/api/send":
            return self.send(body, now, enqueue)
        return 404, {"error": "not found", "code": "not-found"}

    def answer(self, rid, headers, body, now):
        """SC-11: the respond route's own checks, with a device assertion in place of the ed25519
        attest. The resolver is the operator's, stamped here; a body naming one is refused.

        S-1: until the assertion has verified, every refusal is 422 bad_attest, whatever the ask's
        state (missing, answered, changed, of a kind the eye may not answer) or the key's; the cause
        is on the eye-act-refused line. Each counts as a failure, and past FAIL_MAX a minute every Hello answer is
        the same 429 before its ask is looked up. After it verified, the route's own status and code stand. An
        exact resubmit of an answer already recorded is the route's idempotent 200 replay only when
        its assertion is the one recorded (respond_http compares them)."""
        import _stem_operator as O
        device = body.get("device")
        if any(f in body for f in FORCED_FIELDS) or not isinstance(device, str) or not NAME_RE.match(device):
            return self._pre(device, "answer", now, "bad-field")
        att = body.get("attest")
        if isinstance(att, dict) and att.get("alg") == DEVICE_ALG:
            return self._answer_silent(rid, headers, body, att, device, now)
        if not isinstance(att, dict) or att.get("alg") != ALG:
            return self._pre(device, "answer", now, "presence-required", "no-device-assertion")
        if self._fail_full(now):         # every one of them, good or bad: a 429 for some would tell the asks apart
            return self._deny(device, "answer", now, 429, "rate-limited", "failures", retry_after=RATE_WINDOW_S)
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
            # Counted whatever stopped it: were only an open ask's failures counted, the limit itself would tell
            self._failed("answer", now)
            if check.failed:
                return self._pre(device, "answer", now, "presence-failed", check.failed)
            return self._pre(device, "answer", now, code if CODE_RE.match(code) else "refused")
        out["code"] = code
        return status, out

    def _answer_silent(self, rid, headers, body, att, device, now):
        """An answer signed by the silent key (the silent-answers ruling, 2026-12-25): INPUT, never a grant. The signature
        is checked over what the BODY claims, before the ask is looked at, so an unsigned caller learns nothing and
        a signed one is told what is wrong. Only then does the respond route compare the claim with the ask."""
        import _stem_operator as O
        c, dec, gated, skid = body.get("choice"), body.get("decision"), body.get("gated"), att.get("kid")
        if set(body) - set(DEVICE_ANSWER_FIELDS) or ("choice" in body) == ("decision" in body) \
                or ("choice" in body and (type(c) is not int or not 0 <= c < C.BOARD_MAX_OPTIONS)) \
                or ("decision" in body and dec not in ("approve", "deny")) \
                or not isinstance(skid, str) or not A.KID_RE.match(skid) \
                or not isinstance(gated, str) or gated not in ("",) + C.GATED_CLASSES \
                or not isinstance(body.get("ask_sha256"), str) or not SHA_RE.match(body["ask_sha256"]):
            return self._pre(device, "answer", now, "bad-field")
        stale = self._fresh(body, device, "answer", now)
        if stale:
            return stale
        resolver, respond = O.resolver_of(O.operator(self.home)), self._hook("respond")
        if resolver is None:
            return 503, {"error": "answering is closed: operator.json is not configured",
                         "code": "operator_not_configured"}
        if respond is None:
            return 503, {"error": "answering is not wired here", "code": "unavailable"}
        node = self._hook("node")
        host = node() if node else ""
        obj = device_answer_object(device, host, skid, rid, body["ask_sha256"], gated, body["nonce"], body["ts"],
                                   choice=c, decision=dec)
        bad = self._read_silent(body, att, device, challenge(obj), now, verb="answer")
        if bad:
            return bad
        kid = att["kid"]
        capped = self._answer_rate(kid, device, now)
        if capped:
            return capped
        check = _SilentAnswer(self, self.device_keys().get(kid), kid, device, now, dict(body, host=host))
        said = dict((k, body[k]) for k in ("kind", "version", "ask_sha256", "choice", "decision") if k in body)
        status, out = respond(rid, dict(said, attest=att, answered_at=body["ts"], seq=1, resolver=resolver),
                              (headers or {}).get("Idempotency-Key"), eye=check)
        out = dict(out) if isinstance(out, dict) else {"error": "unavailable"}
        if status == 200 and out.get("ok"):
            self._write(C.eye_act_event(device=device, verb="answer", request=rid, protected=False, attached=False,
                                        via="device", kid=kid, gated=gated, now=now))
            return status, out
        code = out.get("code") or RESPOND_CODES.get(status, "refused")
        out["code"] = "answered" if code == "different_answer" else code
        if code == "answer-in-session":
            self._refused(device, "answer", code, "protected", now)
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
        if not self._keep_ts(att["kid"], body["ts"]):
            return self._unsaved(device, "unlock", body["nonce"], now)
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

    def _ask_presence(self, device, kid, why, now, verb="send"):
        """The 403 for a VERIFIED silent send or read that needs presence. Its waking line is written AT ONCE, one per
        refusal: never held or counted with others, as _refused does (the ruling's condition). DEVICE_RATES
        bounds it, because the cap was checked first. The device's own policy is named over HTTP; a listed
        session is not."""
        self._write(_line(ACT_REFUSED, "eye", {"device": device, "verb": verb, "code": "presence-required",
                                               "reason": why, "door": "port", "count": 1, "kid": kid},
                          "eye %s refused for device %s (presence-required, %s)" % (verb, device, why), now))
        return _refusal(403, "presence-required", why if why == "send-auth" else None)

    def _device_check(self, device, att, chal, now):
        """None when `att` is `device`'s silent key's signature over `chal`, else (code, reason). The key is
        active, enrolled as assurance `device`, labelled `device`, and the device holds eye-act now."""
        kid = att.get("kid")
        if set(att) != {"alg", "kid", "signature"} or not isinstance(kid, str) or not A.KID_RE.match(kid):
            return "key-not-enrolled", "bad-kid"
        entry = self.device_keys().get(kid)
        if not isinstance(entry, dict) or entry.get("alg") != "es256" or entry.get("status") != "active" \
                or entry.get("assurance") != "device":
            return "key-not-enrolled", "kid-not-pinned"
        if entry.get("label") != device:
            return "key-not-this-device", None
        if self.device_state(device, now) != "live-act":
            return "key-not-this-device", "device-not-eye-act"
        sig = A.b64url_decode(att.get("signature"))
        if sig is None or not p256_verify(A.b64url_decode(entry["pub"]), chal, sig, use=self.use):
            return "presence-failed", "bad-signature"
        return None

    # -- reading a chat (the scrollback ruling, 2026-12-25) ------------------------------------------

    def read(self, body, now):
        """A signature over read_object opens ONE session's chat to ITS device for READ_S: the silent key's, or a
        presence assertion, which is the only one a device whose policy is `presence` may use. The answer
        carries a pass, kept here only as a hash, that every page must show (chat_page). Nonce, ts, the saved time
        and DEVICE_RATES are a send's. Whatever the session is, the answer to a good signature that opens nothing is
        404 `no-chat`, so it tells no session apart; nothing at all is said before the signature verified."""
        device, session = body.get("device"), body.get("session")
        if set(body) - set(READ_FIELDS) or not (isinstance(device, str) and NAME_RE.match(device)
                                                and isinstance(session, str) and SESSION_RE.match(session)):
            return self._pre(device, "read", now, "bad-field")
        att = body.get("attest")
        alg = att.get("alg") if isinstance(att, dict) else None
        if alg not in (ALG, DEVICE_ALG):
            return self._pre(device, "read", now, "bad-field")
        stale = self._fresh(body, device, "read", now)
        if stale:
            return stale
        node = self._hook("node")
        obj = read_object(device, session, node() if node else "", body["nonce"], body["ts"])
        if alg == ALG:
            bad = self._presence(att, device, "read", obj, now)
            if bad:
                return bad
            if not self._spend(body["nonce"], now):
                return self._deny(device, "read", now, 403, "replay")
            if not self._keep_ts(att["kid"], body["ts"]):
                return self._unsaved(device, "read", body["nonce"], now)
        else:
            bad = self._read_silent(body, att, device, challenge(obj), now)
            if bad:
                return bad
        kid = att["kid"]
        if self.presence_listed(session, now):
            self._refused(device, "read", "no-chat", "protected", now)
            return _refusal(404, "no-chat")
        if not self._chat_file(session):
            return _refusal(404, "no-chat")
        token, until = b64u(os.urandom(32)), int(now) + READ_S
        policy = "device" if alg == DEVICE_ALG else self.send_auth(device)     # the policy it was opened UNDER
        with self.lock:
            ended = [self._read_ended(k, now) for k in self._reads_due(now) + [(device, session)] if k in self.reads]
            mine = sorted((r["until"], k) for k, r in self.reads.items() if k[0] == device)
            ended += [self._read_ended(k, now) for _until, k in mine[:max(0, len(mine) - READS_MAX + 1)]]
            self.reads[(device, session)] = {"kid": kid, "pass": hashlib.sha256(token.encode("ascii")).digest(),
                                             "until": until, "pages": 0, "policy": policy, "alg": alg}
            opens = self.read_opens[device] = [t for t in self.read_opens.get(device, []) if now - t < 3600] + [now]
            many = len(opens) > READS_PER_HOUR and now - self.read_said.get(device, -3600) >= 3600
            if many:
                self.read_said[device] = now
        for ev in ended:
            self._write(ev)
        self._write(_line(EYE_READ, "eye", {"device": device, "verb": "read", "door": "port", "kid": kid,
                                            "session": session, "change": "opened", "until": until},
                          "eye device %s may read the chat of %s until %d" % (device, session, until), now))
        if many:                        # the one eye-read line that wakes: C.eye_read_quiet knows only the other two
            self._write(_line(EYE_READ, "eye", {"device": device, "verb": "read", "door": "port", "kid": kid, "change": "many",
                                                "count": len(opens)},
                              "eye device %s opened %d chats within an hour" % (device, len(opens)), now))
        return 200, {"ok": True, "session": session, "pass": token, "until": until}

    def _read_silent(self, body, att, device, chal, now, verb="read"):
        """None when the silent key signed this read (or answer), else the refusal: the checks of a silent send, in its order."""
        failed = self._device_check(device, att, chal, now)
        if failed:
            if self._failed(verb, now):
                return self._deny(device, verb, now, 429, "rate-limited", "failures", retry_after=RATE_WINDOW_S)
            return self._pre(device, verb, now, *failed)
        kid = att["kid"]
        if self._burnt(kid, body["nonce"], now):
            return self._pre(device, verb, now, "replay")
        if not self._keep_ts(kid, body["ts"]):
            return self._unsaved(device, verb, body["nonce"], now)
        capped = self._device_rate(kid, device, now, body["nonce"], verb=verb)
        if capped:
            return capped
        if not self._spend(body["nonce"], now):
            return self._deny(device, verb, now, 403, "replay")
        if self.send_auth(device) != "device":
            return self._ask_presence(device, kid=kid, why="send-auth", now=now, verb=verb)
        return None

    def _chat_file(self, session):
        import _stem_chat as CHAT
        find = self._hook("chat_file") or CHAT.find
        try:
            return find(session)
        except Exception:               # noqa: BLE001 - a session that cannot be looked up has no chat
            return ""

    def _reads_due(self, now):
        return [k for k, r in self.reads.items() if r["until"] <= now]

    def _read_ended(self, key, now):
        """The line that closes a window: how many pages were read. Called with the lock held."""
        r = self.reads.pop(key)
        return _line(EYE_READ, "eye", {"device": key[0], "verb": "read", "door": "port", "kid": r["kid"], "session": key[1],
                                       "change": "ended", "pages": r["pages"]},
                     "eye device %s read %d pages of the chat of %s" % (key[0], r["pages"], key[1]), now)

    def _read_live(self, key, win, now):
        """Does the window still stand? Its key in force and its device's own, the device with eye-act, the send
        policy the one it was opened under, the session on no list."""
        if win["alg"] == ALG:
            ok = self._key(win["kid"], key[0], now)[1] is None
        else:
            e = self.device_keys().get(win["kid"])
            ok = (isinstance(e, dict) and e.get("alg") == "es256" and e.get("status") == "active"
                  and e.get("assurance") == "device" and e.get("label") == key[0]
                  and self.device_state(key[0], now) == "live-act")
        return ok and self.send_auth(key[0]) == win["policy"] and not self.presence_listed(key[1], now)

    def _read_drop(self, key, win, now):
        """End one window, and say so, unless it already ended or was opened again."""
        with self.lock:
            ended = self._read_ended(key, now) if self.reads.get(key) is win else None
        if ended:
            self._write(ended)
        return ended

    def flush_reads(self, now=None):
        """End the windows whose time is over, and those that no longer stand, so a pass is dropped within a flush
        even when nobody reads. stemd calls this from the door's flush loop."""
        now = time.time() if now is None else now
        with self.lock:
            held = list(self.reads.items())
        return [ev for ev in (self._read_drop(k, r, now) for k, r in held
                              if r["until"] <= now or not self._read_live(k, r, now)) if ev]

    def chat_page(self, session, token, before=None, now=None):
        """(status, json) for one page. Without the pass of an open window for exactly this session: 401, the same
        whatever the session is. The key, its device and the personal list are looked at again for every page, so
        a key that is revoked or removed, and a session put on the list, end the window at once. Only a reader with
        its pass can meet the page limits, so nobody else can use them up."""
        import _stem_chat as CHAT
        now = time.time() if now is None else now
        nope = 401, {"error": "not open: sign a read request first", "code": "read-not-open"}
        if not isinstance(token, str) or not 40 <= len(token) <= 64 or not token.isascii():
            return nope
        digest = hashlib.sha256(token.encode("ascii")).digest()
        with self.lock:
            key, win = next(((k, r) for k, r in self.reads.items() if hmac.compare_digest(r["pass"], digest)), (None, None))
        if key is None or key[1] != session or win["until"] <= now:
            return nope
        if not self._read_live(key, win, now):
            self._read_drop(key, win, now)
            return nope
        with self.lock:
            self.read_times = [t for t in self.read_times if now - t < 60]
            if len(self.read_times) >= READ_PAGES_PER_MIN:
                return _refusal(429, "rate-limited", None, retry_after=int(60 - (now - self.read_times[0])) + 1)
            self.read_times.append(now)
        if not self.read_slots.acquire(blocking=False):
            return _refusal(503, "busy", None, retry_after=1)
        try:
            path = self._chat_file(session)
            got = CHAT.page(path, before) if path else None
        except OSError:
            got = None
        finally:
            self.read_slots.release()
        if got is None:
            return _refusal(404, "no-chat")
        if got.get("changed"):
            return _refusal(409, "chat-changed")
        with self.lock:
            win["pages"] += 1
        return 200, dict(got, session=session)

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
        spent = False
        if alg == ALG:
            bad = self._presence(att, device, "send", obj, now)
            if bad:
                return bad
            via, kid = "presence", att["kid"]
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
            elif self.send_auth(device) != "device":
                failed = ("presence-required", "send-auth")     # presence on EVERY send: no window either
            if failed:
                if self._failed("send", now):
                    return self._deny(device, "send", now, 429, "rate-limited", "failures",
                                      retry_after=RATE_WINDOW_S)
                return self._pre(device, "send", now, *failed)
            if not self._rate_ok(win["kid"], device, "send", now):
                return self._deny(device, "send", now, 429, "rate-limited", None, retry_after=RATE_WINDOW_S)
            via, kid = "window", win["kid"]
        elif alg == DEVICE_ALG:
            # THE SILENT KEY (the no-Hello ruling): no presence, so nothing it signs is ever an approval.
            # A signature that fails is 422 like any other (S-1), in the shared failure bucket.
            failed = self._device_check(device, att, chal, now)
            if failed:
                if self._failed("send", now):
                    return self._deny(device, "send", now, 429, "rate-limited", "failures",
                                      retry_after=RATE_WINDOW_S)
                return self._pre(device, "send", now, *failed)
            # Verified: from here the eye may be told that it must ask for the Hello. The cap comes first and
            # the nonce is spent whatever follows, so a refused send is never replayed, and the bounded nonce
            # store fills no faster than the cap lets it.
            if self._burnt(att["kid"], body["nonce"], now):
                return self._pre(device, "send", now, "replay")
            if not self._keep_ts(att["kid"], body["ts"]):         # before the cap and the policy: both spend it
                return self._unsaved(device, "send", body["nonce"], now)
            capped = self._device_rate(att["kid"], device, now, body["nonce"])
            if capped:
                return capped
            if not self._spend(body["nonce"], now):
                return self._deny(device, "send", now, 403, "replay")
            spent = True
            if self.send_auth(device) != "device":
                return self._ask_presence(device, kid=att["kid"], why="send-auth", now=now)
            if self.presence_listed(session, now):
                return self._ask_presence(device, kid=att["kid"], why="protected", now=now)
            via, kid = "device", att["kid"]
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
        if not spent and not self._spend(body["nonce"], now):
            return self._deny(device, "send", now, 403, "replay")
        if not spent and not self._keep_ts(kid, body["ts"]):
            return self._unsaved(device, "send", body["nonce"], now)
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
                                    via=via, kid=kid, now=now,
                                    delivery="immediate" if q.get("delivery") == "immediate" else "queued"))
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
    #: how the key was used, for the record; and the gated class the signature names (None: it names none)
    assurance = "click"
    signed_gated = None

    def __init__(self, writer, entry, kid, device, now):
        self.w, self.entry, self.kid, self.device, self.now = writer, entry, kid, device, now
        self.failed = None              # why the assertion did not verify (None: not reached, or it did)
        self.verified = False           # the signature verified and the signCount moved forward
        self.rate_limited = False       # verified, but past RATE_MAX this minute

    def marks(self, item):
        """What the answer lines say of an answer from the eye: input, whatever the ask, and its gated class."""
        out = {"via": "eye-device", "eye_device": self.device, "assurance": self.assurance, "grant": "no"}
        if item.get("gated"):
            out["gated"] = item["gated"]
        return out

    def listed(self, item):
        """Is the ask of a session on the operator's own two lists: filed under it, or asked by it?"""
        return any(self.w.presence_listed(s, self.now) for s in (item.get("project"), item.get("by"))
                   if isinstance(s, str) and s)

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


class _SilentAnswer(_AnswerCheck):
    """The silent key's answer, whose signature has ALREADY verified over the body's own ask hash and gated class. The
    respond route compares both with the ask as it stands; nothing is left to verify here."""

    assurance = "device"

    def __init__(self, writer, entry, kid, device, now, signed):
        _AnswerCheck.__init__(self, writer, entry, kid, device, now)
        self.verified, self.signed, self.signed_gated = True, signed, signed["gated"]

    def verify_answer(self, item, att, answered_at, seq, kw, now=None):
        return True, self.kid

    def recorded(self, att):
        """The envelope and what else was signed that the answer line does not already say."""
        return {"alg": att["alg"], "kid": self.kid, "signature": att["signature"], "nonce": self.signed["nonce"],
                "ts": self.signed["ts"], "host": self.signed["host"]}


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
        return handler._h("enqueue", dict(args, eye_door=EYE_DOOR_MARK), getattr(handler, "queues", None))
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
            x = Writer(home=tmp, append=got.append, hooks=hooks, keys=lambda: keys,
                       device_state=lambda label, now: states.get(label, "unknown"), now=now, env=env)
            x.floor = {}            # started on an empty state folder; the restart part below reads the file
            return x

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
        forged["ask"].update(resolver="eye:laptop-eye", eye_device="laptop-eye", why=C.DISMISS_WHY, outcome=C.DISMISS_OUTCOME,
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
        # a MIRRORED approve (its text stripped, as the mirror does) is never closed here: refused, by name, once signed
        far = C.ask_event("20991126-e7e7e7", C.ASK_OPEN, "harbor", now=T - 60)
        far["ask"]["kind"] = "approve"
        far.update(origin="node-2", origin_offset=7)
        FAR = "/api/requests/20991126-e7e7e7/respond"
        lines.append(json.dumps(far))
        try:
            check(pitem("20991126-e7e7e7").get("origin") == "node-2" and "origin" not in pub_item, "the feed names its machine")
            mine_ = body_for("20991126-e7e7e7", "approve", count=0, decision="approve")
            st, out = post(FAR, mine_, writer=mk(), idem="20991126-e7e7e7")
            check((st, out.get("code"), out.get("origin")) == (409, "asked-elsewhere", "node-2"), (st, out))
            mine_["attest"]["signature"] = answer_body()["attest"]["signature"]
            check(sc(post(FAR, mine_, writer=mk(), idem="20991126-e7e7e7")) == BA, "and nothing is said of it unsigned")
            check(not [e for e in got if e.get("state") in (C.EYE_ACT, C.ASK_RESOLVED, R.RESPONDED)], "no line closes it")
        finally:
            lines.pop()
        # the good answer: same lines as a card click apart from attest, answered_at and seq
        del got[:]
        good_body = answer_body(choice=1, seq=3)
        st, out = post(RP, good_body, idem=IDEM)
        check((st, out) == (200, {"ok": True, "id": IDEM}), (st, out))
        res = [e for e in got if e.get("state") == C.ASK_RESOLVED]
        acts = [e for e in got if e.get("state") == C.EYE_ACT]
        check(len(res) == 1 and res[0]["ask"]["resolver"] == "eye:laptop-eye" and res[0]["ask"]["choice"] == 1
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
            # the silent key NEVER verifies a recorded answer, read from a real answer-keys.json that holds
            # both of this device's keys: the click key's line verifies there, the silent key's does not
            import _stem_winacl as WACL_
            dk = TK.KEY_D + 11
            dkid = kid_of(TK.pub_raw(dk))
            kf, saved_kf = os.path.join(tmp, "answer-keys.json"), (O._home, O.OVERRIDE_KEYS)
            with open(kf, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "keys": {kid: entry, dkid: {
                    "alg": "es256", "status": "active", "pub": b64u(TK.pub_raw(dk)), "label": "laptop-eye",
                    "assurance": "device"}}}, f)
            os.chmod(kf, 0o600)
            WACL_.fixture_owner_only(kf)
            try:
                O._home, O.OVERRIDE_KEYS = (lambda home: tmp), None
                real = O.answer_keys(note="none")
                check(sorted(real["es256"]) == [kid] and dkid not in real["keys"] and sorted(real["device_send"]) == [dkid],
                      real)
                att_ = answer_body(choice=1, seq=3, dkey=dk, dkid=dkid)["attest"]
                bare = {"alg": DEVICE_ALG, "kid": dkid, "signature": att_["signature"]}
                for what, a_, want in (("the click key", res[0]["ask"]["attest"], True),
                                       ("the silent key as a WebAuthn answer", recorded(att_), False),
                                       ("the silent envelope", bare, False)):
                    line_ = json.dumps(dict(res[0], ask=dict(res[0]["ask"], attest=a_)))
                    got_ = R.verified_answer(IDEM, lines + [line_], now=T, op=OP, allow_eye=True, keys=real["keys"],
                                             eye_keys=real["es256"])
                    check(got_[0] is want, (what, got_))
                # which one device a read on the door may be taken for, from the same real file
                check(Writer(home=tmp).only_device() == "laptop-eye", "one device, two keys")
                with open(kf, encoding="utf-8") as f:
                    two = json.load(f)
                two["keys"][dkid]["label"] = "other-eye"
                for text, what in ((json.dumps(two), "two devices"), ('{"version": 1, "keys": {}}', "none"), ("{", "unreadable")):
                    with open(kf, "w", encoding="utf-8") as f:
                        f.write(text)
                    check(Writer(home=tmp).only_device() is None, what)
            finally:
                O._home, O.OVERRIDE_KEYS = saved_kf
                os.unlink(kf)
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
        check(post("/api/eye/unlock", unlock_body(S - 50), writer=w6, now=S)[1].get("window_until")
              == S - 50 + FUTURE_S + WINDOW_S, "a late unlock: from its ts (+ FUTURE_S at most)")
        check(post("/api/eye/unlock", unlock_body(S + FUTURE_S), writer=w6, now=S)[1].get("window_until")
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
        for bad in ("mine", {"name": "mine"}, {"session": ""}, {"session": 7}, None):
            with open(plist, "w", encoding="utf-8") as f:
                f.write(json.dumps({"sessions": [{"session": "other"}, bad]}))
            os.chmod(plist, 0o600)
            check(personal_state(plist) == ("unreadable", "bad-entry"), ("an entry without a session name", bad))
        # one parser and one match rule with remote send and the door (addendum 5): the reason goes on the waking line
        for raw, why in (("[" * 60000, "too-deep"), ('{"sessions": [{"session": "mine"}], "sessions": []}', "duplicate-key"),
                         ('{"sessions": [{"session": "mine "}]}', "bad-entry"), ('{"sessions": [{"session": "mi\\u001bne"}]}', "bad-entry")):
            with open(plist, "w", encoding="utf-8") as f:
                f.write(raw)
            os.chmod(plist, 0o600)
            check(personal_state(plist) == ("unreadable", why), (why, personal_state(plist)))
            wd = mk(S2 - NONCE_TTL_S - 1)
            wd.windows["laptop-eye"] = {"kid": kid, "pub": wpub, "until": S + 10 * WINDOW_S}
            del got[:]
            check(sc(post("/api/send", send_body("lane-c", "x", presence=False, window=wseed, ts=S2), writer=wd, now=S2)) == BA,
                  ("no window send with such a list", why))
            pl = [e["eye"] for e in got if e.get("state") == PROTECTED_LIST]
            check(pl == [{"change": "unreadable", "reason": why}], (why, pl))
        os.unlink(plist)
        # NAMED BUT MISSING (security review ruling, 2026-12-24): $STEM_PERSONAL_SESSIONS names a list that
        # is not there, so it is lost, not empty: no window send to anyone, a send with its own presence is
        # still accepted, and one waking line says so. Not named and absent, everything is as it was.
        check(personal_state(plist) == ("absent", frozenset()) and personal_state(plist, named=False)[0] == "absent"
              and personal_state(plist, named=True) == ("unreadable", "missing"), "named and missing")
        for named in (True, False):
            hooks["personal_named"] = lambda n=named: n
            wn = mk(S2 - NONCE_TTL_S - 1)
            wn.windows["laptop-eye"] = {"kid": kid, "pub": wpub, "until": S + 10 * WINDOW_S}
            del got[:]
            res = [sc(post("/api/send", send_body(who, "x", presence=False, window=wseed, ts=S2), writer=wn, now=S2))
                   for who in ("lane-c", "lane-d")]
            check(res == ([BA, BA] if named else [(200, None)] * 2), ("window sends, named %s" % named, res))
            st, out = post("/api/send", send_body("lane-c", "hello", ts=S2), writer=wn, now=S2)
            check(st == 200, ("its own presence, named %s" % named, st, out))
            act = [e["eye"] for e in got if e.get("state") == C.EYE_ACT][-1]
            check((act["via"], act["protected"]) == ("presence", named), act)
            pl = [e for e in got if e.get("state") == PROTECTED_LIST]
            check([e["eye"] for e in pl] == ([{"change": "unreadable", "reason": "missing"}] if named else []), pl)
            check(all(C.quiet_info(e) == "" for e in pl), "it wakes")
        del hooks["personal_named"]
        if os.name != "nt":
            os.symlink(os.path.join(tmp, "nowhere.json"), plist)       # a dangling symlink is there, named or not
            check(personal_state(plist) == personal_state(plist, named=True) == ("unreadable", "untrusted"), "dangling")
            os.unlink(plist)
        # A SEND TO A PERSONAL SESSION NEEDS uv=1 (security review ruling, 2026-12-24): the user was verified, not
        # only a touch. With a good list that names the target, with a list that cannot be read, and with a named
        # list that is missing: up=1 uv=0 is refused and queues nothing, uv=1 is accepted and marked protected.
        for what, text in (("listed", json.dumps({"sessions": [{"session": "mine"}]})), ("unreadable", "{not json"),
                           ("missing", None)):
            if text is not None:
                with open(plist, "w", encoding="utf-8") as f:
                    f.write(text)
                os.chmod(plist, 0o600)
                WACL.fixture_owner_only(plist)
            hooks["personal_named"] = lambda: True
            check(personal_state(plist, named=True)[0] == ("ok" if what == "listed" else "unreadable"), what)
            wu = mk(S2 - NONCE_TTL_S - 1)
            nq = len(queued)
            del got[:]
            st, out = post("/api/send", send_body("mine", "touch only", ts=S2, flags=0x01), writer=wu, now=S2)
            check((st, out.get("code"), out.get("reason")) == (403, "presence-failed", "uv-not-set"),
                  ("uv=0 to a personal session, list %s" % what, st, out))
            # no other name for the algorithm gets round it: only ALG, WINDOW_ALG and DEVICE_ALG are read at all
            for alg in (None, "es256", "ed25519", ALG.upper(), WINDOW_ALG, DEVICE_ALG):
                b = send_body("mine", "touch only", ts=S2, flags=0x01)
                b["attest"]["alg"] = alg
                check(sc(post("/api/send", b, writer=wu, now=S2)) == BA, ("uv=0, alg %r, list %s" % (alg, what)))
            check(len(queued) == nq and not [e for e in got if e.get("state") == C.EYE_ACT],
                  ("uv=0 types nothing, list %s" % what, queued[nq:]))
            st, out = post("/api/send", send_body("mine", "verified", ts=S2), writer=wu, now=S2)
            act = [e["eye"] for e in got if e.get("state") == C.EYE_ACT]
            check(st == 200 and len(queued) == nq + 1 and len(act) == 1 and act[0]["protected"] is True
                  and act[0]["via"] == "presence", ("uv=1 to a personal session, list %s" % what, st, out, act))
            # ...nor does an unlock without uv open a window
            un = nonce()
            uo = unlock_object("laptop-eye", "node-1", un, S2, b64u(wpub))
            ctr[0] += 1
            st, out = post("/api/eye/unlock", {"device": "laptop-eye", "nonce": un, "ts": S2, "window_key": b64u(wpub),
                                               "attest": dict(TK.assertion(d, challenge(uo), flags=0x01, count=ctr[0]),
                                                              kid=kid)}, writer=wu, now=S2)
            check((st, out.get("reason")) == (403, "uv-not-set") and not wu.windows, ("an unlock without uv", st, out))
            if text is not None:
                os.unlink(plist)
        del hooks["personal_named"]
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
        # THE SILENT SEND KEY (the no-Hello ruling, 2026-12-24). Set-and-empty names nobody; garbage does not
        check(_env_protected({PROTECTED_ENV: ""}) == frozenset() and _env_protected({PROTECTED_ENV: "  "}) == frozenset()
              and _env_protected({PROTECTED_ENV: "!!"}) is None and door_may_start(frozenset()) == (True, ""), "empty is none")
        check(all(_env_protected({PROTECTED_ENV: v}) is None for v in (",", " , ", ",,", "ops-lane,!!", "a b,x"))
              and _env_protected({PROTECTED_ENV: "ops-lane,"}) == frozenset(["ops-lane"]), "one bad name closes them all")
        sd = TK.KEY_D + 11
        spub = TK.pub_raw(sd)
        skid = kid_of(spub)
        skey = {"alg": "es256", "status": "active", "pub": b64u(spub), "label": "laptop-eye", "assurance": "device"}
        skeys, policy = {skid: skey}, {}

        def mkd(env=(), now=S2 - NONCE_TTL_S - 1):
            x = mk(now, env=env)
            x._device_keys, x._send_auth = (lambda: skeys), (lambda dev: policy.get(dev, "device"))
            return x

        def silent(session, text="hi", dkey=sd, skid_=skid, device="laptop-eye", ts=S2, signed=None, **att):
            nn = nonce()
            o = send_object(device, session, "node-1", signed or text, None, nn, ts)
            return {"session": session, "text": text, "device": device, "nonce": nn, "ts": ts,
                    "attest": dict({"alg": DEVICE_ALG, "kid": skid_, "signature": b64u(TK.sign(dkey, challenge(o)))}, **att)}
        for b in backends:
            wb = mkd()
            wb.use = b
            check(post("/api/send", silent("lane-a"), writer=wb, now=S2)[0] == 200, "a silent send on " + b)
        wd = mkd()
        del got[:], queued[:]
        one = silent("lane-a", "zq-silent-text")
        check(post("/api/send", one, writer=wd, now=S2)[0] == 200, "a silent send")
        check(queued[-1]["text"] == "[eye:laptop-eye] zq-silent-text" and queued[-1]["source"] == "eye", queued)
        act = [e["eye"] for e in got if e.get("state") == C.EYE_ACT]
        check(len(act) == 1 and act[0]["via"] == "device" and act[0]["kid"] == skid and act[0]["verb"] == "send", act)
        check("zq-silent-text" not in json.dumps(got) and C.quiet_info(got[-1]) == "", "no text, and it wakes")
        check(sc(post("/api/send", one, writer=wd, now=S2)) == BA, "its nonce is spent")
        # every session, the ones protected in code included: the line still says protected
        for who in ("conductor", "bosun", "ops-steward", "lead-pane"):
            del got[:]
            check(post("/api/send", silent(who), writer=wd, now=S2)[0] == 200, who)
            check([e["eye"]["protected"] for e in got if e.get("state") == C.EYE_ACT] == [True], (who, got))
        # the operator's presence list asks for the Hello, and the Hello passes
        wl = mkd(env=("ops-lane",))
        n_q = len(queued)
        st, out = post("/api/send", silent("Ops-Lane"), writer=wl, now=S2)
        check((st, out.get("code"), out.get("reason")) == (403, "presence-required", None), (st, out))
        check(len(queued) == n_q and post("/api/send", silent("conductor"), writer=wl, now=S2)[0] == 200, "only the listed")
        held_ = silent("ops-lane")
        check(sc(post("/api/send", held_, writer=wl, now=S2)) == (403, "presence-required")
              and sc(post("/api/send", held_, writer=wl, now=S2)) == BA, "that 403 spent the nonce")
        # its line is never held: one each, at once, even with this device's minute already used
        del got[:]
        for i in range(1, 4):
            check(sc(post("/api/send", silent("ops-lane"), writer=wl, now=S2)) == (403, "presence-required"), i)
            asked = [e for e in got if e.get("state") == ACT_REFUSED and e["eye"]["code"] == "presence-required"]
            check(len(asked) == i and asked[-1]["eye"]["reason"] == "protected" and asked[-1]["eye"]["kid"] == skid
                  and "ops-lane" not in json.dumps(asked) and C.quiet_info(asked[-1]) == "", asked)
        check(sc(post("/api/send", silent("ops-lane", dkey=other_d), writer=wl, now=S2)) == BA,
              "a listed session with a bad signature is the uniform 422")
        check(post("/api/send", send_body("ops-lane", "x", ts=S2), writer=wl, now=S2)[0] == 200, "presence passes")
        for text_, why in (('{"sessions": [{"host": "h", "session": "mine"}]}', "listed"), ("not json", "unreadable")):
            with open(plist, "w", encoding="utf-8") as f:
                f.write(text_)
            os.chmod(plist, 0o600)
            WACL.fixture_owner_only(plist)
            check(sc(post("/api/send", silent("mine"), writer=wl, now=S2)) == (403, "presence-required"), why)
            check((post("/api/send", silent("lane-a"), writer=wl, now=S2)[0] == 200) == (why == "listed"), why)
        os.unlink(plist)
        # NAMED BUT MISSING asks for the Hello everywhere, as it does for a window send, and a listed name matches
        # whatever its letter case (one list, one match rule: _on_personal_list)
        for named, ok in ((True, False), (False, True)):
            hooks["personal_named"] = lambda v=named: v
            wm = mkd()
            check((post("/api/send", silent("lane-a"), writer=wm, now=S2)[0] == 200) is ok, ("a silent send, named %s" % named))
        del hooks["personal_named"]
        with open(plist, "w", encoding="utf-8") as f:
            f.write(json.dumps({"sessions": [{"host": "h", "session": "Mine"}]}))
        os.chmod(plist, 0o600)
        WACL.fixture_owner_only(plist)
        check(sc(post("/api/send", silent("mINE"), writer=mkd(), now=S2)) == (403, "presence-required"), "letter case aside")
        os.unlink(plist)
        # the policy: presence on EVERY send, so neither the silent key nor a window signs one; read at once
        policy["laptop-eye"] = "presence"
        st, out = post("/api/send", silent("lane-a"), writer=wd, now=S2)
        check((st, out.get("code"), out.get("reason")) == (403, "presence-required", "send-auth"), (st, out))
        held_ = silent("lane-a")
        check(sc(post("/api/send", held_, writer=wd, now=S2)) == (403, "presence-required"), "presence, again")
        policy.clear()
        check(sc(post("/api/send", held_, writer=wd, now=S2)) == BA, "its nonce is spent, though the policy changed back")
        policy["laptop-eye"] = "presence"
        check(sc(post("/api/send", silent("lane-a", dkey=other_d), writer=wd, now=S2)) == BA,
              "a bad signature under presence is the uniform 422")
        check(post("/api/eye/unlock", unlock_body(S2), writer=wd, now=S2)[0] == 200, "an unlock")
        wb_ = send_body("lane-a", "x", presence=False, window=wseed, ts=S2)
        check(sc(post("/api/send", wb_, writer=wd, now=S2)) == BA, "a window send is refused under presence")
        check(post("/api/send", send_body("lane-a", "x", ts=S2), writer=wd, now=S2)[0] == 200, "the Hello passes")
        policy.clear()
        check(post("/api/send", send_body("lane-a", "x", presence=False, window=wseed, ts=S2), writer=wd, now=S2)[0] == 200,
              "and the window again, with the policy back")
        # what it must refuse, each 422 with nothing queued
        n_q, states["phone-eye"] = len(queued), "live-act"
        good_ = silent("lane-a")
        raw_rs = b"".join(v.to_bytes(32, "big") for v in der_decode(A.b64url_decode(good_["attest"]["signature"])))
        for what, bad_ in (
                ("another key's signature", silent("lane-a", dkey=other_d)),
                ("a changed text", silent("lane-a", "hi", signed="ho")),
                ("raw r and s, not DER", dict(good_, attest=dict(good_["attest"], signature=b64u(raw_rs)))),
                ("another device's name", silent("lane-a", device="phone-eye")),
                ("an unknown kid", silent("lane-a", skid_="0" * 16)),
                ("the Hello key in the silent envelope", silent("lane-a", dkey=d, skid_=kid)),
                ("a field too many", silent("lane-a", note="x")),
                ("a kid that is no string", silent("lane-a", skid_=["x"]))):
            check(sc(post("/api/send", bad_, writer=wd, now=S2)) == BA, what)
        for status, state, what in (("revoked", "live-act", "a revoked key"), ("active", "live-read", "no eye-act"),
                                    ("active", "revoked", "a revoked device")):
            skeys[skid], states["laptop-eye"] = dict(skey, status=status), state
            check(sc(post("/api/send", silent("lane-a"), writer=wd, now=S2)) == BA, what)
        skeys[skid], states["laptop-eye"] = skey, "live-act"
        # NEVER an answer or an unlock, in either envelope, even with every presence flag set by hand
        def forged_presence(body):
            return dict(body, attest=dict(body["attest"], kid=skid))
        fa = answer_body(seq=9, dkey=sd, dkid=skid)
        fu = unlock_body(S2)
        fu["attest"] = dict(TK.assertion(sd, challenge(unlock_object("laptop-eye", "node-1", fu["nonce"], S2, fu["window_key"])),
                                         count=0), kid=skid)
        fs = forged_presence(send_body("lane-a", "x", dkey=sd, ts=S2))
        ans_silent = dict(answer_body(seq=9), attest=silent("lane-a")["attest"])
        unl_silent = dict(unlock_body(S2), attest=silent("lane-a")["attest"])
        for what, path, b, idem in (("answer, forged presence", RP, fa, IDEM), ("answer, silent", RP, ans_silent, IDEM),
                                    ("unlock, forged presence", "/api/eye/unlock", fu, None),
                                    ("unlock, silent", "/api/eye/unlock", unl_silent, None),
                                    ("send, forged presence", "/api/send", fs, None)):
            check(sc(post(path, b, writer=wd, now=S2, idem=idem)) == BA, what)
        check(len(queued) == n_q, "nothing refused was queued")
        # the caps: 20 a minute through the route, one waking line; the hour by the counter itself
        wr = mkd()
        del got[:]
        codes = [sc(post("/api/send", silent("lane-a"), writer=wr, now=S2)) for _ in range(DEVICE_RATES[0][1] + 2)]
        check(codes == [(200, None)] * 20 + [(429, "rate-limited")] * 2, codes)
        over = [e for e in got if e.get("state") in (RATE_EXCEEDED, ACT_REFUSED)]
        check(len(over) == 1 and over[0]["eye"]["scope"] == "device-60s" and over[0]["eye"]["limit"] == 20
              and over[0]["eye"]["kid"] == skid and C.quiet_info(over[0]) == "", over)
        check(C.never_hold(over[0]) == C.marker_wakes(over[0]) == RATE_EXCEEDED, ("a rotating Conductor is told of a device cap", over))
        check(post("/api/send", silent("lane-a", ts=S2 + 61), writer=wr, now=S2 + 61)[0] == 200, "a minute later")
        # (a) a 403 counts towards the cap, for every session
        wc = mkd(env=("ops-lane",))
        codes = [sc(post("/api/send", silent("ops-lane"), writer=wc, now=S2)) for _ in range(20)]
        check(codes == [(403, "presence-required")] * 20
              and sc(post("/api/send", silent("lane-a"), writer=wc, now=S2)) == (429, "rate-limited"), codes)
        # a 429 spends its nonce: once the cap frees, that body is a replay and a new one passes
        wc = mkd()
        for i in range(20):
            check(post("/api/send", silent("lane-a", ts=S2), writer=wc, now=S2)[0] == 200, i)
        late = silent("lane-a", ts=S2 + 30)
        check(sc(post("/api/send", late, writer=wc, now=S2 + 30)) == (429, "rate-limited"), "capped")
        check(sc(post("/api/send", late, writer=wc, now=S2 + 61)) == BA, "a capped body is spent")
        check(post("/api/send", silent("lane-a", ts=S2 + 61), writer=wc, now=S2 + 61)[0] == 200, "a new one passes")
        # a flood of capped sends closes its own key only: bounded, and the shared nonce store is untouched
        wc = mkd()
        for i in range(DEVICE_BURNT_MAX + 40):
            wc._device_rate(skid, "laptop-eye", S2, "n%d" % i)
        check(len(wc.device_burnt[skid]) <= DEVICE_BURNT_MAX + 1 and not wc.nonces, len(wc.device_burnt[skid]))
        check(sc(post("/api/send", silent("lane-a", ts=S2 + 61), writer=wc, now=S2 + 61)) == (429, "rate-limited"),
              "closed past the minute")
        check(post("/api/send", send_body("lane-a", "x", ts=S2 + 61), writer=wc, now=S2 + 61)[0] == 200,
              "the Hello key is not")
        S3 = S2 + 62 + NONCE_TTL_S
        check(post("/api/send", silent("lane-a", ts=S3), writer=wc, now=S3)[0] == 200, "and it opens again")
        wh = mkd()
        check(all(wh._device_rate("k", "laptop-eye", S2 + 4 * i) is None for i in range(300)), "300 in an hour")
        st, out = wh._device_rate("k", "laptop-eye", S2 + 1300)
        check(st == 429 and out["retry_after"] == 3600 - 1300 + 1 and len(wh.device_rate["k"]) == 300, (st, out))
        check(wh._device_rate("k", "laptop-eye", S2 + 3601) is None, "and it frees up")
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
        # starting: with no saved time of the key, nothing signed up to FUTURE_S after the start
        fresh = mk(S2)
        check(post("/api/send", send_body("lane-a", "x", ts=S2), writer=fresh, now=S2 + 1)[1].get("code")
              == "starting", "what was spent before this start is not known")
        # READING A CHAT (the scrollback ruling, 2026-12-25): the silent key opens one session's chat for READ_S
        import _stem_chat as CHAT
        n[0] += CHAT.selftest()
        chats = {}
        for name, said in (("lane-a", "zq-chat-of-a"), ("lane-b", "zq-chat-of-b")):
            chats[name] = os.path.join(tmp, "chat-" + name + ".jsonl")
            with open(chats[name], "w", encoding="utf-8") as f:
                f.write(json.dumps({"type": "user", "message": {"role": "user", "content": said}}) + "\n")
        listed = os.path.join(tmp, "read-personal.json")

        def mkr(**kw):
            x = mkd(**kw)
            x.hooks = dict(x.hooks, chat_file=lambda s: chats.get(s, ""), personal_path=lambda: listed)
            return x

        def ask(session, dkey=sd, skid_=skid, device="laptop-eye", ts=S2, signed=None, domain=None, **more):
            nn = nonce()
            o = dict(read_object(device, signed or session, "node-1", nn, ts), **({"domain": domain} if domain else {}))
            return dict({"session": session, "device": device, "nonce": nn, "ts": ts,
                         "attest": {"alg": DEVICE_ALG, "kid": skid_, "signature": b64u(TK.sign(dkey, challenge(o)))}}, **more)
        wr = mkr()
        del got[:]
        closed = (401, "read-not-open")
        for s in ("lane-a", "lane-b", "no-such-lane"):
            for tok in (None, "", "x" * 43, "\u00e9" * 43, 7):
                check(sc(wr.chat_page(s, tok, now=S2)) == closed, ("an unsigned read", s, tok))
        check(len({json.dumps(wr.chat_page(s, None, now=S2)) for s in ("lane-a", "no-such-lane")}) == 1 and not got,
              "an unsigned read says nothing about the session")
        one = ask("lane-a")
        st, out = post("/api/eye/read", one, writer=wr, now=S2)
        check(st == 200 and out["until"] == int(S2) + READ_S and set(out) == {"ok", "session", "pass", "until"}, (st, out))
        tok = out["pass"]
        st, pg = wr.chat_page("lane-a", tok, now=S2 + 1)
        check(st == 200 and pg["turns"][0]["parts"][0]["text"] == "zq-chat-of-a" and pg["session"] == "lane-a", (st, pg))
        check(sc(wr.chat_page("lane-b", tok, now=S2 + 1)) == closed, "a pass opens its own session only")
        check(sc(wr.chat_page("lane-a", tok, "00000000.5", now=S2 + 1)) == (409, "chat-changed"), "another conversation's cursor")
        check(sc(post("/api/eye/read", one, writer=wr, now=S2)) == (422, "bad_attest"), "a read request is good once")
        check(wr.chat_page("lane-a", tok, now=S2 + READ_S - 1)[0] == 200
              and sc(wr.chat_page("lane-a", tok, now=S2 + READ_S)) == closed, "the window ends")
        wr.flush_reads(now=S2 + READ_S)
        lines = [e for e in got if e.get("state") == EYE_READ]
        check([(e["eye"]["change"], e["eye"].get("pages")) for e in lines] == [("opened", None), ("ended", 2)], lines)
        check(all(e["eye"]["kid"] == skid and e["eye"]["device"] == "laptop-eye" and e["eye"]["session"] == "lane-a" for e in lines)
              and "zq-chat" not in json.dumps(got) and tok not in json.dumps(got), "the lines say who and what, never text or the pass")
        # what does not open one: each before the signature verified, so all alike
        wr = mkr()
        for bad in (ask("lane-a", dkey=sd + 1), ask("lane-a", signed="lane-b"), ask("lane-a", domain=SEND_DOMAIN), ask("lane-a", skid_=kid),
                    ask("lane-a", device="other-eye"), ask("lane-a", ts=S2 - NONCE_TTL_S - 60), ask("lane-a", text="x"),
                    dict(ask("lane-a"), attest={"alg": WINDOW_ALG, "kid": kid}), dict(ask("lane-a"), attest=None), ask("no such lane")):
            check(sc(post("/api/eye/read", bad, writer=wr, now=S2)) == (422, "bad_attest") and not wr.reads, bad)
        # after it verified, one answer for every session that has no chat to give
        with open(listed, "w", encoding="utf-8") as f:
            f.write('{"version": 1, "sessions": ["not", "valid"')
        os.chmod(listed, 0o600)
        check(sc(post("/api/eye/read", ask("lane-a"), writer=wr, now=S2)) == (404, "no-chat"), "an unreadable personal list refuses every session")
        os.unlink(listed)
        wp = mkr(env=("lane-a",))
        check(sc(post("/api/eye/read", ask("lane-a"), writer=wp, now=S2)) == (404, "no-chat"), "a listed session")
        check(post("/api/eye/read", ask("lane-b"), writer=wp, now=S2)[0] == 200, "one that is not listed")
        check(sc(post("/api/eye/read", ask("no-such-lane"), writer=wr, now=S2)) == (404, "no-chat"), "no chat")
        # a key that is revoked or removed, a device that loses eye-act, a session that is listed: the window ends at once
        for how in ("revoked", "removed", "device", "policy", "listed"):
            wr, state = mkr(), ["live-act"]
            wr._device_state = lambda label, now, st_=state: st_[0]
            tok = post("/api/eye/read", ask("lane-a"), writer=wr, now=S2)[1]["pass"]
            check(wr.chat_page("lane-a", tok, now=S2)[0] == 200, how)
            if how == "revoked":
                wr._device_keys = lambda: {skid: dict(skey, status="revoked")}
            elif how == "removed":
                wr._device_keys = lambda: {}
            elif how == "policy":
                wr._send_auth = lambda dev: "presence"
            elif how == "device":
                state[0] = "live-read"
            else:
                wr.env = frozenset(["lane-a"])
            check(sc(wr.chat_page("lane-a", tok, now=S2)) == closed and not wr.reads, ("the window ends at once", how))
        # nobody reads: the flush ends such a window all the same, and leaves one that stands alone
        wr, held = mkr(), dict(skeys)
        wr._device_keys = lambda held_=held: held_
        check(post("/api/eye/read", ask("lane-b"), writer=wr, now=S2)[0] == 200 and wr.flush_reads(now=S2) == [] and wr.reads, "it stands")
        held.clear()
        check([e["eye"]["change"] for e in wr.flush_reads(now=S2)] == ["ended"] and not wr.reads, "the flush drops the pass")
        # the audit lines are quiet, and only stemd's own two; a device that opens a great many in an hour wakes, once
        wr = mkr()
        del got[:]
        for i in range(READS_PER_HOUR + 3):
            at = S2 + 100 * i
            check(post("/api/eye/read", ask("lane-a", ts=at), writer=wr, now=at)[0] == 200, i)
        lines = [e for e in got if e.get("state") == EYE_READ]
        loud = [e for e in lines if not C.quiet_info(e)]
        check([(e["eye"]["change"], e["eye"]["count"]) for e in loud] == [("many", READS_PER_HOUR + 1)] and len(lines) > 2 * READS_PER_HOUR, loud)
        for e in ([x for x in lines if x["eye"]["change"] == c][0] for c in ("opened", "ended")):
            check(C.quiet_info(e) == EYE_READ and C.event_noise(e) is None, e)
            for bad in (dict(e, source="x"), dict(e, origin="peer-a"), dict(e, session="lane-a"), dict(e, eye=None), dict(e, msg="decision needed: drop it?"),
                        dict(e, eye=dict(e["eye"], door="unix")), dict(e, eye=dict(e["eye"], verb="send")), dict(e, eye=dict(e["eye"], change=["opened"])),
                        dict(e, eye=dict(e["eye"], until=True, pages=True)), dict(e, eye=dict(e["eye"], until=None, pages=None))):
                check(C.quiet_info(bad) == "", ("wakes", bad))
        # ASKED EVERY TIME (the second addendum): a device whose policy is `presence` opens a chat with a Hello only
        def hello(session, device="laptop-eye", ts=S2):
            nn = nonce()
            ctr[0] += 1
            o = read_object(device, session, "node-1", nn, ts)
            return {"session": session, "device": device, "nonce": nn, "ts": ts,
                    "attest": dict(TK.assertion(d, challenge(o), count=ctr[0]), kid=kid)}
        wr = mkr()
        policy["laptop-eye"] = "presence"
        try:
            del got[:]
            held_ = ask("lane-a")
            st, out = post("/api/eye/read", held_, writer=wr, now=S2)
            check((st, out.get("code"), out.get("reason")) == (403, "presence-required", "send-auth") and not wr.reads, (st, out))
            line = [e["eye"] for e in got if e.get("state") == ACT_REFUSED]
            check(len(line) == 1 and (line[0]["verb"], line[0]["code"], line[0]["kid"]) == ("read", "presence-required", skid)
                  and not any(C.quiet_info(e) for e in got), got)
            check(sc(post("/api/eye/read", held_, writer=wr, now=S2)) == (422, "bad_attest"), "its nonce is spent")
            forged = ask("lane-a")
            forged["attest"]["signature"] = b64u(der_encode(r0, s0))
            check(sc(post("/api/eye/read", forged, writer=wr, now=S2)) == (422, "bad_attest"), "nothing is said before it verified")
            bad = hello("lane-a")
            bad["attest"]["signature"] = b64u(der_encode(r0, s0))
            other = hello("no-such-lane")
            other["attest"]["signature"] = bad["attest"]["signature"]
            two = [post("/api/eye/read", b, writer=wr, now=S2) for b in (bad, other)]
            check(sc(two[0]) == (403, "presence-failed") and two[0] == two[1] and not wr.reads, ("a forged Hello: a send's answer, whatever the session", two))
            good = hello("lane-a")
            st, out = post("/api/eye/read", good, writer=wr, now=S2)
            check(st == 200 and wr.chat_page("lane-a", out["pass"], now=S2)[0] == 200, (st, out))
            check(post("/api/eye/read", good, writer=wr, now=S2)[0] in (403, 422), "a Hello opens once")
            wr.env = frozenset(["lane-b"])
            check(sc(post("/api/eye/read", hello("lane-b"), writer=wr, now=S2)) == (404, "no-chat"), "a listed session, even with a Hello")
            real_keys, wr._keys = wr._keys, lambda: {}
            check(sc(wr.chat_page("lane-a", out["pass"], now=S2)) == closed and not wr.reads, "the Hello's key removed")
            wr._keys = real_keys
            tok = post("/api/eye/read", hello("lane-a"), writer=wr, now=S2)[1]["pass"]
            policy["laptop-eye"] = "device"
            check(sc(wr.chat_page("lane-a", tok, now=S2)) == closed, "any change of the policy ends it")
        finally:
            policy.pop("laptop-eye", None)
        check(post("/api/eye/read", ask("lane-a"), writer=wr, now=S2)[0] == 200
              and post("/api/eye/read", hello("lane-a"), writer=wr, now=S2)[0] == 200, "by default the silent key, or a Hello")
        # caps: a read counts with the sends; pages have a limit of their own that only a reader can use up
        wr = mkr()
        most = DEVICE_RATES[0][1]
        check([post("/api/send", silent("lane-a", "s%d" % i), writer=wr, now=S2)[0] for i in range(most - 1)] == [200] * (most - 1), "sends")
        tok = post("/api/eye/read", ask("lane-a"), writer=wr, now=S2)[1]["pass"]
        check(post("/api/eye/read", ask("lane-b"), writer=wr, now=S2)[0] == 429
              and post("/api/send", silent("lane-a"), writer=wr, now=S2)[0] == 429, "one cap for both")
        for _ in range(READ_PAGES_PER_MIN + 5):
            wr.chat_page("lane-a", "x" * 43, now=S2)
        codes = [wr.chat_page("lane-a", tok, now=S2)[0] for _ in range(READ_PAGES_PER_MIN + 1)]
        check(codes == [200] * READ_PAGES_PER_MIN + [429] and wr.chat_page("lane-a", tok, now=S2 + 61)[0] == 200, codes[-3:])
        for _ in range(READ_SLOTS):
            wr.read_slots.acquire()
        check(sc(wr.chat_page("lane-a", tok, now=S2 + 62)) == (503, "busy"), "two at once")
        for _ in range(READ_SLOTS):
            wr.read_slots.release()
        check(wr.chat_page("lane-a", tok, now=S2 + 62)[0] == 200, "and free again")
        del chats["lane-a"]
        check(sc(wr.chat_page("lane-a", tok, now=S2 + 62)) == (404, "no-chat"), "the chat went away")
        # AN ANSWER BY THE SILENT KEY (the silent-answers ruling, 2026-12-25): input, never a grant
        def opened(aid, kind="choose", project="harbor", text="ship it?", origin=None, **more):
            e = C.ask_event(aid, C.ASK_OPEN, project, "" if origin else text, now=S2 - 60)
            e["ask"].update(kind=kind, **more)
            if kind == "choose":
                e["ask"]["spec"] = {"options": ["main", "dev"]}
            if origin:
                e.update(origin=origin, origin_offset=1)
            return json.dumps(e)
        Q1, Q2, Q3 = "20991126-a1a1a1", "20991126-a2a2a2", "20991126-a3a3a3"
        aboard = [json.dumps(C.board_decide_op("20991126-b0b0b0", "which?", ["x", "y"], now=S2 - 60))]
        alines, clock = [], [S2]
        silent_keys = dict(keys)

        def arespond(rid, body, idem, eye=None):
            if (idem or "") != rid:
                return 422, {"error": "Idempotency-Key must equal the request id"}
            return R.respond_http(rid, body, lines=list(alines), board=list(aboard), op=OP, now=clock[0], eye=eye)

        def mka(**kw):
            x = mkd(**kw)
            x.hooks = dict(x.hooks, respond=arespond, personal_path=lambda: listed)
            return x

        def aitem(rid):
            return R.public_item({i["id"]: i for i in R.collect(alines, aboard)}[rid])

        def sans(rid, item=None, ts=S2, dkey=sd, skid_=skid, signed=None, nn=None, **ans):
            it, nn = item or aitem(rid), nn or nonce()
            ans = ans or {"choice": 1}
            sha, gated = A.ask_sha256(it), it.get("gated", "")
            o = dict(device_answer_object("laptop-eye", "node-1", skid_, rid, sha, gated, nn, ts, **ans), **(signed or {}))
            return dict({"kind": it["kind"], "version": it["version"], "ask_sha256": sha, "gated": gated,
                         "device": "laptop-eye", "nonce": nn, "ts": ts,
                         "attest": {"alg": DEVICE_ALG, "kid": skid_, "signature": b64u(TK.sign(dkey, challenge(o)))}}, **ans)

        def apost(rid, body, x=None, now=S2):
            clock[0] = now
            return post("/api/requests/%s/respond" % rid, body, writer=x or mka(), now=now, idem=rid)

        def wrote(*states_):
            return [e for e in got if e.get("state") in states_]
        CLOSES = (C.EYE_ACT, C.ASK_RESOLVED, R.RESPONDED)
        alines[:] = [opened(Q1), opened(Q2, "approve", gated="spend"), opened(Q3, gated="no-class-of-ours")]
        check(aitem(Q2)["gated"] == "spend" and aitem(Q3)["gated"] == "hold" and "gated" not in aitem(Q1),
              "the feed names the class; one nobody knows still gates")
        plain_ = R.item_version(dict(R.collect(alines[:1], [])[0]))
        check(aitem(Q1)["version"] == plain_ != R.item_version(dict(R.collect(alines[:1], [])[0], gated="spend")),
              "the class is in the version")
        # the record: what the answer says on both lines, in the fields and in the prose
        for rid, ans, gated, words in ((Q1, {"choice": 1}, None, "[eye:laptop-eye, input only, grant: no] dev"),
                                       (Q2, {"decision": "approve"}, "spend",
                                        "[eye:laptop-eye, input only, grant: no, gated: spend] approve")):
            del got[:]
            b = sans(rid, **ans)
            check(apost(rid, b) == (200, {"ok": True, "id": rid}), (rid, got))
            (res_,), (resp_,), (act_,) = wrote(C.ASK_RESOLVED), wrote(R.RESPONDED), wrote(C.EYE_ACT)
            for rec_ in (res_["ask"], resp_["request"]):
                check((rec_["via"], rec_["eye_device"], rec_["assurance"], rec_.get("grant"), rec_.get("gated"))
                      == ("eye-device", "laptop-eye", "device", "no", gated), rec_)
                check(rec_["attest"] == {"alg": DEVICE_ALG, "kid": skid, "signature": b["attest"]["signature"],
                                         "nonce": b["nonce"], "ts": S2, "host": "node-1"}, rec_["attest"])
            check(res_["ask"]["text"] == words and words in resp_["msg"] and res_["ask"]["answered_at"] == S2, res_)
            # nobody who looks at the resolver alone takes it for the operator's: both lines, /api/decided, and the
            # same answer by the operator's own route is no replay of this one
            check(res_["ask"]["resolver"] == resp_["request"]["resolver"] == "eye:laptop-eye", (res_, resp_))
            after = alines + [json.dumps(res_), json.dumps(resp_)]
            check(R.annotate_decided([{"id": rid}], after)[0]["resolver"] == "eye:laptop-eye", "/api/decided")
            check(C.operator_input(res_) == "" and C.operator_input(resp_) == "request-responded", "it still wakes the Conductor")
            st, out = R.respond_http(rid, dict(ans, kind=b["kind"], version=b["version"], resolver="board:ada"), lines=after,
                                     board=[], keys=both_pins, op=OP, now=S2)
            check((st, out.get("code")) == (409, "different_answer"), ("the operator's own answer after it", st, out))
            claimed = json.dumps(dict(res_, ask=dict(res_["ask"], resolver="board:ada")))
            check(R.verified_answer(rid, alines + [claimed], now=S2, op=OP, allow_eye=True, keys={}, eye_keys=silent_keys)[3] is None,
                  "an eye answer under the operator's name is no answer at all")
            check((act_["eye"]["via"], act_["eye"]["kid"], act_["eye"].get("gated")) == ("device", skid, gated), act_)
            # --verify never takes it for an approval, and says why; the grant fold sees nothing at all
            seen = R.verified_answer(rid, alines + [json.dumps(res_)], now=S2, op=OP, allow_eye=True, keys={}, eye_keys=silent_keys)
            check(seen[0] is False and "input only" in seen[1] and seen[3] == {"input_only": True, "eye_device": "laptop-eye",
                                                                              "assurance": "device"}, seen)
            check(R.verified_answer(rid, alines + [json.dumps(res_)], now=S2, op=OP, keys={}, lapse=False)[::3] == (False, None),
                  "not for the grant fold")
        # a Hello answer to a GATED ask is input too: marked, and --verify does not pass on it either
        saved_hs = O.OVERRIDE_DEVICE_STATE
        O.OVERRIDE_DEVICE_STATE = lambda label, now: "live-act"
        try:
            for rid, gated, passes in ((Q1, None, True), (Q3, "hold", False)):
                it_ = aitem(rid)
                ctr[0] += 1
                b = {"kind": "choose", "choice": 0, "version": it_["version"], "device": "laptop-eye", "answered_at": S2, "seq": 1,
                     "attest": dict(TK.assertion(d, challenge(answer_object(kid, "laptop-eye", it_, S2, 1, choice=0)),
                                                 count=ctr[0]), kid=kid)}
                del got[:]
                check(apost(rid, b)[0] == 200, ("Hello", rid, got))
                rec_ = wrote(C.ASK_RESOLVED)[0]["ask"]
                check((rec_["assurance"], rec_.get("grant"), rec_.get("gated")) == ("click", "no", gated), rec_)
                seen = R.verified_answer(rid, alines + [json.dumps(wrote(C.ASK_RESOLVED)[0])], now=S2, op=OP, allow_eye=True,
                                         keys={}, eye_keys=keys)
                check(seen[0] is passes, ("--verify of a Hello answer", rid, seen))
        finally:
            O.OVERRIDE_DEVICE_STATE = saved_hs
        # THE FAILURE LIMIT TELLS NOTHING OF THE ASK: a bad Hello answer to an open ask, a missing one and a changed one
        # reads the same below the limit and past it, where a good one is 429 too, and no ask is looked up
        none_ = dict(aitem(Q1), id="20991126-fefefe")

        def hello_answer(it_, good=False, at=S2, **over):
            ctr[0] += 1
            att_ = dict(TK.assertion(d, challenge(answer_object(kid, "laptop-eye", it_, at, 1, choice=0)), count=ctr[0]), kid=kid)
            if not good:
                att_["signature"] = b64u(der_encode(r0, s0))
            return dict({"kind": "choose", "choice": 0, "version": it_["version"], "device": "laptop-eye", "answered_at": at,
                         "seq": 1, "attest": att_}, **over)
        O.OVERRIDE_DEVICE_STATE = lambda label, now: "live-act"
        try:
            floods, looked = [], []
            for it_, over in ((aitem(Q1), {}), (none_, {}), (aitem(Q1), {"version": "0" * 16})):
                x = mka()
                x.hooks["respond"] = lambda rid, body, idem, eye=None: (looked.append(rid), arespond(rid, body, idem, eye=eye))[1]
                del got[:], looked[:]
                floods.append([apost(it_["id"], hello_answer(it_, **over), x) for _ in range(FAIL_MAX + 4)])
                floods[-1] += [apost(i_["id"], hello_answer(i_, good=True), x) for i_ in (aitem(Q1), none_)]
                check([st for st, _ in floods[-1]] == [422] * (FAIL_MAX + 1) + [429] * 5, (it_["id"], over, floods[-1]))
                check(len(looked) == FAIL_MAX + 1, ("past the limit no ask is looked up", len(looked)))
                fl = wrote(RATE_EXCEEDED)
                check(len(fl) == 1 and fl[0]["eye"]["scope"] == "failures" and not wrote(*CLOSES), ("one waking line", fl))
                late = S2 + RATE_WINDOW_S + 1
                check(apost(Q1, hello_answer(aitem(Q1), good=True, at=late), x, now=late)[0] == 200, "and a minute later it opens again")
            check(floods[0] == floods[1] == floods[2], "an open, a missing and a changed ask answer alike, all the way")
        finally:
            O.OVERRIDE_DEVICE_STATE = saved_hs
        # before the signature verified: one answer, whatever the ask. Each of these is signed over something else
        del got[:]
        gone = dict(aitem(Q1), id="20991126-ffffff")
        for what, b in (("another key", sans(Q1, dkey=other_d)), ("the option changed", dict(sans(Q1), choice=0)),
                        ("the class taken off", dict(sans(Q2, decision="approve"), gated="")),
                        ("another node", sans(Q1, signed={"host": "node-2"})), ("another ask", sans(Q1, signed={"id": Q2})),
                        ("a send's domain", sans(Q1, signed={"domain": SEND_DOMAIN})),
                        ("a read's domain", sans(Q1, signed={"domain": READ_DOMAIN})),
                        ("the Hello answer's domain", sans(Q1, signed={"domain": ANSWER_DOMAIN})),
                        ("both answers", dict(sans(Q1), decision="approve")), ("a field too many", dict(sans(Q1), seq=1)),
                        ("an option past any card", sans(Q1, choice=99)), ("a class that is none", dict(sans(Q1), gated="x"))):
            rid = Q2 if "class taken" in what else Q1
            check(sc(apost(rid, b)) == BA, what)
        check(sc(apost(gone["id"], sans(gone["id"], item=gone, dkey=other_d))) == BA, "a missing ask, unsigned")
        # once it verified: the reason, by name, and nothing is closed
        far_, was = "20991126-a4a4a4", aitem(Q1)
        kinds_ = {"20991126-a5a5a5": "answer", "20991126-a6a6a6": "live-control"}
        alines += [opened(far_, "approve", origin="node-2")] + [opened(i, k) for i, k in kinds_.items()]
        check(sc(apost(gone["id"], sans(gone["id"], item=gone))) == (404, "no-such-request"), "gone")
        st, out = apost(far_, sans(far_, decision="approve"))
        check((st, out.get("code"), out.get("origin")) == (409, "asked-elsewhere", "node-2"), ("mirrored", st, out))
        alines.append(opened("20991126-a7a7a7", "enter-secret", spec={"name": "A_KEY", "sink": "node-1:/etc/a"}))
        check(sc(apost("20991126-a7a7a7", sans("20991126-a7a7a7"))) == (400, "secret-not-here"), "a secret, signed")
        for rid in list(kinds_) + ["20991126-b0b0b0"]:
            check(sc(apost(rid, sans(rid))) == (422, "kind-not-for-eye"), ("free text, live-control, a board decision", rid))
        # the ask changed under it: by its text (even with the new version in the body), and by its class alone
        alines[0] = opened(Q1, text="ship it NOW?")
        check(sc(apost(Q1, sans(Q1, item=was))) == (409, "version_changed"), "changed, the old version")
        check(sc(apost(Q1, dict(sans(Q1, item=was), version=aitem(Q1)["version"]))) == (409, "version_changed"),
              "changed, and the version swapped: the signed hash decides")
        bare_ = dict(aitem(Q2))
        bare_.pop("gated")
        check(sc(apost(Q2, sans(Q2, item=bare_, decision="approve"))) == (409, "version_changed"), "signed as not gated")
        check(not wrote(*CLOSES), ("nothing was closed", got))
        # a device on the presence policy needs Hello; the operator's two lists keep a GATED ask in its session
        policy["laptop-eye"] = "presence"
        try:
            st, out = apost(Q1, sans(Q1))
            check((st, out.get("code"), out.get("reason")) == (403, "presence-required", "send-auth"), (st, out))
        finally:
            policy.clear()
        for who_, x in (("the env list", mka(env=("harbor",))), ("asked by a listed one", mka(env=("asker",)))):
            alines[1] = opened(Q2, "approve", gated="spend", by="asker")
            st, out = apost(Q2, sans(Q2, decision="approve"), x)
            check((st, out.get("code")) == (403, "answer-in-session") and "list" not in json.dumps(out), (who_, st, out))
        for name_, want in (("harbor", (403, "answer-in-session")), ("somewhere-else", (200, None))):
            with open(listed, "w", encoding="utf-8") as f:
                f.write(json.dumps({"version": 1, "sessions": [{"host": "node-1", "session": name_}]}))
            os.chmod(listed, 0o600)
            WACL_.fixture_owner_only(listed)
            check(not (want[0] == 200 and wrote(*CLOSES)), "still nothing")
            check(sc(apost(Q2, sans(Q2, decision="approve"))) == want, ("the personal list", name_))
        os.unlink(listed)
        check(apost(Q1, sans(Q1), mka(env=("harbor",)))[0] == 200, "an ordinary ask of a listed session is answered")
        # already answered, and the same bytes again
        x, b = mka(), sans(Q1)
        del got[:]
        check(apost(Q1, b, x)[0] == 200 and sc(apost(Q1, b, x)) == BA, "a replay")
        was = aitem(Q1)
        alines += [json.dumps(e) for e in wrote(C.ASK_RESOLVED, R.RESPONDED)]
        check(sc(apost(Q1, sans(Q1, item=was), x)) == (409, "answered"), "already answered")
        # the cap: ten answers in ten minutes, the refused ones too, and one waking line
        x = mka()
        del got[:]
        codes = [sc(apost(gone["id"], sans(gone["id"], item=gone, ts=S2 + i), x, now=S2 + i)) for i in range(12)]
        check(codes == [(404, "no-such-request")] * 10 + [(429, "rate-limited")] * 2, codes)
        over = wrote(RATE_EXCEEDED)
        check(len(over) == 1 and (over[0]["eye"]["scope"], over[0]["eye"]["limit"], over[0]["eye"]["verb"])
              == ("answers-600s", 10, "answer") and C.quiet_info(over[0]) == "", over)
        check(C.never_hold(over[0]) == C.marker_wakes(over[0]) == RATE_EXCEEDED, ("and of the answers cap", over))
        check(sc(apost(gone["id"], sans(gone["id"], item=gone, ts=S2 + 601), x, now=S2 + 601)) == (404, "no-such-request"),
              "ten minutes after the first")
        # A RESTART (the security ruling, 2026-12-25). Step 2: the newest ts a key spent is on disk before the act,
        # and after a restart nothing of that key at or under it passes. Step 1, where that is not known: nothing
        # signed up to FUTURE_S after the start.
        lf, R0 = os.path.join(tmp, LAST_TS_FILE), S2 + 5000

        def boot(at, held=None, raw=None, mode=0o600):
            """A Writer started at `at` that reads the file: as it is, or holding `held` / `raw`, or none (held={})."""
            if held is not None or raw is not None:
                if os.path.lexists(lf):
                    os.unlink(lf)
                if raw is not None or held:
                    with open(lf, "w", encoding="utf-8") as f:
                        f.write(raw if raw is not None else json.dumps({"version": 1, "last": held}))
                    os.chmod(lf, mode)
                    if mode == 0o600:
                        WACL_.fixture_owner_only(lf)
            x = mkd(now=at)
            x.floor = None
            return x

        def send_at(x, body, at):
            return post("/api/send", body, writer=x, now=at)

        def unlock_at(x, body, at):
            return post("/api/eye/unlock", body, writer=x, now=at)
        ST, OKAY = (503, "starting"), (200, None)
        del got[:], queued[:]
        x = boot(R0, {})
        res = send_at(x, silent("lane-a", ts=R0 + FUTURE_S), R0 + 1)
        check(sc(res) == ST and res[1]["retry_after"] == FUTURE_S, ("no file: the wait, and how long", res))
        check(sc(send_at(x, silent("lane-a", ts=R0 + FUTURE_S), R0 + 31)) == ST, "the ts decides, not the clock")
        check(sc(unlock_at(x, unlock_body(R0 + FUTURE_S), R0 + 31)) == ST and not x.windows, "an unlock too")
        check(sc(send_at(x, send_body("lane-a", "x", ts=R0 + FUTURE_S), R0 + 31)) == ST and not queued, "a Hello send too")
        check(sc(send_at(x, silent("lane-a", ts=R0 + 31), R0 + 31)) == OKAY, "31 s after the start, not NONCE_TTL_S")
        one, late = silent("lane-a", ts=R0 + 40), silent("lane-a", ts=R0 + 39)
        check([sc(send_at(x, b, R0 + 40)) for b in (one, silent("lane-a", ts=R0 + 40), late)] == [OKAY] * 3,
              "while it runs the nonces decide: the same second twice, and an earlier one after it")
        check(os.path.isfile(lf), "what was spent is on the disk")
        with open(lf, encoding="utf-8") as f:
            check(json.load(f) == {"version": 1, "last": {skid: R0 + 40}}, "the newest, and nothing else")
        check(os.name == "nt" or os.stat(lf).st_mode & 0o777 == 0o600, "0600")
        # restarted a second later: what was sent never goes again, and a new send does not wait
        x, n_r = boot(R0 + 41), len(queued)
        check([sc(send_at(x, b, R0 + 42)) for b in (one, late)] == [BA] * 2 and len(queued) == n_r, "a sent one, replayed")
        check(sc(send_at(x, silent("lane-a", ts=R0 + 42), R0 + 42)) == OKAY, "no wait")
        check(sc(send_at(x, send_body("lane-a", "x", ts=R0 + 42), R0 + 42)) == ST, "the device's other key is not in the file")
        # a refusal that spends the nonce is kept as well: the policy's, and the cap's
        policy["laptop-eye"] = "presence"
        asked = silent("lane-a", ts=R0 + 50)
        check(sc(send_at(x, asked, R0 + 50)) == (403, "presence-required"), "the policy")
        policy.clear()
        x, n_r = boot(R0 + 51), len(queued)
        check(sc(send_at(x, asked, R0 + 52)) == BA and len(queued) == n_r, "refused by the policy, replayed")
        x.device_rate[skid] = [R0 + 52] * DEVICE_RATES[0][1]
        capped_ = silent("lane-a", ts=R0 + 53)
        check(sc(send_at(x, capped_, R0 + 53)) == (429, "rate-limited"), "the cap")
        x = boot(R0 + 54)
        check(sc(send_at(x, capped_, R0 + 55)) == BA and len(queued) == n_r, "refused by the cap, replayed")
        # an unlock, and a send its window signed, after a restart that opened a window for the same window key
        x = boot(R0, {})
        ub_, wb_ = unlock_body(R0 + 60), send_body("lane-b", "x", presence=False, window=wseed, ts=R0 + 61)
        check(sc(unlock_at(x, ub_, R0 + 60)) == OKAY and sc(send_at(x, wb_, R0 + 61)) == OKAY, "opened, and used")
        x, n_r = boot(R0 + 62), len(queued)
        check(sc(unlock_at(x, ub_, R0 + 63)) == BA and not x.windows, "an unlock, replayed")
        check(sc(unlock_at(x, unlock_body(R0 + 63), R0 + 63)) == OKAY, "a new one")
        check(sc(send_at(x, wb_, R0 + 64)) == BA and len(queued) == n_r, "the window's send, replayed")
        # BEFORE THE ACT: the file synced, renamed, its folder synced, and only then the queue
        steps, real = [], (os.fsync, os.replace)
        os.fsync, os.replace = (lambda fd: steps.append("sync") or real[0](fd)), (lambda *a: steps.append("rename") or real[1](*a))
        try:
            check(sc(x.post("/api/send", {}, json.dumps(silent("lane-a", ts=R0 + 100)).encode("utf-8"), now=R0 + 100,
                            enqueue=lambda args: steps.append("act") or enqueue(args))) == OKAY, "sent")
        finally:
            os.fsync, os.replace = real
        check(steps == ["sync", "rename"] + ["sync"] * (os.name != "nt") + ["act"], steps)
        # A WRITE THAT FAILS refuses, whichever way it came, does nothing, and the nonce is spent
        policy_ = {"laptop-eye": "presence"}

        def boom(*a):
            raise OSError("disk full")
        tries = [("silent", send_at, silent("lane-a", ts=R0 + 110), {}), ("policy", send_at, silent("lane-a", ts=R0 + 110), policy_),
                 ("Hello", send_at, send_body("lane-a", "x", ts=R0 + 110), {}), ("unlock", unlock_at, unlock_body(R0 + 110), {}),
                 ("window", send_at, send_body("lane-b", "x", presence=False, window=wseed, ts=R0 + 110), {})]
        n_r, held_w = len(queued), dict(x.windows)
        for what, act_, b, pol in tries:
            policy.update(pol)
            os.replace = boom
            try:
                check(sc(act_(x, b, R0 + 110)) == (503, "not-saved"), (what, "not saved"))
            finally:
                os.replace = real[1]
                policy.clear()
            check(sc(act_(x, b, R0 + 111)) == BA, (what, "its nonce is spent"))
        check(len(queued) == n_r and x.windows == held_w, "and nothing was done")
        check(not [p for p in os.listdir(tmp) if p.startswith(".tmp-eye-last-ts-")], "no temp file left")
        # a file nobody can trust, or a value that is none, is NOT KNOWN: the wait, never no wait
        good = {skid: R0 + 150}
        check(sc(send_at(boot(R0 + 200, good), silent("lane-a", ts=R0 + 201), R0 + 201)) == OKAY, "a good file: no wait")
        bad_ = [("cut short", dict(raw="{")), ("no object", dict(raw="[]")), ("version 2", dict(raw=json.dumps({"version": 2, "last": good}))),
                ("no map", dict(raw='{"version": 1, "last": 7}')), ("another key", dict(held={kid: R0 + 150}))]
        bad_ += [("the value %r" % v, dict(held={skid: v})) for v in ("9", True, -1, 0, 1.5, None)]
        if os.name != "nt":
            bad_ += [("group may read", dict(held=good, mode=0o640)), ("all may write", dict(held=good, mode=0o666))]
        for what, how in bad_:
            check(sc(send_at(boot(R0 + 200, **how), silent("lane-a", ts=R0 + 201), R0 + 201)) == ST, what)
        x, real_tp = boot(R0 + 200, good), WACL_.trust_problem
        WACL_.trust_problem = lambda *a, **k: "owned by another user"
        try:
            check(sc(send_at(x, silent("lane-a", ts=R0 + 201), R0 + 201)) == ST, "somebody else's file")
        finally:
            WACL_.trust_problem = real_tp
        # a read request waits after a restart too, with either key, and nothing at or under the floor opens a chat
        def boot_read(at, held):
            x = boot(at, held)
            x.hooks = dict(x.hooks, chat_file=lambda s: chats["lane-b"])
            return x

        def read_at(x, body, at):
            return post("/api/eye/read", body, writer=x, now=at)
        x = boot_read(R0, {})
        for sign in (ask, hello):
            was = dict((k, dict(v)) for k, v in x.reads.items())      # each open pass too: a change in place counts
            check(sc(read_at(x, sign("lane-b", ts=R0 + FUTURE_S), R0 + 31)) == ST and x.reads == was, "the wait")
            check(sc(read_at(x, sign("lane-b", ts=R0 + 31), R0 + 31)) == OKAY, "after it")
        check(os.path.isfile(lf), "what was spent is on the disk")
        with open(lf, encoding="utf-8") as f:
            check(json.load(f)["last"] == {skid: R0 + 31, kid: R0 + 31}, "both keys' ts are kept")
        x = boot_read(R0 + 200, {skid: R0 + 190, kid: R0 + 190})
        for sign in (ask, hello):
            check(sc(read_at(x, sign("lane-b", ts=R0 + 190), R0 + 201)) == BA and not x.reads, "at the floor")
        for sign in (ask, hello):
            check(sc(read_at(x, sign("lane-b", ts=R0 + 201), R0 + 201)) == OKAY, "above it")
        # and a silent answer: the wait, then the floor, so what was sent before the restart is no answer after it
        def boot_answer(at, held):
            x = boot(at, held)
            x.hooks = dict(x.hooks, respond=arespond, personal_path=lambda: listed)
            return x
        x = boot_answer(R0, {})
        check(sc(apost(Q2, sans(Q2, ts=R0 + FUTURE_S, decision="deny"), x, now=R0 + 31)) == ST, "the wait")
        x = boot_answer(R0 + 200, {skid: R0 + 190})
        early = sans(Q2, ts=R0 + 190, decision="deny")
        check(sc(apost(Q2, early, x, now=R0 + 201)) == BA, "at the floor: a replay after a restart")
        check(apost(Q2, sans(Q2, ts=R0 + 201, decision="deny"), x, now=R0 + 201)[0] == 200, "above it")
        # the clock set back: the key stays closed until it catches up
        x = boot(R0 + 200, {skid: R0 + 900})
        check(sc(send_at(x, silent("lane-a", ts=R0 + 240), R0 + 240)) == BA, "older than what was spent")
        check(sc(send_at(x, silent("lane-a", ts=R0 + 901), R0 + 901)) == OKAY, "caught up")
        del got[:], queued[:]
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
                                 "attached", "via", "kid", "delivery"}, ev)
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
