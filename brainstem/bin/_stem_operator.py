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
  answer-keys.json  {"version": 1, "keys": {kid: {alg, status, pub}}, "keys_url"?}
                    the trust root of POST /api/requests/<id>/respond: the
                    ed25519 keys an answer may be signed with. `keys_url` is
                    the document the daily check (F6) COMPARES with them; it
                    is never a source of trust.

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

RE-READ ON CHANGE (C3): each file is cached on its stat key (path, inode,
mtime_ns, size, mode, uid), as `relay_table` is, so a running stemd picks up a
revocation or a rotation without a restart. A key entry whose kid is not the
first 16 hex of sha256 over its raw key is DROPPED, with the reason on stderr.

OVERRIDE_* are for selftests only and are never set in production.
"""
import json
import os
import re
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

OPERATOR_FILE = "operator.json"
KEYS_FILE = "answer-keys.json"
VERSION = 1
MAX_BYTES = 65536
# A security reviewer's C1: each identity value is a short lowercase slug, or the file is malformed.
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
IDENTITY = ("name", "board_login", "overview_actor")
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
    return fixed(doc["name"], doc["board_login"], doc["overview_actor"]), []


def operator(home=None, note="all"):
    """{name, board_login, overview_actor, trusted, status}. Untrusted means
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

def _keys_result(keys, url, status, problems=()):
    return {"keys": keys, "keys_url": url, "status": status, "problems": list(problems)}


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
    keys, lines = {}, []
    for kid, e in listed.items():
        bad = _entry_problem(kid, e)
        if bad:
            if isinstance(kid, str) and re.match(r"[0-9a-f]{16}\Z", kid):
                lines.append("key %s dropped: %s" % (kid, bad))
            else:
                lines.append("a key entry dropped: %s" % bad)       # never echo a malformed kid
            continue
        keys[kid] = {k: e[k] for k in ("alg", "status", "pub", "not_after") if k in e}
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
    return _keys_result(keys, url, status, problems), lines


def answer_keys(home=None, note="all"):
    """{keys: {kid: entry} (valid entries only), keys_url: str|None, status}.
    status is "ok (N kids)" only with at least one valid active key."""
    if OVERRIDE_KEYS is not None:
        keys = dict(OVERRIDE_KEYS.get("keys") or {})
        n = sum(1 for e in keys.values() if e.get("status") == "active")
        return _keys_result(keys, OVERRIDE_KEYS.get("keys_url"),
                            "ok (%d kid%s)" % (len(keys), "" if len(keys) == 1 else "s") if n
                            else "empty: no valid active key")
    return _cached(os.path.join(_home(home), KEYS_FILE), _build_keys, note)


# THE OVERVIEW ORIGIN, for a link and nothing else. The cockpit cannot answer an ask (that needs a signature by an
# enrolled key), so its card links to that ask on Overview. keys_url is a document Overview serves, so its origin is
# Overview's: the scheme, host and port only, never a path, a query or a user part. Display only, never trust.
ORIGIN_RE = re.compile(r"(https://[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?::[0-9]{1,5})?)(?:[/?#]|\Z)")


def origin_of(url):
    """"https://host[:port]" (lower case) from an https URL, else None."""
    m = ORIGIN_RE.match(url) if isinstance(url, str) else None
    return m.group(1).lower() if m else None


def overview_origin(home=None):
    """The origin of answer-keys.json's keys_url, or None when it is absent, unsafe or not https."""
    return origin_of(answer_keys(home, note="problems").get("keys_url"))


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
    global OVERRIDE_OPERATOR, OVERRIDE_KEYS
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
        check(overview_origin(tmp) == "https://overview.example", overview_origin(tmp))
        for url, want in (("https://Overview.Example:8443/a/b?c#d", "https://overview.example:8443"),
                          ("https://h.example", "https://h.example"),
                          ("https://user:pw@h.example/", None), ("https://user@h.example/", None),
                          ("https://h.example:/", None), ("https://h_x.example/", None),
                          ("http://h.example/", None), ("https://-h.example/", None), (None, None), (7, None)):
            check(origin_of(url) == want, (url, origin_of(url), want))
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
        check(overview_origin(tmp) is None, "no keys_url, no Overview link")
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
        OVERRIDE_OPERATOR = {"name": "x", "board_login": "y", "overview_actor": "z"}
        OVERRIDE_KEYS = {"keys": {k2: e2}, "keys_url": None}
        check(resolver(tmp) == "board:y" and answer_keys(tmp)["keys"] == {k2: e2}, "overrides")
    finally:
        OVERRIDE_OPERATOR, OVERRIDE_KEYS = saved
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
