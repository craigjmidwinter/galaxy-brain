"""A deterministic RFC 8032 section 5.1.6 signer, for SELFTESTS ONLY (N5).

The selftests of stemd, stem-request, stem-ask and _stem_answersig build the
bodies Overview sends with it. It holds no key: every caller passes the public
RFC 8032 TEST 1 seed from fixtures/n5/answer-signing-vectors.json, which no
operator's answer-keys.json should ever hold. The real key is born
on Overview's host and never on fabric (F2).

No runtime path imports this module (a security reviewer's P2-4 on dab0657): only selftest
functions do, inside themselves.
"""
import hashlib

import _stem_answersig as A

# The operator the shared vectors (fixtures/n5) were signed for. Selftests pass
# it explicitly, as they pass the TEST key: OPERATOR to _stem_operator.fixed(),
# FOR/RESOLVER to anything that verifies. It is test data, not a default.
OPERATOR = {"name": "ada", "board_login": "ada", "overview_actor": "ada-overview"}
FOR, RESOLVER = OPERATOR["name"], "board:" + OPERATOR["board_login"]


def _scalar(seed):
    h = hashlib.sha512(seed).digest()
    return (int.from_bytes(h[:32], "little") & ((1 << 254) - 8)) | (1 << 254), h[32:]


def test_sign(seed, msg):
    a, prefix = _scalar(seed)
    pub = A._encode_point(A._mul(a, A._B))
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % A._L
    big_r = A._encode_point(A._mul(r, A._B))
    k = int.from_bytes(hashlib.sha512(big_r + pub + msg).digest(), "little") % A._L
    return big_r + ((r + k * a) % A._L).to_bytes(32, "little")


def test_pin(seed):
    """{kid: entry} trusting the key of `seed`, as a selftest's `keys=`."""
    pub = A._encode_point(A._mul(_scalar(seed)[0], A._B))
    return {A.kid_of(pub): {"alg": "ed25519", "status": "active", "pub": A._b64url(pub)}}


def test_signed_fields(seed, item, *, answered_at, seq, choice=None, decision=None,
                       text=None, dismiss=False, for_=FOR, resolver=RESOLVER):
    """The N5 fields Overview adds to a respond body (server/requests.js
    sendBody), signed with `seed` over the public feed item `item`.
    `dismiss=True` signs the card's reserved "Dismiss / not needed"."""
    kid = sorted(test_pin(seed))[0]
    h = A.ask_sha256(item)
    obj = A.answer_object(kid, item, ask_hash=h, answered_at=answered_at, seq=seq,
                          for_=for_, resolver=resolver, choice=choice, decision=decision, text=text,
                          dismiss=dismiss)
    out = {"attest": {"alg": "ed25519", "kid": kid, "sig": A._b64url(test_sign(seed, A.message(obj)))},
           "answered_at": answered_at, "seq": seq, "ask_sha256": h, "class": obj["class"]}
    if choice is not None:
        out["option_key"] = obj["choice"]
    return out
