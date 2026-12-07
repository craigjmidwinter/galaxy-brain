#!/usr/bin/env python3
"""Answer an open ask over HTTP, signed with a key the operator listed (docs/API.md, "Config files").

    STEMD_URL=http://127.0.0.1:7431 RESPOND_TOKEN=... ANSWER_SEED=<64 hex> \\
    OPERATOR_NAME=<operator.json name> BOARD_LOGIN=<operator.json board_login> \\
        python3 answer_ask.py <ask id> <choice index | approve|deny|grant | answer text...>

It uses the stable routes only: GET /api/requests, then POST /api/requests/<id>/respond with the
respond token as the bearer and Idempotency-Key = the id. stemd rebuilds the signed object itself
from the open ask, so the signature binds the ask as it stands (a changed ask is 409), the operator
(`for`, `resolver`) and the answer. The key is the 32-byte Ed25519 seed whose public half is in the
operator's answer-keys.json under kid = first 16 hex of sha256(public key). Standard library only:
the Ed25519 signer below is RFC 8032 section 5.1.6, checked by `answer_ask.py --selftest` against
the RFC's TEST 1 vector.

Two things this example does that real use should not:
  * The pure-Python Ed25519 is an example and is NOT constant-time. Real use: a vetted library, such as
    `cryptography` (Ed25519PrivateKey).
  * The seed comes from the ANSWER_SEED environment variable, which a process listing or a child process
    can see. Real use keeps the seed in a 0600 file and reads it from there.

Exit: 0 answered (200), 1 refused (the status and body are printed), 2 usage.
"""
import base64, hashlib, json, os, re, sys, time, urllib.error, urllib.request


def _json_body(raw):
    """A reply body as a dict; anything that is not a JSON object (an HTML error page from a
    proxy, a truncated body) is an empty one, so the status code still decides."""
    try:
        out = json.loads(raw.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError, RecursionError):
        return {}
    return out if isinstance(out, dict) else {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would copy the Authorization header to wherever a 3xx points: never follow one."""
    def redirect_request(self, *args, **kwargs):
        return None

# ---- Ed25519 (RFC 8032), stdlib ----------------------------------------------------------------
P = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493


def _inv(x):
    return pow(x, P - 2, P)


D = -121665 * _inv(121666) % P
_I = pow(2, (P - 1) // 4, P)


def _xrecover(y):
    xx = (y * y - 1) * _inv(D * y * y + 1)
    x = pow(xx, (P + 3) // 8, P)
    if (x * x - xx) % P:
        x = x * _I % P
    return P - x if x % 2 else x


_BY = 4 * _inv(5) % P
_BX = _xrecover(_BY)
B = (_BX % P, _BY % P, 1, _BX * _BY % P)


def _add(p, q):
    a = (p[1] - p[0]) * (q[1] - q[0]) % P
    b = (p[1] + p[0]) * (q[1] + q[0]) % P
    c = 2 * p[3] * q[3] * D % P
    d = 2 * p[2] * q[2] % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _mul(s, p):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _enc(p):
    zi = _inv(p[2])
    x, y = p[0] * zi % P, p[1] * zi % P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _expand(seed):
    h = hashlib.sha512(seed).digest()
    return (int.from_bytes(h[:32], "little") & ((1 << 254) - 8)) | (1 << 254), h[32:]


def public_key(seed):
    return _enc(_mul(_expand(seed)[0], B))


def sign(seed, msg):
    a, prefix = _expand(seed)
    pub = _enc(_mul(a, B))
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % L
    big_r = _enc(_mul(r, B))
    k = int.from_bytes(hashlib.sha512(big_r + pub + msg).digest(), "little") % L
    return big_r + ((r + k * a) % L).to_bytes(32, "little")


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


# ---- what Overview signs (docs/API.md; the bytes are fixed by the operator's key, not by us) ----
DOMAIN = b"midwinter.ask-answer.v1\n"
ASK_FIELDS = ("id", "kind", "store", "project", "text", "opened", "options", "image",
              "option_images", "spec", "default", "for", "class")
CLASS_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}\Z")


def jcs(value):
    """RFC 8785 for the values an ask carries: strings, integers, lists and objects with ASCII keys."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def ask_sha256(item):
    return hashlib.sha256(jcs({k: item[k] for k in ASK_FIELDS if k in item}).encode("utf-8")).hexdigest()


def kid_of(pub):
    return hashlib.sha256(pub).hexdigest()[:16]


def signed_answer(seed, item, operator, login, *, answered_at, seq, choice=None, decision=None, text=None):
    """The respond body fields for one answer to `item` (a row of GET /api/requests)."""
    pub = public_key(seed)
    cls = item.get("class")
    h = ask_sha256(item)
    obj = {"v": 1, "typ": "ask-answer", "kid": kid_of(pub), "id": item["id"], "ask_sha256": h,
           "for": operator, "class": cls if isinstance(cls, str) and CLASS_RE.match(cls) else "unclassified",
           "outcome": "answered", "resolver": "board:" + login, "answered_at": answered_at, "seq": seq}
    out = {}
    if choice is not None:
        opt = item["options"][choice]
        obj["choice"] = out["option_key"] = opt.get("key") if isinstance(opt, dict) else opt
        out["choice"] = choice
    if decision is not None:
        obj["verb"] = out["decision"] = decision
    if text is not None:
        obj["text"] = out["text"] = text
    sig = sign(seed, DOMAIN + jcs(obj).encode("utf-8"))
    out.update(resolver="board:" + login, version=item["version"], kind=item["kind"],
               attest={"alg": "ed25519", "kid": obj["kid"], "sig": b64url(sig)},
               answered_at=answered_at, seq=seq, ask_sha256=h, **{"class": obj["class"]})
    return out


def selftest():
    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    assert public_key(seed).hex() == "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    assert sign(seed, b"").hex() == ("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33b"
                                     "acc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
    print("answer_ask selftest: ok (RFC 8032 TEST 1)")


# ---- the client ---------------------------------------------------------------------------------

def main(argv):
    if argv == ["--selftest"]:
        selftest()
        return 0
    if len(argv) < 2:
        sys.stderr.write(__doc__)
        return 2
    base = os.environ.get("STEMD_URL", "http://127.0.0.1:7431")
    try:
        token, seed = os.environ["RESPOND_TOKEN"], bytes.fromhex(os.environ["ANSWER_SEED"])
        operator, login = os.environ["OPERATOR_NAME"], os.environ["BOARD_LOGIN"]
    except (KeyError, ValueError) as exc:
        sys.stderr.write("answer_ask: set RESPOND_TOKEN, ANSWER_SEED (64 hex), OPERATOR_NAME, BOARD_LOGIN (%s)\n" % exc)
        return 2
    rid, answer = argv[0], argv[1:]
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect).open(base + "/api/requests", timeout=5) as r:
        items = {i["id"]: i for i in json.load(r)["requests"]}
    if rid not in items:
        print("answer_ask: no open ask %s" % rid)
        return 1
    item = items[rid]
    now, kw = int(time.time()), {}
    if item["kind"] == "choose":
        kw["choice"] = int(answer[0])
    elif item["kind"] == "answer":
        kw["text"] = " ".join(answer).strip()
    else:
        kw["decision"] = answer[0]
    body = signed_answer(seed, item, operator, login, answered_at=now, seq=1, **kw)
    req = urllib.request.Request(base + "/api/requests/%s/respond" % rid, data=json.dumps(body).encode(),
                                 method="POST", headers={"Authorization": "Bearer " + token,
                                                         "Content-Type": "application/json",
                                                         "Idempotency-Key": rid})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect).open(req, timeout=5) as r:   # a 3xx is an HTTPError
            status, out = r.status, _json_body(r.read())
    except urllib.error.HTTPError as exc:
        status, out = exc.code, _json_body(exc.read())
    print("answer %s -> %s %s" % (rid, status, json.dumps(out, sort_keys=True)))
    return 0 if status == 200 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
