"""The cloud panel's one read: GET /api/cloud serves $CC_COCKPIT_STATE/cloud-status.json.

READ ONLY, and stemd holds no cloud credential: the file is written by the operator's own
tooling (Bosun's), and this module only reads it, re-reads it on every request, and serves a
fixed set of fields from it.

THE FILE is read like a trust file: opened O_NOFOLLOW, one fstat on the descriptor, a regular
file, owned by this user with no group or other write bit (the ACL on Windows), at most
MAX_BYTES, read as MAX_BYTES + 1 so a file that grew after the stat is still refused.

WHAT IS SERVED is a whitelist, not a filter. Every field is rebuilt from the file by type: a
number that is not a finite number, or a string that is not a string, comes out `null`. NEVER A
ZERO FOR SOMETHING UNREAD: an absent or mistyped cost is `null`, so a panel cannot show "$0" for a
number nobody read. Anything else in the file (a token, a key, a note) is not copied, whatever
its name or shape.

THE ANSWER is always a JSON object with `available`:
    no file                  {available: false, reason: "no cloud status"}
    unsafe / over the cap    {available: false, reason: "unsafe: ..."}   (fixed phrase, never the file)
    not JSON / not an object {available: false, reason: "malformed: ..."}
    otherwise                {available: true, stale, at, source, cap_usd, window_hours, spent_usd,
                              committed_usd, deadline, status, error, [error_text], boxes: [...], stops: [...]}
    `stops` is [{id, requester, at, outcome}] (the reaper's record of stop requests, strings only).
    Also in the file, and NOT served: drift, runners, and anything else.
    `error` is a boolean; when true, `error_text` is the fixed phrase "AWS read failed", never the
    file's own string (it may carry account details).
`stale` is true when `at` is more than STALE_S old, in the future by more than that, or is not a
time at all (a file that cannot say when it was written cannot be called fresh).
"""
import errno
import json
import math
import os
import re
import stat
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import _stem as C  # noqa: E402

FILE = "cloud-status.json"
MAX_BYTES = 64 * 1024
STALE_S = 15 * 60
MAX_BOXES = 200
MAX_STR = 120
STOP_DIR = "cloud-stop"
INSTANCE_ID_RE = re.compile(r"i-[0-9a-f]{8,17}")      # fullmatch only; also the file name, so no path trick can pass it
STOP_STR = ("id", "requester", "at", "outcome")        # what a stops[] entry serves (see read_status)
MAX_STOPS = 200

TOP_NUM = ("cap_usd", "window_hours", "spent_usd", "committed_usd")
TOP_STR = ("source", "deadline", "status")
ERROR_TEXT = "AWS read failed"     # the ONLY error text ever served; the file's own string may carry account details
BOX_STR = ("name", "id", "type", "lane", "region", "state", "launched_at", "expires_at")
BOX_NUM = ("price_per_hour", "cost_so_far_usd")


def path(home=None):
    return os.path.join(home or C.state_home(), FILE)


def _num(v):
    """A finite number or None. A bool is not a number, and NaN / Infinity (which json.loads
    accepts) are not either."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if math.isfinite(v) else None


def _str(v):
    """A short printable string or None. Control characters are dropped, the length is capped."""
    if not isinstance(v, str):
        return None
    s = "".join(ch for ch in v if ch.isprintable())[:MAX_STR]
    return s or None


def _epoch(v):
    """Seconds since the epoch from `at` (a number, or an ISO-8601 string), else None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    if isinstance(v, str):
        import calendar
        import re
        m = re.match(r"^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(\.\d+)?(Z|[+-]\d\d:?\d\d)?$", v.strip())
        if not m:
            return None
        try:
            t = calendar.timegm(tuple(int(m.group(i)) for i in range(1, 7)) + (0, 0, 0))
        except (ValueError, OverflowError):
            return None
        z = m.group(8)
        if z and z != "Z":
            off = (int(z[1:3]) * 3600 + int(z[-2:]) * 60) * (1 if z[0] == "+" else -1)
            t -= off
        return float(t)
    return None


def _read(p):
    """(raw bytes, None) for a safe file, else (None, reason). The reason is a fixed phrase."""
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None, "no cloud status"
    except OSError as e:
        return None, "unsafe: cannot open (%s)" % (e.strerror or type(e).__name__)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "unsafe: not a regular file"
        import _stem_winacl as WACL
        why = WACL.trust_problem(st, p)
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
    return raw, None


def _box(b):
    out = {k: _str(b.get(k)) for k in BOX_STR}
    out.update({k: _num(b.get(k)) for k in BOX_NUM})
    return out


def read_status(home=None, now=None):
    """The answer for GET /api/cloud. Never raises; re-reads the file every call."""
    raw, why = _read(path(home))
    if raw is None:
        return {"available": False, "reason": why}
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return {"available": False, "reason": "malformed: not JSON"}
    if not isinstance(doc, dict):
        return {"available": False, "reason": "malformed: not a JSON object"}
    now = time.time() if now is None else now
    at = _epoch(doc.get("at"))
    out = {"available": True,
           "stale": at is None or abs(now - at) > STALE_S,
           "at": _str(doc.get("at")) if isinstance(doc.get("at"), str) else _num(doc.get("at"))}
    for k in TOP_STR:
        out[k] = _str(doc.get(k))
    # `error` in the file means the tooling's AWS read failed. Its text is never copied: it may
    # carry account ids, ARNs or request ids. A present, non-empty value is only "it failed".
    err = doc.get("error")
    out["error"] = err not in (None, "", False, 0, [], {})
    if out["error"]:
        out["error_text"] = ERROR_TEXT
    for k in TOP_NUM:
        out[k] = _num(doc.get(k))
    boxes = doc.get("boxes")
    out["boxes"] = [_box(b) for b in boxes[:MAX_BOXES] if isinstance(b, dict)] if isinstance(boxes, list) else []
    stops = doc.get("stops")
    out["stops"] = [{k: _str(s.get(k)) for k in STOP_STR} for s in stops[:MAX_STOPS] if isinstance(s, dict)] \
        if isinstance(stops, list) else []
    return out


def stop_phrase(box):
    """What the operator types to confirm a stop: "stop " and the box's name (its id when it has none).
    The cockpit shows the cost so far beside it, but the cost is NOT part of the typed phrase: it moves
    while the dialog is open, and a phrase that had to match a moving number would fail for a reason the
    operator cannot see."""
    return "stop " + (box.get("name") or box.get("id") or "")


def _stop_dir(home, nt=None, restrict=None):
    """The cloud-stop directory, created 0700 if absent, and refused unless it is a real directory (not a
    symlink) that is OWNER-ONLY: this user's, with no group or other access of any kind (0700, not merely
    "nobody else may write", because the request names which machines the operator is stopping). On
    Windows, where the mode bits mean nothing, the directory is first made owner-only with restrict() and
    then checked by its ACL. `nt` and `restrict` are test seams. Returns (path, None) or (None, reason)."""
    import _stem_winacl as WACL
    nt = (os.name == "nt") if nt is None else nt
    d = os.path.join(home or C.state_home(), STOP_DIR)
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        st = os.lstat(d)
    except OSError:
        return None, "cannot create %s" % STOP_DIR
    if not stat.S_ISDIR(st.st_mode):
        return None, "%s is not a directory" % STOP_DIR
    if nt and not (restrict or WACL.restrict)(d):
        return None, "could not make %s owner-only" % STOP_DIR
    why = WACL.private_problem(st, d)
    if why:
        return None, "%s is unsafe: %s" % (STOP_DIR, why)
    return d, None


def request_stop(body, requester, home=None, now=None, nt=None, restrict=None):
    """POST /api/cloud/stop: write ONE request file, <state>/cloud-stop/<instance-id>, holding one line
    `requester: NAME`, for the operator's own reaper to act on. This function creates that file and does
    nothing else: it never calls a cloud API and stemd holds no cloud credential.

    Refused, in this order: a body with any key but `id` and `confirm` (400); an `id` that is not exactly
    i- and 8 to 17 lowercase hex digits (400); no readable cloud status, a STALE one (the file's `at` older
    than 15 minutes or unreadable), or no box with that id in it (503 / 503 / 404: a box the file does not
    list, or lists only in a status nobody has refreshed, cannot be stopped from here); a `confirm` that is not exactly
    stop_phrase(box) (409, with the phrase); a request already on disk for that id (409). The file is
    created with O_EXCL | O_NOFOLLOW, 0600, so an existing request is never overwritten or followed.
    Returns (http code, JSON-able dict)."""
    if not isinstance(body, dict) or set(body) - {"id", "confirm"}:
        return 400, {"error": "the body is {id, confirm} and nothing else"}
    iid, confirm = body.get("id"), body.get("confirm")
    if not isinstance(iid, str) or not INSTANCE_ID_RE.fullmatch(iid):
        return 400, {"error": "id must be an instance id: i- and 8 to 17 hex digits"}
    if not isinstance(confirm, str):
        return 400, {"error": "confirm must be the typed phrase"}
    st = read_status(home, now)
    if st.get("available") is not True:
        return 503, {"error": "cloud status unavailable: %s" % st.get("reason")}
    if st.get("stale"):
        # The cockpit hides the button on a stale view; the server refuses too, so a script cannot stop a box
        # on the strength of a status nobody has refreshed (it may no longer exist, or no longer be that box).
        return 503, {"error": "cloud status is stale: refresh it before asking for a stop"}
    box = next((b for b in st["boxes"] if b.get("id") == iid), None)
    if box is None:
        return 404, {"error": "no box with that id in the cloud status"}
    want = stop_phrase(box)
    if confirm.strip() != want:
        return 409, {"error": "the typed phrase does not match", "expected": want}
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,63}", requester or ""):
        return 500, {"error": "the requester name is not usable"}
    d, why = _stop_dir(home, nt, restrict)
    if d is None:
        return 500, {"error": why}
    path = os.path.join(d, iid)
    if os.path.dirname(os.path.abspath(path)) != os.path.abspath(d):      # belt and braces after the regex
        return 400, {"error": "id must be an instance id: i- and 8 to 17 hex digits"}
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError as e:
        if e.errno == errno.EEXIST:
            return 409, {"error": "a stop was already requested for this box", "id": iid}
        return 500, {"error": "could not write the request"}
    nt = (os.name == "nt") if nt is None else nt
    if nt:
        # Windows: a new file INHERITS its folder's ACL and 0600 means nothing; make it owner-only BEFORE any
        # bytes land, and if that cannot be done write nothing (the spill writer's rule).
        import _stem_winacl as WACL
        if not (restrict or WACL.restrict)(path):
            os.close(fd)
            try:
                os.unlink(path)
            except OSError:
                pass
            return 500, {"error": "could not make the request owner-only; nothing was written"}
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            fd = None
            f.write("requester: %s\n" % requester)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        try:
            os.unlink(path)
        except OSError:
            pass
        return 500, {"error": "could not write the request"}
    finally:
        if fd is not None:
            os.close(fd)
    sys.stderr.write("stemd: cloud stop requested for %s (%s) by %s\n" % (iid, box.get("name") or "-", requester))
    return 200, {"ok": True, "requested": True, "id": iid, "name": box.get("name")}


def selftest():
    import tempfile
    base = 1_800_000_000.0

    def iso(t):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    good = {"at": iso(base), "source": "steward", "cap_usd": 50, "window_hours": 24,
            "spent_usd": 3.25, "committed_usd": 9.5, "deadline": iso(base + 3600),
            "boxes": [{"name": "w1", "id": "i-0abc", "type": "c7g.large", "lane": "", "region": "eu-west-1",
                       "state": "running", "launched_at": iso(base - 600), "expires_at": iso(base + 3000),
                       "price_per_hour": 0.0725, "cost_so_far_usd": 0.012}]}
    with tempfile.TemporaryDirectory() as home:
        _restricted = []

        def put(doc, mode=0o600, raw=None):
            p = path(home)
            if os.path.lexists(p):
                os.unlink(p)
            fd = os.open(p, os.O_WRONLY | os.O_CREAT, mode)
            with os.fdopen(fd, "wb") as f:
                f.write(raw if raw is not None else json.dumps(doc).encode())
            os.chmod(p, mode)
            if not _restricted:
                # Windows: owner-only as the operator's own file is (a temp dir's inherited ACL can carry
                # an unresolved SID's Modify, which the trust check refuses: re-measure 11). restrict()
                # protects the parent first, inheritably, so every later fixture here is born owner-only.
                import _stem_winacl as WACL
                WACL.fixture_owner_only(p)
                _restricted.append(p)
            return p

        # no file: not a zero, not an error
        assert read_status(home, base) == {"available": False, "reason": "no cloud status"}
        # a good file: only the whitelisted fields, fresh
        put(good)
        r = read_status(home, base + 60)
        assert r["available"] is True and r["stale"] is False, r
        assert set(r) == {"available", "stale", "at", "source", "cap_usd", "window_hours", "spent_usd",
                          "committed_usd", "deadline", "status", "error", "boxes", "stops"}, sorted(r)
        assert r["error"] is False and "error_text" not in r and r["status"] is None, r
        assert set(r["boxes"][0]) == set(BOX_STR) | set(BOX_NUM) and r["boxes"][0]["id"] == "i-0abc", r
        assert r["spent_usd"] == 3.25 and r["boxes"][0]["cost_so_far_usd"] == 0.012
        # stale: older than 15 minutes (and a future `at` and a missing one cannot be fresh either)
        assert read_status(home, base + STALE_S - 1)["stale"] is False
        assert read_status(home, base + STALE_S + 1)["stale"] is True
        assert read_status(home, base - STALE_S - 1)["stale"] is True
        d = dict(good)
        del d["at"]
        put(d)
        assert read_status(home, base)["stale"] is True and read_status(home, base)["at"] is None
        # a planted extra field, top level and in a box, holding a secret-shaped value, is NOT served
        secret = "AKIA" + "ABCDEFGHIJKLMNOP"
        d = json.loads(json.dumps(good))
        d["aws_secret_access_key"] = secret
        d["note"] = {"token": secret}
        d["boxes"][0]["user_data"] = "export KEY=" + secret
        d["boxes"][0]["tags"] = [secret]
        put(d)
        blob = json.dumps(read_status(home, base))
        assert secret not in blob and "user_data" not in blob and "aws_secret" not in blob, blob
        # the real file's extras: status and stops[] are served (stops: four string fields only); drift and runners are not
        d = json.loads(json.dumps(good))
        d.update({"status": "active", "drift": [{"id": "i-zz"}], "runners": ["r1"],
                  "stops": [{"id": "i-0abc1234", "requester": "operator", "at": iso(base), "outcome": "stopped",
                             "arn": "arn:aws:iam::123456789012:role/x", "note": {"k": "v"}}, "junk", 7]})
        put(d)
        r = read_status(home, base)
        assert r["status"] == "active" and not ({"drift", "runners"} & set(r)), r
        assert r["stops"] == [{"id": "i-0abc1234", "requester": "operator", "at": iso(base), "outcome": "stopped"}], r["stops"]
        assert "123456789012" not in json.dumps(r), "an extra field in a stops entry is dropped"
        # an AWS failure: error:true and the FIXED text; the raw string (account details) is not served
        raw_err = "UnauthorizedOperation: arn:aws:iam::123456789012:user/ops is not authorized; request-id 9f8e"
        d = json.loads(json.dumps(good))
        d["error"] = raw_err
        put(d)
        r = read_status(home, base)
        assert r["available"] is True and r["error"] is True and r["error_text"] == ERROR_TEXT, r
        assert "123456789012" not in json.dumps(r) and "arn:aws" not in json.dumps(r) and "request-id" not in json.dumps(r), r
        d["error"] = {"code": "X", "msg": raw_err}                    # any shape of error is just "failed"
        put(d)
        r = read_status(home, base)
        assert r["error"] is True and "123456789012" not in json.dumps(r), r
        d["error"] = ""                                                # an empty one is not a failure
        put(d)
        assert read_status(home, base)["error"] is False
        # a mistyped number is null, never 0; a bool is not a number; NaN is not a number
        d = json.loads(json.dumps(good))
        d["spent_usd"], d["cap_usd"], d["boxes"][0]["cost_so_far_usd"] = "3.25", True, None
        d["committed_usd"] = float("nan")
        put(None, raw=json.dumps(d).encode())
        r = read_status(home, base)
        assert r["spent_usd"] is None and r["cap_usd"] is None and r["committed_usd"] is None, r
        assert r["boxes"][0]["cost_so_far_usd"] is None, r
        # a string that is long or carries control characters is cut and cleaned
        d = json.loads(json.dumps(good))
        d["boxes"][0]["name"] = "a\x1b[31m" + "b" * 500
        put(d)
        nm = read_status(home, base)["boxes"][0]["name"]
        assert len(nm) <= MAX_STR and "\x1b" not in nm, nm
        # malformed
        put(None, raw=b"{not json")
        assert read_status(home, base) == {"available": False, "reason": "malformed: not JSON"}
        put(None, raw=b"[1, 2]")
        assert read_status(home, base)["reason"] == "malformed: not a JSON object"
        # over the cap: by size, and by the n+1 read (a file the stat said was small)
        put(None, raw=b'{"pad": "' + b"x" * MAX_BYTES + b'"}')
        r = read_status(home, base)
        assert r == {"available": False, "reason": "unsafe: over %d bytes" % MAX_BYTES}, r
        put(None, raw=b" " * MAX_BYTES + b"{}")
        assert read_status(home, base)["available"] is False
        put(None, raw=b" " * (MAX_BYTES - 2) + b"{}")
        assert read_status(home, base)["available"] is True        # exactly at the cap is served
        if os.name != "nt":
            # unsafe: group-writable, a symlink, a FIFO, a directory
            put(good, mode=0o664)
            r = read_status(home, base)
            assert r == {"available": False, "reason": "unsafe: group or other can write it"}, r
            put(good)
            os.rename(path(home), path(home) + ".real")
            os.symlink(path(home) + ".real", path(home))
            assert read_status(home, base)["reason"].startswith("unsafe: cannot open"), read_status(home, base)
            os.unlink(path(home))
            os.mkfifo(path(home))
            t0 = time.time()
            assert read_status(home, base)["reason"] == "unsafe: not a regular file" and time.time() - t0 < 2
            os.unlink(path(home))
            os.mkdir(path(home))
            assert read_status(home, base)["available"] is False
    # ---- request_stop: the one write, one request file ------------------------------------------------
    with tempfile.TemporaryDirectory() as home:
        _restricted2 = []

        def put2(doc):
            p = path(home)
            if os.path.lexists(p):
                os.unlink(p)
            fd = os.open(p, os.O_WRONLY | os.O_CREAT, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(doc, f)
            os.chmod(p, 0o600)
            if not _restricted2:
                # Windows: owner-only by ACL, as put() above makes its fixture (a temp dir's inherited
                # ACL let "another principal write it", so request_stop refused with 503 before any
                # case ran: the Windows host run of 9f29510). restrict() protects the parent first,
                # inheritably, so every later put2 file is born owner-only. A no-op off Windows.
                import _stem_winacl as WACL
                WACL.fixture_owner_only(p)
                _restricted2.append(p)
        put2(dict(good, boxes=[dict(good["boxes"][0], id="i-0abc12345", name="box-alpha"),
                               dict(good["boxes"][0], id="i-0def67890", name=None)]))
        sd = os.path.join(home, STOP_DIR)
        ok = {"id": "i-0abc12345", "confirm": "stop box-alpha"}
        assert request_stop(ok, "operator", home, base + 5)[0] == 200
        f = os.path.join(sd, "i-0abc12345")
        assert open(f).read() == "requester: operator\n" and os.listdir(sd) == ["i-0abc12345"]
        if os.name != "nt":
            assert stat.S_IMODE(os.stat(f).st_mode) == 0o600 and stat.S_IMODE(os.stat(sd).st_mode) == 0o700
        assert request_stop(ok, "operator", home, base + 5)[0] == 409, "a second request is refused, not overwritten"
        assert open(f).read() == "requester: operator\n"
        os.unlink(f)
        # the typed phrase: exact; wrong box, wrong case, empty, and the cost is NOT part of it
        for bad in ("", "stop", "stop box-beta", "Stop box-alpha", "stop box-alpha $0.01", "box-alpha"):
            code, out = request_stop({"id": "i-0abc12345", "confirm": bad}, "operator", home, base)
            assert code == 409 and out["expected"] == "stop box-alpha" and not os.listdir(sd), (bad, code, out)
        assert request_stop({"id": "i-0abc12345", "confirm": "  stop box-alpha  "}, "operator", home, base)[0] == 200, "whitespace around it is not the point"
        os.unlink(f)
        # a box with no name is confirmed by its id
        assert request_stop({"id": "i-0def67890", "confirm": "stop i-0def67890"}, "operator", home, base)[0] == 200
        os.unlink(os.path.join(sd, "i-0def67890"))
        # the id is validated: nothing but i- and 8 to 17 lowercase hex passes, so no path can
        for bad in ("../x", "i-../../etc/passwd", "i-0abc1234/../../x", "i-0ABC12345", "i-0abc123", "i-" + "a" * 18,
                    "i-0abc12345\n", "i-0abc12345 ", "", "/etc/passwd", "i-0abc12345\x00", None, 5, ["i-0abc12345"]):
            code, out = request_stop({"id": bad, "confirm": "stop box-alpha"}, "operator", home, base)
            assert code == 400 and not os.listdir(sd), (bad, code, out)
        assert request_stop({"id": "i-0aaaaaaaa", "confirm": "stop x"}, "operator", home, base)[0] == 404, "a box the file does not list"
        # D1: a STALE status is refused server-side too (the UI hiding the button is not the control): an old `at`,
        # a future `at`, and no `at` at all; nothing is written, and the same request on a fresh status passes
        put2(dict(good, boxes=[dict(good["boxes"][0], id="i-0abc12345", name="box-alpha")]))
        for when, why in ((base + STALE_S + 1, "old"), (base - STALE_S - 1, "future")):
            code, out = request_stop(ok, "operator", home, when)
            assert code == 503 and "stale" in out["error"] and not os.listdir(sd), (why, code, out)
        d = dict(good, boxes=[dict(good["boxes"][0], id="i-0abc12345", name="box-alpha")])
        del d["at"]
        put2(d)
        code, out = request_stop(ok, "operator", home, base)
        assert code == 503 and "stale" in out["error"] and not os.listdir(sd), ("no at", code, out)
        put2(dict(good, boxes=[dict(good["boxes"][0], id="i-0abc12345", name="box-alpha")]))
        assert request_stop(ok, "operator", home, base + STALE_S - 1)[0] == 200, "just inside the window passes"
        os.unlink(os.path.join(sd, "i-0abc12345"))
        # only {id, confirm}; any other key is a 400
        assert request_stop(dict(ok, extra=1), "operator", home, base)[0] == 400
        assert request_stop({"id": "i-0abc12345"}, "operator", home, base)[0] == 400
        assert request_stop([], "operator", home, base)[0] == 400
        # no cloud status, or an unsafe one: nothing is written
        os.unlink(path(home))
        assert request_stop(ok, "operator", home, base)[0] == 503 and not os.listdir(sd)
        # a hostile requester name never reaches the file
        put2(dict(good, boxes=[dict(good["boxes"][0], id="i-0abc12345", name="box-alpha")]))
        for badreq in ("a\nb", "a b", "../x", "", None, "x" * 80):
            assert request_stop(ok, badreq, home, base)[0] == 500 and not os.listdir(sd), badreq
        # a hostile box name (from the file) cannot widen the phrase into something else
        put2(dict(good, boxes=[dict(good["boxes"][0], id="i-0abc12345", name="a\x1b[2Jb")]))
        assert stop_phrase(read_status(home, base)["boxes"][0]) == "stop a[2Jb", "control characters are cleaned by the reader first"
        # box-alpha back, on every OS: the cases after the POSIX-only block below need it (on Windows the
        # block is skipped, and the hostile name stayed: 409 at N2, the Windows host run of 460c6f3d)
        put2(dict(good, boxes=[dict(good["boxes"][0], id="i-0abc12345", name="box-alpha")]))
        if os.name != "nt":
            # the directory: a symlink, a wide mode, or a file in its place is refused; nothing is written through it
            os.rmdir(sd) if os.path.isdir(sd) and not os.listdir(sd) else None
            elsewhere = os.path.join(home, "elsewhere")
            os.mkdir(elsewhere)
            os.symlink(elsewhere, sd)
            assert request_stop(ok, "operator", home, base)[0] == 500 and not os.listdir(elsewhere), "a symlinked cloud-stop"
            os.unlink(sd)
            os.mkdir(sd)
            os.chmod(sd, 0o777)
            assert request_stop(ok, "operator", home, base)[0] == 500 and not os.listdir(sd), "a world-writable cloud-stop"
            # N1: OWNER-ONLY, not just "nobody else may write": any group or other bit at all is refused
            for mode in (0o750, 0o755, 0o770, 0o705, 0o701, 0o710, 0o777):
                os.chmod(sd, mode)
                code, out = request_stop(ok, "operator", home, base)
                assert code == 500 and "unsafe" in out["error"] and not os.listdir(sd), (oct(mode), code, out)
            os.chmod(sd, 0o700)
            assert request_stop(ok, "operator", home, base)[0] == 200, "0700 passes"
            os.unlink(os.path.join(sd, "i-0abc12345"))
            os.symlink(os.path.join(elsewhere, "victim"), os.path.join(sd, "i-0abc12345"))
            assert request_stop(ok, "operator", home, base)[0] in (409, 500) and not os.listdir(elsewhere), "a planted symlink is not followed"
            os.unlink(os.path.join(sd, "i-0abc12345"))
            # N4: O_NOFOLLOW proven ON ITS OWN. O_EXCL already refuses a symlink at the target, so this test takes
            # O_EXCL away (a wrapper strips it from every open under cloud-stop) and plants a dangling symlink: only
            # O_NOFOLLOW stands between the open and the victim file. Remove it from request_stop and this fails.
            real_open = os.open

            def no_excl(p, flags, *a, **k):
                return real_open(p, flags & ~getattr(os, "O_EXCL", 0) if str(p).startswith(sd) else flags, *a, **k)
            victim = os.path.join(elsewhere, "victim")
            os.symlink(victim, os.path.join(sd, "i-0abc12345"))
            os.open = no_excl
            try:
                code, out = request_stop(ok, "operator", home, base)
            finally:
                os.open = real_open
            assert code == 500 and not os.path.lexists(victim) and not os.listdir(elsewhere), ("O_NOFOLLOW alone", code, out)
            os.unlink(os.path.join(sd, "i-0abc12345"))
            seen = []

            def spy(p, flags, *a, **k):
                if str(p).startswith(sd):
                    seen.append(flags)
                return real_open(p, flags, *a, **k)
            os.open = spy
            try:
                assert request_stop(ok, "operator", home, base)[0] == 200
            finally:
                os.open = real_open
            assert seen and all(f & os.O_EXCL and f & os.O_NOFOLLOW and f & os.O_CREAT for f in seen), ("flags", seen)
            os.unlink(os.path.join(sd, "i-0abc12345"))
        # N2: on Windows the directory and then the file are restrict()ed BEFORE any bytes land; if that fails,
        # nothing is written. Driven through the nt / restrict seams so POSIX runs the same code path.
        calls = []

        def fake_restrict(p):
            calls.append((os.path.basename(p), os.path.getsize(p) if os.path.isfile(p) else None))
            return True
        assert request_stop(ok, "operator", home, base, nt=True, restrict=fake_restrict)[0] == 200
        assert calls == [(STOP_DIR, None), ("i-0abc12345", 0)], ("the dir, then the file while still EMPTY", calls)
        assert open(os.path.join(sd, "i-0abc12345")).read() == "requester: operator\n"
        os.unlink(os.path.join(sd, "i-0abc12345"))
        code, out = request_stop(ok, "operator", home, base, nt=True, restrict=lambda p: os.path.basename(p) != "i-0abc12345")
        assert code == 500 and "owner-only" in out["error"] and not os.listdir(sd), ("file restrict fails: nothing left", code, out)
        os.rmdir(sd)
        code, out = request_stop(ok, "operator", home, base, nt=True, restrict=lambda p: False)
        assert code == 500 and "owner-only" in out["error"] and not os.listdir(sd), ("dir restrict fails", code, out)
    return 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        assert selftest() > 0
        print("_stem_cloud: selftest ok")
    else:
        print(json.dumps(read_status()))
