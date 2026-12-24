"""The federation bearer: who may be sent a token, and the only opener that sends it.

OSS release blocker #4 (DESIGN-blocker4-federation-bearer-2026-11-27, the security reviewer's
pre-review PASS-WITH-CONDITIONS C1-C4). Two paths carry a bearer off this machine:

  A  stemd's `fed_fetch`, to each other runner's gbd (`GET /api/sessions`), with
     the shared fabric token from `$CC_COCKPIT_STATE/token`;
  B  a runner's pull of the conductor's bus (`_stem_sessions.sync_remote`), with
     the token from `conductor.json`.

Before this module both went over plain HTTP to any `is_private` host, through
the default urllib opener, which FOLLOWS REDIRECTS WITH THE Authorization HEADER
and HONOURS `*_proxy`. Now:

  * A grant is an explicit label on the peer's existing line in `runners`
    (`<fingerprint> <name> <k=v,...>`, gb's operator-edited inventory):
      bearer=pin:<64 lower-case hex>  https, the leaf certificate's DER sha256
      bearer=lan-http                 plain HTTP, CLEARTEXT, trusted LAN only
      bearer=tailnet-http             plain HTTP inside WireGuard: both ends on YOUR tailnet
    No label, no bearer and NO CONNECTION. First key wins (gb's parse_labels).
  * `lan-http` needs an IP LITERAL inside an explicit allowlist (C1), never
    `ipaddress.is_private`: 10/8, 172.16/12, 192.168/16, 127/8, ::1, fd00::/8.
    IPv4-mapped IPv6 is normalised first; 0.0.0.0 and :: are always refused.
  * `tailnet-http` (a security reviewer's addendum T1-T6, 2026-11-28) needs an IP LITERAL in
    100.64.0.0/10 or fd7a:115c:a1e0::/48 (Tailscale's ranges; mapped normalised
    first), never a MagicDNS name, AND, after connect() and before any byte,
    a LOCAL socket address (getsockname) in the same ranges: else `not-tailnet`.
    That second check is what tells a tailnet from ISP carrier-grade NAT, which
    shares 100.64/10 and is why `lan-http` keeps refusing it. It does NOT catch
    a host whose own NIC sits on 100.64/10 without Tailscale (hotspot, cloud VPC,
    bridged CGNAT modem): the operator confirms with `tailscale ip` first.
  * NO DNS on a bearer path (C2). `lan-http` connects a socket to the validated
    literal itself (never socket.create_connection / getaddrinfo). `pin:` with
    a literal does the same. `pin:` with a HOSTNAME resolves it exactly once,
    connects to that address, and sends nothing until the leaf certificate's
    sha256 equals the pin: the pin, not the DNS answer, decides who gets the
    token, and the resolved address is reported (`addr`) so drift shows.
  * Every bearer request goes through `bearer_open`, built on http.client with
    a socket we connected: http.client never follows a redirect and never reads
    a proxy variable. A 3xx is refused (`redirect`) and not re-sent anywhere.
  * Lines and logs carry the 16-hex prefix of a presented fingerprint (`got`,
    pin-mismatch only) and never a full pin, a token, a URL path or a body (C4).
  * The `runners` file is honoured only when it is a regular file, owned by us,
    with no group or other write bit. On Windows mode bits mean nothing and the
    ACL is NOT checked: that is reported as a named SKIP, never a silent pass (C3).

stdlib only, so the Windows runner (host-e runs B) can load it.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import stat
import time

_V4_STRICT = re.compile(r"\A(0|[1-9][0-9]{0,2})(\.(0|[1-9][0-9]{0,2})){3}\Z")
PIN_RE = re.compile(r"\A[0-9a-f]{64}\Z")
LABEL = "bearer"
# A runners line the operator has PAUSED (`paused=<why>`, e.g. `paused=until-fix`): withheld with
# reason `paused`, whatever else the line grants. Paused wins over `bearer=`: a bearer is never sent
# to a paused runner. It changes only the reason word, never what is granted.
PAUSED_LABEL = "paused"
LAN_HTTP = "lan-http"
TAILNET_HTTP = "tailnet-http"
PIN_PREFIX = "pin:"
# C1: the explicit list. NOT ipaddress.is_private, which also admits 192.0.0/24,
# 198.18/15, the documentation nets, 100.64/10 on some versions, and so on.
LAN_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
    "::1/128", "fd00::/8"))
# T2: Tailscale's CGNAT block and its IPv6 ULA. Both ENDS must be in these (T3).
TAILNET_NETS = tuple(ipaddress.ip_network(n) for n in ("100.64.0.0/10", "fd7a:115c:a1e0::/48"))
TAILNET_DESC = "WireGuard (tailnet), not TLS"
WITHHELD_EVERY = 6 * 3600          # security-review ruling 4: 6 h, in memory, one repeat per restart
FP_SHOW = 16                       # C4: hex digits of a fingerprint any output may carry
EVENT = "fed-bearer-withheld"
# The fixed vocabulary of a withheld line's `reason`.
REASONS = ("not-listed", "not-granted", "paused", "bad-label", "not-private", "runners-unsafe",
           "tls-failed", "pin-mismatch", "redirect", "not-tailnet", "no-credential")
#: Test seam for the runners file's Windows ACL read (_stem_winacl.trust_problem's runner).
_RUNNERS_ACL_RUNNER = None


class BearerRefused(Exception):
    """The bearer was not sent. `reason` is from REASONS; `got` is a 16-hex prefix
    or None. The message is the reason word only, so str(e) can never carry a
    token, a pin or anything the peer sent."""

    def __init__(self, reason, got=None):
        Exception.__init__(self, reason)
        self.reason = reason
        self.got = got


#: The most of a non-2xx body bearer_open keeps (on HTTPStatus.body), for a caller
#: that passes a peer's refusal through (the screen proxy's 404/409/429/503). A
#: refusal is a short JSON object; anything longer is cut, never read further.
ERROR_BODY_MAX = 4096


class HTTPStatus(Exception):
    """A non-2xx, non-3xx answer. str(e) is "HTTP <code>" only; `body` is at most
    ERROR_BODY_MAX bytes of what the peer said, for a caller that parses it."""

    def __init__(self, code, body=b""):
        Exception.__init__(self, "HTTP %d" % code)
        self.code = code
        self.body = body or b""


# ----- addresses -----------------------------------------------------------------

def ip_literal(host):
    """The ip_address for a bare literal (IPv4-mapped IPv6 normalised to v4), else None.
    No brackets, no zone id, no resolution of any kind."""
    h = str(host or "")
    v4 = h.rsplit(":", 1)[-1] if "." in h else ""
    if "%" in h or (v4 and not _V4_STRICT.match(v4)) or (":" not in h and not v4):
        return None                       # a zone id, or a v4 with leading zeros (3.8 reads 010 as 10)
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped if mapped is not None else ip


def _in_nets(host, nets):
    ip = host if isinstance(host, (ipaddress.IPv4Address, ipaddress.IPv6Address)) \
        else ip_literal(host)
    if ip is not None:
        mapped = getattr(ip, "ipv4_mapped", None)
        ip = mapped if mapped is not None else ip
    if ip is None or ip.is_unspecified:
        return None
    for net in nets:
        if ip.version == net.version and ip in net:
            return ip
    return None


def lan_ip(host):
    """The literal when `host` may receive a cleartext bearer (C1), else None."""
    return _in_nets(host, LAN_NETS)


def tailnet_ip(host):
    """The literal when `host` is a tailnet address (T2: 100.64/10, fd7a:115c:a1e0::/48),
    else None. A literal only: a MagicDNS name is None, so nothing is resolved."""
    return _in_nets(host, TAILNET_NETS)


# ----- the runners file ------------------------------------------------------------

def parse_labels(text):
    """`k=v,k=v` -> dict. First key wins, the rule gb's parse_labels has, so an
    appended second `bearer=` changes nothing."""
    out = {}
    for seg in (text or "").split(","):
        k, _, v = seg.partition("=")
        k, v = k.strip(), v.strip()
        if k and v and k not in out:
            out[k] = v
    return out


def parse_runners(text):
    """[{name, labels}] for every line of a runners file, in order."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        out.append({"name": parts[1], "fingerprint": parts[0],
                    "labels": parse_labels(parts[2] if len(parts) > 2 else "")})
    return out


RUNNERS_MAX_BYTES = 64 * 1024


def _load_runners(path):
    """(status, detail, text|None): ONE open of the runners file, checked on that descriptor.

    Opened with O_NOFOLLOW (a symlink is refused, never followed), then fstat on the same fd
    (no stat-then-open window), then at most 64 KiB read: the same shape as
    _stem_operator.read_config (a security reviewer's blocker-4 N1)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))   # N3: no FIFO wait
    except FileNotFoundError:
        return "absent", "no runners file", None
    except OSError as e:
        if os.path.islink(path):
            return "unsafe", "a symbolic link (not followed)", None
        if os.path.isdir(path):
            return "unsafe", "not a regular file", None
        return "absent", "unreadable (%s)" % (e.strerror or type(e).__name__), None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return "unsafe", "not a regular file", None
        if st.st_size > RUNNERS_MAX_BYTES:
            return "unsafe", "over %d bytes" % RUNNERS_MAX_BYTES, None
        # An owner or mode problem is still READ (through this one safe open) so its runners
        # are listed by name and each is shown withheld `runners-unsafe`: status "unsafe" makes
        # every route withheld, so it grants nothing. A link, a non-regular file or an oversize
        # one is never read at all.
        if os.name == "nt":
            # Windows: the owner and ACL by SID, the trust files' write-mask check (the security
            # steward's ruling): no write-class right for anyone but me / SYSTEM / Administrators,
            # unknown SIDs included; other principals' reads are fine (not a secret); an unreadable
            # ACL is unsafe. It replaces the named skip that checked nothing here.
            import _stem_winacl as WACL
            why = WACL.trust_problem(st, path, nt=True, runner=_RUNNERS_ACL_RUNNER)
            if why == "owned by another user":
                status, detail = "unsafe", "not owned by this user"
            elif why:
                status, detail = "unsafe", why
            else:
                status, detail = "ok", "owner-only"
        elif hasattr(os, "geteuid") and st.st_uid != os.geteuid():
            status, detail = "unsafe", "not owned by this user"
        elif st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            status, detail = "unsafe", "group- or other-writable (mode %o)" % (st.st_mode & 0o777)
        else:
            status, detail = "ok", "owner-only"
        try:
            with os.fdopen(fd, "rb") as f:
                fd = None
                raw = f.read(RUNNERS_MAX_BYTES + 1)
        except OSError:
            return "unsafe", "unreadable", None
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw) > RUNNERS_MAX_BYTES:
        return "unsafe", "over %d bytes" % RUNNERS_MAX_BYTES, None
    try:
        return status, detail, raw.decode("utf-8")
    except UnicodeError:
        return "absent", "unreadable (not UTF-8)", None


def file_status(path):
    """("ok"|"absent"|"unsafe", detail) for the runners file at `path`."""
    status, detail, _text = _load_runners(path)
    return status, detail


def read_runners(path):
    """(status, detail, [{name, fingerprint, labels}]). A symlink, a non-regular, oversize or
    unreadable file lists nothing; an owner/mode-unsafe file lists its names with status
    "unsafe", which withholds every route (runners-unsafe)."""
    status, detail, text = _load_runners(path)
    if text is None:
        return status, detail, []
    return status, detail, parse_runners(text)


# ----- which bearer to present (#4b) -----------------------------------------------
#
# gb's per-node credentials: for each peer, THIS machine generated a secret into
# <gb state>/peer-creds/<fingerprint as a filename> (`gb peer-token create --for <peer>`) and the
# peer keeps only its sha256. That is what gbd presents when it mirrors; stemd presents the same
# secret, so a fresh install (legacy switch off) needs no shared token. The shared token is sent
# NEVER by default (a security reviewer's #4b gate): only for a peer whose runners line carries the explicit
# opt-in label `legacy-token=1`, a rollout bridge that is off unless written, shown in /api/health
# (`federation.legacy`), announced by a rate-limited `fed-bearer-legacy` bus line, and ignored after
# LEGACY_TOKEN_SUNSET. A fresh install has no such label, so it never sends the shared token.
# Read here, never imported: brainstem does not import galaxybrain (the boundaries gate).

PEER_CREDS_DIR = "peer-creds"
LEGACY_LABEL = "legacy-token"
#: After this date the `legacy-token=1` opt-in is ignored and such a peer is withheld: the bridge has a
#: dated end, not just an intent. Our fleet's rollout must finish before it (MIGRATION-federation-bearer.md).
LEGACY_TOKEN_SUNSET = "2026-12-31"
CRED_MAX_BYTES = 4096   # a secret is 64 hex characters (a security reviewer's design ruling)
_CRED_NAME_RE = re.compile(r"^SHA256-[A-Za-z0-9_-]{20,60}$")
_FP_RE = re.compile(r"^SHA256:[A-Za-z0-9+/]{20,60}={0,2}$")
_SECRET_RE = re.compile(r"^[0-9a-f]{64}$")


def gb_state():
    """Galaxy Brain's state directory: $GB_STATE, else $FABRIC_STATE, else ~/.fabric."""
    return os.path.abspath(os.path.expanduser(
        os.environ.get("GB_STATE") or os.environ.get("FABRIC_STATE") or "~/.fabric"))


def creds_filename(fp):
    """gb's _creds_filename: `SHA256:`+base64 -> `SHA256-`+url-safe base64, padding dropped.
    None for anything that is not a fingerprint, so no path is built from it."""
    if not isinstance(fp, str) or not _FP_RE.match(fp):
        return None
    name = "SHA256-" + fp[len("SHA256:"):].rstrip("=").replace("+", "-").replace("/", "_")
    # the encoded name is checked against a strict pattern too, so no "/" or ".." can ever reach
    # the path join, whatever the fingerprint check above lets through
    return name if _CRED_NAME_RE.match(name) else None


#: Test seam for read_peer_cred's Windows ACL read (_stem_winacl.private_problem's runner).
_ACL_RUNNER = None


def read_peer_cred(fp, state=None):
    """(secret, why): this machine's per-node secret for peer `fp`, or ("", reason).
    One O_NOFOLLOW open, checked by fstat on that descriptor: a regular file, this user's,
    no group or other access at all (it is a secret), at most CRED_MAX_BYTES. The secret is
    returned to the caller to present and never put in `why`."""
    name = creds_filename(fp)
    if name is None:
        return "", "no fingerprint"
    path = os.path.join(state or gb_state(), PEER_CREDS_DIR, name)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))   # N3: no FIFO wait
    except FileNotFoundError:
        return "", "no peer credential"
    except OSError:
        return "", "peer credential unsafe: cannot open (a symbolic link is not followed)"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return "", "peer credential unsafe: not a regular file"
        if os.name != "nt":
            if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
                return "", "peer credential unsafe: not owned by this user"
            if st.st_mode & 0o077:
                return "", "peer credential unsafe: group or other can access it"
        else:
            # Windows: mode bits mean nothing there, so the ACL by SID, STRICT owner-only (it is a
            # secret): owner me / SYSTEM / Administrators and no right of any kind for any other
            # principal, unknown SIDs included; an unreadable ACL refuses (the owner-only ruling).
            import _stem_winacl as WACL
            why = WACL.private_problem(st, path, nt=True, runner=_ACL_RUNNER)
            if why:
                return "", "peer credential unsafe: %s" % why
        if st.st_size > CRED_MAX_BYTES:
            return "", "peer credential unsafe: too large"
        try:
            with os.fdopen(fd, "rb") as f:
                fd = None
                raw = f.read(CRED_MAX_BYTES + 1)
        except OSError:
            return "", "peer credential unsafe: unreadable"
    finally:
        if fd is not None:
            os.close(fd)
    for line in raw.decode("ascii", "replace").splitlines():
        if _SECRET_RE.match(line.strip()):
            return line.strip(), ""
    return "", "peer credential malformed"


def legacy_opt_in(labels, today=None):
    """True when a runners line opts its peer into the shared token (`legacy-token=1`) and the dated
    sunset has not passed. Off unless written; nothing else turns it on."""
    if (labels or {}).get(LEGACY_LABEL) != "1":
        return False
    today = today or time.strftime("%Y-%m-%d", time.gmtime())
    return today <= LEGACY_TOKEN_SUNSET


def outbound_token(fp, shared, state=None, legacy=False):
    """(token, kind, why) to present to the peer whose runners line names `fp`.

    kind "per-node": its peer-creds secret, the default and the only one a fresh install sends.
    kind "legacy": `shared()` (read only now), ONLY when the caller passes legacy=True, which it
    does only for a line carrying the explicit opt-in (legacy_opt_in). kind "" means present
    nothing: `why` says why, in words (never the secret). An UNSAFE peer credential is a refusal
    and is never bridged to the shared token, opt-in or not."""
    cred, why = read_peer_cred(fp, state)
    if cred:
        return cred, "per-node", ""
    if why.startswith("peer credential"):
        return "", "", why
    if not legacy:
        return "", "", ("withheld: no per-node credential for this peer (%s): run "
                        "`gb peer-token create --for <peer>` here and `gb peer-token accept` there" % why)
    token = (shared() or "").strip()
    if not token:
        return "", "", "%s, and the legacy-token opt-in found no shared token on this machine" % why
    return token, "legacy", ""


LEGACY_EVENT = "fed-bearer-legacy"


def legacy_event(peer, now=None, source="stemd"):
    """The rate-limited bus line for a shared token actually presented under the opt-in.
    Names only; never the token."""
    return {"ts": int(time.time() if now is None else now), "session": "runner/%s" % peer,
            "state": LEGACY_EVENT, "peer": peer, "reason": "legacy-token", "source": source,
            "msg": "legacy shared token presented to %s (runners label legacy-token=1; ignored after %s)"
                   % (peer, LEGACY_TOKEN_SUNSET)}


# ----- the decision ----------------------------------------------------------------

def bearer_route(name, host, port, label, file_ok=True, paused=False):
    """{name, mode, reason, url, host, port, pin}. mode is "pin", "lan-http",
    "tailnet-http" or "withheld"; reason is "" unless withheld. Decided before any socket opens.
    `paused` (the line carries a non-empty `paused=` label) withholds with reason `paused`,
    with or without a `bearer=` label: paused wins.
    `pin` is internal (never printed: see public())."""
    r = {"name": name, "mode": "withheld", "reason": "", "url": "", "host": str(host or ""),
         "port": port, "pin": ""}
    if not file_ok:
        r["reason"] = "runners-unsafe"
        return r
    if paused:
        r["reason"] = "paused"
        return r
    if label is None or label == "":
        r["reason"] = "not-granted"
        return r
    try:
        port = int(port)
        if not 0 < port < 65536:
            raise ValueError
    except (TypeError, ValueError):
        r["reason"] = "bad-label"
        return r
    r["port"] = port
    if label == LAN_HTTP:
        ip = lan_ip(host)
        if ip is None:
            r["reason"] = "not-private"
            return r
        r.update(mode=LAN_HTTP, host=str(ip), url="http://%s:%d" % (_hostport(str(ip)), port))
        return r
    if label == TAILNET_HTTP:
        ip = tailnet_ip(host)
        if ip is None:
            r["reason"] = "not-tailnet"
            return r
        r.update(mode=TAILNET_HTTP, host=str(ip), url="http://%s:%d" % (_hostport(str(ip)), port))
        return r
    if label.startswith(PIN_PREFIX) and PIN_RE.match(label[len(PIN_PREFIX):]):
        h = str(host or "")
        if not h or not _host_ok(h):
            r["reason"] = "bad-label"
            return r
        lit = ip_literal(h)
        h = str(lit) if lit is not None else h
        r.update(mode="pin", host=h, pin=label[len(PIN_PREFIX):],
                 url="https://%s:%d" % (_hostport(h), port))
        return r
    r["reason"] = "bad-label"
    return r


def _host_ok(h):
    if ip_literal(h) is not None:
        return not ip_literal(h).is_unspecified
    return bool(re.match(r"\A[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\Z", h))


def _hostport(h):
    return "[%s]" % h if ":" in h else h


def is_paused(labels):
    """True when a runners line's labels carry a non-empty `paused=` (parse_labels drops an
    empty value, so `paused=` alone is no pause)."""
    return bool((labels or {}).get(PAUSED_LABEL))


def route_for(peer, file_ok=True):
    """bearer_route for a parsed runners entry ({name, fingerprint, labels}); the route
    carries the line's fingerprint, which picks the per-node credential (#4b)."""
    lab = peer.get("labels") or {}
    host = lab.get("host") or lab.get("addr") or lab.get("address") or ""
    r = bearer_route(peer["name"], host, lab.get("port") or 8787, lab.get(LABEL), file_ok,
                     paused=is_paused(lab))
    r["fingerprint"] = peer.get("fingerprint") or ""
    r["legacy"] = legacy_opt_in(lab)
    return r


def self_name(state_dir):
    try:
        with open(os.path.join(state_dir, "runner-name"), encoding="utf-8") as f:
            return f.read().strip()
    except (OSError, UnicodeError):
        return ""


def federation_routes(state_dir, me=None):
    """(status, detail, [(peer, route)]) for every OTHER runner in <state_dir>/runners:
    path A's whole view, shared by stemd, its health and stem-install's preflight."""
    me = self_name(state_dir) if me is None else me
    status, detail, peers = read_runners(os.path.join(state_dir, "runners"))
    ok = status == "ok"
    return status, detail, [(p, route_for(p, ok)) for p in peers if p["name"] != me]


def public(route):
    """What a route may show anywhere: names, modes and reason words. Never the pin."""
    return {k: route.get(k) for k in ("name", "mode", "reason")}


def summary(routes, failures=None):
    """/api/health's `federation`: {pinned, downgraded, tailnet, withheld:[{name, reason}]}.
    `tailnet` is its own list (T4): WireGuard, not TLS, and not a cleartext
    downgrade. `failures` ({name: reason}) adds the last fetch-time refusal
    (tls-failed, pin-mismatch, redirect, not-tailnet) of a route that is
    otherwise granted."""
    failures = failures or {}
    out = {"pinned": [], "downgraded": [], "tailnet": [], "withheld": [],
           "legacy": sorted(r["name"] for r in routes if r.get("legacy"))}
    for r in routes:
        if r["mode"] == "withheld":
            out["withheld"].append({"name": r["name"], "reason": r["reason"]})
            continue
        if r["name"] in failures:
            out["withheld"].append({"name": r["name"], "reason": failures[r["name"]]})
        out[{"pin": "pinned", TAILNET_HTTP: "tailnet"}.get(r["mode"], "downgraded")].append(r["name"])
    return out


def preflight(routes, status, detail):
    """(ok, detail) for stem-install's `federation bearer` check."""
    if status == "unsafe":
        return False, "runners file is not owner-only (%s): no bearer is granted" % detail
    bad = sorted(r["name"] for r in routes if r["reason"] == "bad-label")
    if bad:
        return False, "bad bearer= label: %s" % ", ".join(bad)
    s = summary(routes)
    parts = []
    if s["downgraded"]:
        parts.append("DOWNGRADE plain-http: %s" % ", ".join(sorted(s["downgraded"])))
    if s["tailnet"]:
        parts.append("tailnet (WireGuard, not TLS): %s" % ", ".join(sorted(s["tailnet"])))
    if s["pinned"]:
        parts.append("pinned: %s" % ", ".join(sorted(s["pinned"])))
    text = "; ".join(parts) or "none granted"
    return True, text


# ----- the opener ------------------------------------------------------------------

class Response(object):
    """status, headers (.get), read(n), close(), addr — what both callers use."""

    def __init__(self, conn, resp, addr):
        self._conn, self._resp, self.addr = conn, resp, addr
        self.status, self.headers = resp.status, resp.headers

    def read(self, n=-1):
        return self._resp.read() if n is None or n < 0 else self._resp.read(n)

    def close(self):
        try:
            self._resp.close()
        finally:
            self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _connect(ip, port, timeout):
    """A TCP socket connected to an ip_address. No name is resolved here: the
    address is a parsed literal and goes straight into connect()."""
    fam = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect((str(ip), int(port)))
        return s
    except BaseException:
        s.close()
        raise


def _local_ip(sock):
    """The socket's LOCAL address as an ip_address (mapped normalised), else None."""
    try:
        a = sock.getsockname()
    except OSError:
        return None
    if not a:
        return None
    return ip_literal(str(a[0]).split("%")[0])


def _resolve_once(host, port):
    """pin: with a hostname only. The pin is the proof, not this answer."""
    for fam, _t, _p, _c, sa in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
        if fam in (socket.AF_INET, socket.AF_INET6):
            return ip_literal(sa[0].split("%")[0])
    raise OSError("no address")


def leaf_fingerprint(der):
    return hashlib.sha256(der).hexdigest()


def bearer_open(route, path, token, timeout, accept="application/json"):
    """GET `path` from a granted route with `Authorization: Bearer <token>`.

    Raises BearerRefused before connecting when the route is withheld, and before
    any request byte when TLS fails or the pin does not match. A 3xx is refused
    and never followed. HTTPStatus for any other non-2xx. OSError for the network.
    tailnet-http refuses `not-tailnet` after connect() and before any byte when
    the local address is not a tailnet one (T3).
    Returns a Response (the caller closes it)."""
    import http.client
    if route.get("mode") not in (LAN_HTTP, TAILNET_HTTP, "pin"):
        raise BearerRefused(route.get("reason") or "not-granted")
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("bad path")
    port = int(route["port"])
    host = route["host"]
    if route["mode"] == LAN_HTTP:
        ip = lan_ip(host)                 # re-checked at the socket, not trusted from the label
        if ip is None:
            raise BearerRefused("not-private")
        sock = _connect(ip, port, timeout)
        addr = str(ip)
    elif route["mode"] == TAILNET_HTTP:
        ip = tailnet_ip(host)             # T2, re-checked at the socket
        if ip is None:
            raise BearerRefused("not-tailnet")
        sock = _connect(ip, port, timeout)
        # T3: the route must really leave through the tailnet interface. A host
        # behind a router with a CGNAT WAN has a LAN local address here, so the
        # token never goes toward a 100.64 neighbour. Nothing has been sent.
        if tailnet_ip(_local_ip(sock)) is None:
            sock.close()
            raise BearerRefused("not-tailnet")
        addr = str(ip)
    else:
        import ssl
        lit = ip_literal(host)
        ip = lit if lit is not None else _resolve_once(host, port)
        if ip is None or ip.is_unspecified:
            raise BearerRefused("tls-failed")
        raw = _connect(ip, port, timeout)
        addr = str(ip)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE   # the pin replaces CA validation; there is no unpinned path
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            sock = ctx.wrap_socket(raw, server_hostname=None if lit is not None else host)
            der = sock.getpeercert(binary_form=True) or b""
        except (ssl.SSLError, OSError, ValueError):
            raw.close()
            raise BearerRefused("tls-failed")
        fp = leaf_fingerprint(der)
        if not der or not hmac.compare_digest(fp, route["pin"]):
            sock.close()
            raise BearerRefused("pin-mismatch", got=fp[:FP_SHOW] if der else None)
    # Host: is the literal or the pinned name. Constructing the connection parses
    # host:port and resolves nothing.
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    conn.sock = sock                      # already connected: http.client never connects (or proxies)
    try:
        conn.request("GET", path, headers={"Authorization": "Bearer " + token,
                                           "Accept": accept, "Connection": "close"})
        resp = conn.getresponse()
    except BaseException:
        conn.close()
        raise
    if 300 <= resp.status < 400:
        resp.close()
        conn.close()
        raise BearerRefused("redirect")
    if not 200 <= resp.status < 300:
        code = resp.status
        try:
            body = resp.read(ERROR_BODY_MAX)
        except (OSError, ValueError, http.client.HTTPException):
            body = b""
        resp.close()
        conn.close()
        raise HTTPStatus(code, body)
    return Response(conn, resp, addr)


# ----- the withheld line -----------------------------------------------------------

class Withheld(object):
    """Rate limit for `fed-bearer-withheld`: once per peer per WITHHELD_EVERY, and
    again whenever that peer's reason changes. In memory, so a restart repeats a
    standing reason once. A success clears the peer, so its next refusal is news."""

    def __init__(self, every=WITHHELD_EVERY):
        self.every, self.seen = every, {}

    def due(self, peer, reason, now=None):
        now = time.time() if now is None else now
        last = self.seen.get(peer)
        if last and last[0] == reason and now - last[1] < self.every:
            return False
        self.seen[peer] = (reason, now)
        return True

    def clear(self, peer):
        self.seen.pop(peer, None)


def withheld_event(peer, reason, got=None, now=None, source="stemd"):
    """The bus line. Names, the reason word and (pin-mismatch only) the 16-hex prefix."""
    if reason not in REASONS:
        reason = "bad-label"
    e = {"ts": int(time.time() if now is None else now), "session": "runner/%s" % peer,
         "state": EVENT, "peer": peer, "reason": reason, "source": source,
         "msg": "bearer withheld from %s: %s" % (peer, reason)}
    if reason == "pin-mismatch" and got:
        e["got"] = str(got)[:FP_SHOW]
    return e


def refusal_text(reason):
    """The /api/federation row `error` for a withheld route."""
    return "bearer not granted" if reason == "not-granted" else "bearer withheld: %s" % reason


# ----- selftest --------------------------------------------------------------------

def _write_runners_fixture(path, lines, mode=0o600):
    """THE ONLY WRITER of a runners file anywhere in bin/, and it is a test fixture
    (ruling 5: nothing in brainstem may write a `bearer=` label for a node)."""
    new = not os.path.exists(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(l + "\n" for l in lines))
    os.chmod(path, mode)
    if new:
        # Windows: owner-only as an operator's own file is (a temp dir's inherited ACL can carry an
        # unresolved SID's Modify, which the reader refuses: the real-Windows re-measure 8); a
        # rewrite keeps the ACL
        import _stem_winacl as WACL
        WACL.fixture_owner_only(path)


SENTINEL = "SENTINEL-tok-9f1e2d3c4b5a"


def selftest(log=None):
    """Unit table, C1-C4, and the network cases against real local listeners.
    Returns the number of cases that SKIPPED by name (openssl absent)."""
    import shutil
    import subprocess
    import tempfile
    import threading
    skipped = []

    # 1) THE ROUTE TABLE. One case per design row, plus C1.
    P = "a" * 64

    def mode(label, host="10.255.1.5", port=8787, ok=True):
        r = bearer_route("p", host, port, label, ok)
        return r["mode"], r["reason"]
    assert mode(None) == ("withheld", "not-granted")
    assert mode("") == ("withheld", "not-granted")
    assert mode("lan-http", ok=False) == ("withheld", "runners-unsafe")
    assert mode("yes") == ("withheld", "bad-label")
    assert mode("pin:" + P.upper()) == ("withheld", "bad-label"), "uppercase pin refused"
    assert mode("pin:" + P[:63]) == ("withheld", "bad-label")
    assert mode("pin:" + P + "0") == ("withheld", "bad-label")
    assert mode("pin:" + P + "\n") == ("withheld", "bad-label")
    assert mode("lan-http", port="x") == ("withheld", "bad-label")
    assert mode("lan-http", port=0) == ("withheld", "bad-label")
    assert mode("pin:" + P) == ("pin", "")
    assert mode("pin:" + P, host="gbd.lan.example") == ("pin", ""), "pin may name a host"
    assert mode("pin:" + P, host="0.0.0.0") == ("withheld", "bad-label")
    assert mode("pin:" + P, host="bad host") == ("withheld", "bad-label")
    assert mode("lan-http") == ("lan-http", "")
    # C1: the explicit allowlist, every edge, and what is_private would have let in.
    for good in ("10.0.0.1", "10.255.255.255", "172.16.0.1", "172.31.255.254",
                 "192.168.0.1", "127.0.0.1", "127.9.9.9", "::1", "fd00::1",
                 "fdff:ffff::1", "::ffff:192.168.255.254", "::ffff:10.1.2.3", "::ffff:127.0.0.1"):
        assert mode("lan-http", host=good) == ("lan-http", ""), good
    for bad in ("0.0.0.0", "::", "::ffff:0.0.0.0", "8.8.8.8", "172.15.255.255",
                "172.32.0.1", "192.169.0.1", "11.0.0.1", "100.64.0.1", "169.254.1.1",
                "192.0.0.8", "198.18.0.1", "192.0.2.1", "198.51.100.1", "203.0.113.1",
                "fc00::1", "fe80::1", "fe80::1%eth0", "2001:db8::1", "::ffff:8.8.8.8",
                "::ffff:100.64.0.1", "[::1]", "localhost", "fabric.lan", "", "10.0.0.1 ",
                "010.0.0.1", "1.2.3.4.5", "fd00::1%eth0", "::ffff:010.0.0.1"):
        assert mode("lan-http", host=bad) == ("withheld", "not-private"), bad
    # TAILNET-HTTP (a security reviewer's addendum T1/T2): a NEW label; lan-http is not widened.
    T = "tailnet-http"
    for good in ("100.64.0.0", "100.64.0.1", "100.100.100.100", "100.127.255.255",
                 "fd7a:115c:a1e0::", "fd7a:115c:a1e0::1", "fd7a:115c:a1e0:ab12:4843:cd96:6258:b240",
                 "fd7a:115c:a1e0:ffff:ffff:ffff:ffff:ffff", "::ffff:100.64.0.1",
                 "::ffff:100.127.255.255"):
        assert mode(T, host=good) == (T, ""), good
    for bad in ("100.63.255.255", "100.128.0.0", "::ffff:100.63.255.255", "::ffff:100.128.0.0",
                "fd7a:115c:a1df:ffff:ffff:ffff:ffff:ffff", "fd7a:115c:a1e1::", "fd7a:115c:a1e0::1%tailscale0",
                "0.0.0.0", "::", "::ffff:0.0.0.0", "::ffff:192.168.255.254", "::ffff:8.8.8.8",
                "192.168.255.254", "10.0.0.1", "127.0.0.1", "::1", "fd00::1", "8.8.8.8",
                "peer.tail1234.ts.net", "peer", "localhost", "100.64.0.1.nip.io",
                "[100.64.0.1]", "[fd7a:115c:a1e0::1]", "0100.64.0.1", "100.064.0.1", "", "100.64.0.1 "):
        assert mode(T, host=bad) == ("withheld", "not-tailnet"), bad
    assert mode(T, host="100.64.0.1", port="x") == ("withheld", "bad-label")
    assert mode(T, host="100.64.0.1", ok=False) == ("withheld", "runners-unsafe")
    assert mode("tailnet-https", host="100.64.0.1") == ("withheld", "bad-label")
    # ...and lan-http STILL refuses the whole CGNAT range (T1): it is not widened
    for cgnat in ("100.64.0.0", "100.64.0.1", "100.100.100.100", "100.127.255.255",
                  "::ffff:100.64.0.1"):
        assert mode("lan-http", host=cgnat) == ("withheld", "not-private"), cgnat
    assert bearer_route("p", "::ffff:100.64.0.7", 1, T)["url"] == "http://100.64.0.7:1"
    assert bearer_route("p", "fd7a:115c:a1e0::7", 1, T)["url"] == "http://[fd7a:115c:a1e0::7]:1"
    assert "not-tailnet" in REASONS
    # the mapped form is normalised in the route itself, so the url is the v4 one
    assert bearer_route("p", "::ffff:10.255.1.5", 1, "lan-http")["url"] == "http://10.255.1.5:1"
    assert bearer_route("p", "fd00::5", 1, "lan-http")["url"] == "http://[fd00::5]:1"
    # first key wins, exactly as gb parses labels
    peers = parse_runners("fp1 a host=10.0.0.2,bearer=lan-http,bearer=pin:%s\n"
                          "fp2 b host=10.0.0.3,bearer=,bearer=lan-http\n"
                          "# fp3 c host=10.0.0.4,bearer=lan-http\n"
                          "fp4 d\n" % P)
    assert [p["name"] for p in peers] == ["a", "b", "d"]
    assert route_for(peers[0])["mode"] == "lan-http", "the first bearer= wins"
    assert route_for(peers[1])["mode"] == "lan-http", "an empty value is no key"
    assert route_for(peers[2]) ["reason"] == "not-granted"
    # PAUSED (`paused=<why>` on the line): its own reason word, refused like not-granted, and it
    # wins over a bearer= grant on the same line (a paused runner is never sent a bearer).
    pz = parse_runners("fpA peerA host=10.0.0.5,paused=until-fix\n"
                       "fpB peerB host=10.0.0.6,paused=until-fix,bearer=lan-http\n"
                       "fpC peerC host=10.0.0.7,bearer=lan-http,paused=until-fix\n"
                       "fpD peerD host=10.0.0.8\n"
                       "fpE peerE host=10.0.0.9,paused=,bearer=lan-http\n")
    assert [route_for(p)["reason"] for p in pz] == ["paused", "paused", "paused", "not-granted", ""]
    assert [route_for(p)["mode"] for p in pz] == ["withheld"] * 4 + ["lan-http"], \
        "an EMPTY paused= is no pause; any non-empty one withholds"
    assert route_for(pz[0], file_ok=False)["reason"] == "runners-unsafe", "an unsafe file says so first"
    assert bearer_route("p", "10.0.0.1", 8787, "lan-http", paused=True)["mode"] == "withheld"
    assert "paused" in REASONS and refusal_text("paused") == "bearer withheld: paused"
    assert summary([route_for(pz[1])])["withheld"] == [{"name": "peerB", "reason": "paused"}]
    assert withheld_event("peerA", "paused")["reason"] == "paused", "a known word, not bad-label"
    # public() and summary() never carry the pin (C4)
    rp = route_for({"name": "z", "labels": {"host": "10.0.0.9", "bearer": "pin:" + P}})
    assert P not in repr(public(rp)) and P not in repr(summary([rp]))
    s = summary([rp, route_for(peers[0]), route_for(peers[2])], {"z": "pin-mismatch"})
    assert s == {"pinned": ["z"], "downgraded": ["a"], "tailnet": [],
                 "withheld": [{"name": "z", "reason": "pin-mismatch"},
                              {"name": "d", "reason": "not-granted"}], "legacy": []}, s
    ok, det = preflight([route_for(peers[0])], "ok", "")
    assert ok and det == "DOWNGRADE plain-http: a", det
    assert preflight([], "ok", "") == (True, "none granted")
    bad_r = bearer_route("q", "10.0.0.1", 1, "pin:XYZ")
    assert preflight([bad_r], "ok", "")[0] is False
    assert preflight([], "unsafe", "x")[0] is False
    # T4: tailnet peers are their OWN list: neither pinned nor downgraded
    rt = bearer_route("ts", "100.101.0.2", 8787, "tailnet-http")
    rt6 = bearer_route("ts6", "fd7a:115c:a1e0::2", 8787, "tailnet-http")
    rtx = bearer_route("cg", "100.128.0.1", 8787, "tailnet-http")
    s = summary([rt, rt6, rtx, route_for(peers[0]), rp], {"ts6": "not-tailnet"})
    assert s == {"pinned": ["z"], "downgraded": ["a"], "tailnet": ["ts", "ts6"],
                 "withheld": [{"name": "ts6", "reason": "not-tailnet"},
                              {"name": "cg", "reason": "not-tailnet"}], "legacy": []}, s
    assert summary([]) == {"pinned": [], "downgraded": [], "tailnet": [], "withheld": [], "legacy": []}
    ok, det = preflight([rt6, rt, route_for(peers[0]), rp], "ok", "")
    assert ok and det == ("DOWNGRADE plain-http: a; tailnet (WireGuard, not TLS): ts, ts6; "
                          "pinned: z"), det
    assert "DOWNGRADE" not in preflight([rt], "ok", "")[1], "tailnet is not a downgrade"
    assert preflight([rtx], "ok", "") == (True, "none granted"), "not-tailnet is a withhold, not a FAIL"

    # 2) THE WITHHELD LINE: rate limit, vocabulary, C4.
    w = Withheld()
    assert w.due("p", "not-granted", 0) and not w.due("p", "not-granted", 3600)
    assert w.due("p", "bad-label", 3601), "a changed reason is news"
    assert w.due("p", "not-granted", 3602), "and changing back is news too"
    assert not w.due("p", "not-granted", 3602 + WITHHELD_EVERY - 1)
    assert w.due("p", "not-granted", 3602 + WITHHELD_EVERY), "again after 6 h"
    w.clear("p")
    assert w.due("p", "not-granted", 3603), "a success clears the peer"
    e = withheld_event("host-a", "pin-mismatch", got="0123456789abcdef" * 4, now=5)
    assert e["got"] == "0123456789abcdef" and e["session"] == "runner/host-a"
    assert e["state"] == EVENT and e["reason"] == "pin-mismatch"
    assert "got" not in withheld_event("x", "redirect", got="ab" * 32)
    assert withheld_event("x", "made-up")["reason"] == "bad-label"
    e = withheld_event("ts", "not-tailnet", got="ab" * 32)
    assert e["reason"] == "not-tailnet" and "got" not in e

    # 3) THE FILE CHECK (C3).
    tmp = tempfile.mkdtemp(prefix="fedbearer-selftest-")
    try:
        rpath = os.path.join(tmp, "runners")
        assert file_status(rpath)[0] == "absent"
        _write_runners_fixture(rpath, ["fp x host=10.0.0.1,bearer=lan-http"])
        # WINDOWS (seam, os.name flipped): the write-mask reader check, as for every trust file
        class _AR(object):
            def __init__(self, rc, out=""):
                self.returncode, self.stdout = rc, out
        _me = "S-1-5-21-1-2-3-1001"
        _clean = "ME %s\nOWNER %s\nACE %s 2032127\nACE S-1-5-18 2032127\nACE S-1-5-32-544 2032127\n" % (_me, _me, _me)
        _was_name, _was_run = os.name, _RUNNERS_ACL_RUNNER
        try:
            os.name = "nt"
            for _extra, _want in (("", ("ok", "owner-only")),
                                  ("ACE S-1-5-21-9-9-9-4242 2\n", ("unsafe", "another principal can write it")),
                                  ("ACE S-1-5-32-545 1245631\n", ("unsafe", "group or other can write it")),
                                  ("ACE S-1-5-21-1-2-3-1003 1179817\n", ("ok", "owner-only")),   # a read: fine
                                  ("ACE S-1-5-32-545 1179817\n", ("ok", "owner-only"))):
                globals()["_RUNNERS_ACL_RUNNER"] = lambda *a, _o=_clean + _extra, **k: _AR(0, _o)
                assert file_status(rpath) == _want, (_extra, file_status(rpath))
            globals()["_RUNNERS_ACL_RUNNER"] = lambda *a, **k: _AR(0, "ME %s\nOWNER S-1-5-21-9-9-9-500\n" % _me)
            assert file_status(rpath) == ("unsafe", "not owned by this user")
            globals()["_RUNNERS_ACL_RUNNER"] = lambda *a, **k: _AR(1)
            assert file_status(rpath)[0] == "unsafe", "an unreadable ACL is unsafe"
            assert read_runners(rpath)[0] == "unsafe" and read_runners(rpath)[2], "listed by name, withheld"
        finally:
            os.name = _was_name
            globals()["_RUNNERS_ACL_RUNNER"] = _was_run
        if os.name != "nt":
            assert file_status(rpath)[0] == "ok"
            os.chmod(rpath, 0o644)
            assert file_status(rpath)[0] == "ok", "readable by others is fine: not a secret"
            os.chmod(rpath, 0o620)
            assert file_status(rpath)[0] == "unsafe", "group-writable"
            os.chmod(rpath, 0o602)
            assert file_status(rpath)[0] == "unsafe", "other-writable"
            os.chmod(rpath, 0o600)
            os.mkdir(os.path.join(tmp, "dir-runners"))
            assert file_status(os.path.join(tmp, "dir-runners"))[0] == "unsafe"
            # N1: a symlink is refused, never followed, even to a safe file; >64 KiB is refused.
            os.symlink(rpath, os.path.join(tmp, "link-runners"))
            assert file_status(os.path.join(tmp, "link-runners")) == \
                ("unsafe", "a symbolic link (not followed)"), "symlink followed"
            assert read_runners(os.path.join(tmp, "link-runners"))[2] == [], "symlink read"
            assert read_runners(rpath)[2], "the real file still reads"
            big = os.path.join(tmp, "big-runners")
            _write_runners_fixture(big, ["fp%d x host=10.0.0.1,bearer=lan-http" % i for i in range(3000)])
            assert os.path.getsize(big) > RUNNERS_MAX_BYTES
            assert read_runners(big)[:2] == ("unsafe", "over %d bytes" % RUNNERS_MAX_BYTES), "size cap"
            assert read_runners(big)[2] == []
            assert read_runners(rpath)[2][0]["fingerprint"] == "fp", "the line's fingerprint is kept"

        # #4b: WHICH bearer. The per-node secret, always first. The shared token NEVER by default:
        # only under the explicit per-runner opt-in (legacy=True, from `legacy-token=1`) before the
        # dated sunset. An unsafe secret file is a refusal, never bridged to the shared token.
        gst = os.path.join(tmp, "gbstate")
        os.makedirs(os.path.join(gst, PEER_CREDS_DIR))
        fpx = "SHA256:" + "Ab+/" * 10 + "="
        assert creds_filename(fpx) == "SHA256-" + "Ab-_" * 10, "gb's filename rule"
        assert creds_filename("not-a-fp") is None and creds_filename(None) is None
        assert creds_filename("SHA256:../../etc/passwd" + "A" * 20) is None, "no traversal"
        assert all(creds_filename("SHA256:" + x * 22) is None for x in ("..", "/.", "  ")), "strict name"
        shared = lambda: "SHARED-tok"                         # noqa: E731
        tok, kind, why = outbound_token(fpx, shared, gst)
        assert (tok, kind) == ("", "") and why.startswith("withheld: no per-node credential"), why
        assert outbound_token(fpx, shared, gst, legacy=True)[:2] == ("SHARED-tok", "legacy")
        assert outbound_token(fpx, lambda: "", gst, legacy=True)[0] == "", "no shared token: nothing"
        # the opt-in: off unless the label says exactly 1, and ignored after the dated sunset
        assert legacy_opt_in({LEGACY_LABEL: "1"}, today="2026-11-28")
        assert not legacy_opt_in({}, today="2026-11-28") and not legacy_opt_in({LEGACY_LABEL: "yes"}, "2026-11-28")
        assert not legacy_opt_in({LEGACY_LABEL: "1"}, today="2027-01-01"), "past the sunset: ignored"
        rr = route_for({"name": "b", "fingerprint": fpx,
                        "labels": {"host": "10.0.0.2", LABEL: "lan-http", LEGACY_LABEL: "1"}})
        assert rr["fingerprint"] == fpx and rr["legacy"] is (time.strftime("%Y-%m-%d", time.gmtime()) <= LEGACY_TOKEN_SUNSET)
        assert summary([rr])["legacy"] == (["b"] if rr["legacy"] else []), "health shows the opt-in"
        assert route_for({"name": "c", "labels": {"host": "10.0.0.3", LABEL: "lan-http"}})["legacy"] is False
        ev = legacy_event("b", now=1)
        assert ev["state"] == LEGACY_EVENT and "SHARED-tok" not in json.dumps(ev)
        cpath = os.path.join(gst, PEER_CREDS_DIR, creds_filename(fpx))
        secret = "ab" * 32
        with open(cpath, "w") as f:
            f.write(secret + "\n")
        os.chmod(cpath, 0o600)
        if os.name != "nt":
            assert outbound_token(fpx, shared, gst)[:2] == (secret, "per-node"), "per-node first"
            assert outbound_token(fpx, shared, gst, legacy=True)[:2] == (secret, "per-node"), \
                "a per-node credential wins over the opt-in"
            os.chmod(cpath, 0o640)
            tok, kind, why = outbound_token(fpx, shared, gst, legacy=True)
            assert tok == "" and "unsafe" in why and secret not in why, "unsafe: refused, never bridged"
            os.chmod(cpath, 0o600)
            link = os.path.join(gst, PEER_CREDS_DIR, creds_filename("SHA256:" + "Zz" * 20))
            os.symlink(cpath, link)
            tok, kind, why = outbound_token("SHA256:" + "Zz" * 20, shared, gst, legacy=True)
            assert tok == "" and "symbolic link" in why, "a linked secret is not followed"
        # WINDOWS (seam, os.name flipped): the per-node secret is read only under a STRICT owner-only
        # ACL; another principal's read, an orphan SID, Users, or an unreadable ACL refuses it
        class _R(object):
            def __init__(self, rc, out=""):
                self.returncode, self.stdout = rc, out
        _me = "S-1-5-21-1-2-3-1001"
        _ok = "ME %s\nOWNER %s\nACE %s 2032127\nACE S-1-5-18 2032127\nACE S-1-5-32-544 2032127\n" % (_me, _me, _me)
        _was_name, _was_run = os.name, _ACL_RUNNER
        try:
            os.name = "nt"
            globals()["_ACL_RUNNER"] = lambda *a, **k: _R(0, _ok)
            assert read_peer_cred(fpx, gst) == (secret, ""), "a strictly owner-only secret reads on nt"
            for _extra in ("S-1-5-32-545", "S-1-5-21-1-2-3-1003", "S-1-5-21-9-9-9-4242"):
                globals()["_ACL_RUNNER"] = lambda *a, _x=_extra, **k: _R(0, _ok + "ACE %s 1179817\n" % _x)
                _tok, _why = read_peer_cred(fpx, gst)
                assert _tok == "" and "unsafe" in _why and secret not in _why, (_extra, _why)
            globals()["_ACL_RUNNER"] = lambda *a, **k: _R(1)
            assert read_peer_cred(fpx, gst)[0] == "", "an unreadable ACL refuses the secret"
            assert outbound_token(fpx, shared, gst, legacy=True)[0] == "", "unsafe on nt: never bridged"
        finally:
            os.name = _was_name
            globals()["_ACL_RUNNER"] = _was_run
        with open(cpath, "w") as f:
            f.write("not-hex\n")
        assert outbound_token(fpx, shared, gst, legacy=True)[0] == "", "malformed: refused"
        assert "no-credential" in REASONS

        # N3 (reviewers): a FIFO at any owner-only reader's path is refused PROMPTLY. Before
        # O_NONBLOCK the open itself waited for a writer, before the S_ISREG check could run.
        if os.name != "nt" and hasattr(os, "mkfifo"):
            import signal
            import _stem_operator as OP
            import _stem_project as PJ
            import _stem_task as TK

            def _hang(*_a):
                raise AssertionError("an owner-only reader blocked on a FIFO")
            fifo_dir = os.path.join(tmp, "fifos")
            os.makedirs(fifo_dir)
            for nm in ("runners", "operator.json", "lease-relays", "infra-members"):
                os.mkfifo(os.path.join(fifo_dir, nm), 0o600)
            os.makedirs(os.path.join(fifo_dir, PEER_CREDS_DIR))
            os.mkfifo(os.path.join(fifo_dir, PEER_CREDS_DIR, creds_filename(fpx)), 0o600)
            old = signal.signal(signal.SIGALRM, _hang)
            signal.alarm(5)
            try:
                assert file_status(os.path.join(fifo_dir, "runners"))[0] == "unsafe"
                assert read_runners(os.path.join(fifo_dir, "runners"))[2] == []
                assert outbound_token(fpx, shared, fifo_dir)[0] == "", "a FIFO cred: refused"
                doc, why = OP.read_config(os.path.join(fifo_dir, "operator.json"))
                assert doc is None and "not a regular file" in why, why
                import io
                import contextlib
                with contextlib.redirect_stderr(io.StringIO()):
                    assert TK._read_relays(os.path.join(fifo_dir, "lease-relays")) == {}
                    assert PJ.infra_members(fifo_dir) == frozenset()
            finally:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, old)

        # 3b) OVER 64 KiB: refused, never parsed in part. A read cut at the cap leaves a last line that can be a
        # valid PREFIX of a real name ("host-steward" from "host-stewardship"), so each trust-file reader reads
        # cap + 1 and refuses an oversize file outright (a security read, 2026-12-01).
        import contextlib
        import io
        import _stem_project as PJ
        import _stem_remote_send as RS
        import _stem_sweepenv as SE
        import _stem_task as TK
        import _stem_winacl as WACL
        big = os.path.join(tmp, "over-cap")
        os.makedirs(big)

        def plant(name, tail):
            body = tail.encode()
            pad = b"#" + b"x" * 70 + b"\n"
            fill = b""
            while len(fill) + len(pad) <= 65536 - 12:     # the cut falls 12 bytes into `tail`
                fill += pad
            fill += b"#" * (65536 - 12 - len(fill) - 1) + b"\n"
            assert len(fill) == 65536 - 12 and len(fill) + len(body) > 65536
            p = os.path.join(big, name)
            with open(p, "wb") as f:
                f.write(fill + body)
            os.chmod(p, 0o600)
            # Windows: owner-only as an operator's own file is, or the temp dir's inherited ACL is
            # refused before the size check this case is about (the real-Windows re-measure 8)
            return WACL.fixture_owner_only(p)
        # what a 64 KiB cut would have read: the 12-byte prefixes are valid names, hosts and keys on their own
        assert PJ.ID_RE.match("host-stewardship"[:12]) and RS.HOST_RE.match("host-a.exampl"[:12])
        with contextlib.redirect_stderr(io.StringIO()):
            plant(PJ.INFRA_FILE, "host-stewardship\n")
            # a PROTECTION list fails closed the other way: refused means every project is infrastructure
            assert PJ.infra_members(big) == PJ.INFRA_ALL
            assert PJ.is_infra("anything", {}, big) and PJ.infra_over_cap(big)
            assert not PJ.infra_over_cap(tmp)
            assert RS.read_allow(plant("send-hosts", "host-a.example.org alpha\n")) == {}
            assert TK._read_relays(plant("lease-relays", "box1 relay-a.example.org\n")) == {}
            # over 64 KiB in BYTES but not in characters (2-byte UTF-8): still refused, the cap is in bytes
            multi = os.path.join(big, "send-hosts")
            with open(multi, "w", encoding="utf-8") as f:
                f.write("# " + "\u00e9" * 40000 + "\nhost-a.example.org\n")
            os.chmod(multi, 0o600)
            WACL.fixture_owner_only(multi)
            assert os.path.getsize(multi) > 65536 and len(open(multi, encoding="utf-8").read()) <= 65536
            assert RS.read_allow(multi) == {}
            os.environ.pop("STEM_SE_CUT", None)
            plant(SE.FILE, "STEM_SE_CUT=/a/long/value/cut\n")
            assert SE.load(big) == [] and "STEM_SE_CUT" not in os.environ

        # 4) THE NETWORK. Real listeners on loopback; each records what reached it.
        class Listener(object):
            """Accepts, records every byte, answers with `reply` (bytes or None)."""

            def __init__(self, reply=None, tls=None):
                self.reply, self.tls = reply, tls
                self.accepted, self.data = 0, b""
                self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.sock.bind(("127.0.0.1", 0))
                self.sock.listen(8)
                self.sock.settimeout(0.2)
                self.port = self.sock.getsockname()[1]
                self.stop = False
                self.t = threading.Thread(target=self.run, daemon=True)
                self.t.start()

            def run(self):
                while not self.stop:
                    try:
                        c, _ = self.sock.accept()
                    except (socket.timeout, OSError):
                        continue
                    self.accepted += 1
                    try:
                        c.settimeout(2)
                        if self.tls is not None:
                            try:
                                c = self.tls.wrap_socket(c, server_side=True)
                            except Exception:   # noqa: BLE001 - a refused handshake is the case
                                continue
                        buf = b""
                        while b"\r\n\r\n" not in buf:
                            chunk = c.recv(4096)
                            if not chunk:
                                break
                            buf += chunk
                        self.data += buf
                        if self.reply is not None and buf:
                            c.sendall(self.reply)
                    except OSError:
                        pass
                    finally:
                        try:
                            c.close()
                        except OSError:
                            pass

            def close(self):
                self.stop = True
                self.t.join(2)
                self.sock.close()

        def ok_body(body=b'{"sessions": []}'):
            return (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
                    b"Connection: close\r\n\r\n%s" % (len(body), body))

        def no_dns(*a, **k):
            raise AssertionError("DNS on a bearer path: %r" % (a,))
        texts = []                              # every error text, for the leak guard (8)

        def call(route, path="/api/sessions"):
            real = (socket.getaddrinfo, socket.gethostbyname, socket.create_connection)
            socket.getaddrinfo = socket.gethostbyname = socket.create_connection = no_dns
            try:
                r = bearer_open(route, path, SENTINEL, 2)
                try:
                    return r.status, r.read(), None, r.addr
                finally:
                    r.close()
            except BearerRefused as ex:
                texts.append(str(ex) + repr(ex.args) + str(ex.got))
                return None, b"", ex, None
            except (HTTPStatus, OSError) as ex:
                texts.append(str(ex))
                return None, b"", ex, None
            finally:
                socket.getaddrinfo, socket.gethostbyname, socket.create_connection = real

        # 4a) no grant: NO connection at all.
        L = Listener(ok_body())
        try:
            st_, _b, ex, _a = call(bearer_route("p", "127.0.0.1", L.port, None))
            assert isinstance(ex, BearerRefused) and ex.reason == "not-granted"
            for _lab in (None, "lan-http"):     # paused, alone or over a grant: refused, no connect
                st_, _b, ex, _a = call(bearer_route("p", "127.0.0.1", L.port, _lab, paused=True))
                assert isinstance(ex, BearerRefused) and ex.reason == "paused", _lab
            st_, _b, ex, _a = call(bearer_route("p", "127.0.0.1", L.port, "lan-http", False))
            assert ex.reason == "runners-unsafe"
            time.sleep(0.3)
            assert L.accepted == 0, "a withheld route must not even connect"
            # 4b) the downgrade path: the bearer arrives, over cleartext, with no DNS (C2).
            st_, body, ex, addr = call(bearer_route("p", "127.0.0.1", L.port, "lan-http"))
            assert st_ == 200 and ex is None and addr == "127.0.0.1", ex
            assert ("Authorization: Bearer " + SENTINEL).encode() in L.data
            # IPv4-mapped is normalised and still needs no resolver
            L.data = b""
            st_, body, ex, addr = call(bearer_route("p", "::ffff:127.0.0.1", L.port, "lan-http"))
            assert st_ == 200 and addr == "127.0.0.1", ex
        finally:
            L.close()

        # 4c) REDIRECTS are refused and never followed; the second listener sees nothing.
        L2 = Listener(ok_body())
        L1 = Listener(b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:%d/steal\r\n"
                      b"Content-Length: 0\r\nConnection: close\r\n\r\n" % L2.port)
        try:
            st_, _b, ex, _a = call(bearer_route("p", "127.0.0.1", L1.port, "lan-http"))
            assert isinstance(ex, BearerRefused) and ex.reason == "redirect", ex
            time.sleep(0.3)
            assert L2.accepted == 0 and L2.data == b"", "a redirect target must see nothing"
        finally:
            L1.close()
            L2.close()

        # 4d) PROXY variables are not read: the recording proxy sees nothing.
        PX = Listener(ok_body())
        L = Listener(ok_body())
        saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY",
                                                "https_proxy", "ALL_PROXY", "NO_PROXY", "no_proxy")}
        try:
            for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
                os.environ[k] = "http://127.0.0.1:%d" % PX.port
            for k in ("NO_PROXY", "no_proxy"):
                os.environ.pop(k, None)
            st_, _b, ex, _a = call(bearer_route("p", "127.0.0.1", L.port, "lan-http"))
            assert st_ == 200, ex
            time.sleep(0.3)
            assert PX.accepted == 0 and SENTINEL.encode() not in PX.data
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            PX.close()
            L.close()

        # 4e) a non-2xx is an error and its body is never in the error text.
        L = Listener(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 11\r\n"
                     b"Connection: close\r\n\r\nSECRET-BODY")
        try:
            st_, _b, ex, _a = call(bearer_route("p", "127.0.0.1", L.port, "lan-http"))
            assert isinstance(ex, HTTPStatus) and ex.code == 401 and "SECRET-BODY" not in str(ex)
            # ...but it is kept, capped, on .body for a caller that parses a refusal (H2 C5).
            assert ex.body == b"SECRET-BODY"
        finally:
            L.close()

        # 4e') TAILNET-HTTP (T2, T3). No tailnet exists here, so `_connect` is
        #      redirected to a loopback listener; the peer address the route was
        #      granted for is still what is checked, and getsockname() is REAL
        #      unless `_local_ip` is replaced to stand in for a tailnet interface.
        g = globals()
        real_connect, real_local = g["_connect"], g["_local_ip"]
        L = Listener(ok_body())
        try:
            dialled = []

            def to_loopback(ip, port, timeout):
                dialled.append(str(ip))
                return real_connect(ipaddress.ip_address("127.0.0.1"), L.port, timeout)
            g["_connect"] = to_loopback
            # T3: the peer is in range, the LOCAL address (127.0.0.1) is not:
            # refused AFTER connect and BEFORE one byte, with no DNS.
            st_, _b, ex, _a = call(bearer_route("ts", "100.100.1.2", L.port, "tailnet-http"))
            assert isinstance(ex, BearerRefused) and ex.reason == "not-tailnet", ex
            time.sleep(0.3)
            assert dialled == ["100.100.1.2"] and L.accepted == 1, (dialled, L.accepted)
            assert L.data == b"", "not one byte may follow a non-tailnet local address"
            # a local address in the OTHER private ranges is still not a tailnet
            for local in ("192.168.255.254", "10.0.0.1", "100.128.0.1", "fd00::1", "::ffff:192.168.255.254"):
                g["_local_ip"] = lambda sock, _l=local: ip_literal(_l)
                st_, _b, ex, _a = call(bearer_route("ts", "100.100.1.2", L.port, "tailnet-http"))
                assert isinstance(ex, BearerRefused) and ex.reason == "not-tailnet", (local, ex)
            g["_local_ip"] = lambda sock: None          # getsockname failed
            st_, _b, ex, _a = call(bearer_route("ts", "100.100.1.2", L.port, "tailnet-http"))
            assert isinstance(ex, BearerRefused) and ex.reason == "not-tailnet", ex
            time.sleep(0.3)
            assert L.data == b"", L.data
            # a hostname (MagicDNS) is refused before any socket, so nothing dials
            n = len(dialled)
            st_, _b, ex, _a = call(bearer_route("ts", "peer.tail1234.ts.net", L.port, "tailnet-http"))
            assert ex.reason == "not-tailnet" and len(dialled) == n
            # the granted path: both ends on the tailnet, v4 and the v6 ULA
            for peer, local in (("100.100.1.2", "100.101.9.9"), ("::ffff:100.64.0.3", "100.64.0.4"),
                                ("fd7a:115c:a1e0::2", "fd7a:115c:a1e0::9"),
                                ("100.100.1.2", "::ffff:100.101.9.9")):
                g["_local_ip"] = lambda sock, _l=local: ip_literal(_l)
                L.data = b""
                st_, body, ex, addr = call(bearer_route("ts", peer, L.port, "tailnet-http"))
                assert st_ == 200 and ex is None, (peer, local, ex)
                assert addr == str(ip_literal(peer)), addr
                assert ("Authorization: Bearer " + SENTINEL).encode() in L.data
                assert ("Host: " + _hostport(str(ip_literal(peer)))).encode() in L.data, L.data
        finally:
            g["_connect"], g["_local_ip"] = real_connect, real_local
            L.close()

        # 4f) THE PINNED PATH (openssl mints a self-signed leaf).
        openssl = shutil.which("openssl")
        if not openssl:
            skipped.append("pinned-path: SKIPPED, openssl not on PATH")
        else:
            import ssl
            key, crt = os.path.join(tmp, "k.pem"), os.path.join(tmp, "c.pem")
            r = subprocess.run([openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt",
                                "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", key,
                                "-out", crt, "-days", "1", "-subj", "/CN=gbd.selftest"],
                               capture_output=True)
            assert r.returncode == 0, r.stderr[-400:]
            der = ssl.PEM_cert_to_DER_cert(open(crt, encoding="utf-8").read())
            pin = leaf_fingerprint(der)
            # the pin is what openssl prints, lower-cased with the colons removed
            r = subprocess.run([openssl, "x509", "-noout", "-fingerprint", "-sha256", "-in", crt],
                               capture_output=True, text=True, encoding="utf-8")
            assert r.stdout.strip().split("=", 1)[1].replace(":", "").lower() == pin, r.stdout
            sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            sctx.load_cert_chain(crt, key)
            L = Listener(ok_body(), tls=sctx)
            try:
                st_, body, ex, addr = call(bearer_route("p", "127.0.0.1", L.port, "pin:" + pin))
                assert st_ == 200 and ex is None, ex
                assert ("Authorization: Bearer " + SENTINEL).encode() in L.data
                # wrong pin: we connect, compare, close; the handler reads no request line
                L.data = b""
                wrong = "0" * 64
                st_, _b, ex, _a = call(bearer_route("p", "127.0.0.1", L.port, "pin:" + wrong))
                assert isinstance(ex, BearerRefused) and ex.reason == "pin-mismatch", ex
                assert ex.got == pin[:FP_SHOW], (ex.got, "the 16-hex prefix of what was presented")
                time.sleep(0.3)
                assert L.data == b"", "no request byte may follow a pin mismatch"
                # a pinned HOSTNAME resolves once (the only resolution on any path),
                # is connected to that address, and the address is reported (C2)
                real_gai = socket.getaddrinfo
                calls = []

                def gai(host, port, *a, **k):
                    calls.append(host)
                    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
                socket.getaddrinfo = gai
                try:
                    rr = bearer_open(bearer_route("p", "gbd.selftest", L.port, "pin:" + pin),
                                     "/api/sessions", SENTINEL, 2)
                    assert rr.status == 200 and rr.addr == "127.0.0.1"
                    rr.close()
                finally:
                    socket.getaddrinfo = real_gai
                assert calls == ["gbd.selftest"], calls
            finally:
                L.close()
            # plain HTTP on a pinned port: tls-failed, and no header bytes received
            L = Listener(b"HTTP/1.1 400 Bad\r\nContent-Length: 0\r\n\r\n")
            try:
                st_, _b, ex, _a = call(bearer_route("p", "127.0.0.1", L.port, "pin:" + pin))
                assert isinstance(ex, BearerRefused) and ex.reason == "tls-failed", ex
                time.sleep(0.3)
                assert b"Authorization" not in L.data and SENTINEL.encode() not in L.data
            finally:
                L.close()

        # 8) THE LEAK GUARD across every case above.
        for t in texts:
            assert SENTINEL not in t and "a" * 64 not in t, t
        assert all(len(t) < 200 for t in texts), texts

        # RULING 5: nothing in bin/ writes a runners file except the fixture above.
        here = os.path.dirname(os.path.realpath(__file__))
        writers = []
        for fn in sorted(os.listdir(here)):
            p = os.path.join(here, fn)
            if not os.path.isfile(p) or os.path.islink(p):
                continue
            try:
                src = open(p, encoding="utf-8").read()
            except (OSError, UnicodeError):
                continue
            for i, line in enumerate(src.splitlines(), 1):
                if re.search(r"""["']runners["']""", line) and re.search(
                        r"""open\([^)]*["'][wax+]+["']|\.write\(|os\.replace|os\.rename""", line):
                    writers.append("%s:%d" % (fn, i))
        assert not writers, "a writer of the runners file appeared in bin/: %r" % writers
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for s in skipped:
        (log or (lambda m: None))(s)
    return skipped


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sk = selftest(log=lambda m: sys.stdout.write(m + "\n"))
        print("selftest ok%s" % (" (%d skipped by name)" % len(sk) if sk else ""))
