"""A P-256 WebAuthn assertion maker and an Ed25519 window signer, for SELFTESTS ONLY.

The eye-write selftests build the bodies a device's eye sends with it. It holds no key: every caller
passes a scalar of its own (KEY_D is a fixed test scalar, public by being here), which no operator's
answer-keys.json should ever hold. A real device key is born in the device's platform authenticator and
never leaves it.

No runtime path imports this module: only selftest functions do, inside themselves.
"""
import hashlib
import hmac
import json

import _stem_answersig as A
import _stem_answersig_testkit as ATK
import _stem_eyewrite as EW

#: A fixed test scalar (sha256 of a public phrase, reduced): test data, not a key anyone holds.
KEY_D = int.from_bytes(hashlib.sha256(b"brainstem eye-write selftest key").digest(), "big") % (EW.N - 1) + 1


def pub_raw(d):
    x, y = EW._affine(EW._mul(d, EW.G))
    return b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")


def sign(d, data):
    """A DER ECDSA-P256-SHA256 signature with a deterministic nonce (test only, not RFC 6979)."""
    e = int.from_bytes(hashlib.sha256(data).digest(), "big")
    k = int.from_bytes(hmac.new(d.to_bytes(32, "big"), data, hashlib.sha256).digest(), "big") % (EW.N - 1) + 1
    while True:
        pt = EW._affine(EW._mul(k, EW.G))
        r = pt[0] % EW.N
        s = pow(k, EW.N - 2, EW.N) * (e + r * d) % EW.N
        if r and s:
            return EW.der_encode(r, s)
        k = k % (EW.N - 1) + 1


def assertion(d, challenge, flags=0x05, rp_id=EW.RP_ID, typ="webauthn.get", origin=EW.ORIGIN, cross=None,
              extra=b"", count=1, chal=None):
    """{alg, kid, authenticatorData, clientDataJSON, signature} as a platform authenticator would make it
    for `challenge`. `chal` puts another challenge in the client data (a wrong-challenge case)."""
    ad = hashlib.sha256(rp_id.encode("utf-8")).digest() + bytes([flags]) + count.to_bytes(4, "big") + extra
    cd = {"type": typ, "challenge": EW.b64u(challenge if chal is None else chal), "origin": origin}
    if cross is not None:
        cd["crossOrigin"] = cross
    cdj = json.dumps(cd, separators=(",", ":")).encode("utf-8")
    sig = sign(d, ad + hashlib.sha256(cdj).digest())
    return {"alg": EW.ALG, "kid": EW.kid_of(pub_raw(d)), "authenticatorData": EW.b64u(ad),
            "clientDataJSON": EW.b64u(cdj), "signature": EW.b64u(sig)}


def ed_pub(seed):
    return A._encode_point(A._mul(ATK._scalar(seed)[0], A._B))


def ed_sign(seed, msg):
    return ATK.test_sign(seed, msg)
