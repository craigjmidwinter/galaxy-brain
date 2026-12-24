"""The runner's inbound HTTP surface — eleven routes, all of them GET, and nothing else.

THE INVARIANT THIS FILE EXISTS TO MAKE TESTABLE (CONTRACT §10.1)
---------------------------------------------------------------
A runner's entire inbound surface is read-only. Jobs arrive because the runner *pulls* the
conductor's bus; nothing is ever pushed to it. So:

    Every route on a runner is GET. Any other method on any route returns 405. There is no
    POST, PUT, PATCH, or DELETE anywhere in a runner's routing table.

That is written here as three mechanical facts rather than as a promise:

1. **`ROUTES` is a table, not a chain of `if path ==` branches.** It is enumerable at
   runtime, so D-18's acceptance case ("enumerate the table, assert the method set is
   exactly {GET}, then probe every route with every other method against the live process")
   reads the same object the server routes with. `/api/health` publishes it too, so the
   enumeration can also be done from outside by a harness that never imports this module.
2. **Every entry's `methods` is `("GET",)` and `route_table_problems()` fails the build if
   one is not.** A future edit that adds a POST route has to defeat a function whose only
   job is to notice.
3. **The method check happens BEFORE routing and before authentication.** `__getattr__`
   answers every `do_<METHOD>` other than `do_GET` with one 405 sender, so a mutating
   method cannot reach a path lookup, a state read, or an auth decision — there is no code
   path from a POST to anything. `BaseHTTPRequestHandler` would otherwise answer 501 for a
   method it has no `do_` handler for, which is a different (and weaker) statement than
   "that method is not allowed here".

`HEAD` and `OPTIONS` are refused with everything else. They are read-ish and harmless, but
"the method set is exactly {GET}" is a sentence a test can verify absolutely, and a runner
with two answers to "which methods do you serve" has already started drifting.

AUTH IS THE SOCKET PEER, NEVER A HEADER
---------------------------------------
`_from_loopback()` reads `self.client_address`. `X-Forwarded-For` is set by whatever is in
front of us and by anything that felt like sending one, so trusting it would mean a single
header spoofs local access — this is `cockpitd`'s rule, adopted for its reason, not for
symmetry. Every caller presents a per-node credential (`transport.resolve_bearer`: hash in
`peer-tokens` AND fingerprint in `admitted-peers`), or the shared token while the legacy
switch is on. A runner with neither refuses every caller but a bare loopback health probe.

LOOPBACK CONFERS NO IDENTITY (security review P1 / Q3, 2026-11-27). Behind any local proxy, tunnel or
`ssh -L` (and CONTRACT §16.1-SSH's own rendezvous design), remote traffic arrives FROM
127.0.0.1, so the socket peer being loopback says where the last hop was and nothing about
who is calling. A bare loopback caller is therefore anonymous, exactly like an
unauthenticated LAN peer: 401 on every route, with one exception, `/api/health`, which a
loopback caller may still read with no credential so the local liveness probes (`gbd
--selftest`, a service manager's check) keep working. The old rule (loopback is the conductor
on every route) survives only as an explicit per-node opt-in, the `loopback-trusted` file in
the state home (`transport.loopback_trusted`), absent by default and read per request.

WHY `/api/health` MAY NOT DEPEND ON ANYTHING
--------------------------------------------
Both a preflight and a stalled-runner check call it, which means it is asked precisely when
something is broken. So every section of its payload is gathered through `_safe()`: a
missing bus, an unreadable credentials file, an absent sessions module or a half-deleted
jobs directory each degrade to a field, never to a 500. A health route that crashes when a
file is missing tells the conductor nothing at the one moment it needed an answer.

`/api/bus` AND THE OFFSET HEADER (CONTRACT §16.3)
-------------------------------------------------
`bus.read_from` resets to 0 when the requested offset is past EOF, so a client computing
`offset + len(text)` would advance its cursor by the length of a *replay* after a far-end
shrink. Every `/api/bus` response therefore states the true first byte of the returned
bytes in `X-Fabric-Bus-Offset`, and `transport.fetch_since` bases its arithmetic on that.
The value is computed as `new_offset - len(bytes)` — measured from what was actually read,
not from what was asked for, so it is right whether or not the reset happened.
"""
from __future__ import annotations

import hmac
import json
import os
import platform
import re
import select
import socket
import socketserver
import sys
import threading
import time

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import parse as urllib_parse

from . import __version__, jobs_dir, state_home
from . import agents
from . import bus
from . import claim
from . import creds
from . import events
from . import jobarchive
from . import jobbodies
from . import labels as labels_mod
from . import screen as screen_mod
from .spec import SHA256_RE
from . import federation
from . import remotesig
from . import transport
from .ids import now

#: The only method a runner serves. A tuple of one, referred to everywhere, so the
#: statement is made in a single place and read by the router, the table checker, the 405
#: sender's `Allow:` header, and `/api/health`.
ALLOWED_METHODS = ("GET",)

#: Methods a test (and `fabricd --selftest`) probes every route with. Not the definition of
#: what is refused — `__getattr__` refuses *everything* that is not GET, including verbs
#: nobody has invented yet — but the list the acceptance case walks.
PROBE_METHODS = ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE",
                 "CONNECT", "PROPFIND", "FROBNICATE")

#: Rate limits for the auth events: a legacy hit at most once an hour per source (the sunset
#: is decided from `auth-stats.json`, not from these), refusals at most once a minute per
#: source and reason.
LEGACY_EVENT_S = 3600
REFUSED_EVENT_S = 60
_EVENT_LAST = {}
#: Bound on the limiter's memory: one key per (event, source, ...) is attacker-chosen through
#: the source address, so past this many keys the oldest are dropped (review, SHOULD on 6bf7118).
_EVENT_LAST_MAX = 1024
_EVENT_LOCK = threading.Lock()

#: What a refusal event may say about the REQUEST, so a refusal that arrives through a tunnel
#: (every tunnelled peer is 127.0.0.1) can still be traced to its caller. These are the caller's
#: own words: printable ASCII only, bounded, anything else replaced by "?". Never the bearer, the
#: Authorization header, a cookie or any other header, and never the query string (a query can
#: carry a token): `query` is only whether one was present. A client that writes a secret into
#: its own User-Agent has published it; that is out of scope.
REFUSED_PATH_MAX = 200
REFUSED_UA_MAX = 120
_REFUSED_METHOD_RE = re.compile(r"[A-Z]{1,16}\Z")
_REFUSED_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_REFUSED_AUTHORITY_RE = re.compile(r"[^/]*:[0-9]{1,5}\Z")
#: What `path` says for a CONNECT-style `host:port` target: the host is never recorded.
REFUSED_AUTHORITY_FORM = "<authority>"


def _refusal_text(value, limit, low):
    """(`value` as data, whether it was cut). Characters outside `low`..`~` become "?", so a
    newline, an escape sequence or a non-ASCII byte cannot reach the bus or a terminal."""
    if not isinstance(value, str):
        return "", False
    cut = len(value) > limit
    return "".join(c if low <= c <= "~" else "?" for c in value[:limit]), cut


def _refusal_path(target):
    """Only the PATH component of a request target that has already lost its query and fragment.
    `http.server` does not normalise the target, so an absolute-form one (`http://user:pass@host/x`)
    would otherwise put its userinfo on the bus (review N2 on 429728f3). The scheme and the whole
    authority are dropped, userinfo included. A target that is none of the four RFC 9112 forms is
    "?" rather than a guess, and so is a first segment holding an "@": no route has one, and
    `http.server` collapses a leading `//user:pass@host/x` into exactly that before we see it."""
    if target in ("", "*"):
        return target
    if target.startswith("//"):                          # a network-path reference: //authority/path
        rest = target[2:]
        slash = rest.find("/")
        return _refusal_origin_path(rest[slash:]) if slash >= 0 else "/"
    if target.startswith("/"):                           # origin-form, the ordinary case
        return _refusal_origin_path(target)
    scheme = _REFUSED_SCHEME_RE.match(target)
    if scheme:                                           # absolute-form: scheme://authority/path
        rest = target[scheme.end():]
        slash = rest.find("/")
        return _refusal_origin_path(rest[slash:]) if slash >= 0 else "/"
    if _REFUSED_AUTHORITY_RE.match(target):              # authority-form (CONNECT host:port)
        return REFUSED_AUTHORITY_FORM
    return "?"


def _refusal_origin_path(path):
    """The first-segment rule, for EVERY branch of `_refusal_path` (review nit 1 on 831bcc78): an
    empty authority (`http:///user:pass@host/x`, `///user:pass@host/x`) leaves the userinfo as the
    path's first segment once the authority is dropped. Leading slashes collapse to one, as
    `http.server` does, then a first segment holding "@" or a backslash reads "?"."""
    first, sep, rest = path.lstrip("/").partition("/")
    if "@" in first or "\\" in first:
        return "/?" + sep + rest
    return "/" + first + sep + rest


def refusal_request_detail(method, raw_path, ua):
    """The `method`, `path`, `query` and `ua` fields of an auth refusal event. Pure: no header
    object, so nothing but these three values can leak through it."""
    raw_path = raw_path if isinstance(raw_path, str) else ""
    bare, mark, _query = raw_path.partition("?")
    bare = bare.partition("#")[0]
    path, path_cut = _refusal_text(_refusal_path(bare), REFUSED_PATH_MAX, "!")
    agent, ua_cut = _refusal_text(ua, REFUSED_UA_MAX, " ")
    method = method if isinstance(method, str) and _REFUSED_METHOD_RE.match(method) else "?"
    out = {"method": method, "path": path, "query": bool(mark), "ua": agent}
    if path_cut:
        out["path_cut"] = True
    if ua_cut:
        out["ua_cut"] = True
    return out


def limited_event(state, key, interval_s, payload, msg, name, source, now=None):
    """The rate limiter behind `RunnerHandler._limited_event`. Each key holds
    `{"last", "held", "interval", "pending"}`; `pending` is the most recent held event, kept so
    `flush_held_events` can report its count without another request arriving."""
    t = time.time() if now is None else now
    with _EVENT_LOCK:
        slot = _EVENT_LAST.get((state, key))
        if slot is not None and t - slot["last"] < interval_s:
            slot["held"] += 1
            slot["pending"] = (payload, msg, name, source)
            return False
        held = slot["held"] if slot is not None else 0
        _EVENT_LAST[(state, key)] = {"last": t, "held": 0, "interval": interval_s,
                                     "pending": None}
        _trim_event_last()
    _emit_limited(state, payload, msg, name, source, held)
    return True


def flush_held_events(now=None):
    """Report every held count whose window has passed with no further event. Returns how many
    events it wrote. Cheap when nothing is held; called once per daemon tick."""
    t = time.time() if now is None else now
    due = []
    with _EVENT_LOCK:
        for (state, _key), slot in _EVENT_LAST.items():
            if slot["held"] and slot["pending"] and t - slot["last"] >= slot["interval"]:
                due.append((state, slot["pending"], slot["held"]))
                slot["last"], slot["held"], slot["pending"] = t, 0, None
    for state, (payload, msg, name, source), held in due:
        _emit_limited(state, payload, msg, name, source, held)
    return len(due)


def _trim_event_last():
    if len(_EVENT_LAST) > _EVENT_LAST_MAX:
        for old in sorted(_EVENT_LAST, key=lambda k: _EVENT_LAST[k]["last"])[
                :len(_EVENT_LAST) - _EVENT_LAST_MAX]:
            del _EVENT_LAST[old]


def _emit_limited(state, payload, msg, name, source, held):
    body = dict(payload)
    body["suppressed"] = held
    try:
        bus.append(events.fabric_event(state, name, body, msg, source))
    except Exception:                                      # noqa: BLE001
        pass

#: How long an SSE or session stream waits for new bytes before writing a keepalive.
KEEPALIVE_S = 15

#: Poll interval for the two streaming routes. Short enough to feel live, long enough that
#: an idle stream costs nothing.
STREAM_POLL_S = 0.25

#: A JSON body cap for the log/bus routes is deliberately absent: both are byte-offset
#: reads and the caller controls how much it asks for by how far behind its cursor is.


class Route(object):
    """One route. `methods` is `("GET",)` for every instance and that is checked, not hoped.

    The path is a template with `<name>` parameters, compiled to an anchored regex so
    `/api/jobs/<job_id>` cannot swallow `/api/jobs/<job_id>/log`. Anchoring both ends is
    what makes the table's order irrelevant to correctness — a router whose behaviour
    depends on entry order is a router whose enumeration is not the whole truth.
    """

    def __init__(self, path, handler, note, methods=ALLOWED_METHODS, legacy=False):
        self.path = path
        self.handler = handler
        self.note = note
        self.methods = tuple(methods)
        #: May the shared legacy token reach this route? False by default, so any route added
        #: after per-node credentials (auto-join M-5) is closed to it without anyone having to
        #: remember; only the routes that existed before (nine, /screen included: see its note) are marked True.
        self.legacy = bool(legacy)
        self.params = tuple(re.findall(r"<([a-z_]+)>", path))
        pattern = re.sub(r"<([a-z_]+)>", r"(?P<\1>[^/]+)", re.escape(path)
                         .replace(r"\<", "<").replace(r"\>", ">"))
        self.regex = re.compile("^" + pattern + "$")

    def match(self, path):
        """`{param: value}` when this route serves `path`, else None."""
        m = self.regex.match(path)
        return dict(m.groupdict()) if m else None

    def to_dict(self):
        """The form `/api/health` publishes, so an outside harness can enumerate too."""
        return {"path": self.path, "methods": list(self.methods), "note": self.note}

    def __repr__(self):
        return "Route(%r, methods=%r)" % (self.path, self.methods)


#: THE TABLE. Exactly the routes of CONTRACT §10.1, in its order, every one GET.
ROUTES = (
    Route("/api/health", "health",
          "identity, labels, version, bind addr, uptime, job counts, agent_auth "
          "timestamps. Answers even when the bus is unreadable.", legacy=True),
    Route("/api/bus", "bus",
          "read-only bus fetch by byte offset (?from=<n>); server side of "
          "transport.fetch_since. Sends X-Fabric-Bus-Offset.", legacy=True),
    Route("/events", "sse",
          "SSE live tail (?from=<n>); `id:` is the byte offset so Last-Event-ID resumes "
          "exactly.", legacy=True),
    Route("/api/jobs", "jobs", "jobs on this runner, newest first, from claim/done records; "
          "paged (?limit=<n>&before=<job_id>, `next` is the cursor)",
          legacy=True),
    Route("/api/jobs/<job_id>", "job", "one job: spec, claim record, result, log size",
          legacy=True),
    Route("/api/jobs/<job_id>/log", "job_log",
          "the child's stdout+stderr by byte offset (?from=<n>)", legacy=True),
    Route("/api/sessions", "sessions", "gb sessions on this runner (sessions.py)",
          legacy=True),
    Route("/api/sessions/<name>/stream", "session_stream",
          "read-only output stream by byte offset (?from=<n>). Opening it is attach, "
          "closing it is detach. NO ROUTE ACCEPTS INPUT.", legacy=True),
    Route("/api/job-bodies/<digest>", "job_body",
          "CONDUCTOR ONLY: one job body (a large COMMAND argv moved off the bus, "
          "jobbodies.py), served only to the assignee of a live job whose job-queued line "
          "carries that sha; 404 for everything else. Cap 1 MiB. Never the legacy token."),
    Route("/api/remote-send-text/<rid>", "remote_send_text",
          "CONDUCTOR ONLY: the text of one remote-send request (it never travels on a bus), served only to the "
          "per-node-authenticated runner the request is addressed to, while it is fresh; 404 for everything else. "
          "Never the legacy token."),
    Route("/api/sessions/<name>/screen", "session_screen",
          "SENSITIVE (reads a pane): the session's rendered VISIBLE screen, no scrollback, "
          "SGR colour only. One request, one capture: not attach. Rate-limited (429 + "
          "retry_after). On the legacy list ONLY because /stream already serves the legacy "
          "token a superset (the whole ring); it leaves with /stream at #4b. NO ROUTE ACCEPTS "
          "INPUT.", legacy=True),
)

#: The eleven paths CONTRACT §10.1 fixes. Kept as data next to the table so
#: `route_table_problems()` can compare the two and notice an addition, a removal, or a
#: rename — a route that exists but is not in the contract is as much a finding as the
#: reverse.
CONTRACT_PATHS = ("/api/health", "/api/bus", "/events", "/api/jobs",
                  "/api/jobs/<job_id>", "/api/jobs/<job_id>/log",
                  "/api/sessions", "/api/sessions/<name>/stream",
                  "/api/job-bodies/<digest>", "/api/sessions/<name>/screen",
                  "/api/remote-send-text/<rid>")

#: The routes that existed before per-node credentials, and so the only ones the shared legacy
#: token may reach (M-5: "today's full rights on today's routes, no more"). A route outside
#: this set that declares `legacy=True` is a `route_table_problems` finding. The job-bodies
#: route is NOT one of them: it postdates per-node credentials, so the shared token never
#: reaches it (DESIGN-job-queued-argv-cap-2026-11-27).
LEGACY_PATHS = CONTRACT_PATHS[:8] + ("/api/sessions/<name>/screen",)
# /screen is the one later route on this list (security review of H2, 2026-11-28): the
# legacy token already reads a superset of it through /stream, so it gains no data. It is
# not a precedent, and it leaves this list together with /stream when per-node credentials
# (#4b) retire the shared token, before the legacy sunset.

#: What each role may call. `conductor` is everything; a `runner` credential reads health and
#: the bus and nothing else — no session streams, no job logs (DESIGN-2026-10-29 §1, Roles).
#: The job-bodies route is a runner's too — a remote runner fetches the argv of a job assigned
#: to it from there — and the route itself narrows it further, to the assignee of a live job.
RUNNER_PATHS = ("/api/health", "/api/bus", "/api/job-bodies/<digest>", "/api/remote-send-text/<rid>")

#: What a caller with NO identity may call, and only from a loopback socket peer: the liveness
#: probe. Loopback confers no identity (security review P1, 2026-11-27), so this is not "loopback is
#: trusted for health"; it is "health is the one route local tooling may probe anonymously". An
#: unauthenticated LAN peer still gets 401 here, as before.
ANONYMOUS_PATHS = ("/api/health",)

#: The ONLY keys an anonymous caller's `/api/health` carries (review R1 on c1763b5): liveness,
#: the version, and the route table D-18 and `gbd --selftest` enumerate. Fingerprint, labels,
#: addresses, bind, bus path and size, agent auth, the agent map, job and session counts,
#: python and platform are recon, and go only to an authenticated caller — as does the
#: `X-Fabric-Fingerprint` header.
ANONYMOUS_HEALTH_KEYS = ("ok", "version", "methods", "routes")

#: How often a refused `loopback-trusted` (present, but a symlink, wrong owner or writable by
#: others) is reported on the bus: once an hour per reason, like a legacy hit.
LOOPBACK_TRUST_EVENT_S = 3600


def route_table_problems(routes=None):
    """Human-readable problems with the routing table. `[]` means it satisfies §10.1.

    This is the in-process half of D-18's route enumeration; the other half probes the live
    process over a socket. Both are needed and neither substitutes for the other: this one
    proves the table says GET-only, the live probe proves the *server* agrees with the table.
    """
    table = ROUTES if routes is None else tuple(routes)
    problems = []
    seen = {}
    for route in table:
        if tuple(route.methods) != tuple(ALLOWED_METHODS):
            problems.append("route %s declares methods %s; a runner serves exactly %s "
                            "(CONTRACT §10.1)" % (route.path, list(route.methods),
                                                  list(ALLOWED_METHODS)))
        if route.path in seen:
            problems.append("duplicate route path: %s" % route.path)
        seen[route.path] = route
        if not route.note:
            problems.append("route %s has no note; /api/health publishes it" % route.path)
        if route.legacy and route.path not in LEGACY_PATHS:
            problems.append("route %s accepts the legacy shared token; only the routes that "
                            "predate per-node credentials may (auto-join M-5)" % route.path)
    for path in CONTRACT_PATHS:
        if path not in seen:
            problems.append("CONTRACT §10.1 route missing from the table: %s" % path)
    for path in sorted(seen):
        if path not in CONTRACT_PATHS:
            problems.append("route %s is not in CONTRACT §10.1; add it there first" % path)
    return problems


def method_set(routes=None):
    """Every method any route in the table declares. D-18 asserts this equals `{"GET"}`."""
    table = ROUTES if routes is None else tuple(routes)
    found = set()
    for route in table:
        for method in route.methods:
            found.add(method)
    return found


# ----- the state a handler reads -------------------------------------------


class Context(object):
    """Everything the routes read that is not a file on disk.

    A plain object rather than a reference to the `Runner`, so `api.py` is testable with no
    daemon at all and `runner.py` can hand in live counters without `api` importing it (that
    import would be a cycle: the runner serves the API).

    `jobs_running` is a callable because the daemon knows what it spawned and the filesystem
    only knows what has a claim and no done record. When no daemon is present the
    filesystem's answer is the honest one.
    """

    def __init__(self, name="", fingerprint="", labels=None, bind="127.0.0.1",
                 port=0, started_at=None, stop=None, source="", jobs_running=None,
                 token=None, addresses=None):
        self.name = name or "runner"
        self.fingerprint = fingerprint
        self.labels = dict(labels or {})
        self.bind = bind
        self.port = int(port or 0)
        self.started_at = int(started_at if started_at is not None else now())
        self.stop = stop if stop is not None else threading.Event()
        self.source = source or ("runner/%s" % self.name)
        self._jobs_running = jobs_running
        # None means "read the token file on every request", which is what makes rotation
        # and deletion take effect without a restart. An explicit "" is a test asking for
        # "no bearer accepted", and it is honoured as such: only the anonymous loopback health
        # probe (and the `loopback-trusted` opt-in, when set) gets through.
        self.token = token
        #: A callable returning this runner's current LAN addresses (`addresses.py`), so
        #: health says every address the machine can be reached at, not only this socket's.
        self._addresses = addresses

    def addresses(self):
        if self._addresses is None:
            return [self.bind] if self.bind else []
        try:
            return list(self._addresses())
        except Exception:
            return []

    def jobs_running(self):
        if self._jobs_running is not None:
            try:
                return int(self._jobs_running())
            except Exception:
                return 0
        counts = job_counts()
        return counts.get("claimed_not_done", 0)

    def uptime_s(self):
        return max(0, now() - self.started_at)


# ----- payload builders (pure reads; every one safe to call twice) ----------


def _safe(fn, default):
    """Call `fn`, returning `default` for ANY exception.

    Used only by `/api/health`, and only because health is asked when things are broken.
    Everywhere else an exception is a bug that should be visible as a 500 rather than
    laundered into a plausible-looking field.
    """
    try:
        return fn()
    except Exception:
        return default


def _byte_len(text):
    return len(text.encode("utf-8"))


def job_ids():
    """Every job_id this runner has a LIVE record for, newest first.

    Scans for `.claim` AND `.done`: a refused job never gets a claim (a `needs:` name that
    is not held is refused before anything is created, CONTRACT §6), so a claim-only scan
    would hide exactly the jobs whose absence is hardest to explain later. Job ids sort
    chronologically (ids.py), so `reverse=True` is "newest first" with no timestamp read.

    ONE `os.listdir` and nothing else: no stat, no open. That is what lets `/api/jobs` page
    in time proportional to the page and not to the store (`jobs_payload`). The archive
    (`jobarchive.py`) is `jobs-archive/`, a sibling of `jobs/`, so archived jobs are not
    listed here by construction.

    Names that are not safe job ids are skipped rather than returned, exactly as
    `claim.claim_ids` does: one stray file a human dropped in `jobs/` must not be able to
    take down the route that lists every real job.
    """
    found = set()
    try:
        names = os.listdir(jobs_dir())
    except OSError:
        return []
    for name in names:
        for suffix in (".claim", ".done"):
            if name.endswith(suffix):
                job_id = name[:-len(suffix)]
                if claim._SAFE_ID.match(job_id) and ".." not in job_id:
                    found.add(job_id)
    return sorted(found, reverse=True)


def spec_path(job_id):
    """Where the runner persists the spec it acted on.

    NOT in CONTRACT §2's layout, and flagged in the W2-A report: §10.1 requires
    `/api/jobs/<job_id>` to return "spec", and a runner has no other copy — `job-queued`
    lives on the *conductor's* bus, which the runner reads by cursor and does not keep. So
    the winner of the claim writes the spec it acted on beside the claim, and this route
    serves that file rather than a reconstruction.

    Uses `claim`'s own id check rather than a second copy of the rule: a job_id becomes a
    filename and job ids arrive off the bus, so anything that could escape `jobs_dir()` must
    be refused by exactly the same test that refuses it for the claim.
    """
    return os.path.join(jobs_dir(), claim._safe_job_id(job_id) + ".spec")


def _read_spec_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            body = f.read().strip()
    except OSError:
        return {}
    try:
        obj = json.loads(body)
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def read_spec(job_id):
    """The persisted spec dict, or `{}`. Never raises — a job with no spec file is a job."""
    return _read_spec_file(spec_path(job_id))


def job_records(job_id, base=None):
    """The four records and the log path of one job, read from `base` (default: the live
    `jobs/` directory; `jobarchive.archive_dir()`, `jobs-archive/`, for an archived job).

    Same file names in both places, because archiving is a rename and nothing else.
    """
    job_id = claim._safe_job_id(job_id)
    base = base or jobs_dir()

    def path(suffix):
        return os.path.join(base, job_id + suffix)
    return {
        "claim": claim._read_json_line(path(".claim")),
        "done": claim._read_json_line(path(".done")),
        "child": claim._read_json_line(path(".child")),
        "spec": _read_spec_file(path(".spec")),
        "log": path(".log"),
    }


def job_counts():
    """Job counts for `/api/health`. Cheap, filesystem-only, never raises."""
    counts = {"total": 0, "claimed_not_done": 0, "done": 0, "failed": 0,
              "refused": 0, "cancelled": 0}
    for job_id in job_ids():
        counts["total"] += 1
        done = claim.read_done(job_id)
        if not done:
            counts["claimed_not_done"] += 1
            continue
        outcome = str(done.get("outcome") or "")
        if outcome in counts:
            counts[outcome] += 1
        else:
            counts["failed"] += 1
    return counts


def _state_of(record, done):
    if done:
        return "done" if done.get("outcome") == "done" else str(done.get("outcome") or "failed")
    if record:
        return "running"
    return "unknown"


def job_summary(job_id, base=None, records=None):
    """One row of `/api/jobs`: enough to render a list without a second request."""
    rec = records or job_records(job_id, base)
    record, done, child, spec = rec["claim"], rec["done"], rec["child"], rec["spec"]
    log_bytes, log_state = claim.measure_file(rec["log"])
    return {
        "job_id": job_id,
        "state": _state_of(record, done),
        "assignee": record.get("assignee") or spec.get("assignee") or {},
        "pid": record.get("pid") if record.get("pid") else child.get("pid"),
        "pid_start": record.get("pid_start") or child.get("pid_start") or "",
        "started_at": record.get("started_at"),
        "ended_at": done.get("ended_at"),
        "exit_code": done.get("exit_code") if done else None,
        "outcome": done.get("outcome") if done else None,
        "reason": done.get("reason") if done else None,
        "artifact": done.get("artifact") or spec.get("artifact") or "",
        "artifact_sha256": done.get("artifact_sha256") or "",
        "worktree": record.get("worktree") or done.get("worktree") or "",
        "spec_sha256": record.get("spec_sha256") or "",
        "log_bytes": log_bytes,
        "log_state": log_state,
    }


#: `/api/jobs` page size when the caller gives no `limit`, and the most it may ask for. A
#: runner with years of history used to answer this route by opening every record it had
#: (4,117 jobs, about 20,000 opens, 8-87 s on a Windows runner, 2026-12-01).
JOBS_LIMIT_DEFAULT = 100
JOBS_LIMIT_MAX = 1000


def jobs_payload(limit=None, before=None):
    """`GET /api/jobs` — newest first, from the claim and done records only.

    Deliberately does not read the bus: the bus is a stream of what was *said*, and this
    route answers what is *recorded*. When the two disagree the disagreement is the finding,
    and a route that reconciled them silently would erase it.

    PAGED, and its cost is the page's: one directory listing (no stat, no open) gives every
    live id in order, because ids sort by time; only the `limit` rows returned are opened.
    `before` is a job_id cursor (exclusive): the page holds the newest ids strictly less than
    it. `next` is the cursor for the following page, or None when this page reaches the
    oldest job. `limit=None` is "everything", for in-process callers that genuinely want it.
    `total` is the number of live jobs, counted from the same listing.
    """
    ids = job_ids()
    total = len(ids)
    if before:
        claim._safe_job_id(before)
        ids = [job_id for job_id in ids if job_id < before]
    page = ids if limit is None else ids[:limit]
    more = len(ids) > len(page)
    rows = [job_summary(job_id) for job_id in page]
    return {"runner": None, "count": len(rows), "total": total,
            "next": page[-1] if (more and page) else None, "jobs": rows}


def archived_job_dir(job_id):
    """The archive directory if `job_id` was archived there, else None (`jobarchive.py`)."""
    return jobarchive.archived_base(job_id)


def job_payload(job_id):
    """`GET /api/jobs/<job_id>` — spec, claim record, child sidecar, result, log size.

    The child sidecar is included because CONTRACT §16.1 made the child's identity a second
    file: a consumer asking "which process is this job" must be told which of the two files
    answered, or it cannot tell a claim-with-no-pid from a claim whose pid it simply did not
    look for.

    A miss in the live directory falls back to the archive (`jobarchive.py`), so an id keeps
    resolving after `gb jobs archive` moved it; `archived` says which directory answered.
    """
    rec = job_records(job_id)
    archived = False
    if not (rec["claim"] or rec["done"] or rec["child"] or rec["spec"]):
        base = archived_job_dir(job_id)
        if base is None:
            return None
        rec = job_records(job_id, base)
        archived = True
        if not (rec["claim"] or rec["done"] or rec["child"] or rec["spec"]):
            return None
    record, done = rec["claim"], rec["done"]
    log_bytes, log_state = claim.measure_file(rec["log"])
    return {
        "job_id": job_id,
        "state": _state_of(record, done),
        "spec": rec["spec"],
        "claim": record,
        "child": rec["child"],
        "result": done,
        "log": {"path": rec["log"], "bytes": log_bytes, "state": log_state,
                "route": "/api/jobs/%s/log" % job_id},
        "worktree": record.get("worktree") or done.get("worktree") or "",
        "archived": archived,
    }


def read_file_from(path, offset):
    """`(text, served_offset, next_offset, size)` for a byte-offset read of a plain file.

    Mirrors `bus.read_from`'s offset semantics for the *log*, with two deliberate differences:

    * **No half-line trimming.** A log is not JSONL and its consumer is a human or a
      terminal, so withholding a partial last line would hide the very output somebody is
      watching for.
    * **`next_offset` counts the RAW bytes read, not the encoded length of the decoded text.**
      A job's log is arbitrary bytes (a child can print anything), and
      `bytes.decode(errors="replace")` turns one bad byte into a three-byte replacement
      character — so computing the next cursor from the decoded string would drift the
      reader's position permanently, further with every bad byte.

    `served_offset` is where the returned bytes actually begin, for the same reason
    `/api/bus` sends a header (CONTRACT §16.3).
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return "", 0, 0, 0
    try:
        start = max(0, int(offset))
    except (TypeError, ValueError):
        start = 0
    if start > size:
        start = 0
    try:
        with open(path, "rb") as f:
            f.seek(start)
            raw = f.read()
    except OSError:
        return "", start, start, size
    return raw.decode("utf-8", "replace"), start, start + len(raw), size


def sessions_module():
    """`galaxybrain.sessions` if it is installed on this runner, else None.

    Imported lazily and guarded on purpose. The module is W2-C's and lands separately; a
    Windows runner is explicitly a jobs-only shape with no tmux at all (D-20/OQ9), so
    "sessions are absent" is a real deployment, not only a mid-build state. The two session
    routes then answer 503 naming what is missing, which is a better answer than a 500 and a
    much better answer than pretending there are no sessions.
    """
    try:
        from . import sessions as sessions_mod
    except Exception:
        return None
    return sessions_mod


def sessions_payload():
    """`GET /api/sessions` — whatever `sessions.list_sessions()` reports, plus availability."""
    mod = sessions_module()
    if mod is None:
        return None
    listing = mod.list_sessions()
    rows = list(listing) if isinstance(listing, (list, tuple)) else []
    return {"count": len(rows), "sessions": rows}


def anonymous_health_payload():
    """`GET /api/health` for a caller with no identity (bare loopback): `ANONYMOUS_HEALTH_KEYS`
    and nothing else. Built from scratch rather than filtered from `health_payload`, so a key
    added there later cannot leak here by default."""
    return {
        "ok": True,
        "version": __version__,
        "methods": list(ALLOWED_METHODS),
        "routes": [route.to_dict() for route in ROUTES],
    }


def health_payload(ctx):
    """`GET /api/health`. Every section is wrapped: this route answers or nothing does.

    Publishes the route table (`routes`, `methods`) so D-18's enumeration can be performed
    by a harness that never imports this module — the table the server routes with is the
    table it reports, because both read `ROUTES`.

    `agent_auth` is `creds.agent_auth_expiry()`: timestamps, a subscription tier, and the
    verification **state** — **never a token, not even truncated** (CONTRACT §6). That field is
    the whole reason a conductor can refuse to place a job on a runner whose auth dies mid-job;
    it is **measured here and judged there**, by `creds.auth_ok_from_health` on the conductor
    (CONTRACT §16.14). The split is deliberate: the runner does not know how long the
    conductor's next job will run, so it publishes evidence and no verdict.

    `state` carries the three-state answer §16.13 ruled for: `verified-ok` /
    `verified-expired` when a timestamp was read (linux, the file), `unverifiable` when
    presence is provable and the expiry is not (darwin, the Keychain — reading it would need
    `security -w`, i.e. the token in this process), plus `absent` and `malformed`. `source`
    says which of those two stores answered. A conductor that saw only a boolean here would
    have to choose between refusing every darwin machine and trusting every one of them.
    """
    counts = _safe(job_counts, {})
    payload = {
        "ok": True,
        "runner": ctx.name,
        "fingerprint": ctx.fingerprint,
        "labels": dict(ctx.labels),
        "version": __version__,
        "python": _safe(platform.python_version, ""),
        "platform": _safe(lambda: platform.system().lower(), ""),
        "bind": {"addr": ctx.bind, "port": ctx.port},
        "addresses": _safe(ctx.addresses, []),
        "started_at": ctx.started_at,
        "uptime_s": ctx.uptime_s(),
        "now": now(),
        "jobs": counts,
        "jobs_running": _safe(ctx.jobs_running, 0),
        # The fallback is `absent`, which REFUSES placement. `agent_auth_expiry` is written not
        # to raise, so reaching this means the reader itself broke — and the safe direction for
        # a broken auth reader is the one that costs a placement, not the one that spends a
        # worktree on a job that dies at 3am.
        "agent_auth": _safe(creds.agent_auth_expiry,
                            {"present": False, "expires_at": None,
                             "refresh_expires_at": None, "subscription": "",
                             "state": creds.STATE_ABSENT, "source": creds.SOURCE_NONE,
                             "path": ""}),
        # The GENERALISED auth map: `{kind: {present, auth}}` for every agent this runner knows
        # (claude, codex, ...), so the conductor's placement gate can refuse a job whose agent
        # is absent or unauthed HERE, by name — the same §6/§16.14 discipline as `agent_auth`,
        # past one vendor. `agent_auth` stays as claude's authoritative top-level field so the
        # proven gate is untouched; `agents["claude"]` mirrors it for uniformity. Never a token
        # (each probe returns timestamps/state only), so it is as safe on the bus as `agent_auth`.
        "agents": _safe(agents.probe_all, {}),
        "bus": _safe(_bus_health, {"path": "", "size": 0, "readable": False}),
        "sessions": _safe(_sessions_health, {"available": False, "count": 0}),
        # Security review N1: how many rendered screens were served and refused, per caller name. Counts
        # only: never a session name, never a byte of what was on a screen.
        "screen": _safe(screen_mod.GATE.counters, {}),
        "methods": list(ALLOWED_METHODS),
        "routes": [route.to_dict() for route in ROUTES],
        # Review R3: an operator (or the conductor) reading health can see that this node has
        # widened loopback to the conductor role. Authenticated callers only: this function
        # is never called for an anonymous one.
        "loopback_trusted": _safe(transport.loopback_trusted, False),
    }
    return payload


#: The last `loopback-trusted` state `watch_loopback_trust` saw: None until the first look.
_TRUST_SEEN = {"trusted": None}


def watch_loopback_trust(name, source, out=None):
    """Surface the `loopback-trusted` opt-in from the daemon (review R3). Never raises.

    Called once at startup and on every daemon tick. When the opt-in is honoured and was not
    on the last look (startup included), one stderr line and ONE `loopback-trusted` bus event:
    a node that just widened loopback to the conductor role is a security fact, so it is not
    quiet information. Turning it off is one stderr line and no event. A file that is present
    but refused (`transport.LOOPBACK_TRUST_REFUSALS`) is a rate-limited
    `loopback-trust-ignored` event, the same report a request makes. Returns the event state it
    wrote, or "".
    """
    try:
        trusted, reason = transport.loopback_trust_status()
    except Exception:                                      # noqa: BLE001
        return ""
    stream = out if out is not None else sys.stderr
    was = _TRUST_SEEN["trusted"]
    _TRUST_SEEN["trusted"] = trusted
    wrote = ""
    if trusted and not was:
        path = transport.loopback_trust_path()
        _say(stream, "fabricd: WARNING %s is present: every loopback caller is the conductor on "
                     "every route, bearer or no bearer. Never set this on a node that is "
                     "forwarded, proxied or tunnelled (docs/MIGRATION-loopback-identity.md)"
             % path)
        try:
            bus.append(events.fabric_event(
                "loopback-trusted", name, {"path": path, "trusted": True},
                "%s: loopback-trusted is ON, so loopback is the conductor on every route" % name,
                source))
            wrote = "loopback-trusted"
        except Exception:                                  # noqa: BLE001
            pass
    elif was and not trusted:
        _say(stream, "fabricd: loopback-trusted is off: loopback confers no identity again")
    if reason in transport.LOOPBACK_TRUST_REFUSALS:
        if report_loopback_trust_refusal(reason, name, source):
            _say(stream, "fabricd: ignoring %s (%s)" % (transport.loopback_trust_path(), reason))
            wrote = wrote or "loopback-trust-ignored"
    return wrote


def report_loopback_trust_refusal(reason, name, source):
    """One rate-limited `loopback-trust-ignored` per reason per hour (review R2: ignore it AND
    report it, never raise). True when a line was written."""
    path = transport.loopback_trust_path()
    return limited_event("loopback-trust-ignored", reason, LOOPBACK_TRUST_EVENT_S,
                         {"path": path, "reason": reason},
                         "ignored %s: %s (loopback stays anonymous)" % (path, reason),
                         name, source)


def _say(stream, line):
    try:
        stream.write(line + "\n")
        stream.flush()
    except Exception:                                      # noqa: BLE001
        pass


def _bus_health():
    path = bus.bus_path()
    return {"path": path, "size": bus.size(), "readable": os.path.exists(path)}


def _sessions_health():
    mod = sessions_module()
    if mod is None:
        return {"available": False, "count": 0,
                "note": "galaxybrain.sessions is not installed on this runner"}
    listing = mod.list_sessions()
    rows = list(listing) if isinstance(listing, (list, tuple)) else []
    return {"available": True, "count": len(rows)}


# ----- the handler ---------------------------------------------------------


class RunnerHandler(BaseHTTPRequestHandler):
    """GET-only, by construction rather than by review.

    `do_GET` is the only `do_*` method defined. `__getattr__` answers every other
    `do_<METHOD>` — including verbs that do not exist yet — with one 405 sender, so the
    refusal is not a list that can fall out of date, and no mutating request ever reaches
    routing, state, or auth.
    """

    protocol_version = "HTTP/1.1"
    server_version = "fabricd/" + __version__
    sys_version = ""

    ctx = None                      # a Context, set by serve()

    def log_message(self, fmt, *args):
        pass                        # the access log is noise nobody reads

    # -- the method wall ---------------------------------------------------

    def __getattr__(self, name):
        """Any `do_<METHOD>` other than `do_GET` is 405. Everything else is a real miss.

        Scoped to the `do_` prefix so a genuine typo elsewhere in this class still raises
        `AttributeError` instead of being silently answered with an HTTP response — a
        catch-all `__getattr__` that swallowed every miss would turn a bug into a 405 and
        hide it forever.

        `BaseHTTPRequestHandler.handle_one_request` does `hasattr(self, "do_" + command)`
        and sends 501 when it is False. 501 says "this server does not implement that
        verb"; 405 says "not on this resource, and here is what is". The contract asks for
        the second, and the second is also the stronger claim, because it is made per route.
        """
        if name.startswith("do_"):
            method = name[3:]
            return lambda: self._method_not_allowed(method)
        raise AttributeError(name)

    def _method_not_allowed(self, method):
        """405 with `Allow: GET`. No routing, no auth, no state read on the way here."""
        path = self.path.split("?", 1)[0]
        route = self._match(path)
        self._json({
            "error": "method not allowed",
            "method": method,
            "path": path,
            "allow": list(ALLOWED_METHODS),
            "known_route": bool(route),
            "why": "a runner's entire inbound surface is read-only: jobs arrive because "
                   "the runner pulls the conductor's bus, and no inbound route can cause "
                   "execution or mutation (CONTRACT §10.1, PLAN D-10). Cancellation flows "
                   "by pull too — there is deliberately no cancel route.",
        }, 405, headers=[("Allow", ", ".join(ALLOWED_METHODS))])

    # -- plumbing ----------------------------------------------------------

    def _json(self, obj, code=200, headers=()):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _text(self, text, code=200, headers=(), content_type="text/plain; charset=utf-8"):
        body = text.encode("utf-8") if isinstance(text, str) else text
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _query(self):
        if "?" not in self.path:
            return {}
        raw = urllib_parse.parse_qs(self.path.split("?", 1)[1], keep_blank_values=True)
        return dict((k, v[0]) for k, v in raw.items())

    def _offset(self, query, key="from", default=0):
        try:
            return max(0, int(query.get(key, default)))
        except (TypeError, ValueError):
            return default

    def _match(self, path):
        for route in ROUTES:
            params = route.match(path)
            if params is not None:
                return (route, params)
        return None

    # -- the guard ---------------------------------------------------------

    def _from_loopback(self):
        """THE SOCKET PEER, never a header.

        `X-Forwarded-For` is set by whatever is in front of us and by anything that felt
        like sending one, so reading it here would mean one header grants local access —
        and local access on a runner is the whole token bypass. `cockpitd` draws this exact
        line for this exact reason; the consequence there is that its nginx must present
        the token like any other client, and the consequence here is the same for any proxy
        anybody ever puts in front of a runner.
        """
        peer = (self.client_address or ("",))[0] or ""
        return peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _authorized(self):
        """True when `_principal()` names a caller. Kept for the callers that only need yes/no."""
        return self._principal() is not None

    def _principal(self):
        """Who is calling: a per-node credential, or — while the legacy switch is on — the
        shared token. None refuses. A bare loopback caller is None too (anonymous, like an
        unauthenticated LAN peer); `do_GET` lets it read `/api/health` and nothing else.

        The one exception is the per-node opt-in `loopback-trusted` (off by default): while
        that file exists, loopback is the conductor on every route, exactly the pre-2026-11-27
        rule, bearer or no bearer. It is checked first so the opt-in restores that rule
        byte-for-byte rather than a variant of it.

        The default path is `transport.resolve_bearer`, which reads `peer-tokens`, its
        tombstones, `admitted-peers` and the legacy switch on every call — so revoking,
        deleting a line or switching legacy off bites on the next request with no restart
        (D-19). A per-node success is counted for the sunset (M-6); a legacy hit, a legacy
        refusal and a revoked or un-admitted credential each leave a rate-limited event.

        `ctx.token` is an explicit override for tests, and `ctx.token == ""` means no bearer
        is accepted at all. It never widens anything.
        """
        if self._from_loopback():
            trusted, reason = transport.loopback_trust_status()
            if trusted:
                return {"kind": "loopback", "role": "conductor", "name": ""}
            if reason in transport.LOOPBACK_TRUST_REFUSALS:
                ctx = self.ctx if self.ctx is not None else Context()
                report_loopback_trust_refusal(reason, ctx.name, ctx.source)
        presented = transport.bearer_token(self.headers.get("Authorization"))
        if not presented:
            return None
        ctx = self.ctx
        if ctx is not None and ctx.token is not None:
            if ctx.token and hmac.compare_digest(str(ctx.token), str(presented)):
                return {"kind": "ctx", "role": "conductor", "name": ""}
            return None
        verdict = transport.resolve_bearer(presented)
        source = (self.client_address or ("",))[0] or ""
        if verdict["ok"]:
            if verdict["kind"] == "peer":
                transport.note_auth_success(verdict["name"], verdict["fingerprint"])
            elif self._from_loopback() and \
                    (getattr(self, "path", "") or "").split("?", 1)[0] in ANONYMOUS_PATHS:
                # served from loopback with no bearer at all, so not a dependency on the shared
                # token: its own count, no sunset reset and no legacy-auth event (the security review, 12-05)
                transport.note_legacy_loopback_hit(source, self.headers.get("User-Agent") or "")
            else:
                transport.note_legacy_hit(source)
                self._limited_event("legacy-auth", source, LEGACY_EVENT_S,
                                    {"source_ip": source},
                                    "the shared legacy token was used from %s" % source)
            return verdict
        reason = verdict.get("reason")
        if reason == "legacy-off":
            self._limited_event("legacy-auth-refused", source, REFUSED_EVENT_S,
                                dict(self._refusal_detail(), source_ip=source),
                                "refused the shared legacy token from %s: the switch is off"
                                % source)
        elif reason in ("revoked", "not-admitted"):
            self._limited_event("auth-refused", "%s|%s|%s" % (source, reason, verdict["name"]),
                                REFUSED_EVENT_S,
                                dict(self._refusal_detail(), source_ip=source, reason=reason,
                                     name=verdict.get("name", ""),
                                     fingerprint=verdict.get("fingerprint", "")),
                                "refused %s credential for %s from %s"
                                % (reason, verdict.get("name", "?"), source))
        elif reason == "unknown":
            # S-7: a bearer nobody issued, aggregated to one line per source per minute; the
            # next line carries how many were held back (`suppressed`).
            self._limited_event("auth-refused", "%s|unknown" % source, REFUSED_EVENT_S,
                                dict(self._refusal_detail(), source_ip=source,
                                     reason="unknown"),
                                "refused an unrecognised bearer from %s" % source)
        return None

    def _refusal_detail(self):
        """Which request was refused: method, path without its query, and User-Agent, cleaned
        by `refusal_request_detail`. THE RULE FOR EVERY READER (review N3 on 429728f3): `path`
        and `ua` are the caller's own words and stay in this payload. Nothing that mints an ask,
        a pin, a notification or a `msg` from a refusal may copy them: fixed template text and
        identifiers (`source_ip`, `reason`, `name`, `fingerprint`, `method`, `query`) only. No
        such minter exists in this repository today; the `msg` here is the fixed template. The limiter's key does not include these, so varying them
        cannot multiply events; the `msg` is unchanged (federation's templates), and these keys
        are not in federation.PAYLOAD_SPECS, so they stay on this node's own bus."""
        headers = getattr(self, "headers", None)
        ua = headers.get("User-Agent") if headers is not None else ""
        return refusal_request_detail(getattr(self, "command", ""), getattr(self, "path", ""),
                                      ua)

    def _limited_event(self, state, key, interval_s, payload, msg):
        """At most one `state` event per `key` per `interval_s`; the next one carries how many
        were held back (`suppressed`), so a flood is one line with a count (S-7). A flood that
        STOPS is reported too: `flush_held_events`, called from the daemon's tick, emits the
        held count once the window has passed with no further event (review F1 on a90f1bf)."""
        ctx = self.ctx if self.ctx is not None else Context()
        limited_event(state, key, interval_s, payload, msg, ctx.name, ctx.source)

    def _deny(self):
        self._json({
            "error": "a bearer token is required",
            "hint": "Authorization: Bearer <this node's per-node credential for this peer, "
                    "or the shared token while the legacy switch is on>. A loopback socket "
                    "peer confers no identity, and the peer address is taken from the socket, "
                    "never from a header.",
        }, 401, headers=[("WWW-Authenticate", "Bearer")])

    # -- routing -----------------------------------------------------------

    def do_GET(self):
        # AUTHORIZE FIRST, before even deciding whether the route exists. The 404 body lists
        # every route, so answering it ahead of the guard handed an unauthenticated
        # non-loopback peer a complete map of the surface — and confirmation that this is a
        # Galaxy Brain runner at all — from a single unauthenticated request.
        #
        # The disclosure itself is small: the routes are in `docs/API.md` in a public repo, so
        # a scanner learns nothing it could not read. The ORDER is the point. "No public
        # exposure — enforced in code, not documented as a wish" (CONTRACT §0 rule 6) is not
        # served by a daemon that answers one question before asking who is calling, and the
        # next thing added to that 404 will not necessarily be public.
        #
        # A token-bearing caller still gets its 404. An unauthenticated caller sees 401, and
        # since 2026-11-27 that includes a bare loopback one (loopback confers no identity),
        # with the single exception of `/api/health` from loopback (ANONYMOUS_PATHS).
        path = self.path.split("?", 1)[0]
        principal = self._principal()
        if principal is None:
            if path in ANONYMOUS_PATHS and self._from_loopback():
                principal = {"kind": "anonymous", "role": "anonymous", "name": ""}
            else:
                return self._deny()
        self._caller = principal
        found = self._match(path)
        if found is None:
            return self._json({"error": "no such route", "path": path,
                               "routes": [r.path for r in ROUTES]}, 404)
        route, params = found
        if principal.get("kind") == "legacy" and not route.legacy:
            return self._deny()
        if principal.get("role") == "anonymous" and route.path not in ANONYMOUS_PATHS:
            return self._deny()                    # unreachable by construction; kept as a guard
        if principal.get("role") == "runner" and route.path not in RUNNER_PATHS:
            return self._json({"error": "a runner credential may not call this route",
                               "route": route.path, "allowed": list(RUNNER_PATHS)}, 403)
        try:
            handler = getattr(self, "_route_" + route.handler)
            return handler(params, self._query())
        except (BrokenPipeError, ConnectionResetError):
            return None
        except Exception as exc:                   # noqa: BLE001
            # A 500 with the exception TYPE and no message: an exception string can quote a
            # path, an env value, or a line of a credential file, and this response goes to
            # whoever holds the token. The daemon's own stderr keeps the detail.
            return self._json({"error": "internal error", "type": type(exc).__name__,
                               "route": route.path}, 500)

    # -- routes ------------------------------------------------------------

    def _identity_headers(self):
        """`X-Fabric-Fingerprint`, so a caller can tell this machine from whoever held the
        address before it (`transport.check_fingerprint`). Only ever on an authorized response:
        `do_GET` has already refused everyone else."""
        if self._anonymous():
            return []                              # Review R1: the fingerprint is recon
        fp = getattr(self.ctx, "fingerprint", "") if self.ctx is not None else ""
        return [(transport.FINGERPRINT_HEADER, fp)] if fp else []

    def _anonymous(self):
        return (getattr(self, "_caller", None) or {}).get("role") == "anonymous"

    def _take_report(self):
        """A runner's address report riding this `/api/bus` read (`addresses.py`).

        Recorded into the conductor's address book, and a change goes on the bus as
        `runner-address-changed`. Never allowed to cost the caller its read: the verdict goes
        back in a header and every failure is a verdict, not a 500. The source address is the
        socket peer, the same rule `_from_loopback` keeps — never a header.
        """
        raw = self.headers.get(transport.REPORT_HEADER)
        if not raw:
            return []
        refused = self._foreign_report(raw)
        if refused:
            return [(transport.REPORT_RESULT_HEADER, refused)]
        try:
            from . import addresses
            source = getattr(self.ctx, "source", "") if self.ctx is not None else ""
            verdict = addresses.accept_report(
                raw, seen_from=(self.client_address or ("",))[0] or "", source=source)
        except Exception as exc:                   # noqa: BLE001
            verdict = "ignored: %s" % type(exc).__name__
        return [(transport.REPORT_RESULT_HEADER, verdict)]

    def _foreign_report(self, raw):
        """A per-node caller may report only its OWN address. The report names its fingerprint
        in the body, so before per-node credentials any token-holder could claim another
        runner's address, evict it, and have the conductor send that runner's credential to
        an address it chose (design S-8). The caller's fingerprint now comes from its
        credential, so a mismatch is refused and leaves a rate-limited event. The legacy token
        keeps today's behaviour until the switch is off. A bare loopback caller never gets
        here (it is anonymous and cannot reach `/api/bus`); a trusted loopback caller (the
        `loopback-trusted` opt-in) keeps the old behaviour with the rest of that rule.
        Returns the verdict string for a refusal, else "".
        """
        caller = getattr(self, "_caller", None) or {}
        if caller.get("kind") != "peer":
            return ""
        try:
            from . import addresses
            claimed = addresses.decode_report(raw).get("fingerprint", "")
        except Exception:                          # noqa: BLE001
            return ""                              # accept_report gives the real verdict
        if claimed == caller.get("fingerprint"):
            return ""
        source = (self.client_address or ("",))[0] or ""
        self._limited_event("address-report-refused", "%s|%s" % (source, caller.get("name")),
                            REFUSED_EVENT_S,
                            {"source_ip": source, "name": caller.get("name", ""),
                             "fingerprint": caller.get("fingerprint", ""),
                             "claimed": claimed},
                            # `claimed` is the peer's unchecked string: payload only, never the template
                            "refused %s's address report naming another node's fingerprint"
                            % caller.get("name", "?"))
        return "ignored: the report names another node's fingerprint"

    def _route_health(self, params, query):
        if self._anonymous():
            return self._json(anonymous_health_payload(), headers=self._identity_headers())
        ctx = self.ctx if self.ctx is not None else Context()
        return self._json(health_payload(ctx), headers=self._identity_headers())

    def _route_bus(self, params, query):
        """The server side of `transport.fetch_since`.

        `X-Fabric-Bus-Offset` names the first byte of the body (CONTRACT §16.3). It is derived
        as `new_offset - len(body)` rather than recomputed from `from=` and the file size, for
        two reasons:

        * **It is race-free.** `bus.read_from` decides whether to reset to 0 by comparing the
          requested offset against the size *it* saw; a second `os.path.getsize` here could
          see a file that has since grown and conclude the opposite, which would state an
          offset for bytes that started somewhere else. Deriving it from the read's own return
          value cannot disagree with the read.
        * **It makes the client's cursor land exactly on `new_offset`.** `fetch_since` computes
          `served + len(received_body)`, so stating `new_offset - len(body)` guarantees the two
          machines agree on the position, which is the only number that has to be exact.

        The header is what federation's shrink detection reads (a stated offset below its own
        cursor is the one available signal that the origin's file was truncated), and it is
        always sent — a peer that will not say where its bytes start cannot be mirrored safely
        (CONTRACT §16.9, which makes federation fail closed on its absence).

        SERVED IN RAW BYTES, never decoded. The first version read through `bus.read_from` and
        subtracted a re-encoded length, which was the mirror image of the drift removed from
        `read_from` itself on 2026-08-17: `errors="replace"` turns one invalid byte into U+FFFD,
        which re-encodes to three, so the header understated the start by 2 bytes per invalid
        byte AND the body was the substituted copy — the origin's real bytes unrecoverable by
        any client. Latent, because `json.dumps` cannot emit invalid UTF-8; fixed anyway,
        because a replication route that cannot reproduce its source's bytes is not one.
        Found by W3-A while proving §16.9 end-to-end.
        """
        asked = self._offset(query)
        raw, new_offset = bus.read_bytes_from(asked)
        served = max(0, new_offset - len(raw))
        # `_text` passes bytes through untouched, so no second sender is needed.
        # The generation names the bus FILE these bytes came from, so a mirror can tell a
        # rotated origin from a growing one when the sizes cannot (CONTRACT §16.3). Read, not
        # minted, here: serving a GET must not create state (§16.27), and a route that minted
        # a generation would hand every reader a fresh identity for an unchanged file — the
        # false-rotation alarm this is supposed to prevent. `""` when there is none, which the
        # client reads as "no information" and falls back to the size check.
        headers = [
            (transport.OFFSET_HEADER, str(served)),
            ("X-Fabric-Bus-Next-Offset", str(new_offset)),
            ("X-Fabric-Bus-Size", str(bus.size())),
        ]
        generation = bus.read_generation(mint_if_absent=False)
        if generation:
            headers.append((transport.GENERATION_HEADER, generation))
        headers.extend(self._remote_send_headers())
        headers.extend(self._identity_headers())
        headers.extend(self._take_report())
        return self._text(raw, 200, headers=headers)

    def _remote_send_headers(self):
        """The remote-send state on a bus answer. The plain header is a CLAIM ("on"/"off") that a runner lets switch it off
        and never on (finding F1 on 8f23ba31). The PROOF is added only when: this machine is the conductor, the switch is on,
        the caller is a per-node peer (never the legacy token) and it sent a well-formed nonce. It is the conductor's signature
        over that nonce and the kill epoch (`remotesig.sign_statement`), at most one new signature per peer per
        `remotesig.PROOF_SIGN_MIN_S` (`sign_statement_limited`, N3: one spawn of ssh-keygen each). On the conductor every read
        here also keeps the kill epoch (`remotesig.observe_kill`)."""
        if os.path.exists(transport.conductor_path()):
            return [(transport.REMOTE_SEND_HEADER, "on" if federation.remote_send_on() else "off")]
        on, epoch = remotesig.observe_kill()
        out = [(transport.REMOTE_SEND_HEADER, "on" if on else "off")]
        nonce = str(self.headers.get(transport.REMOTE_SEND_NONCE_HEADER) or "").strip()
        caller = getattr(self, "_caller", None) or {}
        if on and remotesig.NONCE_RE.match(nonce) and caller.get("kind") == "peer":
            proof, _problem = remotesig.sign_statement_limited(caller.get("fingerprint"), nonce, epoch)   # bounded per peer (N3)
            if proof:
                out.append((transport.REMOTE_SEND_PROOF_HEADER, proof))
        return out

    def _no_job_body(self):
        """ONE answer for every refusal on the job-bodies route, so it cannot be used to learn
        which shas exist, which jobs are live, or whether this machine is the conductor."""
        return self._json({"error": "no such job body"}, 404)

    def _caller_fingerprint(self):
        """The fingerprint the job-bodies route authorizes against, or "".

        A per-node credential carries its fingerprint. A loopback caller that presents a
        per-node bearer (a co-located runner with its own state home) is that peer; a bare
        loopback caller is this machine's own identity. The `ctx.token` test override carries
        no identity and gets "".
        """
        caller = getattr(self, "_caller", None) or {}
        kind = caller.get("kind")
        if kind == "peer":
            return str(caller.get("fingerprint") or "")
        if kind == "loopback":
            presented = transport.bearer_token(self.headers.get("Authorization"))
            if presented:
                verdict = transport.resolve_bearer(presented)
                if verdict.get("ok") and verdict.get("kind") == "peer":
                    return str(verdict.get("fingerprint") or "")
                return ""
            # Review R5: a BARE loopback caller has NO identity here. It used to read as this
            # machine's own fingerprint, so any local process could fetch the conductor's own
            # jobs' bodies with no credential. The local runner reads the store file directly
            # (review C6), and a co-located runner with its own state presents its bearer.
            return ""
        return ""

    def _route_job_body(self, params, query):
        """`GET /api/job-bodies/<digest>` — the argv of a job assigned to the caller.

        Order, each step before anything it could leak: the digest's shape (a non-hex or
        wrong-length value is 404 and never reaches the filesystem), then "is this machine the
        conductor", then "is the caller the assignee of a LIVE job carrying this sha" (review
        R1, answered from this conductor's own bus), then the hardened, capped read. Every
        refusal is the same 404. The body is served as stored; the runner verifies it. No byte
        of it is logged (N1).
        """
        digest = params.get("digest") or ""
        if not SHA256_RE.match(digest):
            return self._no_job_body()
        if os.path.exists(transport.conductor_path()):
            return self._no_job_body()
        fingerprint = self._caller_fingerprint()
        if not fingerprint or not jobbodies.assignee_may_read(digest, fingerprint):
            return self._no_job_body()
        try:
            raw = jobbodies.read_body(digest)
        except (jobbodies.BodyStoreError, ValueError, OSError):
            return self._no_job_body()
        return self._text(raw, 200, headers=self._identity_headers(),
                          content_type="application/json")

    def _route_remote_send_text(self, params, query):
        """`GET /api/remote-send-text/<rid>`: the text of one remote-send request, which never travels on a bus (the default-on
        ruling of 2026-12-08). Every refusal is the same 404, decided before anything is read: a malformed id, this machine
        not being the conductor, the kill file, a caller that is not a per-node peer (the legacy token and a bare loopback
        caller never qualify), a record that is missing, stale or unsafe, and a caller whose name is not the request's
        `to_host`. The text itself is never logged."""
        rid = params.get("rid") or ""
        nothing = lambda: self._json({"error": "no such request"}, 404)    # noqa: E731
        if not remotesig.RID_RE.match(rid) or os.path.exists(transport.conductor_path()) \
                or not federation.remote_send_on():
            return nothing()
        caller = getattr(self, "_caller", None) or {}
        if caller.get("kind") != "peer" or not caller.get("name"):
            return nothing()
        rec = remotesig.read_text(state_home(), rid, time.time())
        if rec is None or rec.get("to_host") != str(caller.get("name")).strip().lower():
            return nothing()
        return self._json({"rid": rid, "text": rec["text"]}, 200, headers=self._identity_headers())

    def _route_sse(self, params, query):
        """Live tail. `id:` is the byte offset of the END of the line just sent.

        So `Last-Event-ID` is a resume point, not a re-read point: reconnecting with it
        delivers the next line and not the last one again. This is the rule `cockpitd`
        already uses on its own `/events`, and reusing it means a cockpit that watches a
        conductor and a runner has one notion of position, not two.

        `Last-Event-ID` beats `?from=`, because a browser `EventSource` reconnects to the
        same URL it was given and can only express the new position in the header. With
        neither, the default is the current end of the bus: a UI attaching to a live tail
        wants what happens next, and a client that wants history says so with `from=0`.

        One residual, named rather than hidden: the per-line ids are a running sum of the
        *decoded* lines' encoded lengths, so on a bus line containing invalid UTF-8 an
        intermediate id would be a few bytes off (`bus.read_from` now advances by raw bytes,
        deliberately, and does not report how the two differ). Bus lines are `json.dumps`
        output and are therefore always valid UTF-8, so this is latent rather than live — the
        same class of latency W1-A documents in `read_from` itself. The per-chunk cursor
        (`offset = new_offset`) is exact regardless.
        """
        start = None
        header = self.headers.get("Last-Event-ID")
        if header is not None:
            try:
                start = max(0, int(str(header).strip()))
            except (TypeError, ValueError):
                start = None
        if start is None and "from" in query:
            start = self._offset(query)
        if start is None:
            start = bus.size()

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Fabric-Bus-Offset", str(start))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        stop = self.ctx.stop if self.ctx is not None else threading.Event()
        offset = start
        last_beat = time.time()
        try:
            self.wfile.write(b": open\n\n")
            self.wfile.flush()
            while not stop.is_set():
                text, new_offset = bus.read_from(offset)
                if text:
                    cursor = max(0, new_offset - _byte_len(text))
                    for raw in bus.split_lines(text, True):
                        cursor += _byte_len(raw)
                        line = raw.rstrip("\n")
                        if not line.strip():
                            continue
                        self.wfile.write(("id: %d\ndata: %s\n\n" % (cursor, line))
                                         .encode("utf-8"))
                    self.wfile.flush()
                    offset = new_offset
                    last_beat = time.time()
                elif time.time() - last_beat > KEEPALIVE_S:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    last_beat = time.time()
                else:
                    stop.wait(STREAM_POLL_S)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        return None

    def _route_jobs(self, params, query):
        raw = query.get("limit", "")
        try:
            limit = int(raw) if raw != "" else JOBS_LIMIT_DEFAULT
        except ValueError:
            limit = 0
        if limit < 1:
            return self._json({"error": "limit must be a positive integer", "limit": raw,
                               "max": JOBS_LIMIT_MAX}, 400)
        limit = min(limit, JOBS_LIMIT_MAX)
        before = query.get("before") or None
        try:
            payload = jobs_payload(limit=limit, before=before)
        except ValueError:
            return self._json({"error": "before is not a job id", "before": before}, 400)
        payload["limit"] = limit
        payload["runner"] = self.ctx.name if self.ctx is not None else ""
        return self._json(payload)

    def _route_job(self, params, query):
        try:
            payload = job_payload(params["job_id"])
        except ValueError:
            # An unsafe job_id (a path escape) — refused by claim._safe_job_id rather than
            # sanitized, because a "cleaned" id names a file nobody can find again.
            return self._json({"error": "not a job id", "job_id": params["job_id"]}, 400)
        if payload is None:
            return self._json({"error": "no such job", "job_id": params["job_id"]}, 404)
        return self._json(payload)

    def _route_job_log(self, params, query):
        """The child's stdout+stderr by byte offset.

        NOTE, and reported rather than smoothed over: `docs/EVENTS.md` §5.2 says the log is
        "not fetchable over any route in phase 1", while CONTRACT §10.1 lists this route.
        The contract is authoritative, so the route exists — but §4.3 requires the log to
        persist and §6 names it the one surface where a `needs:` value could linger, so this
        route hands a token-holder the file that argument was about. Flagged in the W2-A
        report as a real conflict with a security dimension, not a typo.
        """
        job_id = params["job_id"]
        try:
            path = claim.log_path(job_id)
        except ValueError:
            return self._json({"error": "not a job id", "job_id": job_id}, 400)
        if not os.path.exists(path):
            # An archived job's log answers from the archive (jobarchive.py), so its id and
            # its log route keep resolving after the move.
            base = archived_job_dir(job_id)
            if base is not None:
                path = os.path.join(base, job_id + ".log")
        if not os.path.exists(path):
            return self._json({"error": "no log for this job", "job_id": job_id}, 404)
        text, served, next_offset, size = read_file_from(path, self._offset(query))
        return self._text(text, 200, headers=[
            ("X-Fabric-Log-Offset", str(served)),
            ("X-Fabric-Log-Next-Offset", str(next_offset)),
            ("X-Fabric-Log-Size", str(size)),
        ])

    def _route_sessions(self, params, query):
        payload = sessions_payload()
        if payload is None:
            return self._json(_no_sessions(), 503)
        payload["runner"] = self.ctx.name if self.ctx is not None else ""
        return self._json(payload)

    def _route_session_stream(self, params, query):
        """Read-only output stream. Opening it is attach; closing it is detach.

        Both emit observer-lifecycle bus events (CONTRACT §11), and they mean exactly
        "somebody started/stopped reading". **No input parameter exists and none is coming**
        — writing into a gb session over the network is keystroke entry off-box, which
        the security boundary forbids; human interactive attach is
        `ssh -t <runner> tmux attach`, the operator's own credentialed hands (CONTRACT §7).

        Resumable by byte offset, which is what makes detach cheap and therefore honest: a
        cockpit that reconnects with `?from=<n>` does not lose the buffer, so closing the
        stream costs nothing and nobody is tempted to hold it open forever.
        """
        mod = sessions_module()
        if mod is None:
            return self._json(_no_sessions(), 503)
        name = params["name"]
        asked = self._offset(query)
        try:
            text, new_offset = mod.read_stream(name, asked)
        except Exception:
            return self._json({"error": "no such session", "name": name}, 404)

        # `sessions.read_stream`'s `new_offset` is AUTHORITATIVE and must not be recomputed
        # from the body: when the ring buffer has wrapped past the requested offset the text
        # begins with an in-band gap notice that is not buffer content, so
        # `new_offset - len(text)` would be short by the notice's length and a reader that
        # trusted it would re-read bytes it already had. The same rule §16.3 imposes on
        # `/api/bus`, arrived at from the other direction.
        served, bounds = _stream_offsets(mod, name, asked)

        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Fabric-Stream-Offset", str(served))
        self.send_header("X-Fabric-Stream-Next-Offset", str(new_offset))
        if bounds is not None:
            # Structural gap reporting, as `sessions.stream_bounds` intends: a client learns
            # that it fell off the back of a bounded live tail by comparing numbers rather
            # than by parsing a human sentence out of the body.
            self.send_header("X-Fabric-Stream-Base", str(bounds[0]))
            self.send_header("X-Fabric-Stream-End", str(bounds[1]))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        started = now()
        self._session_event("session-attached", name, {
            "observer": self._observer(), "mode": "read-only", "stream": "chunked",
            "offset": served})
        stop = self.ctx.stop if self.ctx is not None else threading.Event()
        # Bound BEFORE the try, because the `finally` reads it. Measured: with the assignment
        # after the first write, a client that vanished between the headers and the first chunk
        # made that write raise, and the detach handler then died on an UnboundLocalError — so
        # the attach event stood alone forever and the cockpit's "who is watching this" kept a
        # ghost observer. The one case where a lost detach is unrecoverable is the one where
        # the client left earliest.
        offset = new_offset
        try:
            if text:
                self.wfile.write(text.encode("utf-8"))
                self.wfile.flush()
            while not stop.is_set():
                try:
                    text, new_offset = mod.read_stream(name, offset)
                except Exception:
                    break
                if text:
                    self.wfile.write(text.encode("utf-8"))
                    self.wfile.flush()
                    offset = new_offset
                else:
                    # An IDLE session must still notice a departed client. A write is the only
                    # other thing that would, and by definition there is nothing to write —
                    # so detach would wait for the session to print again, which may be never.
                    if self._client_gone():
                        break
                    stop.wait(STREAM_POLL_S)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self._session_event("session-detached", name, {
                "observer": self._observer(), "mode": "read-only",
                "duration_s": max(0, now() - started), "offset": offset})
        return None

    def _route_session_screen(self, params, query):
        """The session's rendered VISIBLE screen. One request, one capture, nothing else.

        `GET /api/sessions/<name>/screen` (design H2, security review C1-C4). It exists because
        `/stream` frames newline-terminated output and a full-screen TUI writes almost none, so
        `/stream` serves 0 bytes from a full ring; tmux's own rendering of the pane does not.

        What it deliberately is NOT: attach. It emits no `session-attached`/`session-detached`,
        holds no connection, and takes no input — there is no parameter here at all, and
        CONTRACT §7 is untouched. The reader set is `/stream`'s: the same bearer, the same
        `runner`-role 403 (a runner credential reads health, the bus and job bodies only). It is
        closed to the legacy shared token, like every route added after per-node credentials.

        Order: name and record first (404, no fork), then the gate (429, C4), then the capture
        (`sessions.capture_screen`, which does C1-C3). Errors are never an empty 200:
        404 unknown, 409 `no-pane`, 503 backend unavailable.
        """
        mod = sessions_module()
        if mod is None or not hasattr(mod, "capture_screen"):
            return self._json(dict(_no_sessions(), code="backend-unavailable"), 503)
        name = params["name"]
        has_record = getattr(mod, "has_record", None)
        if has_record is not None and not has_record(name):
            return self._json({"error": "no such session", "name": name}, 404)
        client = self._gate_client()
        gate = screen_mod.GATE
        ok, retry_after, scope = gate.admit(client, name)
        if not ok:
            return self._json({"error": "too many screen reads", "code": "rate-limited",
                               "scope": scope, "retry_after": retry_after, "name": name},
                              429, headers=[("Retry-After",
                                             str(max(1, int(-(-retry_after // 1)))))])
        served = False
        try:
            try:
                shot = mod.capture_screen(name)
            except Exception as exc:               # noqa: BLE001 - mapped to a status below
                return self._screen_error(name, exc)
            served = True
            body = {"name": shot.get("name", name), "cols": shot.get("cols"),
                    "rows": shot.get("rows"), "captured_at": shot.get("captured_at"),
                    "text": shot.get("text", ""), "truncated": bool(shot.get("truncated")),
                    "bytes": shot.get("bytes"), "mode": "read-only", "scrollback": False}
            return self._json(body)
        finally:
            gate.release(client, ok=served)

    def _screen_error(self, name, exc):
        """Map `capture_screen`'s refusals to the route's statuses. The message names the
        session and the condition, never a byte of the pane."""
        kind = type(exc).__name__
        if kind == "NoSuchSession" or isinstance(exc, KeyError):
            return self._json({"error": "no such session", "name": name}, 404)
        if kind == "NoPane":
            return self._json({"error": "the session has no live pane", "code": "no-pane",
                               "name": name, "detail": str(exc)[:200]}, 409)
        # The TYPE only, as do_GET's 500 does: a tmux error can quote a configured path.
        return self._json({"error": "the terminal backend is unavailable",
                           "code": "backend-unavailable", "name": name, "type": kind}, 503)

    def _gate_client(self):
        """Who the C4 per-client interval is counted against: the caller's credential name,
        else the socket peer. Never a header."""
        caller = getattr(self, "_caller", None) or {}
        label = caller.get("name") or ""
        if label:
            return "%s:%s" % (caller.get("kind") or "peer", label)
        return "%s@%s" % (caller.get("kind") or "caller",
                          (self.client_address or ("",))[0] or "")

    def _client_gone(self):
        """True once the peer has closed its end of the connection.

        WHY THIS IS NOT OPTIONAL. `/events` can notice a departed client by writing a keepalive
        comment; this route cannot, because its body is **raw pane bytes with no framing** —
        there is no byte we may inject that a reader would not mistake for session output. So
        without this check the only detector is a failing write, and a session that prints
        nothing never writes. Measured before it existed: a chatty session reported
        `session-detached` about 2s after its client left; an **idle** session reported nothing
        at all, and its handler thread stayed alive holding the connection.

        Detecting EOF costs no write: a closed peer makes the socket readable with zero bytes.
        `MSG_PEEK` leaves anything real in the buffer, and since this response set
        `Connection: close`, an unexpected readable byte means a client talking out of turn —
        treated as still-present, because guessing "gone" would cut a live observer off.
        A socket error means gone, which is the direction that emits the event rather than
        leaking the thread.
        """
        conn = getattr(self, "connection", None)
        if conn is None:
            return False
        try:
            readable, _, _ = select.select([conn], [], [], 0)
            if not readable:
                return False
            return conn.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def _observer(self):
        """Who is reading, coarsely. A peer address is not a secret and not an identity."""
        peer = (self.client_address or ("",))[0] or ""
        return "loopback" if self._from_loopback() else (peer or "peer")

    def _session_event(self, state, name, payload):
        """Append an observer-lifecycle event. A failed append never breaks the stream.

        `bus.append` returns False on a full disk and never raises; an observer that could
        not be recorded is still an observer, and dropping the stream to punish the bus
        would be the wrong trade.
        """
        ctx = self.ctx if self.ctx is not None else Context()
        try:
            bus.append(events.session_event(
                state, ctx.name, name, payload,
                "%s %s %s" % (payload.get("observer") or "observer",
                              "attached read-only to" if state == "session-attached"
                              else "detached from", name),
                ctx.source))
        except Exception:
            pass


def _stream_offsets(mod, name, asked):
    """`(served_offset, (base, end) or None)` for a session stream request.

    `served` is where the returned buffer bytes actually begin, which is the requested offset
    unless the buffer has wrapped past it (then the oldest surviving byte) or the offset is
    ahead of the buffer's end (a session recreated under the same name starts a fresh buffer,
    and replaying it silently would show old content at new offsets).

    `stream_bounds` is optional: an older or reduced sessions module without it still serves,
    it just cannot report the gap structurally. Degrading is right — the gap is also stated in
    band by `read_stream` itself.
    """
    bounds_fn = getattr(mod, "stream_bounds", None)
    if bounds_fn is None:
        return asked, None
    try:
        base, end = bounds_fn(name)
    except Exception:
        return asked, None
    if asked < base or asked > end:
        return base, (base, end)
    return asked, (base, end)


def _no_sessions():
    return {
        "error": "sessions are not available on this runner",
        "detail": "galaxybrain.sessions is not installed (a jobs-only runner has no tmux "
                  "surface — D-20/OQ9)",
        "sessions": [],
        "count": 0,
    }


# ----- serving --------------------------------------------------------------


class _LiteralNameServer(ThreadingHTTPServer):
    """`ThreadingHTTPServer` without the reverse-DNS lookup in `server_bind`.

    The stdlib sets `server_name = socket.getfqdn(host)`, which is a reverse
    lookup of the bind address. On macOS that lookup can stall for tens of
    seconds. The first monorepo CI run (48029d7) timed out 18 federation tests
    waiting for a daemon to report its port, and this is the only blocking step
    between bind and that report. Nothing here reads `server_name`, so it is
    the literal address.
    """

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port


def serve(ctx, bind=None, port=None, handler_cls=RunnerHandler):
    """Start the GET-only server. Returns `(httpd, thread)`.

    The bind address goes through `transport.resolve_bind`, which raises `BindRefused` for
    `0.0.0.0`, `::` and every globally-routable address with **no override** — so a runner
    physically cannot serve a public interface, and this function cannot be handed a flag
    that changes that. host-a's primary address is a public IP; a daemon that bound
    it would put a job-execution surface on the open internet (CONTRACT §5.1).

    `port=0` asks the kernel for a free port, which is what tests use, and `ctx.port` is
    updated to the real one so `/api/health` reports where it is actually listening rather
    than what it was asked for.
    """
    addr = transport.resolve_bind(bind if bind is not None else ctx.bind)
    wanted = int(port if port is not None else ctx.port)
    problems = route_table_problems()
    if problems:
        # Refusing to start is the point. A table that has grown a mutating method is not a
        # runner, and starting anyway would serve one while every doc said otherwise.
        raise ValueError("routing table violates CONTRACT §10.1:\n  "
                         + "\n  ".join(problems))

    class _Handler(handler_cls):
        pass

    _Handler.ctx = ctx
    httpd = _LiteralNameServer((addr, wanted), _Handler)
    httpd.daemon_threads = True
    ctx.bind = addr
    ctx.port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever,
                              kwargs={"poll_interval": 0.2}, daemon=True)
    thread.start()
    return httpd, thread


def runner_labels(fingerprint):
    """This machine's labels from the authoritative inventory, or `{}`.

    D-20: `state_home()/runners` is authoritative and **a runner's self-report never
    overrides it**. So health reports what the operator-verified file says about this
    fingerprint, not what the machine thinks about itself — a runner that could label itself
    could place jobs on itself.
    """
    entry = labels_mod.read_inventory().get(fingerprint) or {}
    return dict(entry.get("labels") or {})
